"""Ordered, tamper-evident event history checks; independent of event storage."""
from __future__ import annotations
import hashlib
import json
from typing import Any, Iterable
import threading


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def event_digest(event: dict[str, Any]) -> str:
    body = {k: event[k] for k in ("run_id", "sequence", "event_type", "legacy_type", "created_at", "payload")}
    return "sha256:" + hashlib.sha256(str(event.get("previous_hash") or "").encode("utf-8") + canonical(body)).hexdigest()


class OrderedHistory:
    """Small deterministic history generator with process-local idempotent append.

    This helper is for proof traces/tests, not a replacement for durable AgentRunStore.
    """
    def __init__(self, run_id: str):
        self.run_id = str(run_id)
        self.events: list[dict[str, Any]] = []
        self._keys: dict[str, tuple[str, dict[str, Any]]] = {}
        self._lock = threading.RLock()

    def append(self, idempotency_key: str, event_type: str, payload: dict[str, Any] | None = None, *, created_at: float = 0.0) -> dict[str, Any]:
        if not idempotency_key:
            raise ValueError("idempotency_key is required")
        value = dict(payload or {})
        fingerprint = hashlib.sha256(canonical({"event_type": event_type, "payload": value})).hexdigest()
        with self._lock:
            existing = self._keys.get(idempotency_key)
            if existing:
                if existing[0] != fingerprint:
                    raise ValueError("idempotency_key_conflict")
                return dict(existing[1])
            previous = str(self.events[-1]["event_hash"]) if self.events else ""
            event = {"run_id": self.run_id, "sequence": len(self.events)+1, "event_type": str(event_type), "legacy_type": "", "created_at": float(created_at), "payload": value, "previous_hash": previous}
            event["event_hash"] = event_digest(event)
            event["event_id"] = "evt-" + hashlib.sha256((self.run_id + ":" + idempotency_key).encode()).hexdigest()[:24]
            self.events.append(event)
            self._keys[idempotency_key] = (fingerprint, event)
            return dict(event)


def verify_history(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Verify contiguous sequence, predecessor links, digest and idempotent IDs.

    Exact duplicate event IDs are tolerated only for byte-equivalent event records;
    a conflicting duplicate ID is a failure. Input ordering is authoritative.
    """
    previous, expected = "", 1
    seen: dict[str, str] = {}
    checked = 0
    errors: list[dict[str, Any]] = []
    for index, event in enumerate(events):
        checked += 1
        if not isinstance(event, dict):
            errors.append({"index": index, "reason": "event_not_object"})
            continue
        sequence = event.get("sequence")
        if sequence != expected:
            errors.append({"index": index, "reason": "sequence_gap_or_reorder", "expected": expected, "actual": sequence})
            expected = int(sequence) + 1 if isinstance(sequence, int) else expected + 1
        else:
            expected += 1
        if str(event.get("previous_hash") or "") != previous:
            errors.append({"index": index, "sequence": sequence, "reason": "previous_hash_mismatch"})
        calculated = event_digest(event)
        if event.get("event_hash") != calculated:
            errors.append({"index": index, "sequence": sequence, "reason": "event_hash_mismatch"})
        event_id = str(event.get("event_id") or "")
        if event_id:
            fingerprint = hashlib.sha256(canonical(event)).hexdigest()
            if event_id in seen and seen[event_id] != fingerprint:
                errors.append({"index": index, "sequence": sequence, "reason": "conflicting_duplicate_event_id"})
            seen[event_id] = fingerprint
        previous = str(event.get("event_hash") or "")
    return {"ok": not errors, "events_checked": checked, "head_hash": previous, "errors": errors}
