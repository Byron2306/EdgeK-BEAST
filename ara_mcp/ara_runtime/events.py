"""Append-only runtime events, session boundaries, and local recall."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep, time
from types import MappingProxyType
from typing import Iterable, Iterator, Literal, Mapping


ZERO_HASH = "0" * 64
_DIALOGUE_KINDS = ("user_message", "assistant_message")
_COMPANION_SCOPE = re.compile(r"companion:[A-Za-z0-9_.-]{1,118}")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_DIGESTS = 32
_SQLITE_BUSY_TIMEOUT_S = 30.0
_LOCAL_LEASE_SECONDS = 12.0
_LEGACY_CLAIM_GRACE_SECONDS = 900.0


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _plain_body(body: Mapping[str, object]) -> dict[str, object]:
    if not isinstance(body, Mapping):
        raise ValueError("EVENT_BODY_MUST_BE_MAPPING")
    parsed = json.loads(_canonical(dict(body)))
    if not isinstance(parsed, dict):
        raise ValueError("EVENT_BODY_MUST_BE_MAPPING")
    return parsed


def _digests(values: object, limit: int = _MAX_DIGESTS) -> list[str]:
    if not isinstance(values, (tuple, list)):
        return []
    return list(dict.fromkeys(
        value for value in values[:limit]
        if isinstance(value, str) and _SHA256.fullmatch(value)
    ))


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _observations(value: object, limit: int) -> tuple | list:
    return value[:limit] if isinstance(value, (tuple, list)) else ()


def _number_fields(source: Mapping[str, object], *keys: str) -> dict[str, object]:
    result = {}
    for key in keys:
        value = source.get(key)
        if type(value) in (int, float) and 0 <= value <= 1e12 and math.isfinite(value):
            result[key] = value
    return result


def _compact_sensory(value: object) -> dict[str, object]:
    """Project known evidence fields before any generic JSON serialization."""
    source = _mapping(value)
    summary = {}
    if acoustic := _mapping(source.get("acoustic")):
        fields = _number_fields(acoustic, "duration_s", "dominant_hz", "onset_density")
        if regions := _observations(acoustic.get("speech_regions"), 32):
            fields["speech_region_count"] = len(regions)
        calibration = acoustic.get("calibration")
        if isinstance(calibration, str) and calibration == "relative_uncalibrated":
            fields["calibration"] = calibration
        if fields:
            summary["acoustic"] = fields
    visual = _observations(source.get("visual"), 4)
    if visual:
        frames = [
            frame for item in visual
            for frame in _observations(_mapping(item).get("frames"), 25)
        ]
        fields = {"observation_count": len(visual), "frame_count": len(frames)}
        if hashes := _digests([_mapping(frame).get("frame_sha256") for frame in frames]):
            fields["frame_sha256"] = hashes
        summary["visual"] = fields
    media = _observations(source.get("media"), 1)
    if media and (receipt := _mapping(media[0])):
        fields = _number_fields(receipt, "duration_s", "size", "width", "height")
        if hashes := _digests([receipt.get("sha256")]):
            fields["sha256"] = hashes[0]
        kind = receipt.get("kind")
        if isinstance(kind, str) and kind in ("audio", "image", "video"):
            fields["kind"] = kind
        if fields:
            summary["media"] = fields
    return summary


_SENSORY_FIELDS = {"sensory_observation": _compact_sensory, "artifact_hashes": _digests}


def _event_body(kind: str, body: Mapping[str, object]) -> dict[str, object]:
    if not isinstance(body, Mapping):
        raise ValueError("EVENT_BODY_MUST_BE_MAPPING")
    provenance = _mapping(body.get("provenance"))
    if not any(key in provenance or key in body for key in _SENSORY_FIELDS):
        return _plain_body(body)
    fields = dict(body)
    if _SENSORY_FIELDS.keys() & provenance.keys():
        fields["provenance"] = {key: value for key, value in provenance.items() if key not in _SENSORY_FIELDS}
    for key, compact in _SENSORY_FIELDS.items():
        if kind == "turn_completed" and (key in body or key in provenance):
            fields[key] = compact(body[key] if key in body else provenance[key])
        else:
            fields.pop(key, None)
    return _plain_body(fields)


def _freeze(value: object) -> object:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def canonical_event_hash(
    seq: int,
    previous_hash: str,
    kind: str,
    session_id: str,
    body: Mapping[str, object],
    timestamp: str,
) -> str:
    payload = [seq, previous_hash, kind, session_id, _plain_body(body), timestamp]
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class EventRecord:
    seq: int
    previous_hash: str
    kind: str
    session_id: str
    body: Mapping[str, object]
    timestamp: str
    hash: str


@dataclass(frozen=True)
class EventHead:
    seq: int
    hash: str
    events: int


@dataclass(frozen=True)
class RuntimeMemoryHit:
    event_seq: int
    session_id: str
    excerpt: str
    score: float
    role: Literal["user", "assistant"] | None = None


class EventStore:
    def __init__(self, database: Path | str):
        self.database = Path(database).expanduser().resolve()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=_SQLITE_BUSY_TIMEOUT_S, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def initialize(self) -> None:
        self.database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._connect() as connection:
            deadline = monotonic() + _SQLITE_BUSY_TIMEOUT_S
            while True:
                try:
                    connection.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or monotonic() >= deadline:
                        raise
                    # Competing journal-mode changes can return SQLITE_BUSY immediately.
                    sleep(0.01)
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runtime_events(
                    seq INTEGER PRIMARY KEY,
                    previous_hash TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    body TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    hash TEXT NOT NULL UNIQUE
                );
                CREATE INDEX IF NOT EXISTS runtime_request_idx
                    ON runtime_events(session_id, json_extract(body, '$.request_id'), seq);
                CREATE TABLE IF NOT EXISTS runtime_sessions(
                    session_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_session_links(
                    source_session TEXT NOT NULL,
                    target_session TEXT NOT NULL,
                    event_seq INTEGER NOT NULL REFERENCES runtime_events(seq),
                    PRIMARY KEY(source_session, target_session)
                );
                CREATE INDEX IF NOT EXISTS runtime_session_links_target_idx
                    ON runtime_session_links(target_session, source_session);
                CREATE TABLE IF NOT EXISTS runtime_media(
                    sha256 TEXT PRIMARY KEY,
                    pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0,1)),
                    updated_at TEXT NOT NULL,
                    event_seq INTEGER REFERENCES runtime_events(seq)
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS runtime_event_search USING fts5(
                    event_seq UNINDEXED,
                    session_id UNINDEXED,
                    content,
                    tokenize='unicode61'
                );
                CREATE TABLE IF NOT EXISTS runtime_turn_leases(
                    session_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    owner_token TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY(session_id, request_id)
                );
                CREATE TRIGGER IF NOT EXISTS runtime_terminal_requires_owner
                BEFORE INSERT ON runtime_events WHEN NEW.kind IN ('turn_completed','turn_failed')
                AND EXISTS (
                    SELECT 1 FROM runtime_turn_leases WHERE session_id=NEW.session_id
                    AND request_id=json_extract(NEW.body, '$.request_id')
                    AND owner_token IS NOT json_extract(NEW.body, '$.owner_token')
                ) BEGIN
                    SELECT RAISE(ABORT, 'REQUEST_OWNER_MISMATCH');
                END;
                CREATE TRIGGER IF NOT EXISTS runtime_terminal_releases_lease
                AFTER INSERT ON runtime_events WHEN NEW.kind IN ('turn_completed','turn_failed') BEGIN
                    DELETE FROM runtime_turn_leases WHERE session_id=NEW.session_id
                    AND request_id=json_extract(NEW.body, '$.request_id');
                END;
                CREATE TRIGGER IF NOT EXISTS runtime_failed_request_closed
                BEFORE INSERT ON runtime_events
                WHEN json_extract(NEW.body, '$.request_id') IS NOT NULL AND EXISTS (
                    SELECT 1 FROM runtime_events WHERE session_id=NEW.session_id
                    AND json_extract(body, '$.request_id')=json_extract(NEW.body, '$.request_id')
                    AND kind='turn_failed'
                ) BEGIN
                    SELECT RAISE(ABORT, 'REQUEST_FAILED');
                END;
                CREATE TRIGGER IF NOT EXISTS runtime_events_no_update
                BEFORE UPDATE ON runtime_events BEGIN
                    SELECT RAISE(ABORT, 'RUNTIME_EVENTS_INSERT_ONLY');
                END;
                CREATE TRIGGER IF NOT EXISTS runtime_events_no_delete
                BEFORE DELETE ON runtime_events BEGIN
                    SELECT RAISE(ABORT, 'RUNTIME_EVENTS_INSERT_ONLY');
                END;
                """
            )

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="microseconds")

    @staticmethod
    def _record(row: sqlite3.Row) -> EventRecord:
        body = json.loads(row["body"])
        if not isinstance(body, dict):
            raise ValueError(f"EVENT_BODY_INVALID: {row['seq']}")
        return EventRecord(
            seq=row["seq"],
            previous_hash=row["previous_hash"],
            kind=row["kind"],
            session_id=row["session_id"],
            body=_freeze(body),
            timestamp=row["timestamp"],
            hash=row["hash"],
        )

    def _append_in_transaction(
        self,
        connection: sqlite3.Connection,
        kind: str,
        body: Mapping[str, object],
        session_id: str,
    ) -> EventRecord:
        if not kind or not session_id:
            raise ValueError("EVENT_KIND_AND_SESSION_REQUIRED")
        normalized = _event_body(kind, body)
        last = connection.execute(
            "SELECT seq, hash FROM runtime_events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        seq = 0 if last is None else last["seq"] + 1
        previous = ZERO_HASH if last is None else last["hash"]
        timestamp = self._timestamp()
        event_hash = canonical_event_hash(seq, previous, kind, session_id, normalized, timestamp)
        connection.execute(
            "INSERT OR IGNORE INTO runtime_sessions(session_id, created_at) VALUES(?,?)",
            (session_id, timestamp),
        )
        connection.execute(
            "INSERT INTO runtime_events VALUES(?,?,?,?,?,?,?)",
            (seq, previous, kind, session_id, _canonical(normalized), timestamp, event_hash),
        )
        text = normalized.get("text")
        if kind in _DIALOGUE_KINDS and isinstance(text, str) and text.strip():
            connection.execute(
                "INSERT INTO runtime_event_search(event_seq, session_id, content) VALUES(?,?,?)",
                (seq, session_id, text.strip()),
            )
        return EventRecord(seq, previous, kind, session_id, _freeze(normalized), timestamp, event_hash)

    def append(self, kind: str, body: Mapping[str, object], session_id: str) -> EventRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                record = self._append_in_transaction(connection, kind, body, session_id)
            except Exception:
                connection.rollback()
                raise
            connection.commit()
            return record

    @staticmethod
    def _request_event(connection: sqlite3.Connection, session_id: str, request_id: str) -> EventRecord | None:
        row = connection.execute(
            "SELECT * FROM runtime_events WHERE session_id=? AND json_extract(body, '$.request_id')=? "
            "AND kind IN ('turn_received','user_message','assistant_message','turn_completed','turn_failed') "
            "ORDER BY kind IN ('turn_completed','turn_failed') DESC, seq LIMIT 1",
            (session_id, request_id),
        ).fetchone()
        return EventStore._record(row) if row is not None else None

    def accept_turn_submission(
        self, session_id: str, request_id: str, fingerprint: str, *, accept_new: bool,
    ) -> bool:
        """Bind an adapter's input fingerprint before it acknowledges processing."""
        if not session_id or not request_id or not _SHA256.fullmatch(fingerprint):
            raise ValueError("INVALID_TURN_SUBMISSION")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE" if accept_new else "BEGIN")
            row = connection.execute(
                "SELECT json_extract(body, '$.fingerprint') FROM runtime_events "
                "WHERE session_id=? AND json_extract(body, '$.request_id')=? AND kind='turn_submitted'",
                (session_id, request_id),
            ).fetchone()
            if row is not None:
                if row[0] != fingerprint:
                    raise ValueError("REQUEST_ID_CONFLICT")
                return True
            if self._request_event(connection, session_id, request_id) is not None:
                raise ValueError("REQUEST_ID_CONFLICT")
            if not accept_new:
                return False
            self._append_in_transaction(
                connection, "turn_submitted", {"request_id": request_id, "fingerprint": fingerprint}, session_id,
            )
            return True

    @staticmethod
    def _expired(connection: sqlite3.Connection, event: EventRecord) -> bool:
        if event.kind != "turn_received":
            return False
        row = connection.execute(
            "SELECT expires_at FROM runtime_turn_leases WHERE session_id=? AND request_id=?",
            (event.session_id, event.body["request_id"]),
        ).fetchone()
        if row:
            return time() >= row["expires_at"]
        # A rolling upgrade can encounter a still-running, pre-lease worker.
        return time() >= datetime.fromisoformat(event.timestamp).timestamp() + _LEGACY_CLAIM_GRACE_SECONDS

    def _fence_expired(self, connection: sqlite3.Connection, event: EventRecord) -> EventRecord:
        """Called with a write transaction. Expiry and the terminal fence are indivisible."""
        if self._expired(connection, event):
            metadata = {key: event.body[key] for key in ("request_id", "scope_session", "owner_token", "request_fingerprint")
                        if key in event.body}
            return self._append_in_transaction(connection, "turn_failed", {
                **metadata, "reason": "LOCAL_CLAIM_EXPIRED",
            }, event.session_id)
        return event

    def request_status(self, session_id: str, request_id: str) -> Literal["pending", "completed", "failed"]:
        with self._connect() as connection:
            connection.execute("PRAGMA busy_timeout=100")
            connection.execute("BEGIN")
            event = self._request_event(connection, session_id, request_id)
            if event is None:
                # An unknown dispatch may still arrive.
                return "pending"
            if self._expired(connection, event):
                connection.commit()
                connection.execute("BEGIN IMMEDIATE")
                event = self._request_event(connection, session_id, request_id)
                event = self._fence_expired(connection, event)
        return {"turn_completed": "completed", "turn_failed": "failed"}.get(event.kind, "pending")

    def begin_local_turn(self, session_id: str, body: dict) -> EventRecord | None:
        """Claim this request, or return the existing writer's durable outcome."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = self._request_event(connection, session_id, body["request_id"])
            if existing is not None:
                if existing.body.get("scope_session", body.get("scope_session")) != body.get("scope_session"):
                    raise ValueError("REQUEST_SCOPE_CONFLICT")
                fingerprint = existing.body.get("request_fingerprint")
                if fingerprint and fingerprint != body["request_fingerprint"]:
                    raise ValueError("REQUEST_ID_CONFLICT")
                return self._fence_expired(connection, existing)
            expires_at = time() + _LOCAL_LEASE_SECONDS
            self._append_in_transaction(connection, "turn_received", {**body, "lease_expires_at": expires_at}, session_id)
            connection.execute(
                "INSERT INTO runtime_turn_leases(session_id,request_id,owner_token,expires_at) VALUES(?,?,?,?)",
                (session_id, body["request_id"], body["owner_token"], expires_at),
            )
            return None

    @contextmanager
    def maintain_local_lease(self, session_id: str, request_id: str, owner: str):
        stop = threading.Event()

        def heartbeat():
            while not stop.wait(_LOCAL_LEASE_SECONDS / 3):
                try:
                    with self._connect() as connection:
                        connection.execute("PRAGMA busy_timeout=100")
                        now = time()
                        changed = connection.execute(
                            "UPDATE runtime_turn_leases SET expires_at=? WHERE session_id=? AND request_id=? "
                            "AND owner_token=? AND expires_at>?",
                            (now + _LOCAL_LEASE_SECONDS, session_id, request_id, owner, now),
                        ).rowcount
                    if not changed:
                        return
                except sqlite3.OperationalError:
                    # A busy writer can delay a heartbeat. An expired lease cannot be renewed.
                    continue

        thread = threading.Thread(target=heartbeat, name="ara-turn-lease", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()

    def record_request_failure(
        self, session_id: str, request_id: str, reason: str, *, owner: str | None = None, scope_session: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = self._request_event(connection, session_id, request_id)
            metadata = {"request_id": request_id, "reason": reason}
            if scope_session is not None:
                metadata["scope_session"] = scope_session
            if existing is not None:
                if existing.kind != "turn_received" or owner is None or existing.body.get("owner_token") != owner:
                    return
                metadata.update({key: existing.body[key] for key in ("owner_token", "request_fingerprint", "scope_session")
                                 if key in existing.body})
            self._append_in_transaction(connection, "turn_failed", metadata, session_id)

    def fence_absent_request(
        self, session_id: str, request_id: str, reason: str, *, scope_session: str | None = None,
    ) -> bool:
        """Atomically fail a dispatch only if the runtime never admitted it.

        The immediate transaction is the fence: a delayed claim or external
        completion must observe the terminal event and lose to the closed-request
        trigger. An admitted request, including an active lease, is never touched.
        """
        if not session_id or not request_id or not reason:
            raise ValueError("INVALID_ABSENT_REQUEST_FENCE")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._request_event(connection, session_id, request_id) is not None:
                return False
            body = {"request_id": request_id, "reason": reason}
            if scope_session is not None:
                body["scope_session"] = scope_session
            self._append_in_transaction(connection, "turn_failed", body, session_id)
            return True

    def append_external_turn_once(
        self,
        session_id: str,
        request_id: str,
        user_text: str,
        reply: str,
        *,
        source: str,
        model: str = "",
        provenance: Mapping[str, object] | None = None,
        degraded: tuple[str, ...] = (),
        memory_refs: tuple[str, ...] = (),
        dedupe_across_sessions: bool = False,
        dedupe_by_request: bool | None = None,
        scope_session: str | None = None,
        conversation_fingerprint: str | None = None,
        sensory_observation: Mapping[str, object] | None = None,
        artifact_hashes: tuple[str, ...] | list[str] | None = None,
    ) -> tuple[EventRecord, bool]:
        """Append one exchange, honoring local claims and terminal failures.

        Runtime adapters share one session/request key. Legacy imports keep
        their source-specific keys and may deduplicate across sessions.
        """
        if not session_id or not request_id or not source or not reply.strip():
            raise ValueError("INVALID_EXTERNAL_TURN")
        if dedupe_by_request is None:
            dedupe_by_request = not dedupe_across_sessions
        if scope_session is not None:
            self.validate_scope(scope_session, session_id)
        if conversation_fingerprint is not None and (
            not isinstance(conversation_fingerprint, str)
            or len(conversation_fingerprint) != 64
            or any(character not in "0123456789abcdef" for character in conversation_fingerprint)
        ):
            raise ValueError("INVALID_CONVERSATION_FINGERPRINT")
        if artifact_hashes is None:
            hashes = ()
        elif type(artifact_hashes) not in (tuple, list) or len(artifact_hashes) > _MAX_DIGESTS:
            raise ValueError("INVALID_SHA256")
        else:
            hashes = tuple(artifact_hashes)
            if len(hashes) > _MAX_DIGESTS or any(type(value) is not str or not _SHA256.fullmatch(value)
                                                for value in hashes):
                raise ValueError("INVALID_SHA256")
        metadata = {
            "request_id": request_id,
            "source": source,
            "provenance": {**(provenance or {}), "model": model, "source": source},
        }
        if scope_session is not None:
            metadata["scope_session"] = scope_session
        if conversation_fingerprint is not None:
            metadata["conversation_fingerprint"] = conversation_fingerprint
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            claimed = self._request_event(connection, session_id, request_id)
            if claimed is not None:
                if claimed.kind != "turn_completed":
                    raise ValueError("REQUEST_FAILED" if claimed.kind == "turn_failed" else "REQUEST_PENDING")
                if dedupe_by_request:
                    if scope_session is not None and claimed.body.get("scope_session", scope_session) != scope_session:
                        raise ValueError("REQUEST_SCOPE_CONFLICT")
                    stored_fingerprint = claimed.body.get("conversation_fingerprint")
                    if (conversation_fingerprint is not None and stored_fingerprint is not None
                            and stored_fingerprint != conversation_fingerprint):
                        raise ValueError("REQUEST_ID_CONFLICT")
                    return claimed, False
            if not dedupe_by_request:
                existing = connection.execute(
                    "SELECT * FROM runtime_events WHERE kind='turn_completed' "
                    "AND json_extract(body, '$.request_id')=? "
                    "AND coalesce(json_extract(body, '$.source'), json_extract(body, '$.provenance.source'))=? "
                    "AND (? OR session_id=?) ORDER BY seq LIMIT 1",
                    (request_id, source, dedupe_across_sessions, session_id),
                ).fetchone()
                if existing is not None:
                    return self._record(existing), False

            self._append_in_transaction(
                connection, "turn_received",
                {**metadata, "channel": session_id.split(":", 1)[0], "external": True}, session_id,
            )
            if user_text.strip():
                self._append_in_transaction(
                    connection, "user_message", {**metadata, "text": user_text}, session_id,
                )
            self._append_in_transaction(
                connection, "assistant_message", {**metadata, "text": reply, "model": model}, session_id,
            )
            result = {**metadata, "reply": reply, "degraded": list(degraded)}
            if memory_refs:
                result["memory_refs"] = list(memory_refs)
            if sensory_observation is not None:
                result["sensory_observation"] = sensory_observation
            if hashes:
                result["artifact_hashes"] = hashes
            completed = self._append_in_transaction(connection, "turn_completed", result, session_id)
            return completed, True

    def completed_turn(self, session_id: str, request_id: str) -> EventRecord | None:
        """Return the original completion for a request within one session."""
        return self.first_request_event(session_id, request_id, "turn_completed")

    def first_request_event(self, session_id: str, request_id: str, kind: str) -> EventRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM runtime_events WHERE kind=? AND session_id=? "
                "AND json_extract(body, '$.request_id')=? ORDER BY seq LIMIT 1",
                (kind, session_id, request_id),
            ).fetchone()
        return self._record(row) if row is not None else None

    def has_request_dialogue(self, session_id: str, request_id: str) -> bool:
        """Check for a dialogue write even if the turn never completed."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM runtime_events WHERE session_id=? AND kind IN (?,?) "
                "AND json_extract(body, '$.request_id')=? LIMIT 1",
                (session_id, *_DIALOGUE_KINDS, request_id),
            ).fetchone()
        return row is not None

    def verify_chain(self) -> EventHead:
        previous = ZERO_HASH
        expected_seq = 0
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM runtime_events ORDER BY seq").fetchall()
        for row in rows:
            if row["seq"] != expected_seq or row["previous_hash"] != previous:
                raise ValueError(f"CHAIN_LINK_MISMATCH: {expected_seq}")
            try:
                body = json.loads(row["body"])
                calculated = canonical_event_hash(
                    expected_seq,
                    previous,
                    row["kind"],
                    row["session_id"],
                    body,
                    row["timestamp"],
                )
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError(f"CHAIN_BODY_INVALID: {expected_seq}") from exc
            if calculated != row["hash"]:
                raise ValueError(f"CHAIN_HASH_MISMATCH: {expected_seq}")
            previous = row["hash"]
            expected_seq += 1
        return EventHead(expected_seq - 1, previous, expected_seq)

    def session_context(self, session_id: str, limit: int) -> list[EventRecord]:
        if limit < 1:
            return []
        with self._connect() as connection:
            sources = [
                row[0]
                for row in connection.execute(
                    "SELECT source_session FROM runtime_session_links WHERE target_session=?",
                    (session_id,),
                )
            ]
            session_ids = [session_id, *sources]
            placeholders = ",".join("?" for _ in session_ids)
            rows = connection.execute(
                f"SELECT * FROM runtime_events WHERE session_id IN ({placeholders}) "
                "AND kind != 'session_link' ORDER BY seq DESC LIMIT ?",
                (*session_ids, limit),
            ).fetchall()
        return [self._record(row) for row in reversed(rows)]

    @staticmethod
    def _linked_sessions(connection: sqlite3.Connection, target: str) -> tuple[str, ...]:
        sessions = []
        visited: set[str] = set()
        pending = [target]
        while pending:
            session_id = pending.pop()
            if session_id in visited:
                continue
            visited.add(session_id)
            sessions.append(session_id)
            pending.extend(
                row[0] for row in connection.execute(
                    "SELECT source_session FROM runtime_session_links WHERE target_session=? "
                    "ORDER BY source_session DESC",
                    (session_id,),
                )
            )
        return tuple(sessions)

    def linked_sessions(self, target: str) -> tuple[str, ...]:
        """Return a target and every source linked to it transitively."""
        with self._connect() as connection:
            connection.execute("BEGIN")
            return self._linked_sessions(connection, target)

    def validate_scope(self, scope: str, channel: str | None = None) -> None:
        if not isinstance(scope, str) or not _COMPANION_SCOPE.fullmatch(scope):
            raise ValueError("INVALID_CONVERSATION_SCOPE")
        linked = self.linked_sessions(scope)
        if len(linked) < 2 or (channel is not None and (channel == scope or channel not in linked)):
            raise ValueError("UNLINKED_CONVERSATION_CHANNEL")

    def companion_scopes(self, channel: str) -> tuple[str, ...]:
        """Find companion targets reachable from a channel, following outbound links."""
        with self._connect() as connection:
            rows = connection.execute(
                "WITH RECURSIVE targets(id) AS (VALUES(?) UNION "
                "SELECT links.target_session FROM runtime_session_links AS links "
                "JOIN targets ON links.source_session=targets.id) "
                "SELECT id FROM targets WHERE id GLOB 'companion:?*' ORDER BY id",
                (channel,),
            )
            return tuple(row[0] for row in rows if _COMPANION_SCOPE.fullmatch(row[0]))

    def dialogue_context(self, target: str, limit: int) -> list[EventRecord]:
        """Return the latest linked dialogue in chronological event order."""
        if limit < 1:
            return []
        with self._connect() as connection:
            connection.execute("BEGIN")
            session_ids = self._linked_sessions(connection, target)
            placeholders = ",".join("?" for _ in session_ids)
            rows = connection.execute(
                f"SELECT * FROM runtime_events WHERE session_id IN ({placeholders}) "
                "AND kind IN (?,?) ORDER BY seq DESC LIMIT ?",
                (*session_ids, *_DIALOGUE_KINDS, limit),
            ).fetchall()
        return [self._record(row) for row in reversed(rows)]

    def search_runtime(
        self, query: str, limit: int, session_ids: tuple[str, ...] | None = None,
    ) -> list[RuntimeMemoryHit]:
        terms = re.findall(r"\w+", query, flags=re.UNICODE)[:12]
        if not terms or limit < 1 or session_ids == ():
            return []
        expression = " AND ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms)
        predicate = ""
        if session_ids is not None:
            placeholders = ",".join("?" for _ in session_ids)
            predicate = f"AND search.session_id IN ({placeholders}) "
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT search.event_seq, search.session_id, search.content, events.kind, "
                "bm25(runtime_event_search) AS rank FROM runtime_event_search AS search "
                "JOIN runtime_events AS events ON events.seq=search.event_seq "
                "WHERE runtime_event_search MATCH ? "
                f"{predicate}ORDER BY rank LIMIT ?",
                (expression, *(session_ids or ()), min(limit, 100)),
            ).fetchall()
        roles = {"user_message": "user", "assistant_message": "assistant"}
        return [
            RuntimeMemoryHit(
                row["event_seq"], row["session_id"], row["content"], -float(row["rank"]), roles.get(row["kind"]),
            )
            for row in rows
        ]

    def link_sessions(self, source: str, target: str) -> EventRecord:
        if not source or not target or source == target:
            raise ValueError("INVALID_SESSION_LINK")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT events.* FROM runtime_session_links AS links "
                "JOIN runtime_events AS events ON events.seq=links.event_seq "
                "WHERE links.source_session=? AND links.target_session=?",
                (source, target),
            ).fetchone()
            if existing is not None:
                return self._record(existing)

            record = self._append_in_transaction(
                connection,
                "session_link",
                {"source": source, "target": target},
                target,
            )
            connection.execute(
                "INSERT INTO runtime_session_links VALUES(?,?,?)",
                (source, target, record.seq),
            )
            return record

    def pin_media(self, sha256: str) -> EventRecord:
        digest = sha256.lower()
        if not _SHA256.fullmatch(digest):
            raise ValueError("INVALID_SHA256")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                record = self._append_in_transaction(
                    connection,
                    "media_pin",
                    {"sha256": digest},
                    "system:media",
                )
                connection.execute(
                    "INSERT INTO runtime_media(sha256,pinned,updated_at,event_seq) VALUES(?,1,?,?) "
                    "ON CONFLICT(sha256) DO UPDATE SET pinned=1, updated_at=excluded.updated_at, "
                    "event_seq=excluded.event_seq",
                    (digest, record.timestamp, record.seq),
                )
            except Exception:
                connection.rollback()
                raise
            connection.commit()
            return record

    def is_media_pinned(self, sha256: str) -> bool:
        if not _SHA256.fullmatch(sha256.lower()):
            return False
        with self._connect() as connection:
            row = connection.execute(
                "SELECT pinned FROM runtime_media WHERE sha256=?",
                (sha256.lower(),),
            ).fetchone()
        return bool(row and row[0] == 1)


    @contextmanager
    def media_pin_guard(self, digests: Iterable[str]) -> Iterator[bool]:
        """Serialize an irreversible cleanup decision against media pin writes."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            yield any(connection.execute(
                "SELECT 1 FROM runtime_media WHERE sha256=? AND pinned=1", (digest,),
            ).fetchone() is not None for digest in digests)
