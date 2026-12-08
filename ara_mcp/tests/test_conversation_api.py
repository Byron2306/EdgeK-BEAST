"""Shared runtime contracts over real ASGI routes and an on-disk event chain."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient, httpx

from ara_mcp.ara_conversation import ConversationRequest, ConversationService, SensoryEvidence
from ara_mcp.ara_runtime.client import RuntimeClient
from ara_mcp.ara_runtime.cognition import CognitionResult
from ara_mcp.ara_runtime.controller import RuntimeController
from ara_mcp.ara_runtime.events import EventStore
from ara_mcp.ara_runtime.memory import MemoryHit, MemoryService
from ara_mcp.ara_runtime.web import create_app


SCOPE = "companion:byron"
TG = "telegram:42"
DASH = "dashboard:byron"
PROVENANCE = {"channel_session": DASH, "channel_request_id": "original:7"}


class Historical:
    def retrieve(self, query, limit):
        return [MemoryHit("historical:7", "historical", "orchid", "h", None, None, None, 1, ())]


class Cognition:
    def respond(self, request):
        refs = tuple(hit.memory_id for hit in request.memory.hits)
        return CognitionResult("A reply", refs, (), None, "model", "digest", "packet", 1, 1)


@pytest.fixture
def runtime(tmp_path):
    events = EventStore(tmp_path / "events.db")
    events.initialize()
    events.link_sessions(TG, SCOPE)
    events.link_sessions(DASH, SCOPE)

    def open_runtime():
        controller = RuntimeController(
            SimpleNamespace(verify=lambda: SimpleNamespace(head="identity")),
            MemoryService(Historical(), events), None, None, Cognition(), events,
        )
        web = TestClient(create_app(controller))
        return SimpleNamespace(web=web, controller=controller, events=events,
                               client=RuntimeClient(http=web), reopen=open_runtime)
    return open_runtime()


def test_dialogue_is_scoped_projected_and_chronological(runtime):
    ev = runtime.events
    one = ev.append("user_message", {"request_id": "t1", "text": "first", "private": "/tmp"}, TG)
    ev.append("assistant_message", {"request_id": "unused", "text": "unrelated"}, "local:other")
    two = ev.append("assistant_message", {"request_id": "internal", "provenance": PROVENANCE,
                                          "text": "second", "model": "private"}, DASH)
    assert runtime.client.dialogue(SCOPE)["messages"] == [
        {"text": "first", "role": "user", "channel": TG, "request_id": "t1",
         "timestamp": one.timestamp, "seq": one.seq},
        {"text": "second", "role": "assistant", "channel": DASH, "request_id": "original:7",
         "timestamp": two.timestamp, "seq": two.seq},
    ]
    assert [m["text"] for m in runtime.client.dialogue(SCOPE, 1)["messages"]] == ["second"]


@pytest.mark.parametrize("scope", ["local:other", "companion:unlinked", "../anything"])
def test_dialogue_rejects_invalid_or_unlinked_scopes(runtime, scope):
    assert runtime.web.get("/api/dialogue", params={"scope_session": scope}).status_code == 422


def test_scoped_recall_preserves_roles_and_unscoped_compatibility(runtime):
    ev = runtime.events
    a = ev.append("user_message", {"text": "orchid"}, TG)
    b = ev.append("assistant_message", {"text": "orchid"}, DASH)
    c = ev.append("assistant_message", {"text": "orchid"}, "local:other")
    hits = runtime.client.recall(DASH, "orchid", scope_session=SCOPE)["hits"]
    assert {h["id"]: h["role"] for h in hits} == {
        f"runtime:{a.seq}": "user", f"runtime:{b.seq}": "assistant", "historical:7": None,
    }
    assert f"runtime:{c.seq}" in {h["id"] for h in runtime.client.recall(TG, "orchid")["hits"]}


@pytest.mark.parametrize(("path", "body"), [
    ("/api/turn", {"text": "one", "request_id": "r"}),
    ("/api/recall", {"query": "one"}),
    ("/api/remember", {"request_id": "r", "reply": "one"}),
])
def test_unlinked_dashboard_cannot_use_conversation_routes(runtime, path, body):
    assert runtime.web.post(path, json={**body, "session_id": "dashboard:other"}).status_code == 422


def test_local_turn_wires_scope_and_replays_durable_result(runtime):
    first = runtime.events.append("assistant_message", {"text": "orchid"}, TG)
    hidden = runtime.events.append("assistant_message", {"text": "orchid"}, "local:other")
    args = ("r", DASH, "orchid")
    kwargs = dict(scope_session=SCOPE, provenance=PROVENANCE, degraded=("cloud", "vision"))
    answer = runtime.client.turn(*args, **kwargs)
    assert f"runtime:{first.seq}" in answer["memory_refs"]
    assert f"runtime:{hidden.seq}" not in answer["memory_refs"]
    assert answer["degraded"] == ["cloud", "vision"]
    assert {key: answer["provenance"][key] for key in PROVENANCE} == PROVENANCE
    head = runtime.events.verify_chain()
    assert runtime.reopen().client.turn(*args, **kwargs) == answer
    assert runtime.events.verify_chain() == head
    assert runtime.client.local_status(DASH, "r", timeout=0.2) == "completed"
    assert [m["request_id"] for m in runtime.client.dialogue(SCOPE, 2)["messages"]] == ["original:7"] * 2
    assert runtime.client.local_status(TG, "r", timeout=0.2) == "pending"
    assert runtime.client.turn("r", TG, "another")["event_head"] != answer["event_head"]


def test_concurrent_status_reads_and_retries_never_start_a_second_writer(runtime):
    entered, release = threading.Event(), threading.Event()
    respond = runtime.controller.cognition.respond

    def blocked(request):
        entered.set()
        assert release.wait(5)
        return respond(request)
    runtime.controller.cognition.respond = blocked
    with ThreadPoolExecutor() as pool:
        task = pool.submit(runtime.client.turn, "same", TG, "orchid")
        assert entered.wait(2)
        try:
            other = runtime.reopen().client
            head = runtime.events.verify_chain()
            assert other.local_status(TG, "same", timeout=0.2) == "pending"
            with pytest.raises(httpx.HTTPStatusError):
                other.turn("same", TG, "orchid")
            with pytest.raises(httpx.HTTPStatusError):
                other.remember(TG, "same", "orchid", "parallel reply")
            assert runtime.events.verify_chain() == head
        finally:
            release.set()
        assert task.result()["reply"] == "A reply"


def test_failed_turn_is_durable_and_late_retries_are_fenced(runtime):
    def fail(request):
        raise RuntimeError("inference unavailable")
    runtime.controller.cognition.respond = fail
    with pytest.raises(httpx.HTTPStatusError):
        runtime.client.turn("failed", TG, "question")
    other = runtime.reopen()
    head = other.events.verify_chain()
    assert other.client.local_status(TG, "failed", timeout=0.2) == "failed"
    with pytest.raises(httpx.HTTPStatusError):
        other.client.turn("failed", TG, "question")
    with pytest.raises(httpx.HTTPStatusError):
        other.client.remember(TG, "failed", "question", "late")
    assert other.events.verify_chain() == head
    assert other.events.completed_turn(TG, "failed") is None
    assert len(other.events.dialogue_context(SCOPE, 28)) <= 1


def test_remember_is_atomic_idempotent_and_replays_original_provenance(runtime):
    args = (DASH, "r", "question", "original answer")
    kwargs = dict(model="cloud-model", provenance=PROVENANCE, memory_refs=("runtime:9",), degraded=("sensor",))
    first = runtime.client.remember(*args, **kwargs)
    head = runtime.events.verify_chain()
    assert runtime.reopen().client.remember(*args, **kwargs) == first
    assert runtime.client.remember_status(DASH, "r", timeout=0.5) == "completed"
    assert runtime.client.remember_status(TG, "r", timeout=0.5) == "pending"
    assert runtime.events.verify_chain() == head
    event = runtime.events.completed_turn(DASH, "r")
    assert first == {"event_head": event.hash, "provenance": {**PROVENANCE, "model": "cloud-model", "source": "cloud"},
                     "memory_refs": ["runtime:9"], "degraded": ["sensor"]}
    assert event.body["provenance"] == {**PROVENANCE, "model": "cloud-model", "source": "cloud"}
    assert event.body["degraded"] == ("sensor",)
    assert event.body["memory_refs"] == ("runtime:9",)
    assert [m["request_id"] for m in runtime.client.dialogue(SCOPE)["messages"]] == ["original:7"] * 2


def test_rolled_back_remember_cannot_later_commit(runtime):
    with sqlite3.connect(runtime.events.database) as db:
        db.execute("""CREATE TRIGGER simulate_disk_failure BEFORE INSERT ON runtime_events
                      WHEN NEW.kind='assistant_message' BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    args = (TG, "broken", "question", "answer")
    with pytest.raises(httpx.HTTPStatusError):
        runtime.client.remember(*args)
    with sqlite3.connect(runtime.events.database) as db:
        db.execute("DROP TRIGGER simulate_disk_failure")
    assert runtime.events.dialogue_context(SCOPE, 28) == []
    client = runtime.reopen().client
    head = runtime.events.verify_chain()
    assert client.remember_status(TG, "broken", timeout=0.2) == "failed"
    with pytest.raises(httpx.HTTPStatusError):
        client.remember(*args)
    with pytest.raises(httpx.HTTPStatusError):
        client.turn("broken", TG, "question")
    assert runtime.events.verify_chain() == head


def test_legacy_nested_source_replays_original_external_completion(runtime):
    original = runtime.events.append("turn_completed", {"request_id": "v1", "reply": "old",
                                     "provenance": {"model": "legacy", "source": "cloud"}}, TG)
    head = runtime.events.verify_chain()
    assert runtime.client.remember(TG, "v1", "question", "new") == {"event_head": original.hash}
    receipt, inserted = runtime.events.append_external_turn_once(TG, "v1", "q", "new", source="cloud")
    assert not inserted and receipt.hash == original.hash
    assert runtime.events.verify_chain() == head


@pytest.mark.parametrize("path", ["/api/dialogue", "/api/turn/status", "/api/remember/status"])
def test_conversation_reads_keep_loopback_boundary(runtime, path):
    for headers in ({"origin": "https://outside.example"}, {"x-forwarded-for": "192.0.2.1"},
                    {"host": "outside.example"}):
        assert runtime.web.get(path, headers=headers).status_code == 403


@pytest.mark.parametrize("method", ["local_status", "remember_status"])
def test_client_status_forwards_budget_and_rejects_malformed_states(method):
    class BadTransport:
        def get(self, url, *, params, timeout):
            assert 0 < timeout <= 0.125
            return httpx.Response(200, json={"status": "absent"}, request=httpx.Request("GET", url))
    with pytest.raises(ValueError, match="INVALID.*STATUS"):
        getattr(RuntimeClient(http=BadTransport()), method)(TG, "r", timeout=0.125)


def test_projection_handles_malformed_legacy_events_without_returning_nested_data(runtime):
    runtime.events.append("user_message", {"text": {"private": "/home/path"}}, TG)
    runtime.events.append("user_message", {"text": "hello", "request_id": "fallback",
                                          "provenance": {"channel_request_id": {"private": "secret"}}}, TG)
    runtime.events.append("assistant_message", {"text": "hi", "request_id": "known",
                                               "provenance": "old"}, DASH)
    messages = runtime.client.dialogue(SCOPE)["messages"]
    assert [(m["text"], m["request_id"]) for m in messages] == [("hello", "fallback"), ("hi", "known")]


def test_admitted_local_failure_does_not_leave_shared_scope_waiting(runtime):
    with pytest.raises(httpx.HTTPStatusError):
        runtime.client.turn("admitted", DASH, "", scope_session=SCOPE, provenance=PROVENANCE)
    assert runtime.client.local_status(DASH, "admitted", timeout=0.2) == "failed"
    with pytest.raises(httpx.HTTPStatusError):
        runtime.client.turn("admitted", DASH, "late", scope_session=SCOPE)


def test_unlinked_channel_is_denied_access_to_an_existing_scope(runtime):
    assert runtime.web.post("/api/recall", json={
        "scope_session": SCOPE, "session_id": "telegram:unknown", "query": "orchid",
    }).status_code == 422
    assert runtime.web.post("/api/turn", json={
        "scope_session": SCOPE, "session_id": "local:other", "request_id": "r", "text": "orchid",
    }).status_code == 422


@pytest.mark.parametrize("cloud", [True, False])
def test_conversation_service_can_complete_and_replay_both_runtime_paths(runtime, tmp_path, cloud):
    channel, scope = "dashboard:acceptance", "companion:acceptance"
    runtime.events.link_sessions(channel, "local:intermediate")
    runtime.events.link_sessions("local:intermediate", scope)
    client = runtime.client
    service = ConversationService(
        events=runtime.events, scope_session=scope,
        cloud_chat=(lambda messages: ("Cloud reply", {"model": "cloud-model"})) if cloud else None,
        local_turn=client.turn, local_status=client.local_status, recall=client.recall,
        remember=client.remember, remember_status=client.remember_status,
        local_resolution_timeout=0.3, remember_resolution_timeout=0.3,
        lock_root=tmp_path / "locks", style_path=tmp_path / "style.json",
        clock=lambda: datetime.now(timezone.utc), notes=lambda: [],
    )
    request = ConversationRequest("7", scope, channel, "orchid", SensoryEvidence())
    first = service.respond(request)
    assert first.source == ("cloud" if cloud else "local")
    assert first.reply == ("Cloud reply" if cloud else "A reply")
    assert first.memory_refs
    assert "cloud" in first.degraded if not cloud else not first.degraded
    head = runtime.events.verify_chain()
    assert service.respond(request) == first
    assert runtime.events.verify_chain() == head
    assert [m["request_id"] for m in client.dialogue(scope)["messages"]] == ["7", "7"]
    stored = runtime.events.dialogue_context(scope, 1)[0].body["request_id"]
    assert client.local_status(channel, stored, timeout=0.2) == "completed"


def test_terminal_failure_also_fences_a_legacy_writer_using_plain_append(runtime):
    runtime.events.append("turn_failed", {"request_id": "r", "reason": "RuntimeError"}, TG)
    assert runtime.client.local_status(TG, "r", timeout=0.2) == "failed"
    with pytest.raises(sqlite3.IntegrityError, match="REQUEST_FAILED"):
        runtime.events.append("turn_completed", {"request_id": "r", "reply": "late"}, TG)
    assert runtime.events.completed_turn(TG, "r") is None
