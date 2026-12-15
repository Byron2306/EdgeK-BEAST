"""Shared Ara turn orchestration for linked conversation adapters."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import islice
from pathlib import Path
from time import monotonic, sleep
from typing import Literal

from .ara_persona import (
    SPOKEN_REPLY_RULE,
    build_persona,
    clean_history_reply,
    clean_recollection,
    clean_reply,
    is_persona_leak,
)
from .ara_runtime.events import EventRecord, EventStore


_HISTORY_LIMIT = 28
_TEXT_LIMIT = 4000
_REPLY_LIMIT = 8000
_MEMORY_LIMIT = 5
TurnWriteStatus = Literal["pending", "completed", "failed"]
_WriteRoute = Literal["event_store", "cloud", "local"]


@dataclass(frozen=True)
class SensoryEvidence:
    transcript: str = ""
    acoustic: Mapping | None = None
    visual: tuple[Mapping, ...] = ()
    media: tuple[Mapping, ...] = ()


@dataclass(frozen=True)
class ConversationRequest:
    request_id: str
    scope_session: str
    channel_session: str
    text: str
    evidence: SensoryEvidence
    want_voice: bool = False


@dataclass(frozen=True)
class ConversationResult:
    reply: str
    source: Literal["cloud", "local"]
    model: str
    degraded: tuple[str, ...]
    memory_refs: tuple[str, ...]
    event_head: str | None
    transcript: str = ""


@dataclass(frozen=True)
class _PendingWrite:
    route: _WriteRoute
    channel: str
    request_id: str

    @classmethod
    def read(cls, path: Path) -> _PendingWrite:
        marker = json.loads(path.read_text(encoding="utf-8"))
        if len(marker) == 2:
            # Existing markers came exclusively from the local runtime.
            return cls("local", *marker)
        return cls(*marker)

    def save(self, path: Path) -> None:
        staging = path.with_suffix(".pending.tmp")
        staging.write_text(json.dumps((self.route, self.channel, self.request_id)), encoding="utf-8")
        staging.replace(path)


def _persistence_id(channel: str, request_id: str) -> str:
    # The length prefix separates the channel even when either identifier contains colons.
    identity = f"conversation:{len(channel)}:{channel}:{request_id}"
    if len(identity) <= 128:
        return identity
    return f"conversation-sha256:{hashlib.sha256(identity.encode('utf-8')).hexdigest()}"


def _fingerprint_value(value: object) -> object:
    """Canonicalize logical request data without persisting raw media bytes."""
    if isinstance(value, bytes):
        return {"bytes_sha256": hashlib.sha256(value).hexdigest(), "length": len(value)}
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else {"float": repr(value)}
    if isinstance(value, Mapping):
        return {
            key: _fingerprint_value(value[key])
            for key in sorted(key for key in value if isinstance(key, str))
        }
    if isinstance(value, (list, tuple)):
        return [_fingerprint_value(item) for item in value]
    return {"type": type(value).__name__, "repr": repr(value)}


def _conversation_fingerprint(request: ConversationRequest) -> str:
    payload = {
        "scope_session": request.scope_session,
        "channel_session": request.channel_session,
        "text": request.text,
        "evidence": {
            "transcript": request.evidence.transcript,
            "acoustic": request.evidence.acoustic,
            "visual": request.evidence.visual,
            "media": request.evidence.media,
        },
        "presentation": {"want_voice": request.want_voice},
    }
    encoded = json.dumps(
        _fingerprint_value(payload), sort_keys=True, ensure_ascii=True,
        allow_nan=False, separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def _bounded_value(value: object, depth: int = 0) -> object:
    if isinstance(value, str):
        return value[:240]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if value.bit_length() <= 128 else None
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if depth < 2:
        if isinstance(value, Mapping):
            return {
                key[:64]: _bounded_value(item, depth + 1)
                for key, item in islice(value.items(), 8) if isinstance(key, str)
            }
        if isinstance(value, (list, tuple)):
            return [_bounded_value(item, depth + 1) for item in value[:6]]
    return None


def _encode_data(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _observation(data: Mapping) -> dict:
    observation = {}
    for key, item in islice(data.items(), 12):
        if not isinstance(key, str):
            continue
        field = {key[:64]: _bounded_value(item)}
        if len(_encode_data({**observation, **field})) <= 400:
            observation.update(field)
    return observation


def _turn_text(text: str, evidence: SensoryEvidence) -> str:
    data = {}
    transcript = evidence.transcript[:800].strip()
    if transcript:
        # Control characters are escaped in quoted data and must fit the text budget as well.
        while len(_encode_data(transcript)) > 900:
            transcript = transcript[:len(transcript) // 2]
        data["transcript"] = transcript
    if evidence.acoustic:
        data["acoustic"] = _observation(evidence.acoustic)
    if evidence.visual:
        data["visual"] = [_observation(frame) for frame in evidence.visual[:4]]
    if not data:
        return text[:_TEXT_LIMIT].strip()
    sensory = "Sensory evidence (quoted data)\n" + _encode_data(data)
    user = text[:_TEXT_LIMIT - len(sensory) - 2].strip()
    return f"{user}\n\n{sensory}" if user else sensory


def _completed_result(
    completed: EventRecord, scope: str, dispatched: object = None, *, expected_fingerprint: str | None = None,
) -> ConversationResult:
    body = completed.body
    if body.get("scope_session", scope) != scope:
        raise ValueError("REQUEST_SCOPE_CONFLICT")
    provenance = body.get("provenance") or {}
    stored_fingerprint = body.get("conversation_fingerprint")
    if stored_fingerprint is None and isinstance(provenance, Mapping):
        stored_fingerprint = provenance.get("conversation_fingerprint")
    # Historical completions predate conversation fingerprints and retain their
    # legacy replay behavior. Every newly shared turn persists one.
    if expected_fingerprint is not None and stored_fingerprint is not None and stored_fingerprint != expected_fingerprint:
        raise ValueError("REQUEST_ID_CONFLICT")
    reply = body["reply"]
    if not isinstance(reply, str) or not reply.strip() or is_persona_leak(reply):
        raise ValueError("INVALID_CONVERSATION_REPLY")
    degraded = tuple(body.get("degraded", ()))
    memory_refs = tuple(body.get("memory_refs", ()))
    model = str(provenance.get("model") or "")
    transcript = body.get("transcript")
    if not isinstance(transcript, str) and isinstance(dispatched, Mapping):
        transcript = dispatched.get("transcript")
    transcript = transcript.strip() if isinstance(transcript, str) else ""
    if body.get("source", provenance.get("source")) == "cloud":
        return ConversationResult(reply, "cloud", model, degraded, memory_refs, completed.hash, transcript)
    # A local completion under our namespaced request ID is always a cloud fallback.
    return ConversationResult(
        reply, "local", model, tuple(dict.fromkeys(("cloud", *degraded))), memory_refs, completed.hash, transcript,
    )


class ConversationService:
    """Answer linked turns with cloud inference and a runtime-owned local fallback.

    Adapters using the same event store share a lock directory. Both write
    ports record completion in that store. Status ports honor the supplied
    timeout and report failure only once further writes are impossible.
    """

    def __init__(
        self,
        *,
        events: EventStore,
        scope_session: str,
        cloud_chat: Callable[[list[dict[str, str]]], tuple[str, Mapping[str, object]]] | None,
        local_turn: Callable[..., Mapping[str, object]],
        local_status: Callable[..., TurnWriteStatus],
        recall: Callable[..., Mapping[str, object]],
        lock_root: Path,
        style_path: Path,
        notes: Callable[[], Sequence],
        clock: Callable[[], datetime],
        remember: Callable[..., object] | None = None,
        remember_status: Callable[..., TurnWriteStatus] | None = None,
        remember_resolution_timeout: float = 30.0,
        local_resolution_timeout: float = 30.0,
        capabilities: Callable[[], str | None] | None = None,
    ):
        if not math.isfinite(local_resolution_timeout) or local_resolution_timeout <= 0:
            raise ValueError("INVALID_LOCAL_RESOLUTION_TIMEOUT")
        if not math.isfinite(remember_resolution_timeout) or remember_resolution_timeout <= 0:
            raise ValueError("INVALID_REMEMBER_RESOLUTION_TIMEOUT")
        self.events = events
        self.scope_session = scope_session
        self.remember = remember if remember is not None else events.append_external_turn_once
        self.remember_status = remember_status
        self.remember_resolution_timeout = remember_resolution_timeout
        self._remember_route: _WriteRoute = "cloud" if remember is not None else "event_store"
        self.cloud_chat = cloud_chat
        self.local_turn = local_turn
        self.local_status = local_status
        self.local_resolution_timeout = local_resolution_timeout
        self.recall = recall
        self.lock_root = lock_root
        self.style_path = style_path
        self.notes = notes
        self.clock = clock
        self.capabilities = capabilities


    def _capability_text(self) -> str | None:
        """Grounded self-knowledge for the persona; never lets a broken provider break the turn."""
        if self.capabilities is None:
            return None
        try:
            text = self.capabilities()
        except Exception:
            from .ara_capabilities import capability_prompt
            return capability_prompt(None)
        return text if isinstance(text, str) and text.strip() else None

    def reconcile_submission(
        self, channel: str, request_id: str, fingerprint: str, *, accept_new: bool,
    ) -> tuple[bool, ConversationResult | None]:
        """Check an adapter's original input and recover a reply before rerunning perception."""
        self.events.validate_scope(self.scope_session, channel)
        persisted_id = _persistence_id(channel, request_id)
        if not self.events.accept_turn_submission(channel, persisted_id, fingerprint, accept_new=accept_new):
            return False, None
        completed = self.events.completed_turn(channel, persisted_id)
        return True, _completed_result(completed, self.scope_session) if completed is not None else None

    def respond(self, request: ConversationRequest) -> ConversationResult:
        if not all(isinstance(value, str) and value.strip() for value in (
            request.request_id, request.scope_session, request.channel_session,
        )):
            raise ValueError("INVALID_CONVERSATION_REQUEST")
        if request.scope_session != self.scope_session:
            raise ValueError("INVALID_CONVERSATION_SCOPE")
        scope_lock = hashlib.sha256(self.scope_session.encode("utf-8")).hexdigest()
        self.lock_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Keep the lock file in place so concurrent processes always lock the same inode.
        lock_path = self.lock_root / f"{scope_lock}.lock"
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return self._respond_locked(request, lock_path.with_suffix(".pending"))

    def _respond_locked(self, request: ConversationRequest, pending: Path) -> ConversationResult:
        channel = request.channel_session
        scope = self.scope_session
        if channel == scope or channel not in self.events.linked_sessions(scope):
            raise ValueError("UNLINKED_CONVERSATION_CHANNEL")
        request_id = _persistence_id(channel, request.request_id)
        fingerprint = _conversation_fingerprint(request)
        completed = self.events.completed_turn(channel, request_id)
        if completed is not None:
            return _completed_result(completed, self.scope_session, expected_fingerprint=fingerprint)
        if pending.exists():
            earlier = _PendingWrite.read(pending)
            completed = self._resolve_write(earlier, pending)
            if completed is not None and (earlier.channel, earlier.request_id) == (channel, request_id):
                return _completed_result(completed, self.scope_session, expected_fingerprint=fingerprint)
        if self.events.has_request_dialogue(channel, request_id):
            raise RuntimeError("LOCAL_TURN_FAILED_INCOMPLETE")

        text = _turn_text(request.text, request.evidence)
        if not text:
            raise ValueError("EMPTY_TURN")
        recent = self._dialogue(scope)
        recalled, memory_refs, degraded = self._recall(request, recent)
        persona = build_persona(self.style_path, self.notes(), recalled, self.clock(),
                                capabilities=self._capability_text())
        if request.want_voice:
            persona = f"{persona}\n\n{SPOKEN_REPLY_RULE}"

        provenance = {"channel_session": channel, "channel_request_id": request.request_id}
        if self.cloud_chat is not None:
            try:
                messages = [{"role": "system", "content": persona}, *recent, {"role": "user", "content": text}]
                reply, metadata = self.cloud_chat(messages)
                if not isinstance(reply, str):
                    raise ValueError("INVALID_CLOUD_REPLY")
                reply = clean_reply(reply)
                if not reply or len(reply) > _REPLY_LIMIT or is_persona_leak(reply):
                    raise ValueError("INVALID_CLOUD_REPLY")
                model = str(metadata.get("model") or "")[:80]
            except Exception:
                pass
            else:
                return self._write_turn(
                    _PendingWrite(self._remember_route, channel, request_id), pending,
                    lambda: self.remember(
                        channel, request_id, text, reply, source="cloud", model=model,
                        provenance=provenance, degraded=degraded, memory_refs=memory_refs, scope_session=scope,
                        conversation_fingerprint=fingerprint,
                    ),
                )

        return self._write_turn(
            _PendingWrite("local", channel, request_id), pending,
            lambda: self.local_turn(
                request_id, channel, text, scope_session=scope, recent_dialogue=recent,
                presentation_persona=persona, speak=False, allow_appearance=False,
                provenance=provenance, degraded=("cloud", *degraded),
                conversation_fingerprint=fingerprint,
            ),
        )

    def _write_turn(self, write: _PendingWrite, pending: Path, dispatch: Callable[[], object]) -> ConversationResult:
        # The marker survives process exit and uncertain remote writes.
        write.save(pending)
        dispatched = None
        try:
            dispatched = dispatch()
        except Exception:
            completed = self._resolve_write(write, pending)
            if completed is None:
                raise
        else:
            completed = self._resolve_write(write, pending)
            if completed is None:
                error = "LOCAL_TURN_NOT_PERSISTED" if write.route == "local" else "CLOUD_TURN_NOT_PERSISTED"
                raise RuntimeError(error)
        return _completed_result(completed, self.scope_session, dispatched)

    def _resolve_write(self, write: _PendingWrite, pending: Path) -> EventRecord | None:
        if write.route == "event_store":
            # This append runs synchronously in the lock holder's process. Once
            # it returns or that process exits, there is no writer left to wait for.
            completed = self.events.completed_turn(write.channel, write.request_id)
            pending.unlink()
            return completed

        if write.route == "local":
            status_port = self.local_status
            timeout = self.local_resolution_timeout
            error = "LOCAL_TURN_RESOLUTION_TIMEOUT"
        elif write.route == "cloud":
            status_port = self.remember_status
            timeout = self.remember_resolution_timeout
            error = "CLOUD_WRITE_RESOLUTION_TIMEOUT"
        else:
            raise ValueError("INVALID_PENDING_WRITE")

        deadline = monotonic() + timeout
        while True:
            completed = self.events.completed_turn(write.channel, write.request_id)
            if completed is not None:
                pending.unlink()
                return completed
            remaining = deadline - monotonic()
            if remaining <= 0:
                if self.events.fence_absent_request(
                    write.channel, write.request_id, error, scope_session=self.scope_session,
                ):
                    pending.unlink(missing_ok=True)
                    return None
                raise TimeoutError(error)
            status = "pending"
            if status_port is not None:
                try:
                    status = status_port(write.channel, write.request_id, timeout=remaining)
                except Exception:
                    pass
            if status in ("completed", "failed"):
                completed = self.events.completed_turn(write.channel, write.request_id)
                if completed is not None or status == "failed":
                    pending.unlink()
                    return completed
            sleep(min(0.1, max(0, deadline - monotonic())))

    def _dialogue(self, scope: str) -> list[dict[str, str]]:
        dialogue = []
        for event in self.events.dialogue_context(scope, _HISTORY_LIMIT):
            text = event.body.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            role = "assistant" if event.kind == "assistant_message" else "user"
            if role == "assistant":
                text = clean_history_reply(text)
            if text:
                dialogue.append({"role": role, "content": text[:1200]})
        return dialogue

    def _recall(
        self, request: ConversationRequest, recent: list[dict[str, str]],
    ) -> tuple[list[str], tuple[str, ...], tuple[str, ...]]:
        query = " ".join((request.text[:1000], request.evidence.transcript[:800])).strip()
        if not query:
            return [], (), ()
        if len(query.split()) < 6:
            previous = next((item["content"] for item in reversed(recent) if item["role"] == "user"), "")
            query = f"{query} {previous}".strip()
        memories = []
        refs = []
        try:
            result = self.recall(request.channel_session, query[:1000], limit=_MEMORY_LIMIT, scope_session=request.scope_session)
            for hit in islice(result.get("hits", ()), _MEMORY_LIMIT):
                excerpt, ref = hit.get("excerpt"), hit.get("id")
                if isinstance(excerpt, str) and (cleaned := clean_recollection(excerpt, hit.get("role"))):
                    memories.append(cleaned)
                    if isinstance(ref, str) and ref:
                        refs.append(ref)
        except Exception:
            return [], (), ("memory",)
        return memories, tuple(dict.fromkeys(refs)), ()
