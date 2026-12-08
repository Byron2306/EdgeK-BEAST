"""Import sealed Vita R4 dashboard dialogue into the runtime event chain."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from ara_mcp.ara_runtime.events import EventStore


_SOURCE = "vita-r4-legacy"
_DASHBOARD_SESSION = "dashboard:byron"
_TELEGRAM_SESSION = "telegram:7741224318"
_CANONICAL_SESSION = "companion:byron"


@dataclass(frozen=True)
class LegacyTurn:
    legacy_id: str
    timestamp: str
    finished: str
    user_text: str
    reply: str
    record_sha256: str
    seal_sha256: str


@dataclass(frozen=True)
class ImportReceipt:
    proposed: int
    imported: int
    existing: int


def _read_turn(directory: Path) -> LegacyTurn | None:
    try:
        status = json.loads((directory / "status.json").read_bytes())
        if (
            not isinstance(status, dict)
            or status.get("id") != directory.name
            or status.get("phase") != "COMPLETE"
            or status.get("sealed") is not True
        ):
            return None
        seal_bytes = (directory / "EVIDENCE.sha256").read_bytes()
        record_bytes = (directory / "record.json").read_bytes()
        record_sha256 = hashlib.sha256(record_bytes).hexdigest()
        record_seal_entry = [record_sha256.encode("ascii"), b"record.json"]
        if not any(line.split(maxsplit=1) == record_seal_entry for line in seal_bytes.splitlines()):
            return None
        record = json.loads(record_bytes)
    except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
        return None

    if not isinstance(record, dict) or record.get("id") != directory.name or record.get("phase") != "COMPLETE":
        return None
    user_text = record.get("input_text")
    if not isinstance(user_text, str) or not user_text.strip():
        user_text = record.get("transcript")
    reply = record.get("reply")
    timestamp = record.get("created")
    finished = record.get("finished")
    if not all(isinstance(value, str) and value.strip() for value in (user_text, reply, timestamp, finished)):
        return None
    try:
        if datetime.fromisoformat(timestamp).utcoffset() is None:
            return None
    except ValueError:
        return None
    return LegacyTurn(
        directory.name, timestamp, finished, user_text, reply, record_sha256,
        hashlib.sha256(seal_bytes).hexdigest(),
    )


def read_vita_r4_turns(root: Path) -> tuple[LegacyTurn, ...]:
    """Read completed, sealed user/reply pairs in their original chronological order."""
    turns = [
        turn for directory in (root / "turns").iterdir()
        if directory.is_dir() and (turn := _read_turn(directory)) is not None
    ]
    return tuple(sorted(turns, key=lambda turn: (datetime.fromisoformat(turn.timestamp), turn.legacy_id)))


def import_vita_r4(events: EventStore, root: Path, session_id: str = _DASHBOARD_SESSION) -> ImportReceipt:
    if events.database.is_relative_to(root.resolve()):
        raise ValueError("The runtime database must be outside the legacy root")
    turns = read_vita_r4_turns(root)
    events.initialize()
    imported = 0
    for turn in turns:
        _, appended = events.append_external_turn_once(
            session_id, f"vita-r4:{turn.legacy_id}", turn.user_text, turn.reply, source=_SOURCE,
            dedupe_across_sessions=True,
            provenance={
                "legacy_id": turn.legacy_id,
                "legacy_timestamp": turn.timestamp,
                "legacy_finished": turn.finished,
                "legacy_record_sha256": turn.record_sha256,
                "legacy_seal_sha256": turn.seal_sha256,
            },
        )
        imported += appended
    return ImportReceipt(proposed=len(turns), imported=imported, existing=len(turns) - imported)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Vita R4 history root")
    parser.add_argument("--database", type=Path, required=True, help="runtime database opened only with --apply")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--dry-run", action="store_true", help="count sealed source turns without opening the database")
    modes.add_argument("--apply", action="store_true", help="import new turns, count existing imports, and link sessions")
    args = parser.parse_args()

    link_event_seqs = {}
    if args.dry_run:
        receipt = ImportReceipt(proposed=len(read_vita_r4_turns(args.root)), imported=0, existing=0)
    else:
        events = EventStore(args.database)
        receipt = import_vita_r4(events, args.root)
        link_event_seqs = {
            source: events.link_sessions(source, _CANONICAL_SESSION).seq
            for source in (_DASHBOARD_SESSION, _TELEGRAM_SESSION)
        }
    print(json.dumps({**asdict(receipt), "link_event_seqs": link_event_seqs}, sort_keys=True))


if __name__ == "__main__":
    main()
