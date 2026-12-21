"""Canonical trace generation and deterministic mutation replay."""
from __future__ import annotations
import hashlib
import json
import random
from typing import Any
from .history import verify_history, canonical, event_digest


def canonical_trace(events: list[dict[str, Any]], *, source: str = "provided_events") -> dict[str, Any]:
    ordered = sorted((dict(item) for item in events), key=lambda item: (str(item.get("run_id", "")), int(item.get("sequence", 0))))
    body = {"beast_object_type": "beast_proof_canonical_trace", "version": "1", "source": source, "events": ordered}
    body["trace_hash"] = "sha256:" + hashlib.sha256(canonical(body)).hexdigest()
    return body


def fuzz_trace(events: list[dict[str, Any]], *, seed: int, cases: int = 100) -> dict[str, Any]:
    rng = random.Random(seed)
    failures = []
    detected = 0
    mutations = ["swap", "drop", "payload", "previous_hash", "event_hash"]
    baseline = verify_history(events)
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
        result = verify_history(mutated)
        # The supplied trace length and authenticated head are the reference
        # envelope. A valid prefix after tail truncation is still divergent.
        accepted_as_original = result["ok"] and len(mutated) == len(events) and result.get("head_hash") == baseline.get("head_hash")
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
    return {"ok": not failures, "seed": seed, "cases": max(0, int(cases)), "mutations": mutations, "detected": detected, "first_divergence": first, "shrunk": bool(first), "baseline": baseline, "reference_event_count": len(events), "reference_head_hash": baseline.get("head_hash")}
