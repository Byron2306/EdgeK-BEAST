import hashlib
import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from ara_mcp.ara_continuity_import import import_vita_r4, read_vita_r4_turns
from ara_mcp.ara_runtime.events import EventStore


EARLY_ID = "f" * 32
LATE_ID = "a" * 32
EARLY_TIMESTAMP = "2026-12-05T07:12:00.123456+00:00"
LATE_TIMESTAMP = "2026-12-05T07:13:00.123456+00:00"
FINISHED = "2026-12-05T07:15:00.234567+00:00"


def _write_turn(
    root, turn_id, created, user_text, reply, *, phase="COMPLETE", transcript="", sealed=True,
):
    turn = root / "turns" / turn_id
    turn.mkdir(parents=True)
    record = {
        "id": turn_id,
        "phase": phase,
        "created": created,
        "finished": FINISHED,
        "input_text": user_text,
        "transcript": transcript,
        "reply": reply,
    }
    (turn / "record.json").write_text(json.dumps(record), encoding="utf-8")
    status = {"id": turn_id, "phase": phase, "sealed": sealed}
    (turn / "status.json").write_text(json.dumps(status), encoding="utf-8")
    if sealed:
        digest = hashlib.sha256((turn / "record.json").read_bytes()).hexdigest()
        (turn / "EVIDENCE.sha256").write_text(f"{digest}  record.json\n", encoding="utf-8")
    return turn


def _snapshot(root):
    return {
        path.relative_to(root): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.fixture
def legacy_root(tmp_path):
    root = tmp_path / "vita"
    _write_turn(root, LATE_ID, LATE_TIMESTAMP, "", "The fern is ready.", transcript="Fern update?")
    _write_turn(root, EARLY_ID, EARLY_TIMESTAMP, "Where is the fern?", "In the kitchen.")
    _write_turn(root, "b" * 32, LATE_TIMESTAMP, "Failed prompt", "Failed reply", phase="FAILED")
    return root


def test_reader_requires_a_sealed_completed_pair(legacy_root):
    _write_turn(legacy_root, "c" * 32, LATE_TIMESTAMP, "Unsealed prompt", "Unsealed reply", sealed=False)
    _write_turn(legacy_root, "d" * 32, LATE_TIMESTAMP, "No reply prompt", " ")
    tampered = _write_turn(legacy_root, "e" * 32, LATE_TIMESTAMP, "Old prompt", "Old reply")
    record = tampered / "record.json"
    record.write_text(record.read_text().replace("Old reply", "New reply"), encoding="utf-8")

    turns = read_vita_r4_turns(legacy_root)

    assert [turn.legacy_id for turn in turns] == [EARLY_ID, LATE_ID]


def test_import_preserves_dialogue_provenance_and_is_idempotent(tmp_path, legacy_root):
    events = EventStore(tmp_path / "events.sqlite")
    events.initialize()
    events.append("turn_completed", {"request_id": f"vita-r4:{EARLY_ID}", "source": "other"}, "local:test")
    original = _snapshot(legacy_root)

    first = import_vita_r4(events, legacy_root)
    head_after_first = events.verify_chain()

    assert (first.proposed, first.imported, first.existing) == (2, 2, 0)
    records = events.dialogue_context("dashboard:byron", limit=10)
    assert [(event.kind, event.body["text"]) for event in records] == [
        ("user_message", "Where is the fern?"),
        ("assistant_message", "In the kitchen."),
        ("user_message", "Fern update?"),
        ("assistant_message", "The fern is ready."),
    ]
    assert len(events.search_runtime("fern", 10, ("dashboard:byron",))) == 3
    for event, turn_id, timestamp in zip(
        records, (EARLY_ID, EARLY_ID, LATE_ID, LATE_ID),
        (EARLY_TIMESTAMP, EARLY_TIMESTAMP, LATE_TIMESTAMP, LATE_TIMESTAMP), strict=True,
    ):
        assert event.body["source"] == "vita-r4-legacy"
        assert event.body["request_id"] == f"vita-r4:{turn_id}"
        provenance = event.body["provenance"]
        assert provenance["legacy_id"] == turn_id
        assert provenance["legacy_timestamp"] == timestamp
        assert provenance["legacy_finished"] == FINISHED
        record_bytes, _ = original[Path("turns", turn_id, "record.json")]
        seal_bytes, _ = original[Path("turns", turn_id, "EVIDENCE.sha256")]
        assert provenance["legacy_record_sha256"] == hashlib.sha256(record_bytes).hexdigest()
        assert provenance["legacy_seal_sha256"] == hashlib.sha256(seal_bytes).hexdigest()

    second = import_vita_r4(events, legacy_root)

    assert (second.proposed, second.imported, second.existing) == (2, 0, 2)
    assert events.verify_chain() == head_after_first
    assert _snapshot(legacy_root) == original


def test_overlapping_importers_record_each_request_once(tmp_path, legacy_root):
    def run_import(events, start):
        start.wait(timeout=5)
        return import_vita_r4(events, legacy_root)

    with ThreadPoolExecutor(max_workers=2) as pool:
        # WAL initialization and the first append can overlap in either order.
        for attempt in range(20):
            database = tmp_path / f"events-{attempt}.sqlite"
            events = EventStore(database)
            start = Barrier(2)
            futures = [pool.submit(run_import, EventStore(database), start) for _ in range(2)]
            receipts = [future.result(timeout=10) for future in futures]

            assert sum(receipt.imported for receipt in receipts) == 2
            assert sum(receipt.existing for receipt in receipts) == 2
            assert len(events.dialogue_context("dashboard:byron", 10)) == 4
            assert events.verify_chain().events == 8


def test_import_rolls_back_an_incomplete_append(tmp_path, legacy_root):
    events = EventStore(tmp_path / "events.sqlite")
    events.initialize()
    with sqlite3.connect(events.database) as connection:
        connection.execute("""
            CREATE TRIGGER reject_assistant BEFORE INSERT ON runtime_events
            WHEN NEW.kind = 'assistant_message' BEGIN
                SELECT RAISE(ABORT, 'test assistant append failure');
            END
        """)

    with pytest.raises(sqlite3.IntegrityError, match="test assistant append failure"):
        import_vita_r4(events, legacy_root)

    assert events.verify_chain().events == 0
    assert events.search_runtime("fern", 10) == []
    with sqlite3.connect(events.database) as connection:
        connection.execute("DROP TRIGGER reject_assistant")
    assert import_vita_r4(events, legacy_root).imported == 2


def test_cli_dry_run_and_apply_link_canonical_sessions(tmp_path, legacy_root):
    database = tmp_path / "uncreated" / "events.sqlite"
    command = [
        sys.executable, "-m", "ara_mcp.ara_continuity_import", "--root", str(legacy_root),
        "--database", str(database),
    ]
    original = _snapshot(legacy_root)

    dry_run = json.loads(subprocess.check_output([*command, "--dry-run"], text=True))

    assert (dry_run["proposed"], dry_run["imported"], dry_run["existing"]) == (2, 0, 0)
    assert not database.parent.exists()
    assert _snapshot(legacy_root) == original

    apply = json.loads(subprocess.check_output([*command, "--apply"], text=True))

    assert (apply["proposed"], apply["imported"], apply["existing"]) == (2, 2, 0)
    events = EventStore(database)
    assert events.linked_sessions("companion:byron") == (
        "companion:byron", "dashboard:byron", "telegram:7741224318",
    )
    assert len(events.dialogue_context("companion:byron", 10)) == 4

    head = events.verify_chain()
    second = json.loads(subprocess.check_output([*command, "--apply"], text=True))

    assert (second["proposed"], second["imported"], second["existing"]) == (2, 0, 2)
    assert events.verify_chain() == head
    assert _snapshot(legacy_root) == original


def test_import_deduplicates_legacy_ids_even_if_target_session_changes(tmp_path, legacy_root):
    events = EventStore(tmp_path / "events.sqlite")
    assert import_vita_r4(events, legacy_root).imported == 2
    head = events.verify_chain()

    second = import_vita_r4(events, legacy_root, "dashboard:other")

    assert (second.proposed, second.imported, second.existing) == (2, 0, 2)
    assert events.dialogue_context("dashboard:other", limit=10) == []
    assert events.verify_chain() == head
