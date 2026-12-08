"""Channel-neutral orchestration for one complete Ara turn."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass, fields
from typing import Callable, Protocol
from uuid import uuid4

from .cognition import CognitionRequest, CognitionService
from .events import EventRecord, EventStore
from .identity import IdentityStore
from .memory import MemoryContext, MemoryService
from .sensors import SensorService
from .vision import VisionService


MediaInput = tuple[bytes, str, str]


class AppearancePort(Protocol):
    def enqueue(self, proposal: object) -> object: ...


@dataclass(frozen=True)
class TurnRequest:
    request_id: str
    session_id: str
    channel: str
    text: str = ""
    audio: MediaInput | None = None
    image: MediaInput | None = None
    speak: bool = False
    allow_appearance: bool = False
    presentation_persona: str | None = None
    recent_dialogue: tuple = ()
    scope_session: str | None = None
    provenance: dict[str, str] | None = None
    degraded: tuple[str, ...] = ()
    conversation_fingerprint: str | None = None

    def fingerprint(self, scope: str | None) -> str:
        payload = {field.name: getattr(self, field.name) for field in fields(self)}
        payload["scope_session"] = scope
        for field in ("audio", "image"):
            if media := payload[field]:
                data, mime, source = media
                payload[field] = (hashlib.sha256(data).hexdigest(), mime, source)
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class TurnResult:
    reply: str
    transcript: str | None
    observation: str | None
    memory_refs: tuple[str, ...]
    visual_refs: tuple[str, ...]
    appearance_job: object | None
    degraded: tuple[str, ...]
    event_head: str
    provenance: dict[str, object]
    speech: object | None = None
    scope_session: str | None = None


@dataclass(frozen=True)
class RuntimeHealth:
    ok: bool
    identity_usable: bool
    event_chain_usable: bool
    event_head: str | None
    details: dict[str, object]


def _validate_dialogue(dialogue) -> None:
    if not isinstance(dialogue, tuple) or len(dialogue) > 40:
        raise ValueError("INVALID_RECENT_DIALOGUE")
    total = 0
    for item in dialogue:
        if (not isinstance(item, tuple) or len(item) != 2 or item[0] not in ("user", "assistant")
                or not isinstance(item[1], str) or len(item[1]) > 2000):
            raise ValueError("INVALID_RECENT_DIALOGUE")
        total += len(item[1])
    if total > 40000:
        raise ValueError("INVALID_RECENT_DIALOGUE")


class RuntimeController:
    def __init__(
        self,
        identity: IdentityStore,
        memory: MemoryService,
        sensors: SensorService,
        vision: VisionService,
        cognition: CognitionService,
        events: EventStore,
        *,
        tts: Callable[[str], object] | None = None,
        appearance: AppearancePort | None = None,
    ):
        self.identity = identity
        self.memory = memory
        self.sensors = sensors
        self.vision = vision
        self.cognition = cognition
        self.events = events
        self.tts = tts
        self.appearance = appearance
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._results: dict[tuple[str, str], tuple[str, TurnResult]] = {}

    def _session_lock(self, session_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(session_id, threading.Lock())

    @staticmethod
    def _validate(request: TurnRequest) -> None:
        if len(request.text) > 4000:
            raise ValueError("USER_TEXT_TOO_LONG")
        if request.presentation_persona is not None and (
            not isinstance(request.presentation_persona, str) or len(request.presentation_persona) > 8000
        ):
            raise ValueError("INVALID_PRESENTATION_PERSONA")
        _validate_dialogue(request.recent_dialogue)
        if not request.text.strip() and request.audio is None and request.image is None:
            raise ValueError("EMPTY_TURN")
        fingerprint = request.conversation_fingerprint
        if fingerprint is not None and (
            not isinstance(fingerprint, str) or len(fingerprint) != 64
            or any(character not in "0123456789abcdef" for character in fingerprint)
        ):
            raise ValueError("INVALID_CONVERSATION_FINGERPRINT")

    def _channel_scope(self, session: str, scope: str | None) -> str | None:
        if scope is not None:
            self.events.validate_scope(scope, session)
        elif session.startswith("dashboard:"):
            scopes = self._dashboard_scopes(session)
            if len(scopes) != 1:
                raise ValueError("EXPLICIT_SCOPE_REQUIRED")
            scope = scopes[0]
        return scope

    def _dashboard_scopes(self, session: str) -> tuple[str, ...]:
        scopes = self.events.companion_scopes(session)
        if not scopes:
            raise ValueError("UNLINKED_CONVERSATION_CHANNEL")
        for scope in scopes:
            self.events.validate_scope(scope, session)
        return scopes

    @staticmethod
    def _validate_metadata(session, provenance, degraded, memory_refs=()) -> None:
        if provenance is not None and (
            not isinstance(provenance, dict) or set(provenance) != {"channel_session", "channel_request_id"}
            or provenance["channel_session"] != session or not isinstance(provenance["channel_request_id"], str)
            or not provenance["channel_request_id"].strip() or len(provenance["channel_request_id"]) > 4000
        ):
            raise ValueError("INVALID_CHANNEL_PROVENANCE")
        for values in (degraded, memory_refs):
            if not isinstance(values, (list, tuple)) or len(values) > 32 or not all(
                isinstance(value, str) and 0 < len(value) <= 256 for value in values
            ):
                raise ValueError("INVALID_TURN_METADATA")

    def dialogue(self, scope_session: str, limit: int = 28) -> list[dict]:
        self.events.validate_scope(scope_session)
        if not 1 <= limit <= 40:
            raise ValueError("INVALID_DIALOGUE_LIMIT")
        messages = []
        for record in self.events.dialogue_context(scope_session, limit):
            text = record.body.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            provenance = record.body.get("provenance")
            provenance = provenance if isinstance(provenance, Mapping) else {}
            ids = (provenance.get("channel_request_id"), provenance.get("legacy_id"), record.body.get("request_id"))
            messages.append({
                "text": text,
                "role": "user" if record.kind == "user_message" else "assistant",
                "channel": record.session_id,
                "request_id": next((value for value in ids if isinstance(value, str) and value), None),
                "timestamp": record.timestamp,
                "seq": record.seq,
            })
        return messages

    def request_status(self, session_id: str, request_id: str) -> str:
        self._validate_address(session_id, request_id)
        if session_id.startswith("dashboard:"):
            self._dashboard_scopes(session_id)
        return self.events.request_status(session_id, request_id)

    @staticmethod
    def _validate_address(session_id: str, request_id: str) -> None:
        if not isinstance(session_id, str) or not session_id.startswith(("local:", "telegram:", "dashboard:")):
            raise ValueError("INVALID_SESSION_OR_REQUEST")
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
            raise ValueError("INVALID_REQUEST_ID")

    def health(self) -> RuntimeHealth:
        identity_health = self.identity.health()
        try:
            head = self.events.verify_chain()
            chain_ok = True
            event_head = head.hash
            chain_error = None
        except Exception as exc:
            chain_ok = False
            event_head = None
            chain_error = f"{type(exc).__name__}: {exc}"
        identity_ok = bool(identity_health.get("usable"))
        return RuntimeHealth(
            ok=identity_ok and chain_ok,
            identity_usable=identity_ok,
            event_chain_usable=chain_ok,
            event_head=event_head,
            details={"identity": identity_health, "event_error": chain_error},
        )

    def turn(self, request: TurnRequest) -> TurnResult:
        self._validate_address(request.session_id, request.request_id)
        if request.channel not in {"local", "telegram", "dashboard"}:
            raise ValueError("INVALID_CHANNEL")
        if not request.session_id.startswith(f"{request.channel}:"):
            raise ValueError("SESSION_CHANNEL_MISMATCH")
        scope = self._channel_scope(request.session_id, request.scope_session)
        try:
            self._validate(request)
            self._validate_metadata(request.session_id, request.provenance, request.degraded)
            fingerprint = request.fingerprint(scope)
        except ValueError as exc:
            self.events.record_request_failure(request.session_id, request.request_id, type(exc).__name__, scope_session=scope)
            raise
        key = (request.session_id, request.request_id)
        with self._session_lock(request.session_id):
            cached = self._results.get(key)
            if cached is not None:
                if cached[0] != fingerprint:
                    raise ValueError("REQUEST_ID_CONFLICT")
                return cached[1]
            metadata = {"request_id": request.request_id, "scope_session": scope}
            if request.conversation_fingerprint is not None:
                metadata["conversation_fingerprint"] = request.conversation_fingerprint
            if request.provenance is not None:
                metadata["provenance"] = request.provenance
            owner = uuid4().hex
            claim_metadata = {"owner_token": owner, "request_fingerprint": fingerprint}
            existing = self.events.begin_local_turn(request.session_id, {
                **metadata, **claim_metadata, "channel": request.channel,
                "has_audio": request.audio is not None, "has_image": request.image is not None,
            })
            if existing is not None:
                if existing.kind != "turn_completed":
                    raise ValueError("REQUEST_FAILED" if existing.kind == "turn_failed" else "REQUEST_PENDING")
                body = existing.body
                return TurnResult(
                    reply=body["reply"], transcript=body.get("transcript"), observation=body.get("observation"),
                    memory_refs=tuple(body.get("memory_refs", ())), visual_refs=tuple(body.get("visual_refs", ())),
                    appearance_job=None, degraded=tuple(body.get("degraded", ())), event_head=existing.hash,
                    provenance=dict(body.get("provenance", {})), scope_session=body.get("scope_session"),
                )
            try:
                with self.events.maintain_local_lease(request.session_id, request.request_id, owner):
                    result = self._run_turn(request, scope, metadata, claim_metadata)
            except Exception as exc:
                self.events.record_request_failure(request.session_id, request.request_id, type(exc).__name__,
                                                   owner=owner, scope_session=scope)
                raise
            self._results[key] = (fingerprint, result)
            return result

    def _run_turn(self, request: TurnRequest, scope: str | None, metadata: dict, claim_metadata: dict) -> TurnResult:
        try:
            identity = self.identity.verify()
        except Exception as exc:
            raise RuntimeError("IDENTITY_UNAVAILABLE") from exc

        degraded = list(request.degraded)
        transcript = None
        speech = None
        if request.audio is not None:
            self.events.append("audio_started", {"request_id": request.request_id}, request.session_id)
            speech = self.sensors.accept_audio(*request.audio)
            transcript = speech.transcript
            self.events.append(
                "audio_received",
                {"request_id": request.request_id, "sha256": speech.receipt.sha256, "source": speech.receipt.source, "transcript": transcript},
                request.session_id,
            )

        receipt = None
        visual = None
        observation = None
        if request.image is not None:
            self.events.append("image_started", {"request_id": request.request_id}, request.session_id)
            receipt = self.sensors.accept_image(*request.image)
            self.events.append(
                "image_received",
                {"request_id": request.request_id, "sha256": receipt.sha256, "source": receipt.source},
                request.session_id,
            )
            self.events.append("vision_started", {"request_id": request.request_id, "sha256": receipt.sha256}, request.session_id)
            try:
                visual = self.vision.observe(receipt)
                observation = visual.observation
                self.events.append("vision_completed", {"request_id": request.request_id, "frame_sha256": visual.frame_sha256, "observation": observation}, request.session_id)
            except Exception as exc:
                degraded.append("vision")
                self.events.append("vision_failed", {"request_id": request.request_id, "error": type(exc).__name__}, request.session_id)

        selected_text = request.text.strip()
        if transcript:
            selected_text = "\n".join(part for part in (selected_text, transcript) if part)
        if selected_text:
            self.events.append("user_message", {**metadata, "text": selected_text}, request.session_id)
        try:
            memory = self.memory.retrieve(selected_text or observation or "current frame", request.session_id, limit=6,
                                          **({"scope_session": scope} if scope is not None else {}))
            self.events.append("memory_completed", {"request_id": request.request_id, "refs": [hit.memory_id for hit in memory.hits]}, request.session_id)
        except Exception as exc:
            degraded.append("memory")
            memory = MemoryContext((), 0)
            self.events.append("memory_failed", {"request_id": request.request_id, "error": type(exc).__name__}, request.session_id)

        self.events.append("cognition_started", {"request_id": request.request_id}, request.session_id)
        try:
            cognition = self.cognition.respond(
                CognitionRequest(
                    selected_text or "Please respond to the supplied visual evidence.",
                    identity,
                    memory,
                    speech,
                    visual,
                    presentation_persona=request.presentation_persona,
                    recent_dialogue=request.recent_dialogue,
                )
            )
        except Exception as exc:
            try:
                self.events.append(
                    "cognition_failed",
                    {"request_id": request.request_id, "reason": type(exc).__name__, "detail": str(exc)[:200]},
                    request.session_id,
                )
            except Exception:
                pass
            raise
        self.events.append(
            "assistant_message",
            {**metadata, "text": cognition.reply, "memory_refs": list(cognition.memory_refs), "visual_refs": list(cognition.visual_refs), "model": cognition.model, "model_digest": cognition.model_digest},
            request.session_id,
        )

        speech_output = None
        if request.speak and self.tts is not None:
            self.events.append("tts_started", {"request_id": request.request_id}, request.session_id)
            try:
                speech_output = self.tts(cognition.reply)
                self.events.append("tts_completed", {"request_id": request.request_id}, request.session_id)
            except Exception as exc:
                degraded.append("tts")
                self.events.append("tts_failed", {"request_id": request.request_id, "error": type(exc).__name__}, request.session_id)

        appearance_job = None
        if request.allow_appearance and cognition.appearance is not None and self.appearance is not None:
            self.events.append("appearance_started", {"request_id": request.request_id}, request.session_id)
            try:
                appearance_job = self.appearance.enqueue(cognition.appearance)
                self.events.append("appearance_submitted", {"request_id": request.request_id, "job": appearance_job}, request.session_id)
            except Exception as exc:
                degraded.append("appearance")
                self.events.append("appearance_failed", {"request_id": request.request_id, "error": type(exc).__name__}, request.session_id)

        provenance = {
            **(request.provenance or {}),
            "request_id": request.request_id,
            "identity_head": identity.head,
            "model": cognition.model,
            "model_digest": cognition.model_digest,
            "packet_sha256": cognition.packet_sha256,
        }
        completed = self.events.append(
            "turn_completed",
            {**metadata, **claim_metadata, "reply": cognition.reply, "transcript": transcript, "observation": observation, "memory_refs": list(cognition.memory_refs), "visual_refs": list(cognition.visual_refs), "degraded": sorted(set(degraded)), "provenance": provenance},
            request.session_id,
        )
        return TurnResult(
            reply=cognition.reply,
            transcript=transcript,
            observation=observation,
            memory_refs=cognition.memory_refs,
            visual_refs=cognition.visual_refs,
            appearance_job=appearance_job,
            degraded=tuple(sorted(set(degraded))),
            event_head=completed.hash,
            provenance=provenance,
            speech=speech_output, scope_session=scope,
        )

    def recall(self, query: str, session_id: str, limit: int = 5, *, scope_session: str | None = None) -> MemoryContext:
        """Long-term memory lookup for adapters that answer without a local turn (Telegram cloud path)."""
        if not isinstance(query, str) or not query.strip() or len(query) > 2000:
            raise ValueError("INVALID_RECALL_QUERY")
        scope = self._channel_scope(session_id, scope_session)
        return self.memory.retrieve(query, session_id, limit=max(1, min(int(limit), 6)),
                                    **({"scope_session": scope} if scope is not None else {}))

    def record_external_turn(
        self, session_id: str, request_id: str, user_text: str, reply: str, model: str = "", source: str = "cloud",
        *, provenance: dict | None = None, degraded: tuple = (), memory_refs: tuple = (), scope_session: str | None = None,
        conversation_fingerprint: str | None = None,
    ) -> EventRecord:
        """Persist or replay the single committed exchange for this request."""
        self._validate_address(session_id, request_id)
        scope = self._channel_scope(session_id, scope_session)
        try:
            self._validate_metadata(session_id, provenance, degraded, memory_refs)
            if not isinstance(user_text, str) or len(user_text) > 4000 or not isinstance(reply, str) or not reply.strip() or len(reply) > 8000:
                raise ValueError("INVALID_EXTERNAL_TURN")
            record, _ = self.events.append_external_turn_once(
                session_id, request_id, user_text, reply, model=model[:80], source=source[:32],
                provenance=provenance, degraded=degraded, memory_refs=memory_refs, scope_session=scope,
                conversation_fingerprint=conversation_fingerprint,
            )
        except Exception as exc:
            self.events.record_request_failure(session_id, request_id, type(exc).__name__, scope_session=scope)
            raise
        return record

    def continue_session(self, source: str, target: str) -> EventRecord:
        return self.events.link_sessions(source, target)
