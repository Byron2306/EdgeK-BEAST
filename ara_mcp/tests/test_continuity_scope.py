import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from ara_mcp.ara_runtime.events import EventStore
from ara_mcp.ara_runtime.memory import HistoricalMemory, MemoryService


COMPANION = "companion:byron"
TELEGRAM = "telegram:7741224318"
DASHBOARD = "dashboard:byron"
ACCEPTANCE = "local:acceptance"


@pytest.fixture
def store(tmp_path):
    events = EventStore(tmp_path / "runtime.db")
    events.initialize()
    return events


def test_linked_sessions_follow_transitive_sources_through_cycles(store):
    store.link_sessions(TELEGRAM, DASHBOARD)
    store.link_sessions(DASHBOARD, COMPANION)
    store.link_sessions(COMPANION, TELEGRAM)
    store.link_sessions(COMPANION, ACCEPTANCE)

    sessions = store.linked_sessions(COMPANION)

    assert sessions[0] == COMPANION
    assert len(sessions) == 3
    assert set(sessions) == {COMPANION, DASHBOARD, TELEGRAM}
    assert store.linked_sessions("local:unknown") == ("local:unknown",)


def test_dialogue_context_returns_latest_linked_messages_in_global_sequence(store):
    telegram_user = store.append("user_message", {"text": "Telegram question"}, TELEGRAM)
    dashboard_user = store.append("user_message", {"text": "Dashboard question"}, DASHBOARD)
    store.append("user_message", {"text": "Acceptance question"}, ACCEPTANCE)
    telegram_reply = store.append("assistant_message", {"text": "Telegram reply"}, TELEGRAM)
    companion_reply = store.append("assistant_message", {"text": "Companion reply"}, COMPANION)
    store.append("turn_completed", {"reply": "Companion reply"}, COMPANION)
    store.link_sessions(TELEGRAM, DASHBOARD)
    store.link_sessions(DASHBOARD, COMPANION)

    assert store.dialogue_context(COMPANION, 10) == [
        telegram_user, dashboard_user, telegram_reply, companion_reply,
    ]
    assert store.dialogue_context(COMPANION, 2) == [telegram_reply, companion_reply]
    assert store.dialogue_context(COMPANION, 0) == []


def test_repeated_link_returns_original_event_without_extending_chain(store):
    first = store.link_sessions(TELEGRAM, COMPANION)
    store.append("user_message", {"text": "Telegram question"}, TELEGRAM)
    head = store.verify_chain()

    reopened = EventStore(store.database)
    repeated = reopened.link_sessions(TELEGRAM, COMPANION)

    assert repeated == first
    assert reopened.verify_chain() == head


def test_concurrent_link_retries_return_the_same_event(store):
    def link():
        return EventStore(store.database).link_sessions(TELEGRAM, COMPANION)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(link)
        second = pool.submit(link)
        assert first.result() == second.result()

    assert store.verify_chain().events == 1


def test_runtime_search_applies_session_scope_before_result_limit(store):
    acceptance = store.append("user_message", {"text": "orchid orchid orchid"}, ACCEPTANCE)
    telegram = store.append("user_message", {"text": "I saw an orchid on Telegram"}, TELEGRAM)
    dashboard = store.append("assistant_message", {"text": "I saw an orchid on the dashboard"}, DASHBOARD)
    scoped_ids = (COMPANION, TELEGRAM, DASHBOARD)

    assert [hit.event_seq for hit in store.search_runtime("orchid", 1)] == [acceptance.seq]
    assert {hit.event_seq for hit in store.search_runtime("orchid", 2, session_ids=scoped_ids)} == {
        telegram.seq, dashboard.seq,
    }
    assert store.search_runtime("orchid", 2, session_ids=()) == []


def test_scoped_memory_keeps_historical_recall_and_excludes_unlinked_runtime(store, tmp_path):
    history = "An orchid from historical memory"
    digest = hashlib.sha256(history.encode()).hexdigest()
    with sqlite3.connect(tmp_path / "associativa.sqlite3") as db:
        db.executescript("""
            CREATE TABLE memory_policy(source_row INTEGER PRIMARY KEY, decision TEXT, message_sha256 TEXT);
            CREATE TABLE fragments(
                fragment_id INTEGER PRIMARY KEY, source_row INTEGER, text TEXT, fragment_sha256 TEXT,
                message_sha256 TEXT, sender TEXT, timestamp_ns INTEGER, conversation_ordinal INTEGER,
                fragment_ordinal INTEGER
            );
            CREATE VIRTUAL TABLE fragment_search USING fts5(text);
        """)
        db.execute("INSERT INTO memory_policy VALUES (1, 'INDEX', ?)", (digest,))
        db.execute(
            "INSERT INTO fragments VALUES (1, 1, ?, ?, ?, 'human', 100, 1, 0)",
            (history, digest, digest),
        )
        db.execute("INSERT INTO fragment_search(rowid, text) VALUES (1, ?)", (history,))

    telegram = store.append("user_message", {"text": "An orchid from Telegram"}, TELEGRAM)
    dashboard = store.append("assistant_message", {"text": "An orchid from the dashboard"}, DASHBOARD)
    acceptance = store.append("user_message", {"text": "An orchid from acceptance"}, ACCEPTANCE)
    store.link_sessions(TELEGRAM, COMPANION)
    store.link_sessions(DASHBOARD, COMPANION)
    memory = MemoryService(HistoricalMemory(tmp_path), store)

    scoped = memory.retrieve("orchid", DASHBOARD, scope_session=COMPANION)

    assert {hit.memory_id for hit in scoped.hits} == {
        "historical:1", f"runtime:{telegram.seq}", f"runtime:{dashboard.seq}",
    }
    assert {hit.memory_id: hit.role for hit in scoped.hits} == {
        "historical:1": "user",
        f"runtime:{telegram.seq}": "user",
        f"runtime:{dashboard.seq}": "assistant",
    }
    unscoped = memory.retrieve("orchid", DASHBOARD)
    assert f"runtime:{acceptance.seq}" in {hit.memory_id for hit in unscoped.hits}
