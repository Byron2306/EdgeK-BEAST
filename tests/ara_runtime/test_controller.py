import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from ara_mcp.ara_runtime.cognition import CognitionResult
from ara_mcp.ara_runtime.controller import RuntimeController, TurnRequest
from ara_mcp.ara_runtime.events import EventStore
from ara_mcp.ara_runtime.memory import MemoryContext


class Identity:
    def __init__(self, snapshot=SimpleNamespace(projection={"name": "Ara"}, head="a" * 64)): self.snapshot = snapshot
    def verify(self):
        if isinstance(self.snapshot, Exception): raise self.snapshot
        return self.snapshot
    def health(self): return {"ok": not isinstance(self.snapshot, Exception), "usable": not isinstance(self.snapshot, Exception)}


class Memory:
    def __init__(self, log, error=None): self.log, self.error = log, error
    def retrieve(self, text, session_id, limit=6):
        self.log.append("memory")
        if self.error: raise self.error
        return MemoryContext((), 0)


class Sensors:
    def __init__(self, log): self.log = log
    def accept_audio(self, data, mime, source):
        self.log.append("asr"); return SimpleNamespace(transcript="heard words", receipt=SimpleNamespace(sha256="1" * 64, source=source))
    def accept_image(self, data, mime, source):
        self.log.append("image"); return SimpleNamespace(sha256="2" * 64, source=source, kind="image")


class Vision:
    def __init__(self, log, error=None): self.log, self.error = log, error
    def observe(self, receipt):
        self.log.append("vision")
        if self.error: raise self.error
        return SimpleNamespace(observation="A room may be visible", frame_sha256=receipt.sha256, source=receipt.source)


class Cognition:
    def __init__(self, log, appearance=None, gate=None): self.log, self.appearance, self.gate = log, appearance, gate
    def respond(self, request):
        self.log.append("cognition")
        if self.gate: self.gate.wait(timeout=2)
        return CognitionResult("Hello from Ara", (), (), self.appearance, "local", "d" * 64, "e" * 64, 10, 5)


class Appearance:
    def __init__(self, error=None): self.error = error
    def enqueue(self, proposal):
        if self.error: raise self.error
        return {"job_id": "render-1", "canonical": False}


def build(tmp_path, *, identity=None, memory_error=None, vision_error=None, tts=None, appearance=None, gate=None):
    log = []
    events = EventStore(tmp_path / "ara.db"); events.initialize()
    controller = RuntimeController(identity or Identity(), Memory(log, memory_error), Sensors(log), Vision(log, vision_error), Cognition(log, appearance=SimpleNamespace() if appearance else None, gate=gate), events, tts=tts, appearance=appearance)
    return controller, events, log


def test_text_turn_orders_retrieval_before_cognition_and_records_provenance(tmp_path):
    controller, events, log = build(tmp_path)
    result = controller.turn(TurnRequest("r1", "local:a", "local", text="hello"))
    assert result.reply == "Hello from Ara"
    assert log == ["memory", "cognition"]
    kinds = [event.kind for event in events.session_context("local:a", 50)]
    assert kinds == ["turn_received", "user_message", "memory_completed", "cognition_started", "assistant_message", "turn_completed"]
    assert result.provenance["model_digest"] == "d" * 64


def test_audio_and_image_are_processed_before_retrieval_and_cognition(tmp_path):
    controller, _, log = build(tmp_path)
    result = controller.turn(TurnRequest("r2", "local:a", "local", audio=(b"audio", "audio/wav", "live_capture"), image=(b"image", "image/png", "live_capture")))
    assert log == ["asr", "image", "vision", "memory", "cognition"]
    assert result.transcript == "heard words" and result.observation.startswith("A room")


def test_identity_failure_closes_turn_before_any_adapter(tmp_path):
    controller, _, log = build(tmp_path, identity=Identity(ValueError("bad identity")))
    with pytest.raises(RuntimeError, match="IDENTITY_UNAVAILABLE"):
        controller.turn(TurnRequest("r", "local:a", "local", text="hello"))
    assert log == []
    assert controller.health().identity_usable is False


def test_memory_vision_tts_and_appearance_failures_are_isolated(tmp_path):
    def bad_tts(_): raise RuntimeError("tts down")
    appearance = Appearance(RuntimeError("gpu down"))
    controller, _, _ = build(tmp_path, memory_error=RuntimeError("memory down"), vision_error=RuntimeError("vision down"), tts=bad_tts, appearance=appearance)
    result = controller.turn(TurnRequest("r", "local:a", "local", text="hello", image=(b"i", "image/png", "uploaded"), speak=True, allow_appearance=True))
    assert set(result.degraded) == {"memory", "vision", "tts", "appearance"}
    assert result.reply == "Hello from Ara"


def test_duplicate_request_is_idempotent(tmp_path):
    controller, events, log = build(tmp_path)
    request = TurnRequest("same", "local:a", "local", text="hello")
    first = controller.turn(request); second = controller.turn(request)
    assert first == second
    assert log.count("cognition") == 1
    assert [e.kind for e in events.session_context("local:a", 100)].count("turn_completed") == 1


def test_sessions_run_concurrently_but_same_session_serializes(tmp_path):
    gate = threading.Barrier(2)
    controller, _, _ = build(tmp_path, gate=gate)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(controller.turn, [TurnRequest("a", "telegram:1", "telegram", text="a"), TurnRequest("b", "local:1", "local", text="b")]))
    assert len(results) == 2


def test_explicit_session_continuation_links_context(tmp_path):
    controller, events, _ = build(tmp_path)
    controller.turn(TurnRequest("a", "telegram:1", "telegram", text="from telegram"))
    record = controller.continue_session("telegram:1", "local:1")
    assert record.kind == "session_link"
    assert any(event.body.get("text") == "from telegram" for event in events.session_context("local:1", 50))
