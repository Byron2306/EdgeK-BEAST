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
    kwargs = dict(scope_session=SCOPE, model="cloud-model", provenance=PROVENANCE,
                  memory_refs=("runtime:9",), degraded=("sensor",))
    first = runtime.client.remember(*args, **kwargs)
    head = runtime.events.verify_chain()
    assert runtime.reopen().client.remember(*args, **kwargs) == first
    assert runtime.client.remember_status(DASH, "r", timeout=0.5) == "completed"
    assert runtime.client.remember_status(TG, "r", timeout=0.5) == "pending"
    assert runtime.events.verify_chain() == head
    event = runtime.events.completed_turn(DASH, "r")
    assert first == {"event_head": event.hash, "scope_session": SCOPE, "provenance": {**PROVENANCE, "model": "cloud-model", "source": "cloud"},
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
    completed = runtime.events.completed_turn(channel, next(
        row.body["request_id"] for row in runtime.events.session_context(channel, 20)
        if row.kind == "turn_completed"
    ))
    assert completed is not None and len(completed.body["conversation_fingerprint"]) == 64
    restarted = ConversationService(
        events=EventStore(runtime.events.database), scope_session=scope,
        cloud_chat=(lambda messages: ("Changed", {"model": "cloud-model"})) if cloud else None,
        local_turn=runtime.reopen().client.turn, local_status=runtime.reopen().client.local_status,
        recall=runtime.reopen().client.recall, remember=runtime.reopen().client.remember,
        remember_status=runtime.reopen().client.remember_status,
        local_resolution_timeout=0.3, remember_resolution_timeout=0.3,
        lock_root=tmp_path / "locks", style_path=tmp_path / "style.json",
        clock=lambda: datetime.now(timezone.utc), notes=lambda: [],
    )
    with pytest.raises(ValueError, match="REQUEST_ID_CONFLICT"):
        restarted.respond(ConversationRequest("7", scope, channel, "changed", SensoryEvidence()))
    assert [m["request_id"] for m in client.dialogue(scope)["messages"]] == ["7", "7"]
    stored = runtime.events.dialogue_context(scope, 1)[0].body["request_id"]
    assert client.local_status(channel, stored, timeout=0.2) == "completed"


def test_terminal_failure_also_fences_a_legacy_writer_using_plain_append(runtime):
    runtime.events.append("turn_failed", {"request_id": "r", "reason": "RuntimeError"}, TG)
    assert runtime.client.local_status(TG, "r", timeout=0.2) == "failed"
    with pytest.raises(sqlite3.IntegrityError, match="REQUEST_FAILED"):
        runtime.events.append("turn_completed", {"request_id": "r", "reply": "late"}, TG)
    assert runtime.events.completed_turn(TG, "r") is None


def test_remote_remember_and_local_receipts_retain_validated_scope(runtime):
    response = runtime.client.remember(TG, "cloud", "q", "a", scope_session=SCOPE)
    assert response["scope_session"] == SCOPE
    local = runtime.client.turn("local", TG, "q", scope_session=SCOPE)
    assert local["scope_session"] == SCOPE
    for rid in ("cloud", "local"):
        rows = [row for row in runtime.events.session_context(TG, 60)
                if row.kind in ("turn_received", "turn_completed") and row.body["request_id"] == rid]
        assert len(rows) == 2
        assert all(row.body["scope_session"] == SCOPE for row in rows)
    assert runtime.reopen().client.turn("local", TG, "q", scope_session=SCOPE) == local


@pytest.mark.parametrize("change", [{"text": "changed"}, {"speak": True}, {"recent_dialogue": [{"role": "user", "content": "x"}]},
                                    {"presentation_persona": "changed"}, {"degraded": ["changed"]}])
def test_reopened_local_controller_rejects_changed_payload(runtime, change):
    body = {"session_id": TG, "request_id": "retry", "text": "original"}
    assert runtime.web.post("/api/turn", json=body).status_code == 200
    head = runtime.events.verify_chain()
    retry = runtime.reopen().web.post("/api/turn", json={**body, **change})
    assert retry.status_code == 422 and retry.json() == {"error": "REQUEST_ID_CONFLICT"}
    assert runtime.events.verify_chain() == head


@pytest.mark.parametrize("path", ["/api/turn", "/api/recall", "/api/remember", "/api/turn/status"])
def test_implicit_dashboard_cannot_use_a_malformed_discovered_scope(runtime, path):
    channel = "dashboard:malformed"
    runtime.events.link_sessions(channel, "companion:bad:scope")
    if path.endswith("/status"):
        response = runtime.web.get(path, params={"session_id": channel, "request_id": "bad"})
    else:
        body = {"/api/turn": {"request_id": "bad", "text": "test"},
                "/api/recall": {"query": "test"},
                "/api/remember": {"request_id": "bad", "reply": "test"}}[path]
        response = runtime.web.post(path, json={"session_id": channel, **body})
    assert response.status_code == 422


def test_recovery_fences_an_unresponsive_local_worker_before_reporting_failure(runtime, monkeypatch):
    from ara_mcp.ara_runtime import events as event_module
    entered, release = threading.Event(), threading.Event()
    def paused(request):
        entered.set()
        assert release.wait(5)
        return Cognition().respond(request)
    runtime.controller.cognition.respond = paused
    with ThreadPoolExecutor() as pool:
        work = pool.submit(runtime.client.turn, "late", TG, "q", scope_session=SCOPE)
        assert entered.wait(2)
        try:
            claim = runtime.events.session_context(TG, 20)[0]
            assert claim.kind == "turn_received"
            assert claim.body.get("owner_token") and claim.body.get("request_fingerprint")
            assert claim.body.get("lease_expires_at") and claim.body["scope_session"] == SCOPE
            for kind in ("turn_failed", "turn_completed"):
                with pytest.raises(sqlite3.IntegrityError, match="OWNER"):
                    runtime.events.append(kind, {"request_id": "late", "owner_token": "wrong"}, TG)
            other = runtime.reopen().client
            assert other.local_status(TG, "late", timeout=0.2) == "pending"
            monkeypatch.setattr(event_module, "time", lambda: claim.body["lease_expires_at"] + 1)
            assert other.local_status(TG, "late", timeout=0.2) == "failed"
            head = runtime.events.verify_chain()
        finally:
            release.set()
        with pytest.raises(httpx.HTTPStatusError):
            work.result()
    assert runtime.events.verify_chain() == head
    assert runtime.events.completed_turn(TG, "late") is None


def test_direct_writer_replays_completed_local_request_across_source(runtime):
    done = runtime.client.turn("one", TG, "q", scope_session=SCOPE)
    head = runtime.events.verify_chain()
    event, added = runtime.events.append_external_turn_once(TG, "one", "q", "late", source="cloud")
    assert not added and event.hash == done["event_head"]
    assert runtime.events.verify_chain() == head


def _service_for_restart_test(events, client, directory):
    return ConversationService(
        events=events, scope_session=SCOPE, cloud_chat=None, local_turn=client.turn,
        local_status=client.local_status, recall=client.recall, local_resolution_timeout=0.5,
        lock_root=directory / "locks", style_path=directory / "styles",
        clock=lambda: datetime.now(timezone.utc), notes=lambda: [],
    )


def _crash_at_inference(database, channel):
    from os import _exit
    events = EventStore(database)
    controller = RuntimeController(SimpleNamespace(verify=lambda: SimpleNamespace(head="ok")),
                                  MemoryService(Historical(), events), None, None,
                                  SimpleNamespace(respond=lambda req: _exit(81)), events)
    client = RuntimeClient(http=TestClient(create_app(controller)))
    _service_for_restart_test(events, client, database.parent).respond(
        ConversationRequest("lost", SCOPE, channel, "question", SensoryEvidence()))


@pytest.mark.parametrize(("channel", "next_channel"), [(TG, DASH), (DASH, TG)])
def test_restarted_service_resolves_crashed_process_marker_and_serves_next_channel(
    runtime, tmp_path, monkeypatch, channel, next_channel,
):
    from multiprocessing import get_context
    from ara_mcp.ara_runtime import events as event_module
    if channel == DASH:
        runtime.events.link_sessions(DASH, "companion:bad:scope")
    worker = get_context("spawn").Process(target=_crash_at_inference, args=(runtime.events.database, channel))
    worker.start()
    worker.join(10)
    try:
        assert worker.exitcode == 81
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join()
    assert list((tmp_path / "locks").glob("*.pending"))
    claim = runtime.events.session_context(channel, 30)[0]
    assert "lease_expires_at" in claim.body
    monkeypatch.setattr(event_module, "time", lambda: claim.body["lease_expires_at"] + 1)
    restarted = _service_for_restart_test(EventStore(runtime.events.database), runtime.reopen().client, tmp_path)
    result = restarted.respond(ConversationRequest("next", SCOPE, next_channel, "next question", SensoryEvidence()))
    assert result.reply == "A reply"
    assert not list((tmp_path / "locks").glob("*.pending"))
    assert runtime.client.local_status(channel, claim.body["request_id"]) == "failed"


@pytest.mark.parametrize("cloud", [True, False])
def test_shared_replay_rejects_same_channel_id_in_a_different_scope(runtime, tmp_path, cloud):
    channel, alternate = TG, "companion:alternate"
    runtime.events.link_sessions(channel, alternate)
    engine = _service_for_restart_test(runtime.events, runtime.client, tmp_path)
    if cloud:
        engine.cloud_chat = lambda messages: ("cloud", {})
    first = engine.respond(ConversationRequest("same", SCOPE, channel, "original", SensoryEvidence()))
    assert first.reply
    engine.scope_session = alternate
    with pytest.raises(ValueError, match="SCOPE"):
        engine.respond(ConversationRequest("same", alternate, channel, "original", SensoryEvidence()))


def test_local_replay_of_a_remembered_request_respects_its_original_scope(runtime):
    alternate = "companion:alternate"
    runtime.events.link_sessions(TG, alternate)
    runtime.client.remember(TG, "remembered", "q", "private", scope_session=SCOPE)
    different = runtime.web.post("/api/turn", json={"session_id": TG, "request_id": "remembered",
                                                    "text": "q", "scope_session": alternate})
    assert different.status_code == 422 and "SCOPE" in different.json()["error"]


def test_status_leaves_standalone_historical_dialogue_unchanged(runtime, monkeypatch):
    from ara_mcp.ara_runtime import events as event_module
    runtime.events.append("user_message", {"request_id": "standalone", "text": "older dialogue"}, TG)
    head = runtime.events.verify_chain()
    monkeypatch.setattr(event_module, "time", lambda: 9999999999)
    assert runtime.client.local_status(TG, "standalone") == "pending"
    assert runtime.events.verify_chain() == head


def test_stale_prelease_claim_is_fenced_during_upgrade(runtime, monkeypatch):
    from ara_mcp.ara_runtime import events as event_module
    runtime.events.append("turn_received", {"request_id": "legacy", "channel": "telegram"}, TG)
    assert runtime.client.local_status(TG, "legacy") == "pending"
    monkeypatch.setattr(event_module, "time", lambda: 9999999999)
    assert runtime.client.local_status(TG, "legacy") == "failed"
    with pytest.raises(sqlite3.IntegrityError):
        runtime.events.append("turn_completed", {"request_id": "legacy", "reply": "late"}, TG)


def test_live_worker_renews_its_lease_past_the_original_deadline(runtime, monkeypatch):
    from time import sleep, time
    from ara_mcp.ara_runtime import events as event_module
    monkeypatch.setattr(event_module, "_LOCAL_LEASE_SECONDS", 0.9)
    entered, release = threading.Event(), threading.Event()
    def paused(request):
        entered.set()
        assert release.wait(6)
        return Cognition().respond(request)
    runtime.controller.cognition.respond = paused
    with ThreadPoolExecutor() as pool:
        work = pool.submit(runtime.client.turn, "long", TG, "q", scope_session=SCOPE)
        assert entered.wait(2)
        try:
            claim = runtime.events.session_context(TG, 20)[0]
            sleep(max(0, claim.body["lease_expires_at"] - time()) + 0.1)
            assert runtime.reopen().client.local_status(TG, "long", timeout=0.2) == "pending"
        finally:
            release.set()
        assert work.result()["reply"] == "A reply"


def test_malformed_secondary_link_keeps_valid_dashboard_status_and_implicit_scope(runtime):
    runtime.events.link_sessions(DASH, "companion:bad:scope")
    runtime.client.turn("explicit", DASH, "question", scope_session=SCOPE)
    assert runtime.client.local_status(DASH, "explicit") == "completed"
    assert runtime.client.remember_status(DASH, "unknown") == "pending"
    assert runtime.client.turn("implicit", DASH, "question")["scope_session"] == SCOPE


def test_admitted_surrogate_text_has_durable_terminal_status(runtime):
    import json
    payload = {"session_id": TG, "request_id": "invalid-unicode", "scope_session": SCOPE, "text": chr(0xd800)}
    response = runtime.web.post("/api/turn", content=json.dumps(payload).encode("ascii"),
                                headers={"content-type": "application/json"})
    assert response.status_code == 422
    assert runtime.reopen().client.local_status(TG, "invalid-unicode") == "failed"
    assert runtime.events.dialogue_context(SCOPE, 10) == []
    with pytest.raises(httpx.HTTPStatusError):
        runtime.client.turn("invalid-unicode", TG, "retry", scope_session=SCOPE)


@pytest.mark.parametrize("session", [TG, DASH])
def test_remember_replay_omitting_scope_returns_only_legacy_event_head(runtime, session):
    args = (session, "private", "question", "answer")
    first = runtime.client.remember(*args, scope_session=SCOPE, memory_refs=("runtime:8",),
                                    provenance={"channel_session": session, "channel_request_id": "original"})
    assert first["scope_session"] == SCOPE and first["memory_refs"] == ["runtime:8"]
    head = runtime.events.verify_chain()
    for extra in ({}, {"memory_refs": []}, {"scope_session": None, "degraded": ["memory"]}):
        assert runtime.client.remember(*args, **extra) == {"event_head": first["event_head"]}
    assert runtime.events.verify_chain() == head
