"""Canonical trace generation and deterministic mutation replay."""
from __future__ import annotations
import hashlib
import json
import random
from typing import Any
from .history import verify_history, canonical


def _events_are_canonical(events: list[dict[str, Any]]) -> bool:
    try:
        ordered = sorted((dict(item) for item in events), key=lambda item: (str(item.get("run_id", "")), int(item.get("sequence", 0))))
        return canonical(ordered) == canonical(events)
    except (TypeError, ValueError, AttributeError):
        return False


def verify_event_histories(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Check each run independently, global event-ID uniqueness and return heads."""
    groups: dict[str, list[dict[str, Any]]] = {}
    global_ids: dict[str, int] = {}
    errors: list[dict[str, Any]] = []
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            return {"ok": False, "events_checked": len(events), "history_heads": {}, "errors": [{"reason": "event_not_object", "index": index}]}
        event_id = str(event.get("event_id") or "")
        if event_id and event_id in global_ids:
            errors.append({"index": index, "reason": "duplicate_event_id_global", "event_id": event_id, "first_index": global_ids[event_id]})
        elif event_id:
            global_ids[event_id] = index
        groups.setdefault(str(event.get("run_id") or ""), []).append(event)
    heads: dict[str, str] = {}
    checked = 0
    for run_id in sorted(groups):
        result = verify_history(groups[run_id])
        checked += int(result.get("events_checked") or 0)
        heads[run_id] = str(result.get("head_hash") or "")
        errors.extend({"run_id": run_id, **error} for error in result.get("errors", []))
    return {"ok": not errors, "events_checked": checked, "history_heads": heads, "errors": errors}


def canonical_trace(events: list[dict[str, Any]], *, source: str = "provided_events") -> dict[str, Any]:
    ordered = sorted((dict(item) for item in events), key=lambda item: (str(item.get("run_id", "")), int(item.get("sequence", 0))))
    validation = verify_event_histories(ordered)
    if not validation["ok"]:
        raise ValueError("cannot canonicalize invalid event histories: " + json.dumps(validation["errors"], sort_keys=True))
    body = {"beast_object_type": "beast_proof_canonical_trace", "version": "1", "source": source,
            "event_count": len(ordered), "history_heads": validation["history_heads"], "events": ordered}
    body["trace_hash"] = "sha256:" + hashlib.sha256(canonical(body)).hexdigest()
    return body


def verify_canonical_trace(trace: dict[str, Any]) -> dict[str, Any]:
    """Independent artifact recheck: envelope hash, event ordering, count and per-run chains."""
    errors: list[dict[str, Any]] = []
    if not isinstance(trace, dict) or trace.get("beast_object_type") != "beast_proof_canonical_trace" or trace.get("version") != "1":
        return {"ok": False, "errors": [{"reason": "trace_type_or_version_invalid"}]}
    events = trace.get("events")
    if not isinstance(events, list):
        return {"ok": False, "errors": [{"reason": "events_not_list"}]}
    if trace.get("event_count") != len(events):
        errors.append({"reason": "event_count_mismatch", "expected": trace.get("event_count"), "actual": len(events)})
    try:
        ordered = sorted((dict(item) for item in events), key=lambda item: (str(item.get("run_id", "")), int(item.get("sequence", 0))))
        if canonical(ordered) != canonical(events):
            errors.append({"reason": "event_order_not_canonical"})
    except (TypeError, ValueError, AttributeError):
        errors.append({"reason": "event_shape_invalid"})
        ordered = []
    histories = verify_event_histories(events) if all(isinstance(item, dict) for item in events) else {"ok": False, "history_heads": {}, "errors": [{"reason": "event_not_object"}]}
    errors.extend(histories.get("errors", []))
    if trace.get("history_heads") != histories.get("history_heads"):
        errors.append({"reason": "history_heads_mismatch"})
    body = {key: value for key, value in trace.items() if key != "trace_hash"}
    actual_hash = "sha256:" + hashlib.sha256(canonical(body)).hexdigest()
    if trace.get("trace_hash") != actual_hash:
        errors.append({"reason": "trace_hash_mismatch", "expected": trace.get("trace_hash"), "actual": actual_hash})
    return {"ok": not errors, "event_count": len(events), "trace_hash": actual_hash, "history_heads": histories.get("history_heads", {}), "errors": errors}


def fuzz_trace(events: list[dict[str, Any]], *, seed: int, cases: int = 100) -> dict[str, Any]:
    rng = random.Random(seed)
    failures = []
    detected = 0
    mutations = ["swap", "drop", "payload", "previous_hash", "event_hash"]
    baseline = verify_event_histories(events)
    if not _events_are_canonical(events):
        baseline = {**baseline, "ok": False, "errors": [*baseline.get("errors", []), {"reason": "event_order_not_canonical"}]}
    if not baseline["ok"]:
        return {"ok": False, "seed": seed, "cases": 0, "first_divergence": {"case": 0, "mutation": "baseline_invalid", "result": baseline}, "minimal_counterexample": events[:1]}
    for case in range(max(0, int(cases))):
        mutated = [dict(event) for event in events]
        mutation = rng.choice(mutations)
        if len(mutated) < 2 and mutation == "swap":
            mutation = "payload"
        index = rng.randrange(len(mutated)) if mutated else 0
        if not mutated:
            continue
        if mutation == "swap" and len(mutated) > 1:
            other = (index + 1) % len(mutated)
            mutated[index], mutated[other] = mutated[other], mutated[index]
        elif mutation == "drop":
            mutated.pop(index)
        elif mutation == "payload":
            mutated[index]["payload"] = {"mutated": True, "previous": mutated[index].get("payload")}
        elif mutation == "previous_hash":
            mutated[index]["previous_hash"] = "sha256:forged"
        elif mutation == "event_hash":
            mutated[index]["event_hash"] = "sha256:forged"
        # The supplied trace length and authenticated head are the reference
        # envelope. A valid prefix after tail truncation is still divergent.
        histories = verify_event_histories(mutated)
        accepted_as_original = histories["ok"] and _events_are_canonical(mutated) and len(mutated) == len(events) and histories.get("history_heads") == baseline.get("history_heads")
        if accepted_as_original:
            failures.append({"case": case, "mutation": mutation, "index": index, "trace": mutated})
            break
        detected += 1
    first = failures[0] if failures else None
    if first:
        # Greedy deterministic deletion shrinker, preserving the discovered failure.
        shrunk = list(first["trace"])
        changed = True
        while changed and len(shrunk) > 1:
            changed = False
            for i in range(len(shrunk)):
                candidate = shrunk[:i] + shrunk[i + 1:]
                if not verify_history(candidate)["ok"]:
                    shrunk, changed = candidate, True
                    break
        first["minimal_counterexample"] = shrunk
    return {"ok": not failures, "seed": seed, "cases": max(0, int(cases)), "mutations": mutations, "detected": detected, "first_divergence": first, "shrunk": bool(first), "baseline": baseline, "reference_event_count": len(events), "reference_history_heads": baseline.get("history_heads", {})}
