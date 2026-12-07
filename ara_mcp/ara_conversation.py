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
from typing import Literal

from .ara_persona import (
    SPOKEN_REPLY_RULE,
    build_persona,
    clean_reply,
    is_bad_history_reply,
    is_persona_leak,
)
from .ara_runtime.events import EventRecord, EventStore


_HISTORY_LIMIT = 28
_TEXT_LIMIT = 4000
_REPLY_LIMIT = 8000
_MEMORY_LIMIT = 5


@dataclass(frozen=True)
class SensoryEvidence:
    transcript: str = ""
    acoustic: Mapping | None = None
    visual: tuple[Mapping, ...] = ()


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


def _persistence_id(request: ConversationRequest) -> str:
    channel = request.channel_session
    # The length prefix separates the channel even when either identifier contains colons.
    identity = f"conversation:{len(channel)}:{channel}:{request.request_id}"
    if len(identity) <= 128:
        return identity
    return f"conversation-sha256:{hashlib.sha256(identity.encode('utf-8')).hexdigest()}"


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


def _completed_result(completed: EventRecord) -> ConversationResult:
    body = completed.body
    reply = body["reply"]
    if not isinstance(reply, str) or not reply.strip() or is_persona_leak(reply):
        raise ValueError("INVALID_CONVERSATION_REPLY")
    provenance = body.get("provenance") or {}
    degraded = tuple(body.get("degraded", ()))
    memory_refs = tuple(body.get("memory_refs", ()))
    model = str(provenance.get("model") or "")
    if body.get("source", provenance.get("source")) == "cloud":
        return ConversationResult(reply, "cloud", model, degraded, memory_refs, completed.hash)
    # A local completion under our namespaced request ID is always a cloud fallback.
    return ConversationResult(reply, "local", model, tuple(dict.fromkeys(("cloud", *degraded))), memory_refs, completed.hash)


class ConversationService:
    """Answer linked turns with cloud inference and a runtime-owned local fallback.

    Adapters using the same event store share a lock directory. The local turn
    callable records its completion in that store before returning.
    """

    def __init__(
        self,
        *,
        events: EventStore,
        cloud_chat: Callable[[list[dict[str, str]]], tuple[str, Mapping[str, object]]] | None,
        local_turn: Callable[..., Mapping[str, object]],
        recall: Callable[..., Mapping[str, object]],
        lock_root: Path,
        style_path: Path,
        notes: Callable[[], Sequence],
        clock: Callable[[], datetime],
    ):
        self.events = events
        self.cloud_chat = cloud_chat
        self.local_turn = local_turn
        self.recall = recall
        self.lock_root = lock_root
        self.style_path = style_path
        self.notes = notes
        self.clock = clock

    def respond(self, request: ConversationRequest) -> ConversationResult:
        if not all(isinstance(value, str) and value.strip() for value in (
            request.request_id, request.scope_session, request.channel_session,
        )):
            raise ValueError("INVALID_CONVERSATION_REQUEST")
        scope_lock = hashlib.sha256(request.scope_session.encode("utf-8")).hexdigest()
        self.lock_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Keep the lock file in place so concurrent processes always lock the same inode.
        with (self.lock_root / f"{scope_lock}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return self._respond_locked(request)

    def _respond_locked(self, request: ConversationRequest) -> ConversationResult:
        channel = request.channel_session
        scope = request.scope_session
        if channel == scope or channel not in self.events.linked_sessions(scope):
            raise ValueError("UNLINKED_CONVERSATION_CHANNEL")
        request_id = _persistence_id(request)
        completed = self.events.completed_turn(channel, request_id)
        if completed is not None:
            return _completed_result(completed)

        text = _turn_text(request.text, request.evidence)
        if not text:
            raise ValueError("EMPTY_TURN")
        recent = self._dialogue(scope)
        recalled, memory_refs, degraded = self._recall(request, recent)
        persona = build_persona(self.style_path, self.notes(), recalled, self.clock())
        if request.want_voice:
            persona = f"{persona}\n\n{SPOKEN_REPLY_RULE}"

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
                completed, _ = self.events.append_external_turn_once(
                    channel, request_id, text, reply, source="cloud", model=model,
                    provenance={"channel_session": channel, "channel_request_id": request.request_id},
                    degraded=degraded, memory_refs=memory_refs,
                )
                return _completed_result(completed)

        try:
            self.local_turn(
                request_id, channel, text, scope_session=scope, recent_dialogue=recent,
                presentation_persona=persona, speak=False, allow_appearance=False,
            )
        except Exception:
            completed = self.events.completed_turn(channel, request_id)
            if completed is None:
                raise
        else:
            completed = self.events.completed_turn(channel, request_id)
            if completed is None:
                raise RuntimeError("LOCAL_TURN_NOT_PERSISTED")
        return _completed_result(completed)

    def _dialogue(self, scope: str) -> list[dict[str, str]]:
        dialogue = []
        for event in self.events.dialogue_context(scope, _HISTORY_LIMIT):
            text = event.body.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            role = "assistant" if event.kind == "assistant_message" else "user"
            if role == "assistant" and is_bad_history_reply(text):
                continue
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
                if isinstance(excerpt, str) and excerpt.strip():
                    memories.append(excerpt)
                    if isinstance(ref, str) and ref:
                        refs.append(ref)
        except Exception:
            return [], (), ("memory",)
        return memories, tuple(dict.fromkeys(refs)), ()
