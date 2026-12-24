"""Small, dependency-free verifier for serialized Proof Booster trace bundles.

This intentionally does not import the trace producer or its verifier. It uses a
separate implementation of canonical encoding and event-chain validation so a
persisted receipt can be checked after generation in a fresh process.
"""
from __future__ import annotations
import hashlib
import json
from typing import Any


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def _event_hash(event: dict[str, Any], predecessor: str) -> str:
    payload = {
        "run_id": event["run_id"],
        "sequence": event["sequence"],
        "event_type": event["event_type"],
        "legacy_type": event.get("legacy_type", ""),
        "created_at": event["created_at"],
        "payload": event["payload"],
    }
    return "sha256:" + hashlib.sha256(predecessor.encode("utf-8") + _canonical(payload)).hexdigest()


_EVENT_FIELDS = {"run_id", "sequence", "event_id", "event_type", "legacy_type", "created_at", "payload", "previous_hash", "event_hash"}


def verify_bundle(bundle: Any) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    if not isinstance(bundle, dict) or bundle.get("beast_object_type") != "beast_proof_canonical_trace" or bundle.get("version") != "1":
        return {"ok": False, "events_checked": 0, "errors": [{"reason": "unsupported_bundle_header"}]}
    events = bundle.get("events")
    if not isinstance(events, list):
        return {"ok": False, "events_checked": 0, "errors": [{"reason": "events_not_array"}]}
    if isinstance(bundle.get("event_count"), bool) or not isinstance(bundle.get("event_count"), int) or bundle.get("event_count") != len(events):
        issues.append({"reason": "event_count_mismatch", "recorded": bundle.get("event_count"), "actual": len(events)})

    groups: dict[str, list[dict[str, Any]]] = {}
    ids: set[str] = set()
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            issues.append({"index": index, "reason": "event_not_object"})
            continue
        run_id = event.get("run_id")
        event_id = event.get("event_id")
        if not isinstance(run_id, str) or not run_id:
            issues.append({"index": index, "reason": "run_id_missing"})
        if set(event) != _EVENT_FIELDS:
            issues.append({"index": index, "reason": "event_schema_mismatch", "missing": sorted(_EVENT_FIELDS - set(event)), "extra": sorted(set(event) - _EVENT_FIELDS)})
        if not isinstance(event_id, str) or not event_id:
            issues.append({"index": index, "reason": "event_id_missing"})
        elif event_id in ids:
            issues.append({"index": index, "reason": "duplicate_event_id_global", "event_id": event_id})
        else:
            ids.add(event_id)
        groups.setdefault(str(run_id or ""), []).append(event)

    def order_key(event: Any) -> tuple[str, int, str]:
        if not isinstance(event, dict):
            return ("", -1, "")
        sequence = event.get("sequence")
        # Malformed sequence values should be reported as invalid, not crash
        # the verifier while attempting to sort hostile input.
        numeric_sequence = sequence if isinstance(sequence, int) and not isinstance(sequence, bool) else -1
        return (str(event.get("run_id", "")), numeric_sequence, str(sequence))

    ordered = sorted(events, key=order_key)
    if _canonical(ordered) != _canonical(events):
        issues.append({"reason": "event_order_not_canonical"})

    heads: dict[str, str] = {}
    checked = 0
    for run_id in sorted(groups):
        predecessor = ""
        expected_sequence = 1
        for event in groups[run_id]:
            checked += 1
            sequence = event.get("sequence")
            if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence != expected_sequence:
                issues.append({"run_id": run_id, "reason": "sequence_gap_or_reorder", "expected": expected_sequence, "actual": sequence})
            if event.get("previous_hash", "") != predecessor:
                issues.append({"run_id": run_id, "sequence": sequence, "reason": "predecessor_hash_mismatch"})
            required = ("run_id", "sequence", "created_at", "event_type", "payload")
            if any(key not in event for key in required):
                issues.append({"run_id": run_id, "sequence": sequence, "reason": "event_field_missing"})
                expected_sequence += 1
                continue
            expected_hash = _event_hash(event, predecessor)
            if event.get("event_hash") != expected_hash:
                issues.append({"run_id": run_id, "sequence": sequence, "reason": "event_digest_mismatch"})
            predecessor = str(event.get("event_hash") or "")
            expected_sequence += 1
        heads[run_id] = predecessor

    if bundle.get("history_heads") != heads:
        issues.append({"reason": "history_heads_mismatch", "recorded": bundle.get("history_heads"), "actual": heads})
    envelope = {key: value for key, value in bundle.items() if key != "trace_hash"}
    digest = "sha256:" + hashlib.sha256(_canonical(envelope)).hexdigest()
    if bundle.get("trace_hash") != digest:
        issues.append({"reason": "envelope_digest_mismatch", "recorded": bundle.get("trace_hash"), "actual": digest})
    return {"ok": not issues, "events_checked": checked, "trace_hash": digest, "history_heads": heads, "errors": issues}
