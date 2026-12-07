"""Channel-neutral orchestration for one complete Ara turn."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable, Protocol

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
        self._results: dict[str, tuple[TurnRequest, TurnResult]] = {}

    def _session_lock(self, session_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(session_id, threading.Lock())

    @staticmethod
    def _validate(request: TurnRequest) -> None:
        if not request.request_id or len(request.request_id) > 128:
            raise ValueError("INVALID_REQUEST_ID")
        if request.channel not in {"local", "telegram"}:
            raise ValueError("INVALID_CHANNEL")
        if not request.session_id.startswith(f"{request.channel}:"):
            raise ValueError("SESSION_CHANNEL_MISMATCH")
        if len(request.text) > 4000:
            raise ValueError("USER_TEXT_TOO_LONG")
        if request.presentation_persona is not None and (
            not isinstance(request.presentation_persona, str) or len(request.presentation_persona) > 8000
        ):
            raise ValueError("INVALID_PRESENTATION_PERSONA")
        _validate_dialogue(request.recent_dialogue)
        if not request.text.strip() and request.audio is None and request.image is None:
            raise ValueError("EMPTY_TURN")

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
        self._validate(request)
        lock = self._session_lock(request.session_id)
        with lock:
            cached = self._results.get(request.request_id)
            if cached is not None:
                if cached[0] != request:
                    raise ValueError("REQUEST_ID_CONFLICT")
                return cached[1]
            try:
                identity = self.identity.verify()
            except Exception as exc:
                raise RuntimeError("IDENTITY_UNAVAILABLE") from exc

            self.events.append(
                "turn_received",
                {"request_id": request.request_id, "channel": request.channel, "has_audio": request.audio is not None, "has_image": request.image is not None},
                request.session_id,
            )
            degraded: list[str] = []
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
                self.events.append("user_message", {"request_id": request.request_id, "text": selected_text}, request.session_id)
            try:
                memory = self.memory.retrieve(selected_text or observation or "current frame", request.session_id, limit=6)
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
                {"request_id": request.request_id, "text": cognition.reply, "memory_refs": list(cognition.memory_refs), "visual_refs": list(cognition.visual_refs), "model": cognition.model, "model_digest": cognition.model_digest},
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
                "request_id": request.request_id,
                "identity_head": identity.head,
                "model": cognition.model,
                "model_digest": cognition.model_digest,
                "packet_sha256": cognition.packet_sha256,
            }
            completed = self.events.append(
                "turn_completed",
                {"request_id": request.request_id, "reply": cognition.reply, "transcript": transcript, "observation": observation, "memory_refs": list(cognition.memory_refs), "visual_refs": list(cognition.visual_refs), "degraded": sorted(set(degraded)), "provenance": provenance},
                request.session_id,
            )
            result = TurnResult(
                reply=cognition.reply,
                transcript=transcript,
                observation=observation,
                memory_refs=cognition.memory_refs,
                visual_refs=cognition.visual_refs,
                appearance_job=appearance_job,
                degraded=tuple(sorted(set(degraded))),
                event_head=completed.hash,
                provenance=provenance,
                speech=speech_output,
            )
            self._results[request.request_id] = (request, result)
            return result

    def recall(self, query: str, session_id: str, limit: int = 5) -> MemoryContext:
        """Long-term memory lookup for adapters that answer without a local turn (Telegram cloud path)."""
        if not isinstance(query, str) or not query.strip() or len(query) > 2000:
            raise ValueError("INVALID_RECALL_QUERY")
        return self.memory.retrieve(query, session_id, limit=max(1, min(int(limit), 6)))

    def record_external_turn(self, session_id: str, request_id: str, user_text: str, reply: str,
                             model: str = "", source: str = "cloud") -> EventRecord:
        """Persist an exchange answered outside the local model, so it becomes searchable memory."""
        if not isinstance(session_id, str) or not session_id.startswith(("telegram:", "local:")):
            raise ValueError("INVALID_SESSION_OR_REQUEST")
        if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            raise ValueError("INVALID_REQUEST_ID")
        if not isinstance(user_text, str) or len(user_text) > 4000 or not isinstance(reply, str) or not reply.strip() or len(reply) > 8000:
            raise ValueError("INVALID_EXTERNAL_TURN")
        channel = session_id.split(":", 1)[0]
        with self._session_lock(session_id):
            self.events.append("turn_received", {"request_id": request_id, "channel": channel, "external": True, "source": str(source)[:32]}, session_id)
            if user_text.strip():
                self.events.append("user_message", {"request_id": request_id, "text": user_text}, session_id)
            self.events.append("assistant_message", {"request_id": request_id, "text": reply, "model": str(model)[:80], "source": str(source)[:32]}, session_id)
            return self.events.append("turn_completed", {"request_id": request_id, "reply": reply, "degraded": [], "provenance": {"model": str(model)[:80], "source": str(source)[:32]}}, session_id)

    def continue_session(self, source: str, target: str) -> EventRecord:
        return self.events.link_sessions(source, target)
