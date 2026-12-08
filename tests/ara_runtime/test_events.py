import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from ara_mcp.ara_runtime.events import EventStore, ZERO_HASH, canonical_event_hash


def legacy_database(path):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, body TEXT)")
        db.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY, body TEXT)")
        db.execute("CREATE TABLE spend(id INTEGER PRIMARY KEY, amount REAL)")
        db.execute("CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO messages(body) VALUES ('keep me')")


def test_initialize_is_additive_and_idempotent(tmp_path):
    database = tmp_path / "ara.db"
    legacy_database(database)
    store = EventStore(database)
    store.initialize()
    store.initialize()
    with sqlite3.connect(database) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"messages", "notes", "spend", "kv"} <= tables
        assert {"runtime_events", "runtime_event_search", "runtime_sessions", "runtime_media"} <= tables
        assert db.execute("SELECT body FROM messages").fetchone()[0] == "keep me"


def test_canonical_hash_and_restart_verification(tmp_path):
    store = EventStore(tmp_path / "ara.db")
    store.initialize()
    record = store.append("user_message", {"z": 2, "a": "hello"}, "local:one")
    expected = hashlib.sha256(json.dumps(
        [0, ZERO_HASH, "user_message", "local:one", {"a": "hello", "z": 2}, record.timestamp],
        sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    assert record.hash == expected
    assert canonical_event_hash(0, ZERO_HASH, record.kind, record.session_id, record.body, record.timestamp) == expected
    head = EventStore(tmp_path / "ara.db").verify_chain()
    assert (head.seq, head.hash, head.events) == (0, expected, 1)


def test_concurrent_connections_allocate_one_ordered_chain(tmp_path):
    database = tmp_path / "ara.db"
    EventStore(database).initialize()

    def add(index):
        return EventStore(database).append("user_message", {"text": f"message {index}"}, f"local:{index % 2}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        records = list(pool.map(add, range(32)))
    assert sorted(record.seq for record in records) == list(range(32))
    assert EventStore(database).verify_chain().events == 32


def test_events_are_insert_only_and_tampering_is_detected(tmp_path):
    database = tmp_path / "ara.db"
    store = EventStore(database)
    store.initialize()
    store.append("user_message", {"text": "unaltered"}, "local:one")
    with sqlite3.connect(database) as db:
        with pytest.raises(sqlite3.IntegrityError, match="INSERT_ONLY"):
            db.execute("UPDATE runtime_events SET body='{}' WHERE seq=0")
        with pytest.raises(sqlite3.IntegrityError, match="INSERT_ONLY"):
            db.execute("DELETE FROM runtime_events WHERE seq=0")
        db.execute("DROP TRIGGER runtime_events_no_update")
        db.execute("UPDATE runtime_events SET body='{}' WHERE seq=0")
    with pytest.raises(ValueError, match="CHAIN_HASH_MISMATCH"):
        EventStore(database).verify_chain()


def test_sessions_are_separate_until_explicitly_linked(tmp_path):
    store = EventStore(tmp_path / "ara.db")
    store.initialize()
    store.append("user_message", {"text": "telegram only"}, "telegram:42")
    store.append("user_message", {"text": "local only"}, "local:abc")
    assert [r.body["text"] for r in store.session_context("local:abc", 10)] == ["local only"]
    link = store.link_sessions("telegram:42", "local:abc")
    assert link.kind == "session_link"
    context = store.session_context("local:abc", 10)
    assert [r.body.get("text") for r in context if "text" in r.body] == ["telegram only", "local only"]


def test_fts_indexes_dialogue_but_never_copies_memory_context(tmp_path):
    store = EventStore(tmp_path / "ara.db")
    store.initialize()
    user = store.append("user_message", {"text": "The moon orchid is flowering"}, "local:abc")
    store.append("assistant_message", {"text": "I remember the silver petals"}, "local:abc")
    store.append("memory_context", {"excerpt": "RESTRICTED-CANARY-991"}, "local:abc")
    hits = store.search_runtime("moon orchid", 5)
    assert len(hits) == 1
    assert hits[0].event_seq == user.seq
    assert hits[0].excerpt == "The moon orchid is flowering"
    assert hits[0].session_id == "local:abc"
    assert store.search_runtime("RESTRICTED CANARY 991", 5) == []
    with sqlite3.connect(tmp_path / "ara.db") as db:
        copied = " ".join(row[0] for row in db.execute("SELECT content FROM runtime_event_search"))
    assert "RESTRICTED-CANARY-991" not in copied


def test_pin_media_is_auditable_and_validates_digest(tmp_path):
    store = EventStore(tmp_path / "ara.db")
    store.initialize()
    digest = "a" * 64
    record = store.pin_media(digest)
    assert record.kind == "media_pin"
    with sqlite3.connect(tmp_path / "ara.db") as db:
        assert db.execute("SELECT pinned FROM runtime_media WHERE sha256=?", (digest,)).fetchone()[0] == 1
    with pytest.raises(ValueError, match="INVALID_SHA256"):
        store.pin_media("../bad")


def test_import_finds_legacy_nested_source_across_sessions(tmp_path):
    events = EventStore(tmp_path / "db")
    events.initialize()
    events.append("turn_completed", {"request_id": "legacy", "reply": "different source",
                                    "provenance": {"source": "cloud"}}, "local:one")
    original = events.append("turn_completed", {"request_id": "legacy", "reply": "original",
                             "provenance": {"source": "vita-r4-legacy"}}, "dashboard:original")
    head = events.verify_chain()
    record, added = events.append_external_turn_once(
        "dashboard:replacement", "legacy", "question", "retry", source="vita-r4-legacy",
        dedupe_across_sessions=True,
    )
    assert not added and record.hash == original.hash
    assert events.verify_chain() == head
