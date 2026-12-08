"""Observable Telegram adapter behavior before and after shared-core migration."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
import pytest
import requests

from ara_mcp import ara_bridge as bridge
from ara_mcp.ara_conversation import ConversationResult
from ara_mcp.ara_runtime.events import EventStore

common = bridge.C
REAL_TYPING = bridge._Typing


class _Typing:
    def __init__(self, action):
        self.action = action

    def stop(self):
        return None


class _Runtime:
    def __init__(self, events):
        self.events = events
        self.turn_results = []
        self.turn_calls = []
        self.remember_calls = []

    def turn(self, *args, **kwargs):
        self.turn_calls.append((args, kwargs))
        result = self.turn_results.pop(0) if self.turn_results else {"reply": "local reply"}
        if isinstance(result, BaseException):
            raise result
        self.events.append_external_turn_once(
            args[1], args[0], args[2], result["reply"], source="local", model="test-local",
            provenance=kwargs.get("provenance"), degraded=kwargs.get("degraded"),
            scope_session=kwargs.get("scope_session"),
        )
        return result

    def recall(self, *args, **kwargs):
        return {"hits": []}

    def remember(self, *args, **kwargs):
        self.remember_calls.append((args, kwargs))
        completed, _ = self.events.append_external_turn_once(
            args[0], args[1], args[2], args[3], source=kwargs.get("source", "cloud"),
            model=kwargs.get("model", ""), provenance=kwargs.get("provenance"),
            degraded=kwargs.get("degraded"), memory_refs=kwargs.get("memory_refs"),
            scope_session=kwargs.get("scope_session"),
        )
        return {"event_head": completed.hash, "scope_session": kwargs.get("scope_session")}

    def local_status(self, session_id, request_id, **kwargs):
        return "completed" if self.events.completed_turn(session_id, request_id) is not None else "failed"

    def remember_status(self, *args, **kwargs):
        return "completed"


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    database = tmp_path / "ara.db"
    monkeypatch.setattr(common, "DB_PATH", database)
    events = EventStore(database)
    events.initialize()
    events.link_sessions("telegram:42", "companion:byron")

    runtime = _Runtime(events)
    sent = []
    voices = []
    cloud = {"reply": "cloud reply", "error": None, "calls": []}

    monkeypatch.setattr(bridge, "OWNER", "42")
    monkeypatch.setattr(bridge, "LOCAL_RETRY_BACKOFF", 0)
    monkeypatch.setattr(bridge, "_Typing", _Typing)
    monkeypatch.setattr(bridge, "runtime_client", lambda: runtime)
    monkeypatch.setattr(bridge, "replies_last_hour", lambda: 0)
    monkeypatch.setattr(common, "spend_today", lambda: 0.0)
    monkeypatch.setattr(common, "XAI_KEY", "")
    monkeypatch.setattr(common, "transcribe", lambda path: "meet at noon")
    monkeypatch.setattr(bridge, "_plan_photo", lambda text: None)
    monkeypatch.setattr(common, "tg", lambda *args, **kwargs: {})
    monkeypatch.setattr(common, "tg_download", lambda file_id: (b"media", f"files/{file_id}"))

    def send_text(text):
        sent.append(text)
        common.log_message("42", "Ara", "out", "text", text, mcp_read=1)
        return {}

    def send_voice(chat_id, text, source="tts"):
        voices.append((str(chat_id), text, source))
        return {"backend": "test"}

    def chat(messages, model, source="chat"):
        cloud["calls"].append((messages, model, source))
        if cloud["error"] is not None:
            raise cloud["error"]
        return cloud["reply"], {
            "usd": 0,
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "seconds": 0,
            "model": model,
        }

    monkeypatch.setattr(bridge, "send_text", send_text)
    monkeypatch.setattr(common, "send_voice", send_voice)
    monkeypatch.setattr(bridge, "chat", chat)
    bridge._photo_handlers.clear()
    if hasattr(bridge, "_conversation_service"):
        monkeypatch.setattr(bridge, "_conversation_service", None)

    def rows():
        with common.db() as connection:
            return [tuple(row) for row in connection.execute(
                "SELECT direction, kind, text, update_id FROM messages ORDER BY id"
            )]

    yield SimpleNamespace(runtime=runtime, sent=sent, voices=voices, cloud=cloud, rows=rows)
    bridge._photo_handlers.clear()


def update(update_id=101, *, text="hello", body=None):
    message = {"chat": {"id": 42, "first_name": "Byron"}}
    if body is None:
        message["text"] = text
    else:
        message.update(body)
    return {"update_id": update_id, "message": message}


def test_text_delivers_and_persists_text_kinds(adapter):
    bridge._handle(update())

    assert adapter.sent == ["local reply"]
    assert [(row[0], row[1]) for row in adapter.rows()] == [("in", "text"), ("out", "text")]


@pytest.mark.parametrize(
    "body",
    [
        {"caption": "look at this", "photo": [{"file_id": "small.jpg"}, {"file_id": "large.jpg"}]},
        {"caption": "look at this", "document": {"file_id": "image.png", "mime_type": "image/png"}},
    ],
)
def test_photo_and_image_document_deliver_and_persist_image_kind(adapter, body):
    bridge._handle(update(body=body))

    assert adapter.sent == ["local reply"]
    assert [(row[0], row[1], row[2]) for row in adapter.rows()] == [
        ("in", "image", "look at this"),
        ("out", "text", "local reply"),
    ]
    assert adapter.runtime.turn_calls[0][1]["image"][0] == b"media"


def test_voice_note_transcript_and_voice_reply_are_persisted(adapter):
    adapter.runtime.turn_results = [{"reply": "heard you", "transcript": "meet at noon"}]
    bridge._handle(update(body={"voice": {"file_id": "note.ogg"}}))

    assert adapter.sent == []
    assert adapter.voices == [("42", "heard you", "bridge-local")]
    assert [(row[0], row[1], row[2]) for row in adapter.rows()] == [
        ("in", "voice", "meet at noon"),
        ("out", "voice", "heard you"),
    ]
    assert adapter.runtime.turn_calls[0][1]["audio"][0] == b"media"


def test_runtime_hearing_repairs_inbound_row_when_bridge_transcription_fails(adapter, monkeypatch):
    def unavailable(path):
        raise RuntimeError("bridge whisper unavailable")

    monkeypatch.setattr(common, "transcribe", unavailable)
    adapter.runtime.turn_results = [{"reply": "I heard you", "transcript": "bring the blue folder"}]

    bridge._handle(update(body={"voice": {"file_id": "note.ogg"}}))

    assert adapter.voices == [("42", "I heard you", "bridge-local")]
    assert adapter.runtime.turn_calls[0][1]["audio"][0] == b"media"
    assert [(row[0], row[1], row[2]) for row in adapter.rows()] == [
        ("in", "voice", "bring the blue folder"),
        ("out", "voice", "I heard you"),
    ]


def test_cloud_failure_falls_back_to_local_without_notice(adapter, monkeypatch):
    monkeypatch.setattr(common, "XAI_KEY", "test-key")
    adapter.cloud["error"] = RuntimeError("cloud down")
    adapter.runtime.turn_results = [{"reply": "local after cloud"}]

    bridge._handle(update())

    assert adapter.sent == ["local after cloud"]
    assert [(row[0], row[1]) for row in adapter.rows()] == [("in", "text"), ("out", "text")]


def test_cloud_reply_avoids_unneeded_local_fallback(adapter, monkeypatch):
    monkeypatch.setattr(common, "XAI_KEY", "test-key")
    adapter.runtime.turn_results = [requests.exceptions.ConnectionError("local down")] * 2

    bridge._handle(update())

    assert adapter.sent == ["cloud reply"]
    assert adapter.runtime.turn_calls == []
    assert [(row[0], row[1]) for row in adapter.rows()] == [("in", "text"), ("out", "text")]


def test_local_failure_without_cloud_persists_inbound_and_sends_nothing(adapter):
    adapter.runtime.turn_results = [requests.exceptions.ConnectionError("local down")] * 2

    bridge._handle(update())

    assert adapter.sent == [] and adapter.voices == []
    assert len(adapter.runtime.turn_calls) == 2
    assert [(row[0], row[1]) for row in adapter.rows()] == [("in", "text")]


def test_local_runtime_retries_once_before_delivery(adapter):
    adapter.runtime.turn_results = [requests.exceptions.ReadTimeout("slow"), {"reply": "retry reply"}]

    bridge._handle(update())

    assert adapter.sent == ["retry reply"]
    assert len(adapter.runtime.turn_calls) == 2


@pytest.mark.parametrize("cap", ["hourly", "daily"])
def test_cloud_caps_fall_back_locally_without_cloud_spend(adapter, monkeypatch, cap):
    monkeypatch.setattr(common, "XAI_KEY", "test-key")
    if cap == "hourly":
        monkeypatch.setattr(bridge, "replies_last_hour", lambda: bridge.RATE_PER_HOUR)
    else:
        monkeypatch.setattr(common, "spend_today", lambda: bridge.DAILY_CAP + 1)

    bridge._handle(update())

    assert adapter.sent == ["local reply"]
    assert adapter.cloud["calls"] == []


def test_typing_refreshes_until_shared_reply_finishes(adapter, monkeypatch):
    actions = []

    class SlowShared:
        def respond(self, request):
            time.sleep(0.06)
            return ConversationResult("slow reply", "local", "local", ("cloud",), (), "head")

    monkeypatch.setattr(bridge, "conversation_service", lambda: SlowShared())
    monkeypatch.setattr(bridge, "_Typing", REAL_TYPING)
    monkeypatch.setattr(bridge, "TYPING_REFRESH_S", 0.01)
    monkeypatch.setattr(common, "tg", lambda method, **kwargs: actions.append((method, kwargs.get("json", {}).get("action"))) or {})

    bridge.handle(update())

    assert adapter.sent == ["slow reply"]
    assert sum(method == "sendChatAction" and action == "typing" for method, action in actions) >= 3


def test_duplicate_update_replays_the_same_delivery_and_message_kinds(adapter):
    duplicate = update(update_id=404, text="same update")

    bridge._handle(duplicate)
    bridge._handle(duplicate)

    assert adapter.sent == ["local reply", "local reply"]
    assert [(row[0], row[1], row[3]) for row in adapter.rows()] == [
        ("in", "text", 404), ("out", "text", None),
        ("in", "text", 404), ("out", "text", None),
    ]


def test_photo_request_dispatches_render_hook_after_persisted_reply(adapter):
    received = []
    done = threading.Event()

    def photo_handler(request):
        received.append((request, adapter.rows()))
        done.set()

    bridge.register_photo_handler(photo_handler)
    bridge.handle(update(text="send me a selfie"))

    assert done.wait(2)
    request, rows_at_hook = received[0]
    assert (request["text"], request["reply"], request["source"]) == (
        "send me a selfie", "local reply", "local",
    )
    assert [(row[0], row[1]) for row in rows_at_hook] == [("in", "text"), ("out", "text")]


def test_voice_request_delivers_and_persists_voice_kind(adapter):
    bridge._handle(update(text="say that in a voice note"))

    assert adapter.sent == []
    assert adapter.voices == [("42", "local reply", "bridge-local")]
    assert [(row[0], row[1]) for row in adapter.rows()] == [("in", "text"), ("out", "voice")]


def test_non_owner_is_persisted_but_never_answered(adapter, monkeypatch):
    class Forbidden:
        def respond(self, request):
            pytest.fail("non-owner reached shared cognition")

    monkeypatch.setattr(bridge, "conversation_service", lambda: Forbidden())
    foreign = {"update_id": 919, "message": {"chat": {"id": 99, "first_name": "Other"}, "text": "hello"}}

    bridge.handle(foreign)

    assert adapter.sent == [] and adapter.voices == []
    assert [(row[0], row[1], row[2]) for row in adapter.rows()] == [("in", "text", "hello")]


def test_adapter_delegates_canonical_request_to_shared_conversation_service(adapter, monkeypatch):
    requests_seen = []

    class Shared:
        def respond(self, request):
            requests_seen.append(request)
            return ConversationResult("shared reply", "cloud", "grok", (), (), "head")

    monkeypatch.setattr(bridge, "conversation_service", lambda: Shared(), raising=False)

    bridge._handle(update(update_id=515, text="remember me"))

    assert adapter.sent == ["shared reply"]
    request = requests_seen[0]
    assert (request.request_id, request.channel_session, request.scope_session, request.text) == (
        "515", "telegram:42", "companion:byron", "remember me",
    )
