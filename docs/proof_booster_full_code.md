# Proof Booster complete new-code bundle

Generated source snapshot. Authoritative editable files remain at the listed workspace paths. No source bodies are abbreviated. Modified pre-existing BEAST files are supplied as exact patches in `proof_booster_modified.diff`.

## `app/kernel/proof_booster/__init__.py`

```python
"""Additive, opt-in proof assurance utilities for BEAST."""
from .history import OrderedHistory, verify_history
from .passport import issue_passport, admit_passport
from .ledger import evaluate_promotion

__all__ = ["OrderedHistory", "verify_history", "issue_passport", "admit_passport", "evaluate_promotion"]

```

## `app/kernel/proof_booster/assumption_ledger.json`

```json
{
  "beast_object_type": "beast_proof_assumption_coverage_ledger",
  "version": "1",
  "updated_for": "proof-booster-v1",
  "rules": [
    {"id":"PB-HIST-001","critical":true,"confidence":"TESTED","scope":"history verifier checks contiguous sequence, predecessor hash and event digest on supplied histories","evidence":"tests/test_proof_booster.py::test_history_order_chain_and_idempotency"},
    {"id":"PB-PASS-001","critical":true,"confidence":"TESTED","scope":"HMAC token binds audience and expiry; sqlite nonce admission is one-use in local process/database deployment","evidence":"tests/test_proof_booster.py::test_cookie_signature_binding_freshness_replay"},
    {"id":"PB-TRACE-001","critical":false,"confidence":"TESTED","scope":"seeded synthetic JSON event trace mutations are found by verifier; not an exhaustive fuzzer proof","evidence":"tests/test_proof_booster.py::test_trace_mutations_detected"},
    {"id":"PB-OPS-001","critical":true,"confidence":"ASSUMED","scope":"production deployments set a stable secret, secure cookie transport, shared replay DB and enforce mode deliberately","evidence":"deployment configuration review required"},
    {"id":"PB-EVENT-001","critical":true,"confidence":"UNPROVED","scope":"complete event sourcing, durable append idempotency and concurrent ordering across every BEAST producer","evidence":"broader repository audit required"},
    {"id":"PB-EVID-001","critical":true,"confidence":"UNPROVED","scope":"Evidence Bus artifact authenticity, external mutation resistance and cross-process atomic updates","evidence":"requires signed artifact design and concurrency audit"},
    {"id":"PB-VERIFY-001","critical":true,"confidence":"TESTED","scope":"Persisted canonical trace checker independently validates schema, ordering, counts, event chains, global IDs and envelope digest","evidence":"tests/test_proof_booster.py::test_independent_bundle_verifier_rejects_unhashed_event_extensions; standalone persisted valid/tamper receipts"},
    {"id":"PB-LEDGER-001","critical":true,"confidence":"TESTED","scope":"Promotion ledger rejects empty, malformed, duplicate-ID, non-boolean and unknown-confidence inputs","evidence":"tests/test_proof_booster.py::test_ledger_fails_closed_on_unknown_confidence_and_malformed_rules"}
  ]
}

```

## `app/kernel/proof_booster/history.py`

```python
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

```

## `app/kernel/proof_booster/independent_verifier.py`

```python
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

```

## `app/kernel/proof_booster/ledger.py`

```python
"""Fail-closed confidence ledger and opt-in promotion enforcement."""
from __future__ import annotations
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_LEDGER = Path(__file__).with_name("assumption_ledger.json")
_VALID_CONFIDENCE = frozenset({"TESTED", "PROVED", "PARTIAL", "ASSUMED", "UNPROVED"})
_PROMOTABLE_CONFIDENCE = frozenset({"TESTED", "PROVED"})


def load_ledger(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path or os.environ.get("BEAST_PROOF_LEDGER", DEFAULT_LEDGER))
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise ValueError("ledger must be an object containing a rules list")
    return data


def evaluate_promotion(ledger: dict[str, Any] | None = None, *, path: str | Path | None = None) -> dict[str, Any]:
    """Evaluate ledger integrity and critical-rule confidence without fail-open coercion.

    This is a policy check, not a proof checker: TESTED means a named test ran;
    only the producer of a ledger may claim PROVED, and BEAST does not mint that
    status from tests. Unknown or malformed entries block promotion because their
    criticality cannot be safely inferred.
    """
    data = ledger if ledger is not None else load_ledger(path)
    blockers: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    rules = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(rules, list) or not rules:
        errors.append({"reason": "rules_missing_or_empty"})
        rules = []

    seen_ids: set[str] = set()
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict):
            errors.append({"index": index, "reason": "rule_not_object"})
            blockers.append({"rule_id": f"invalid-{index}", "confidence": "INVALID", "scope": "malformed rule entry"})
            continue
        rule_id = rule.get("id")
        confidence_raw = rule.get("confidence")
        critical = rule.get("critical")
        if not isinstance(rule_id, str) or not rule_id.strip():
            errors.append({"index": index, "reason": "rule_id_missing"})
        elif rule_id in seen_ids:
            errors.append({"index": index, "reason": "duplicate_rule_id", "rule_id": rule_id})
        else:
            seen_ids.add(rule_id)
        if not isinstance(critical, bool):
            errors.append({"index": index, "reason": "critical_not_boolean", "rule_id": rule_id})
        if not isinstance(confidence_raw, str):
            confidence = "INVALID"
            errors.append({"index": index, "reason": "confidence_missing_or_not_string", "rule_id": rule_id})
        else:
            confidence = confidence_raw.strip().upper()
            if confidence not in _VALID_CONFIDENCE:
                errors.append({"index": index, "reason": "unknown_confidence", "rule_id": rule_id, "confidence": confidence})
        evidence = rule.get("evidence")
        if confidence in _PROMOTABLE_CONFIDENCE and (not isinstance(evidence, str) or not evidence.strip()):
            errors.append({"index": index, "reason": "evidence_missing_for_promotable_confidence", "rule_id": rule_id})
        malformed = any(error.get("index") == index for error in errors)
        if malformed:
            blockers.append({"rule_id": rule_id if isinstance(rule_id, str) and rule_id else f"invalid-{index}", "confidence": confidence, "scope": str(rule.get("scope") or "malformed rule metadata")})
        elif critical and confidence not in _PROMOTABLE_CONFIDENCE:
            blockers.append({"rule_id": rule_id, "confidence": confidence, "scope": str(rule.get("scope") or "")})

    return {
        "allowed": not blockers and not errors,
        "blockers": blockers,
        "errors": errors,
        "rule_count": len(rules),
        "ledger_version": data.get("version", "1") if isinstance(data, dict) else "invalid",
    }


def enforcement_active() -> bool:
    return (os.environ.get("BEAST_PROOF_BOOSTER_MODE", "shadow").lower() == "enforce" and
            os.environ.get("BEAST_PROOF_BOOSTER_KILL_SWITCH", "0").lower() not in {"1", "true", "yes", "on"})

```

## `app/kernel/proof_booster/passport.py`

```python
"""Short-lived HMAC passport cookies with audience binding and one-use nonces."""
from __future__ import annotations
import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _secret(secret: str | bytes | None) -> bytes:
    value = secret if secret is not None else os.environ.get("BEAST_PASSPORT_HMAC_KEY", "")
    if isinstance(value, str):
        value = value.encode("utf-8")
    if len(value) < 32:
        raise ValueError("BEAST_PASSPORT_HMAC_KEY must contain at least 32 bytes")
    return value


def issue_passport(subject: str, audience: str, *, binding: str = "", secret: str | bytes | None = None, ttl_seconds: int = 300, now: int | None = None) -> str:
    if not subject or not audience:
        raise ValueError("subject and audience are required")
    ttl = max(1, min(int(ttl_seconds), 900))
    issued = int(time.time() if now is None else now)
    payload = {"sub": str(subject), "aud": str(audience), "bind": str(binding or ""), "iat": issued, "exp": issued + ttl, "jti": secrets.token_urlsafe(24), "v": 1}
    body = _b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_secret(secret), body.encode("ascii"), hashlib.sha256).digest())
    return body + "." + sig


def admit_passport(token: str, audience: str, *, binding: str = "", secret: str | bytes | None = None, replay_db: str | Path, now: int | None = None, leeway_seconds: int = 15) -> dict[str, Any]:
    """Validate and atomically consume jti; a valid token is admitted once only."""
    try:
        body, supplied = str(token or "").split(".", 1)
        expected = _b64(hmac.new(_secret(secret), body.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(supplied, expected):
            return {"ok": False, "reason": "bad_signature"}
        claims = json.loads(_unb64(body))
        current = int(time.time() if now is None else now)
        if claims.get("v") != 1 or claims.get("aud") != audience:
            return {"ok": False, "reason": "audience_or_version_mismatch"}
        if str(claims.get("bind") or "") != str(binding or ""):
            return {"ok": False, "reason": "binding_mismatch"}
        if not claims.get("sub") or not claims.get("jti"):
            return {"ok": False, "reason": "missing_claim"}
        if int(claims.get("iat", 0)) > current + int(leeway_seconds) or int(claims.get("exp", 0)) <= current:
            return {"ok": False, "reason": "expired_or_not_yet_valid"}
        path = Path(replay_db)
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(path), timeout=5) as db:
            db.execute("CREATE TABLE IF NOT EXISTS consumed_passports(jti TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
            db.execute("DELETE FROM consumed_passports WHERE expires < ?", (current,))
            try:
                db.execute("INSERT INTO consumed_passports(jti,expires) VALUES(?,?)", (str(claims["jti"]), int(claims["exp"])))
            except sqlite3.IntegrityError:
                return {"ok": False, "reason": "replay"}
        return {"ok": True, "subject": str(claims["sub"]), "audience": audience, "expires_at": int(claims["exp"]), "jti_hash": hashlib.sha256(str(claims["jti"]).encode()).hexdigest()}
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, OSError, sqlite3.Error):
        return {"ok": False, "reason": "malformed_or_unavailable"}


def admission_decision(request: Any, root: str | Path, audience: str, *, binding: str = "") -> dict[str, Any]:
    """Feature policy: shadow reports; enforce requires cookie; kill switch disables enforcement."""
    mode = os.environ.get("BEAST_PROOF_BOOSTER_MODE", "shadow").strip().lower()
    killed = os.environ.get("BEAST_PROOF_BOOSTER_KILL_SWITCH", "0").strip().lower() in {"1", "true", "yes", "on"}
    enforce = mode == "enforce" and not killed
    token = request.cookies.get("beast_passport", "") if request is not None else ""
    result = admit_passport(token, audience, binding=binding, replay_db=Path(root) / ".beast" / "proof_booster" / "passport_replay.sqlite3") if token else {"ok": False, "reason": "missing_cookie"}
    return {**result, "mode": mode, "enforced": enforce, "allowed": bool(result.get("ok") or not enforce), "kill_switch": killed}

```

## `app/kernel/proof_booster/trace.py`

```python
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

```

## `scripts/proof_booster/_runner.py`

```python
#!/usr/bin/env python3
"""Shared standard-library CLI implementation for Proof Booster tools."""
from __future__ import annotations
import argparse, importlib.util, json, os, random, re, shutil, sqlite3, subprocess, sys, tempfile, time, traceback
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from app.kernel.proof_booster.trace import canonical_trace, fuzz_trace, verify_event_histories

def atomic_write_text(path, text):
    target=Path(path); target.parent.mkdir(parents=True,exist_ok=True)
    fd,temp_path=tempfile.mkstemp(prefix=target.name+".",suffix=".tmp",dir=str(target.parent))
    try:
        with os.fdopen(fd,"w",encoding="utf-8",newline="") as stream:
            stream.write(text); stream.flush(); os.fsync(stream.fileno())
        os.replace(temp_path,target)
    except Exception:
        try: os.unlink(temp_path)
        except OSError: pass
        raise

def receipt(seed, started, checks, passed, failed, **extra):
    result={"beast_object_type":"proof_booster_script_receipt","seed":seed,"counts":{"checks":checks,"passed":passed,"failed":failed},"ok":failed==0,"duration_seconds":round(time.monotonic()-started,6),"exit_code":0 if failed==0 else 1,**extra}
    print(json.dumps(result,sort_keys=True,indent=2,default=str)); return result["exit_code"]

def synthetic(seed,n=20):
    rng=random.Random(seed); events=[]; previous=""
    from app.kernel.proof_booster.history import event_digest
    for i in range(1,max(1,n)+1):
        e={"run_id":"synthetic","sequence":i,"event_type":"proof_booster.generated","legacy_type":"","created_at":float(i),"payload":{"draw":rng.randrange(1_000_000)},"previous_hash":previous}
        e["event_hash"]=event_digest(e); e["event_id"]=f"synthetic-{seed}-{i}"; previous=e["event_hash"]; events.append(e)
    return events

def get_events(args):
    if getattr(args,"events",None):
        return json.loads(Path(args.events).read_text(encoding="utf-8"))
    if getattr(args,"run_id",None):
        db_path=Path(args.root)/".beast"/"agent_runs"/"agent_runs.sqlite3"
        if not db_path.is_file(): raise FileNotFoundError(f"AgentRunStore database not found: {db_path}")
        with sqlite3.connect(str(db_path)) as db:
            db.row_factory=sqlite3.Row
            rows=db.execute("SELECT run_id,sequence,event_id,event_type,legacy_type,created_at,payload_json,previous_hash,event_hash FROM agent_run_events WHERE run_id=? ORDER BY sequence",(args.run_id,)).fetchall()
        if not rows: raise ValueError(f"no AgentRun events found for run_id={args.run_id}")
        return [{"run_id":row["run_id"],"sequence":row["sequence"],"event_id":row["event_id"],"event_type":row["event_type"],"legacy_type":row["legacy_type"],"created_at":row["created_at"],"payload":json.loads(row["payload_json"]),"previous_hash":row["previous_hash"],"event_hash":row["event_hash"]} for row in rows]
    return synthetic(getattr(args,"seed",1),getattr(args,"count",20))

def main(kind):
    p=argparse.ArgumentParser(description=f"BEAST Proof Booster {kind} utility (Python standard library first)")
    p.add_argument("--seed",type=int,default=17)
    p.add_argument("--events",help="JSON event array or canonical trace JSON")
    p.add_argument("--run-id",help="load real AgentRunStore events")
    p.add_argument("--root",default=".")
    p.add_argument("--count",type=int,default=20)
    p.add_argument("--cases",type=int,default=250)
    p.add_argument("--output",default="")
    p.add_argument("--patch",default="")
    p.add_argument("--backup-dir",default="")
    p.add_argument("--paths",nargs="*",default=[])
    started=time.monotonic(); args=p.parse_args()
    try:
        if kind in {"smoke","stress","guard","all"}:
            if kind=="all":
                cmd=[sys.executable,"-m","pytest","-q"]
                proc=subprocess.run(cmd,cwd=ROOT,text=True,capture_output=True)
                summary=proc.stdout+"\n"+proc.stderr
                counts={name:int(match.group(1)) for name,pattern in (("passed",r"(\d+) passed"),("failed",r"(\d+) failed"),("errors",r"(\d+) error"),("skipped",r"(\d+) skipped")) if (match:=re.search(pattern,summary))}
                checks=sum(counts.values()); failed=counts.get("failed",0)+counts.get("errors",0)
                if proc.returncode and not checks: failed=1
                if proc.stdout: print(proc.stdout,end="")
                if proc.stderr: print(proc.stderr,end="",file=sys.stderr)
                return receipt(args.seed,started,checks,max(0,checks-failed),failed,command=cmd,pytest_counts=counts,stdout=proc.stdout[-4000:],stderr=proc.stderr[-4000:],pytest_exit_code=proc.returncode)
            data=get_events(args); verified=verify_event_histories(data)
            if kind=="guard":
                from app.kernel.proof_booster.ledger import evaluate_promotion
                gate=evaluate_promotion(); return receipt(args.seed,started,2,int(verified["ok"])+int(gate["allowed"]),int(not verified["ok"])+int(not gate["allowed"]),history=verified,promotion_gate=gate)
            if kind=="smoke":
                return receipt(args.seed,started,2,int(verified["ok"])+1,int(not verified["ok"]),history=verified,deterministic=canonical_trace(data)["trace_hash"]==canonical_trace(data)["trace_hash"])
            fuzz=fuzz_trace(data,seed=args.seed,cases=args.cases)
            fails=int(not verified["ok"])+int(not fuzz["ok"])
            return receipt(args.seed,started,args.cases+1,args.cases+1-fails,fails,history=verified,fuzzer=fuzz)
        if kind=="trace-replay":
            data=get_events(args); result=fuzz_trace(data,seed=args.seed,cases=args.cases)
            if args.output: Path(args.output).write_text(json.dumps(result,indent=2,sort_keys=True),encoding="utf-8")
            return receipt(args.seed,started,args.cases,int(result["ok"])*args.cases,args.cases if not result["ok"] else 0,fuzzer=result,output=args.output)
        if kind=="canonical-trace":
            if not args.run_id and not args.events: raise ValueError("requires --run-id (real BEAST AgentRun events) or --events")
            trace=canonical_trace(get_events(args),source="AgentRunStore" if args.run_id else args.events)
            text=json.dumps(trace,indent=2,sort_keys=True)
            output=args.output or str(Path(args.root)/".beast"/"proof_booster"/"traces"/(str(args.run_id or "provided-events").replace("/","_")+".json"))
            target=Path(output); atomic_write_text(target,text+chr(10))
            recheck_cmd=[sys.executable,str(ROOT/"scripts"/"proof_booster"/"verify_trace_bundle.py"),"--events",str(target)]
            recheck=subprocess.run(recheck_cmd,cwd=ROOT,text=True,capture_output=True)
            if recheck.returncode != 0:
                raise RuntimeError("persisted trace recheck failed: "+recheck.stderr[-1000:])
            recheck_receipt=json.loads(recheck.stdout)
            bus_spec=importlib.util.spec_from_file_location("proof_booster_evidence_bus",ROOT/"app"/"kernel"/"evidence"/"evidence_bus.py")
            bus_module=importlib.util.module_from_spec(bus_spec); bus_spec.loader.exec_module(bus_module)
            bus_receipt=bus_module.EvidenceBus(args.root).register(artifact_type="beast_proof_canonical_trace",artifact_path=target,artifact_hash=trace["trace_hash"],source="proof_booster",task_id=str(args.run_id or "provided-events"),status="canonicalized",summary=f"Canonical event trace with {len(trace['events'])} event(s)",metadata={"event_count":len(trace["events"]),"trace_hash":trace["trace_hash"],"rechecked":bool((recheck_receipt.get("verification") or {}).get("ok"))})
            return receipt(args.seed,started,len(trace["events"])+1,len(trace["events"])+1,0,trace_hash=trace["trace_hash"],output=str(target),recheck_receipt=recheck_receipt,evidence_bus_receipt=bus_receipt)
        if kind=="apply-patch":
            if not args.patch: raise ValueError("--patch is required")
            cmd=["git","apply","--check",args.patch]; check=subprocess.run(cmd,cwd=ROOT,capture_output=True,text=True)
            if check.returncode: return receipt(args.seed,started,1,0,1,stage="preflight",stderr=check.stderr,git_exit_code=check.returncode)
            proc=subprocess.run(["git","apply",args.patch],cwd=ROOT,capture_output=True,text=True)
            return receipt(args.seed,started,2,1+int(proc.returncode==0),int(proc.returncode!=0),stage="apply",stderr=proc.stderr,git_exit_code=proc.returncode)
        if kind=="rollback":
            if not args.backup_dir or not args.paths: raise ValueError("requires --backup-dir and one or more --paths")
            backup=Path(args.backup_dir).resolve(); root=Path(args.root).resolve(); restored=[]
            for name in args.paths:
                rel=Path(name)
                if rel.is_absolute() or ".." in rel.parts: raise ValueError(f"unsafe rollback path: {name}")
                src=backup/rel; dst=root/rel
                if not src.is_file(): raise FileNotFoundError(f"backup missing: {src}")
                dst.parent.mkdir(parents=True,exist_ok=True); shutil.copy2(src,dst); restored.append(name)
            return receipt(args.seed,started,len(args.paths),len(restored),0,restored=restored,root=str(root))
    except Exception as exc:
        return receipt(args.seed,started,1,0,1,error=f"{type(exc).__name__}: {exc}",traceback=traceback.format_exc()[-3000:])
    return 2

if __name__=="__main__":
    if len(sys.argv)<2: raise SystemExit("internal usage: _runner.py COMMAND")
    command=sys.argv.pop(1); raise SystemExit(main(command))

```

## `scripts/proof_booster/apply_patch.py`

```python
#!/usr/bin/env python3
"""Run Proof Booster apply-patch; invoke with --help for flags and failure behavior."""
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("apply-patch"))

```

## `scripts/proof_booster/canonical_trace_generator.py`

```python
#!/usr/bin/env python3
"""Run Proof Booster canonical-trace; invoke with --help for flags and failure behavior."""
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("canonical-trace"))

```

## `scripts/proof_booster/guard.py`

```python
#!/usr/bin/env python3
"""Run Proof Booster guard; invoke with --help for flags and failure behavior."""
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("guard"))

```

## `scripts/proof_booster/issue_passport.py`

```python
#!/usr/bin/env python3
"""Issue short-lived Agent Passport cookie value; secret comes only from environment."""
import argparse, json, os, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app.kernel.proof_booster.passport import issue_passport
p=argparse.ArgumentParser(description=__doc__); p.add_argument("subject"); p.add_argument("audience",choices=["agent_session_create","agent_run_create"]); p.add_argument("--ttl",type=int,default=180); p.add_argument("--bind",default="",help="exact session ID for agent_run_create, or agent_id/objective for session create"); a=p.parse_args()
try:
    token=issue_passport(a.subject,a.audience,binding=a.bind,ttl_seconds=a.ttl)
    print(json.dumps({"cookie_name":"beast_passport","audience":a.audience,"ttl_seconds":max(1,min(a.ttl,900)),"cookie_value":token,"secure_cookie_header_example":"beast_passport=<value>; HttpOnly; Secure; SameSite=Strict"},sort_keys=True,indent=2))
except Exception as e:
    print(json.dumps({"ok":False,"error":str(e)})); raise SystemExit(1)

```

## `scripts/proof_booster/rollback.py`

```python
#!/usr/bin/env python3
"""Run Proof Booster rollback; invoke with --help for flags and failure behavior."""
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("rollback"))

```

## `scripts/proof_booster/run_all_tests.py`

```python
#!/usr/bin/env python3
"""Run Proof Booster all; invoke with --help for flags and failure behavior."""
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("all"))

```

## `scripts/proof_booster/smoke.py`

```python
#!/usr/bin/env python3
"""Run Proof Booster smoke; invoke with --help for flags and failure behavior."""
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("smoke"))

```

## `scripts/proof_booster/stress.py`

```python
#!/usr/bin/env python3
"""Run Proof Booster stress; invoke with --help for flags and failure behavior."""
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("stress"))

```

## `scripts/proof_booster/trace_replay_fuzzer.py`

```python
#!/usr/bin/env python3
"""Run Proof Booster trace-replay; invoke with --help for flags and failure behavior."""
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("trace-replay"))

```

## `scripts/proof_booster/verify_trace_bundle.py`

```python
#!/usr/bin/env python3
"""Standalone persisted trace verifier; intentionally does not import the producer."""
from __future__ import annotations
import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERIFIER_PATH = ROOT / "app" / "kernel" / "proof_booster" / "independent_verifier.py"
_spec = importlib.util.spec_from_file_location("beast_standalone_bundle_verifier", VERIFIER_PATH)
if _spec is None or _spec.loader is None:
    raise RuntimeError(f"cannot load independent verifier: {VERIFIER_PATH}")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
verify_bundle = _module.verify_bundle


def _emit(result: dict, *, seed: int, started: float, source: str, output: str) -> int:
    failed = int(not result.get("ok"))
    checks = max(1, int(result.get("events_checked") or 0) + 4)
    receipt = {
        "beast_object_type": "proof_booster_script_receipt",
        "seed": seed,
        "counts": {"checks": checks, "passed": checks - failed, "failed": failed},
        "ok": failed == 0,
        "duration_seconds": round(time.monotonic() - started, 6),
        "exit_code": failed,
        "verification": result,
        "source": source,
        "output": output,
    }
    print(json.dumps(receipt, sort_keys=True, indent=2))
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(description="Independently recheck a persisted BEAST canonical trace bundle")
    parser.add_argument("--events", required=True, help="path to canonical trace bundle JSON")
    parser.add_argument("--output", default="", help="optional path for verification result JSON")
    parser.add_argument("--seed", type=int, default=17, help="receipt seed (does not affect verification)")
    args = parser.parse_args()
    started = time.monotonic()
    try:
        bundle = json.loads(Path(args.events).read_text(encoding="utf-8"))
        result = verify_bundle(bundle)
        if args.output:
            target = Path(args.output)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        return _emit(result, seed=args.seed, started=started, source=args.events, output=args.output)
    except Exception as exc:
        failure = {"ok": False, "events_checked": 0, "errors": [{"reason": "verifier_error", "detail": f"{type(exc).__name__}: {exc}"}]}
        return _emit(failure, seed=args.seed, started=started, source=args.events, output=args.output)


if __name__ == "__main__":
    raise SystemExit(main())

```

## `tests/test_proof_booster.py`

```python
from __future__ import annotations
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from app.kernel.proof_booster.history import OrderedHistory, canonical, event_digest, verify_history
from app.kernel.proof_booster.passport import issue_passport, admit_passport, admission_decision
from app.kernel.proof_booster.ledger import evaluate_promotion
from app.kernel.proof_booster.trace import canonical_trace, fuzz_trace, verify_canonical_trace, verify_event_histories
from app.kernel.proof_booster.independent_verifier import verify_bundle


def history(n=3):
    events=[]; previous=""
    for i in range(1,n+1):
        event={"run_id":"r","sequence":i,"event_type":"test.event","legacy_type":"","created_at":float(i),"payload":{"i":i},"previous_hash":previous}
        event["event_hash"]=event_digest(event)
        event["event_id"]="evt-"+hashlib.sha256(canonical(event)).hexdigest()[:24]
        previous=event["event_hash"]; events.append(event)
    return events


class ProofBoosterTests(unittest.TestCase):
    def test_history_order_chain_and_idempotency(self):
        engine=OrderedHistory("run")
        first=engine.append("request-1","opened",{"n":1},created_at=1)
        self.assertEqual(engine.append("request-1","opened",{"n":1},created_at=9),first)
        with self.assertRaisesRegex(ValueError,"idempotency_key_conflict"):
            engine.append("request-1","opened",{"n":2})
        self.assertTrue(verify_history(engine.events)["ok"])
        events=history()
        self.assertTrue(verify_history(events)["ok"])
        self.assertFalse(verify_history([events[1], events[0], events[2]])["ok"])
        duplicate=[*events, dict(events[0], sequence=4)]
        self.assertFalse(verify_history(duplicate)["ok"])

    def test_cookie_signature_binding_freshness_replay(self):
        with tempfile.TemporaryDirectory() as d:
            secret="x"*32
            token=issue_passport("operator","agent_run_create",secret=secret,now=100,ttl_seconds=20)
            admitted=admit_passport(token,"agent_run_create",secret=secret,replay_db=Path(d)/"r.db",now=105)
            self.assertTrue(admitted["ok"])
            self.assertEqual(admit_passport(token,"agent_run_create",secret=secret,replay_db=Path(d)/"r.db",now=105)["reason"],"replay")
            self.assertEqual(admit_passport(issue_passport("x","other",secret=secret,now=100),"agent_run_create",secret=secret,replay_db=Path(d)/"r.db",now=105)["reason"],"audience_or_version_mismatch")
            self.assertEqual(admit_passport(issue_passport("x","agent_run_create",secret=secret,now=100,ttl_seconds=20),"agent_run_create",secret=secret,replay_db=Path(d)/"r.db",now=200)["reason"],"expired_or_not_yet_valid")

    def test_ledger_blocks_critical_assumed_and_unproved(self):
        result=evaluate_promotion({"version":"1","rules":[{"id":"ok","critical":True,"confidence":"TESTED","evidence":"test evidence"},{"id":"gap","critical":True,"confidence":"ASSUMED"}]})
        self.assertFalse(result["allowed"]); self.assertEqual(result["blockers"][0]["rule_id"],"gap")

    def test_ledger_fails_closed_on_unknown_confidence_and_malformed_rules(self):
        unknown=evaluate_promotion({"rules":[{"id":"x","critical":True,"confidence":"verified-ish"}]})
        self.assertFalse(unknown["allowed"])
        self.assertIn("unknown_confidence",[item["reason"] for item in unknown["errors"]])
        malformed=evaluate_promotion({"rules":[{"id":"x","critical":"false","confidence":"TESTED"}]})
        self.assertFalse(malformed["allowed"])
        self.assertIn("critical_not_boolean",[item["reason"] for item in malformed["errors"]])
        self.assertFalse(evaluate_promotion({"rules":[]})["allowed"])
        no_evidence=evaluate_promotion({"rules":[{"id":"claim","critical":True,"confidence":"TESTED"}]})
        self.assertFalse(no_evidence["allowed"])
        self.assertIn("evidence_missing_for_promotable_confidence",[item["reason"] for item in no_evidence["errors"]])
        duplicate=evaluate_promotion({"rules":[{"id":"same","critical":False,"confidence":"TESTED","evidence":"test"},{"id":"same","critical":False,"confidence":"UNPROVED"}]})
        self.assertFalse(duplicate["allowed"])
        self.assertIn("duplicate_rule_id",[item["reason"] for item in duplicate["errors"]])

    def test_trace_mutations_detected(self):
        result=fuzz_trace(history(),seed=13,cases=50)
        self.assertTrue(result["ok"]); self.assertEqual(result["seed"],13)

    def test_loophole_01_event_reordering_is_detected(self):
        self.assertFalse(verify_history([history()[1],history()[0]])["ok"])

    def test_loophole_02_event_tampering_is_detected(self):
        events=history(); events[0]["payload"]["i"]=99
        self.assertFalse(verify_history(events)["ok"])

    def test_loophole_03_passport_forgery_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            token=issue_passport("a","agent_run_create",secret="a"*32)
            self.assertFalse(admit_passport(token,"agent_run_create",secret="b"*32,replay_db=Path(d)/"r.db")["ok"])

    def test_loophole_04_passport_audience_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            token=issue_passport("a","agent_session_create",secret="a"*32)
            result=admit_passport(token,"agent_run_create",secret="a"*32,replay_db=Path(d)/"r.db")
            self.assertFalse(result["ok"])

    def test_loophole_05_replayed_cookie_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            token=issue_passport("a","agent_run_create",secret="a"*32)
            admit_passport(token,"agent_run_create",secret="a"*32,replay_db=Path(d)/"r.db")
            self.assertEqual(admit_passport(token,"agent_run_create",secret="a"*32,replay_db=Path(d)/"r.db")["reason"],"replay")

    def test_loophole_06_critical_ledger_gap_blocks_promotion(self):
        self.assertFalse(evaluate_promotion({"rules":[{"id":"critical","critical":True,"confidence":"UNPROVED"}]})["allowed"])

    def test_loophole_07_mutated_trace_is_divergent(self):
        trace=canonical_trace(history())
        trace["events"][0]["payload"]["changed"]=True
        self.assertFalse(verify_history(trace["events"])["ok"])

    def test_loophole_09_trace_artifact_tampering_is_rejected(self):
        trace=canonical_trace(history())
        self.assertTrue(verify_canonical_trace(trace)["ok"])
        self.assertTrue(verify_bundle(trace)["ok"])
        trace["events"][0]["payload"]["i"]=999
        result=verify_bundle(trace)
        self.assertFalse(result["ok"])
        self.assertIn("event_digest_mismatch",[item["reason"] for item in result["errors"]])
        self.assertIn("envelope_digest_mismatch",[item["reason"] for item in result["errors"]])

    def test_independent_bundle_verifier_rejects_unhashed_event_extensions(self):
        trace=canonical_trace(history(1))
        trace["events"][0]["uncommitted_metadata"]="smuggled"
        trace["trace_hash"]="sha256:"+hashlib.sha256(canonical({key:value for key,value in trace.items() if key!="trace_hash"})).hexdigest()
        result=verify_bundle(trace)
        self.assertFalse(result["ok"])
        self.assertIn("event_schema_mismatch",[item["reason"] for item in result["errors"]])

    def test_independent_bundle_verifier_rejects_boolean_count_and_sequence(self):
        trace=canonical_trace([])
        trace["event_count"]=False
        trace["trace_hash"]="sha256:"+hashlib.sha256(canonical({key:value for key,value in trace.items() if key!="trace_hash"})).hexdigest()
        self.assertFalse(verify_bundle(trace)["ok"])
        trace=canonical_trace(history(1))
        trace["events"][0]["sequence"]=True
        trace["trace_hash"]="sha256:"+hashlib.sha256(canonical({key:value for key,value in trace.items() if key!="trace_hash"})).hexdigest()
        self.assertFalse(verify_bundle(trace)["ok"])

    def test_independent_bundle_verifier_rejects_recomputed_duplicate_id(self):
        first=history(1)[0]
        second_history=history(1)
        second=dict(second_history[0], run_id="other", event_id=first["event_id"])
        from app.kernel.proof_booster.history import event_digest
        second["event_hash"]=event_digest(second)
        # Build a well-formed envelope manually: per-run chains are valid, but
        # global event-ID uniqueness must still reject it.
        events=sorted([first,second],key=lambda event:(event["run_id"],event["sequence"]))
        heads={"other":second["event_hash"],"r":first["event_hash"]}
        body={"beast_object_type":"beast_proof_canonical_trace","version":"1","source":"test","event_count":2,"history_heads":heads,"events":events}
        body["trace_hash"]="sha256:"+hashlib.sha256(canonical(body)).hexdigest()
        result=verify_bundle(body)
        self.assertFalse(result["ok"])
        self.assertIn("duplicate_event_id_global",[item["reason"] for item in result["errors"]])

    def test_canonical_trace_groups_multiple_runs_and_checks_each_chain(self):
        a=OrderedHistory("a"); b=OrderedHistory("b")
        a.append("a1","opened",{"v":1},created_at=1)
        b.append("b1","opened",{"v":2},created_at=1)
        trace=canonical_trace([b.events[0],a.events[0]])
        self.assertTrue(verify_canonical_trace(trace)["ok"])
        self.assertEqual(trace["event_count"],2)
        self.assertEqual(sorted(trace["history_heads"]),["a","b"])

    def test_loophole_10_duplicate_event_id_across_runs_is_rejected(self):
        a=OrderedHistory("a"); b=OrderedHistory("b")
        first=a.append("a1","opened",{"v":1},created_at=1)
        second=b.append("b1","opened",{"v":2},created_at=1)
        second["event_id"]=first["event_id"]
        self.assertFalse(verify_event_histories([first,second])["ok"])

    def test_loophole_08_kill_switch_returns_enforcement_to_shadow(self):
        class Request:
            cookies={}
        old_mode=os.environ.get("BEAST_PROOF_BOOSTER_MODE"); old_kill=os.environ.get("BEAST_PROOF_BOOSTER_KILL_SWITCH")
        try:
            os.environ["BEAST_PROOF_BOOSTER_MODE"]="enforce"; os.environ["BEAST_PROOF_BOOSTER_KILL_SWITCH"]="0"
            with tempfile.TemporaryDirectory() as d:
                self.assertFalse(admission_decision(Request(),d,"agent_run_create",binding="s")["allowed"])
                os.environ["BEAST_PROOF_BOOSTER_KILL_SWITCH"]="1"
                self.assertTrue(admission_decision(Request(),d,"agent_run_create",binding="s")["allowed"])
        finally:
            if old_mode is None: os.environ.pop("BEAST_PROOF_BOOSTER_MODE",None)
            else: os.environ["BEAST_PROOF_BOOSTER_MODE"]=old_mode
            if old_kill is None: os.environ.pop("BEAST_PROOF_BOOSTER_KILL_SWITCH",None)
            else: os.environ["BEAST_PROOF_BOOSTER_KILL_SWITCH"]=old_kill

    def test_empty_history_is_well_formed(self):
        self.assertTrue(verify_history([])["ok"])

    def test_promotion_path_blocks_critical_ledger_gaps_only_in_enforce(self):
        old_mode=os.environ.get("BEAST_PROOF_BOOSTER_MODE"); old_kill=os.environ.get("BEAST_PROOF_BOOSTER_KILL_SWITCH")
        try:
            os.environ["BEAST_PROOF_BOOSTER_MODE"]="enforce"; os.environ["BEAST_PROOF_BOOSTER_KILL_SWITCH"]="0"
            from app.kernel.capability.skill_tree import SkillTree
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaisesRegex(ValueError,"proof_booster_critical_assumptions_block_promotion"):
                    SkillTree(data_dir=d).promote_candidate("not-present")
        finally:
            if old_mode is None: os.environ.pop("BEAST_PROOF_BOOSTER_MODE",None)
            else: os.environ["BEAST_PROOF_BOOSTER_MODE"]=old_mode
            if old_kill is None: os.environ.pop("BEAST_PROOF_BOOSTER_KILL_SWITCH",None)
            else: os.environ["BEAST_PROOF_BOOSTER_KILL_SWITCH"]=old_kill

    def test_passport_binding_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            token=issue_passport("a","agent_run_create",binding="session-A",secret="a"*32)
            result=admit_passport(token,"agent_run_create",binding="session-B",secret="a"*32,replay_db=Path(d)/"r.db")
            self.assertEqual(result["reason"],"binding_mismatch")

if __name__ == "__main__":
    unittest.main()

```

## `docs/proof_booster.md`

```markdown
# BEAST Proof Booster (additive, opt-in)

Proof Booster is a bolt-on beside SourcePlan, Policy Gates, Evidence Bus, and the existing durable AgentRun store. It does not replace them and introduces no Rattle, SCTP, or AnTT dependency. Runtime imports use only Python's standard library plus BEAST's existing modules. The trace exporter now writes atomically, then launches a separate `verify_trace_bundle.py` process to re-open and re-check the persisted bytes before it registers the Evidence Bus pointer. The persisted checker now has a distinct implementation in `independent_verifier.py`, but it is still not an independently verified formal kernel or signature verifier. The Rattle review is in [`proof_booster_rattle_review.md`](proof_booster_rattle_review.md); the nine-system comparison and explicit unclosed gaps are in [`proof_booster_systems_review.md`](proof_booster_systems_review.md).

## Rollout / trust boundaries

* `BEAST_PROOF_BOOSTER_MODE=shadow` is the default. IDE session creation, durable AgentRun creation, worktree mission creation, and Zero Desktop Review creation validate/report passport admission but do not block when it fails. A supplied valid cookie nonce is still consumed, so issue separate one-use cookies for each resource-creation request.
* `BEAST_PROOF_BOOSTER_MODE=enforce` rejects those creates with HTTP 401 unless a valid one-use HMAC passport is present. `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` immediately returns behavior to shadow. Any value other than exact `enforce` is non-blocking.
* Set `BEAST_PASSPORT_HMAC_KEY` to at least 32 unpredictable bytes, through the deployment secret manager. Do not use a committed/default key. `scripts/proof_booster/issue_passport.py` prints a short-lived cookie value; transport only over HTTPS, set `HttpOnly; Secure; SameSite=Strict`, and do not log it. `agent_session_create` is bound to `agent_id`, else objective/task; the `agent_run_create` passport is bound to the exact session ID. The signed audience, binding, `iat`, `exp`, version, and random `jti` are validated. Nonces are consumed with SQLite uniqueness at `<workspace>/.beast/proof_booster/passport_replay.sqlite3`.
* Passport issuance is an operator/admin trust boundary; this subsystem does not authenticate the issuer, establish user identity, or set cookies in the browser. The cookie is a proof of possession, not a replacement for upstream authentication/CSRF defenses. Distributed deployments must provide a shared, durable replay DB with appropriate locking; local workspace SQLite has not been proven cross-host safe.
* SkillTree `promote_candidate` consults the machine ledger only in enforce mode. Critical `ASSUMED`, `UNPROVED`, or `PARTIAL` rules block promotion; malformed/empty ledgers, duplicate IDs, non-boolean critical flags, unknown confidence labels, and TESTED/PROVED labels without an evidence reference also fail closed. The checked-in ledger intentionally contains unresolved production/deployment and complete-producer-history critical rules, so **enforce-mode promotion remains blocked until reviewers update the ledger with scoped evidence**. Do not relabel a rule merely to bypass the gate.
* `history.verify_history` checks a supplied ordered list for sequence continuity, predecessor hashes, recomputed digest, and conflicting repeated event IDs. A list alone cannot prove that an authenticated final tail was not omitted; the replay fuzzer separately pins expected event count and head hash for each run. The repository AgentRun store remains the source of real events.

## Commands and failure behavior

Run from the repository root with Python 3.10+ (implementation checks were run on 3.11):

| Script | Exact invocation | Failure behavior |
| --- | --- | --- |
| Apply patch | `python3 scripts/proof_booster/apply_patch.py --patch change.patch` | Emits JSON receipt; nonzero if preflight or `git apply` fails; preflight runs before mutation. |
| All repository tests | `python3 scripts/proof_booster/run_all_tests.py` | Runs `python -m pytest -q` across the repository; emits receipt and nonzero if pytest is unavailable or any test fails. |
| Smoke | `python3 scripts/proof_booster/smoke.py --seed 17` | Validates provided JSON (`--events`) or a seeded local synthetic history; nonzero if invariants fail. |
| Stress | `python3 scripts/proof_booster/stress.py --seed 17 --cases 10000 --count 250` | Seeded mutation campaign; nonzero if a mutation is incorrectly accepted; reports first divergence and shrunk counterexample when found. |
| Guard | `python3 scripts/proof_booster/guard.py --seed 17` | Checks history and promotion ledger; nonzero if either gate fails (current checked-in ledger is expected to fail promotion eligibility). |
| Trace replay fuzzer | `python3 scripts/proof_booster/trace_replay_fuzzer.py --events events.json --seed 17 --cases 1000 --output replay.json` or use `--root PATH --run-id ID` | Requires valid event histories; nonzero on first undetected mutation or invalid baseline. JSON includes divergence/shrink details and per-run head map. |
| Canonical trace generator | `python3 scripts/proof_booster/canonical_trace_generator.py --root PATH --run-id ID` | Loads AgentRunStore SQLite events, writes atomically, launches the standalone persisted-artifact rechecker, then registers the verified trace pointer in Evidence Bus. Nonzero if recheck or storage fails. `--events FILE` accepts an explicit event array. |
| Persisted trace verifier | `python3 scripts/proof_booster/verify_trace_bundle.py --events trace-bundle.json` | Reopens an exported bundle and verifies envelope hash, count/order, exact event schema, each run's chain/head, and globally unique IDs using a separately implemented checker; nonzero on any mismatch. It is not an independently verified proof kernel or a cryptographic signature verifier. |
| Rollback | `python3 scripts/proof_booster/rollback.py --root WORKSPACE --backup-dir BACKUP --paths relative/file1 relative/file2` | Copies only listed paths; rejects absolute/parent-traversal paths and fails if any backup is missing. It is not automatic transactional rollback; back up first. |

All run receipts are JSON with seed, check counts, pass/fail counts, duration, and exit code. `issue_passport.py` is the operator cookie utility: `BEAST_PASSPORT_HMAC_KEY=... python3 scripts/proof_booster/issue_passport.py SUBJECT agent_run_create --bind SESSION_ID --ttl 180`. Session creation uses `agent_session_create --bind AGENT_ID_OR_OBJECTIVE`. The value must be conveyed as the `beast_passport` cookie, not a request parameter.

## Apply / rollback and configuration sequence

1. Snapshot the current branch/worktree and export a secure passport key. Keep a file backup outside the repository for all files touched by a patch.
2. Validate a proposed patch: `python3 scripts/proof_booster/apply_patch.py --patch PATCHFILE` (the script performs `git apply --check` before apply).
3. Run: `python3 scripts/proof_booster/run_all_tests.py`, then `python3 scripts/proof_booster/smoke.py`, `python3 scripts/proof_booster/stress.py --seed 17 --cases 1000`, and `python3 scripts/proof_booster/guard.py`.
4. Deploy `BEAST_PROOF_BOOSTER_MODE=shadow` (or leave unset). Observe admission receipts and ensure one-use cookie flows, key distribution, secure transport, replay persistence, and trace parity are operational.
5. Update and review `app/kernel/proof_booster/assumption_ledger.json` only with evidence references and precise scope. Do not promote while critical unresolved rules remain.
6. Enable `BEAST_PROOF_BOOSTER_MODE=enforce` only after operational prerequisites and ledger review. Keep a tested kill switch: set `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` to resume shadow behavior. Never set secret keys in command history in production; the examples indicate syntax only.
7. Roll back by setting mode to shadow (kill switch works immediately), then restore only the modified files from the captured backup using the rollback script. Verify `git diff`, run the applicable tests, and preserve any evidence files created under `.beast` as operational records unless policy requires otherwise.

```

## `docs/proof_booster_delivery.md`

```markdown
# Super BEAST Proof Booster — delivery report

## 1. Verdict (≤10 lines)

**Built as an additive, opt-in subsystem** alongside SourcePlan, Policy Gates, Evidence Bus, and AgentRun storage. Shadow is the default; enforcement and a kill switch are separate. The AgentRun history verifier now runs from the existing `verify_chain` method; create gates cover session, run, worktree-mission, and Zero Desktop Review allocation paths. The persisted trace verifier now uses a distinct, standard-library implementation, and promotion-ledger parsing fails closed on malformed or unknown values. The dedicated unittest module passes 22 tests; deterministic stress detected all 1,000 seeded mutations. The repository-wide suite is **NOT RUN** because pytest is unavailable. Do not enable enforce in production yet: critical deployment, producer-history, and Evidence Bus ledger rules remain ASSUMED/UNPROVED and intentionally block Capability promotion. No Rattle/SCTP/AnTT dependency or optional spike was added.

## 2. Repo Gate

- **PASS:** current branch `arena/660cbe06-edgek-beast`, based at the supplied `9ebb40f3c237d2e57f329b6b4d3de72cdd7aff57`.
- The checkout already contained the uncommitted Proof Booster transplant when this systems-review task began. This work extends that in-place worktree; no branch switch, commit, or push was performed.
- End-of-work `git diff --check`: exit 0. Exact edits are in [`proof_booster_modified.diff`](proof_booster_modified.diff).

## 3. Run-as-is baseline

- Pre-change baseline: **NOT RUN**. `python3 -m pytest --version` failed: `/usr/bin/python3: No module named pytest`.
- Post-change repository-wide `python3 -m pytest -q` via `scripts/proof_booster/run_all_tests.py`: **NOT RUN** for the same missing module; wrapper emitted a JSON failure receipt, exit 1. This is an environment/setup failure, not a claimed test failure or pass.
- Python 3.11 syntax compilation of Booster modules, modified routes, SkillTree, AgentRunStore, scripts, and tests: exit 0.
- The dedicated standard-library test module was run separately and passed (22/22). This does not replace the repo-wide suite.

## 4. Loophole register

| LOOP-ID | Loophole / attack surface | Fix and exact BEAST transplant | Regression test | State / residual boundary |
| --- | --- | --- | --- | --- |
| LOOP-01 | Event reordering, sequence gaps, bad predecessor links, or event hash tampering could be accepted by a consumer. | `app/kernel/proof_booster/history.py::verify_history`; wired into `app/kernel/agents/run_store.py::AgentRunStore.verify_chain`. | `tests/test_proof_booster.py::test_loophole_01_event_reordering_is_detected` | TESTED on generated histories; not a proof that every event producer invokes verification. |
| LOOP-02 | Payload mutation with an old digest, or conflicting reuse of an event ID. | Same verifier recomputes canonical digests and checks conflicting IDs; real AgentRun chain gets this check in `verify_chain`. | `test_loophole_02_event_tampering_is_detected` | TESTED for supplied histories; exact duplicate/id collision semantics are bounded by the verifier's input. |
| LOOP-03 | Forged or unsigned passport cookie. | HMAC-SHA256 issue/admit at `app/kernel/proof_booster/passport.py`; gate before allocation in the route files listed in LOOP-04. | `test_loophole_03_passport_forgery_is_rejected` | TESTED with independent keys; issuer identity/authentication is UNPROVED and external. |
| LOOP-04 | Valid token replayed against another audience or resource binding. | Signed `aud` and `bind` claims; per-route bindings and `HTTP 401` enforce response in `ide_routes/agent_sessions.py`, `agent_runs.py`, `worktrees.py`, `zero_desktop_review.py`, and `routes/agent_runs.py`. | `test_loophole_04_passport_audience_mismatch_is_rejected`; `test_passport_binding_mismatch_is_rejected` | TESTED at helper scope; HTTP/ASGI end-to-end behavior NOT RUN because FastAPI is absent. |
| LOOP-05 | Expired/not-yet-valid token or replay of an admitted `jti`. | Expiry bounds, clock leeway, SQLite unique nonce insert under `.beast/proof_booster/passport_replay.sqlite3`. | `test_cookie_signature_binding_freshness_replay`; `test_loophole_05_replayed_cookie_is_rejected` | TESTED against temporary SQLite; multi-host shared-DB behavior ASSUMED, not proven. |
| LOOP-06 | Promote a candidate while critical rules are merely ASSUMED/UNPROVED. | `app/kernel/proof_booster/ledger.py::evaluate_promotion` called at the real `app/kernel/capability/skill_tree.py::SkillTree.promote_candidate` path only in enforce mode. | `test_loophole_06_critical_ledger_gap_blocks_promotion`; `test_promotion_path_blocks_critical_ledger_gaps_only_in_enforce` | TESTED. Current ledger blocks enforce-mode promotions intentionally. |
| LOOP-07 | Seeded trace mutations or tail truncation look like valid replay. | `app/kernel/proof_booster/trace.py::fuzz_trace` pins event count and per-run head maps, reports first missed divergence and attempts greedy shrink; canonical traces are registered in Evidence Bus only after a persisted-artifact recheck. | `test_loophole_07_mutated_trace_is_divergent`; `test_trace_mutations_detected` | TESTED for five mutation classes; finite seeded campaign only, not exhaustive. |
| LOOP-08 | Emergency enforcement cannot be safely disabled, or shadow unexpectedly blocks existing clients. | `passport.py::admission_decision`: default shadow; `BEAST_PROOF_BOOSTER_KILL_SWITCH` forces non-blocking behavior. | `test_loophole_08_kill_switch_returns_enforcement_to_shadow` | TESTED at helper scope; live deployment flag propagation NOT RUN. |
| LOOP-09 | A canonical trace changes after generation, is truncated on write, or has a forged event/head map. | Atomic write and separate re-open/recheck through `scripts/proof_booster/verify_trace_bundle.py`, which calls `independent_verifier.py` rather than the producer verifier, before Evidence Bus registration. | `test_loophole_09_trace_artifact_tampering_is_rejected`; persisted-file tamper command receipt | TESTED for payload tampering and generator→rechecker flow; SHA-256 is not a signature and an attacker able to rewrite both bundle and index can recompute it. |
| LOOP-10 | Event IDs collide across distinct AgentRuns, defeating global event lookup/idempotency assumptions. | `trace.py::verify_event_histories` enforces global event-ID uniqueness across a multi-run bundle; the persisted checker independently repeats this constraint. | `test_loophole_10_duplicate_event_id_across_runs_is_rejected`; `test_independent_bundle_verifier_rejects_recomputed_duplicate_id` | TESTED on generated histories and a recomputed bundle; does not add durable event append idempotency. |
| LOOP-11 | Malformed/empty ledger, unknown confidence, duplicate IDs, or truthy string criticality may fail open. | `app/kernel/proof_booster/ledger.py::evaluate_promotion` strictly validates rules, requires an evidence reference for TESTED/PROVED labels, and blocks ambiguous policy input. | `test_ledger_fails_closed_on_unknown_confidence_and_malformed_rules` | TESTED. This is a policy validation check, not proof of evidence correctness; TESTED remains distinct from PROVED. |

## 5. LOOP-ID fix / improvement / transplant / regression matrix

| ID | Change type | Precise transplant location | Regression | Compatibility / gate |
| --- | --- | --- | --- | --- |
| LOOP-01 | Improve | `app/kernel/agents/run_store.py::AgentRunStore.verify_chain` calls `app.kernel.proof_booster.history.verify_history`. | `test_loophole_01_event_reordering_is_detected` | Existing hash-check response remains; additional invariant report is additive. |
| LOOP-02 | Fix | `app/kernel/proof_booster/history.py::event_digest`, `verify_history` | `test_loophole_02_event_tampering_is_detected` | Does not rewrite historical events. |
| LOOP-03 | Fix | `app/kernel/proof_booster/passport.py::_secret`, `issue_passport`, `admit_passport` | `test_loophole_03_passport_forgery_is_rejected` | Secret must be supplied by operator; no committed key/default. |
| LOOP-04 | Transplant | Route allocation handlers: session create, both durable run-create registrars, worktree mission create, Zero Desktop Review create. | `test_loophole_04_passport_audience_mismatch_is_rejected`; `test_passport_binding_mismatch_is_rejected` | Shadow default; enforce only by explicit mode. Route execution itself is UNTESTED here. |
| LOOP-05 | Fix | `passport.py::admit_passport` plus SQLite `jti` primary-key table | `test_cookie_signature_binding_freshness_replay`; `test_loophole_05_replayed_cookie_is_rejected` | Each create call needs a distinct token; request binding has to match exactly. |
| LOOP-06 | Transplant | `app/kernel/capability/skill_tree.py::SkillTree.promote_candidate` (not read-only CapabilityPlane) | `test_loophole_06_critical_ledger_gap_blocks_promotion`; `test_promotion_path_blocks_critical_ledger_gaps_only_in_enforce` | Enforce blocks on current ledger's unresolved critical rules. |
| LOOP-07 | Add | `trace.py::fuzz_trace`, `scripts/proof_booster/trace_replay_fuzzer.py`, `canonical_trace_generator.py` | `test_loophole_07_mutated_trace_is_divergent`; `test_trace_mutations_detected` | Mutations are synthetic transformations of actual/provided event arrays; no production replay mutation. |
| LOOP-08 | Add | `passport.py::admission_decision`, all guarded create handlers | `test_loophole_08_kill_switch_returns_enforcement_to_shadow` | Kill switch changes admission blocking only; other policy gates remain active. |
| LOOP-09 | Add (Rattle-inspired artifact recheck) | `trace.py::verify_canonical_trace`; atomic export and separate `verify_trace_bundle.py` process before Evidence Bus registration | `test_loophole_09_trace_artifact_tampering_is_rejected` | Detects artifact corruption and stale/partial persisted bytes, not an adversary able to rewrite the whole unauthenticated hash chain. |
| LOOP-10 | Fix | `trace.py::verify_event_histories` and `independent_verifier.py::verify_bundle` check event IDs across run groups in generation and persisted recheck | `test_loophole_10_duplicate_event_id_across_runs_is_rejected`; `test_independent_bundle_verifier_rejects_recomputed_duplicate_id` | Snapshot-level uniqueness only; does not change AgentRunStore's durable insert/idempotency semantics. |
| LOOP-11 | Fix | `app/kernel/proof_booster/ledger.py::evaluate_promotion` | `test_ledger_fails_closed_on_unknown_confidence_and_malformed_rules` | Unknown/malformed data blocks promotion; does not independently validate the evidence behind a confidence claim. |

## 6. Architecture, flows, trust boundaries, and states

**Placement:** Pure proof logic in `app/kernel/proof_booster/`; durable event history stays in AgentRunStore; route gates guard existing resource creation; promotion enforcement is called at SkillTree's mutating method; canonical trace receipts are indexed through existing Evidence Bus. SourcePlan and existing policy gates are unchanged. No standalone replacement plane.

**Flows**

1. **Event history:** AgentRunStore events → existing `verify_chain` hash/sequence check → Proof Booster verifier checks ordered sequence, canonical digest, predecessor, conflicting event IDs → stored run head compared → verified report. `OrderedHistory` provides a process-local deterministic generator and idempotent test appends; it is not the durable store.
2. **Passport admission:** operator provisions a ≥32-byte secret → issue short-lived token for a specific audience and binding → browser sends `beast_passport` cookie → route validates signature, version, audience, exact binding, issue/expiry → atomically inserts nonce → shadow records result/nonblocking decision, or enforce rejects invalid/missing cookie before create.
3. **Canonical evidence/replay:** load existing AgentRunStore SQLite events or explicit JSON → canonical order and stable trace hash → write trace → register pointer in Evidence Bus → seeded mutations (swap/drop/payload/predecessor/hash) compare to original count/head and chain invariants → report first missed mutation and greedy shrink attempt.
4. **Promotion:** `SkillTree.promote_candidate` → if mode is enforce and kill switch is off, parse ledger → block if any critical rule is not TESTED/PROVED or if ledger data is malformed → only then continue existing D6/validation/approval checks. Shadow retains previous promotion behavior.

**Rattle features scrutinized and adapted:** At upstream `anthropics/rattle` commit `3237c1496bb7566637d2bacf51c67d8c984d4e56`, `rattle/bootstrap/recheck/README.md` describes an independent AnTT recheck of proof artifacts, and `rattle/tests/programs/README.md` describes refusing stale proof artifacts when cited source/spec/interface inputs change (checksums detect damage, not forgery). BEAST now atomically writes trace bundles and launches a separate process to reopen/recheck the persisted artifact before Evidence Bus registration; its envelope binds event count, per-run heads and event digests. This is an integrity/reproducibility adaptation, **not** Rattle's independent formal proof kernel: the persisted rechecker has a separate implementation, but shares the format/hash specification, Python runtime and trust domain; hashes are unsigned. The detailed source-by-source review and limits are in [`proof_booster_rattle_review.md`](proof_booster_rattle_review.md).

**Trust boundaries:** HMAC key distribution and token issuance are trusted operator controls. Cookies require HTTPS and secure attributes. A nonce SQLite file is local workspace state, not a proven multi-host replay service. The ledger is review-controlled data. Evidence Bus stores pointers/metadata; it does not make artifacts immutable. Browser/API authentication and CSRF remain upstream responsibilities.

| State / flag | Default | Admission effect | Promotion effect |
| --- | --- | --- | --- |
| Mode unset or `shadow` | Yes | Report result, do not block resource creation. | Existing promotion flow; Booster ledger does not block. |
| `BEAST_PROOF_BOOSTER_MODE=enforce` | Explicit opt-in | Missing/invalid/replayed passport returns 401 at guarded creation handlers. | Critical confidence below TESTED, malformed ledger data, and missing evidence references block `SkillTree.promote_candidate`. |
| `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` (also true/yes/on) | Off | Overrides enforce to shadow/nonblocking. | Overrides Booster ledger enforcement only; other governance checks continue. |

## 7. Exact new/modified file tree

**New:**
```text
app/kernel/proof_booster/__init__.py
app/kernel/proof_booster/assumption_ledger.json
app/kernel/proof_booster/history.py
app/kernel/proof_booster/independent_verifier.py
app/kernel/proof_booster/ledger.py
app/kernel/proof_booster/passport.py
app/kernel/proof_booster/trace.py
docs/proof_booster.md
docs/proof_booster_delivery.md
docs/proof_booster_full_code.md
docs/proof_booster_modified.diff
docs/proof_booster_rattle_patch.diff
docs/proof_booster_rattle_review.md
docs/proof_booster_systems_review.md
docs/proof_booster_test_receipts.json
scripts/proof_booster/_runner.py
scripts/proof_booster/apply_patch.py
scripts/proof_booster/canonical_trace_generator.py
scripts/proof_booster/guard.py
scripts/proof_booster/issue_passport.py
scripts/proof_booster/rollback.py
scripts/proof_booster/run_all_tests.py
scripts/proof_booster/smoke.py
scripts/proof_booster/stress.py
scripts/proof_booster/trace_replay_fuzzer.py
scripts/proof_booster/verify_trace_bundle.py
tests/test_proof_booster.py
```

**Modified:**
```text
app/kernel/agents/run_store.py
app/kernel/capability/skill_tree.py
app/routes/agent_runs.py
app/routes/ide_routes/agent_runs.py
app/routes/ide_routes/agent_sessions.py
app/routes/ide_routes/worktrees.py
app/routes/ide_routes/zero_desktop_review.py
```

## 8. Full new code

The complete, unabridged source of all new Python modules, tests, utility scripts (including the shared CLI runner and persisted-trace verifier), ledger JSON, and Booster review documentation is in [`proof_booster_full_code.md`](proof_booster_full_code.md). The listed source paths are authoritative and editable. It includes every complete standalone script; no script body is elided. Exact new code is also present directly at the paths in section 7. The nine-system comparison and explicit remaining holes are in [`proof_booster_systems_review.md`](proof_booster_systems_review.md).

## 9. Precise diffs for modified files

The refreshed [`proof_booster_modified.diff`](proof_booster_modified.diff) is the complete working-tree patch against the current branch base, including every tracked modification and newly added source, test, receipt, and user-facing documentation file; the self-referential generated bundles and historical Rattle snapshot are excluded. It covers the original Booster transplant plus the independent-checker and fail-closed-ledger improvements. `proof_booster_rattle_patch.diff` remains a historical incremental snapshot, not the authoritative current patch.

## 10. Scripts table and complete scripts

All script bodies are included in `proof_booster_full_code.md` under their exact path headings. They are cross-platform Python and use the standard library first. `scripts/proof_booster/_runner.py` contains common receipt and workflow logic.

| Script | Exact invocation | Expected success / failure semantics |
| --- | --- | --- |
| Apply patch | `python3 scripts/proof_booster/apply_patch.py --patch change.patch` | JSON receipt; nonzero on missing patch, failed `git apply --check`, or failed apply. Preflight precedes modification. |
| All repository tests | `python3 scripts/proof_booster/run_all_tests.py` | Executes `python -m pytest -q`; nonzero if pytest missing or suite fails. Current environment: pytest missing. |
| Smoke | `python3 scripts/proof_booster/smoke.py --seed 17` | JSON receipt; nonzero for invalid supplied/generated history. |
| Stress | `python3 scripts/proof_booster/stress.py --seed 2026 --cases 1000 --count 64` | JSON receipt; nonzero on any injected mutation not detected; reports first missed divergence and shrink. |
| Guard | `python3 scripts/proof_booster/guard.py --seed 17` | JSON receipt; nonzero if history invalid or any critical ledger gap blocks promotion. Current checked-in ledger intentionally blocks. |
| Trace replay fuzzer | `python3 scripts/proof_booster/trace_replay_fuzzer.py --events trace.json --seed 17 --cases 1000 --output replay.json` (or `--root PATH --run-id ID`) | Nonzero for invalid baseline or first undetected mutation. Output includes seed, classes, count/head reference, divergence and shrink fields. |
| Canonical trace generator | `python3 scripts/proof_booster/canonical_trace_generator.py --root PATH --run-id ID` (or `--events events.json`) | Reads AgentRunStore SQLite event schema or a JSON array, atomically writes the bundle, invokes the persisted-byte rechecker, then registers Evidence Bus pointer; nonzero on input/recheck/storage errors. |
| Persisted trace verifier | `python3 scripts/proof_booster/verify_trace_bundle.py --events trace-bundle.json` | Reopens an existing trace and checks its envelope hash, event count/order, exact event schema, per-run chains and heads, globally unique event IDs, and digest integrity using a separate implementation from the producer verifier. Nonzero on any mismatch. |
| Rollback | `python3 scripts/proof_booster/rollback.py --root WORKSPACE --backup-dir BACKUP --paths relative/file.py relative/other.py` | Restores only explicit relative paths. Nonzero for missing backups/unsafe paths; backup is operator-created. |
| Passport issuer helper | `BEAST_PASSPORT_HMAC_KEY=<secret-from-secret-store> python3 scripts/proof_booster/issue_passport.py SUBJECT agent_run_create --bind SESSION_ID --ttl 180` | Emits a one-use cookie value; nonzero for absent/short secret or invalid arguments. Never put production secrets into shell history/logs. |

Every execution script receipt carries seed, check counts, pass/fail counts, duration, and exit code. Passport issuer emits issuance metadata rather than a test receipt.

## 11. Ordered integration commands, config/flags, migration, compatibility

1. Back up every file to be changed and retain the branch/worktree state. Do not deploy enforce while critical ledger blockers remain.
2. Provision `BEAST_PASSPORT_HMAC_KEY` from a secrets manager; minimum 32 bytes. Never commit it. Example local-only issuance syntax: `BEAST_PASSPORT_HMAC_KEY='local-test-secret-at-least-32-bytes' python3 scripts/proof_booster/issue_passport.py operator agent_session_create --bind 'My objective'`. For a run, issue a **different** token with audience `agent_run_create --bind SESSION_ID`.
3. Keep `BEAST_PROOF_BOOSTER_MODE=shadow` (or unset). Cookie name is `beast_passport`; use HTTPS and `HttpOnly; Secure; SameSite=Strict`. Session-create binding is `agent_id`, else objective/task/default objective; worktree create binds `agent_id` or objective; run creation binds exact session ID; Zero Review binds its run ID. The token must be sent as a cookie. Shadow is compatible with existing callers but records the failed admission result.
4. Run dedicated tests: `python3 -m unittest discover -s tests -p 'test_proof_booster.py' -v`; compile/import environment checks; smoke/stress; canonical trace; inspect JSON receipts. Run `python3 scripts/proof_booster/run_all_tests.py` in a project environment with its normal dependencies to execute the full pytest suite.
5. Review operational receipts and update the ledger only when evidence exists. The default ledger has `PB-OPS-001=ASSUMED`, `PB-EVENT-001=UNPROVED`, and `PB-EVID-001=UNPROVED`; no manual override flag bypasses these blockers.
6. After external auth/CSRF, secure cookie, secret rotation, replay storage and full suite are validated, opt in using `BEAST_PROOF_BOOSTER_MODE=enforce`. Monitor HTTP 401s, passport reason codes, replay database availability and promotion blocks.
7. Emergency rollback: set `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` or mode to `shadow`. Then restore backed-up modified files with the rollback script and rerun checks. Compatibility migration is additive; event schema is untouched, no database migration is required for existing AgentRuns, and replay nonce DB is created on first cookie use.

## 12. Full tests and expected results

| Test/check | Expected result | Actual result / scope |
| --- | --- | --- |
| Dedicated Booster unittest | 22 pass | **TESTED:** 22/22 pass. Includes history ordering/idempotency, HMAC signature/audience/binding/freshness/replay, fail-closed ledger parsing, promotion-path gate, multi-run canonicalization, independent persisted-artifact tamper/schema checks, mutation replay, and kill switch. |
| Smoke, seed 17 | 2 checks pass | **TESTED:** 2/2 pass. |
| Stress, seed 2026, 1,000 cases, 64 generated events | 1,001 checks pass; 1,000 mutations detected | **TESTED:** 1,001/1,001 pass, 1,000 detected; no missed divergence. This is finite, seeded coverage only. |
| Replay fuzzer, seed 17, 100 cases | 100 mutations detected | **TESTED:** exit 0; 100 detected. |
| Guard, seed 17 | History passes; promotion gate blocks due unresolved critical rules | **TESTED expected block:** exit 1, one check passes and one fails as intended. |
| Canonical trace + Evidence Bus + persisted-byte recheck | Trace emitted atomically, reopened verifier accepts, Evidence Bus pointer written only after successful recheck | **TESTED:** seven-event fixture generated and independently re-opened by a separate verifier process; post-write payload tampering caused verifier exit 1. A second five-event SQLite schema fixture exercised `--root/--run-id`; handcrafted, not a live AgentRun. |
| `compileall` affected files | exit 0 | **TESTED:** exit 0. |
| `git diff --check` | exit 0 | **TESTED:** exit 0. |
| Repository-wide pytest | Depends on installed pytest/dependencies | **NOT RUN:** Python reports `No module named pytest`. |
| FastAPI route construction / HTTP admission E2E | Expected route registration and 401/shadow behavior | **NOT RUN:** FastAPI is absent (`ModuleNotFoundError`); route files compile. |
| Direct live AgentRunStore/evidence package import | Expected with project deps | **NOT RUN:** `structlog` is absent in this environment; generator itself was tested through its SQLite input path. |

Actual captured JSON receipts and subprocess exit codes are in [`proof_booster_test_receipts.json`](proof_booster_test_receipts.json). `PROVED` is not claimed for production security or exhaustiveness. `TESTED` means only the exact scopes above. Ledger entries record `ASSUMED` / `UNPROVED` separately.

## 13. Actual receipts / exit codes / NOT RUN

- Booster unittest: **exit 0**, 22 tests passed.
- Smoke: **exit 0**, 2/2 passed.
- Stress: **exit 0**, seed 2026, 1,000 mutations detected, 1,001/1,001 checks passed.
- Replay fuzzer: **exit 0**, seed 17, 100 mutations detected.
- Canonical trace: **exit 0**, 7-event persisted bundle passed a separate-process recheck before Evidence Bus registration; intentional post-write tampering made the verifier exit 1. SQLite fixture read-path exit 0 with five events.
- Guard: **exit 1 expected**, because three critical ledger entries remain unresolved; this confirms promotion blocking rather than a test crash.
- Repository-wide pytest: **NOT RUN**, wrapper exit 1 due missing pytest module; no pytest test count was produced.
- FastAPI route E2E: **NOT RUN** due missing FastAPI. `structlog` also absent for imports through existing BEAST AgentRun/Evidence packages.
- Source compile and diff check: **exit 0** each.

See the receipt artifact for the verbatim JSON, command strings, stdout/stderr and recorded actual exits. There are no fabricated receipts or inferred full-suite outcomes.

## 14. Rollback procedure / script

1. Set `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` immediately (or mode to `shadow`).
2. Restore only modified files from a known-good external backup; example: `python3 scripts/proof_booster/rollback.py --root /path/to/workspace --backup-dir /path/to/backup --paths app/kernel/agents/run_store.py app/kernel/capability/skill_tree.py app/routes/agent_runs.py app/routes/ide_routes/agent_runs.py app/routes/ide_routes/agent_sessions.py app/routes/ide_routes/worktrees.py app/routes/ide_routes/zero_desktop_review.py`.
3. Verify `git diff --check`, inspect `git status`, and run relevant checks before re-enabling traffic. The rollback script deliberately does not guess backups, delete evidence, or restore unlisted files. Its complete implementation is included in the full-code bundle.

## 15. Hostile remaining-holes assessment

- **Issuer trust is absent:** HMAC validates possession, not who issued the passport. Protect issuance behind actual operator authentication/authorization. No route issues tokens automatically.
- **CSRF/upstream auth are not solved:** secure cookie attributes reduce exposure but are not a complete origin/CSRF policy. Existing API auth must remain authoritative.
- **Replay storage boundary:** local SQLite atomic uniqueness is tested on one database; shared filesystem semantics, multi-process/host locking, failover, backup/restore, and clock skew are not proven. Enforce must fail closed on DB errors (it currently does, by returning invalid admission).
- **History coverage is incomplete:** only AgentRun `verify_chain` and explicit trace tools consume the new checker. It does not hook every Sensorium, SourcePlan, or Evidence Bus writer. `OrderedHistory` idempotency is process-local and cannot substitute for durable exactly-once writes. Tail omission requires an externally trusted expected head/count; the fuzzer only pins these for a campaign.
- **Fuzzer limits:** five deterministic mutation classes and finite seeds do not establish invariant completeness, concurrency safety, parser robustness, or event semantic correctness. Shrinking is greedy and only runs after an undetected mutation.
- **Evidence Bus is an index, not immutability:** artifact hashes and pointers can be altered by workspace operators; no signing, append-only store, or external verifier was added.
- **Ledger governance:** JSON edits are not signed. Reviewers could downgrade a rule without independent governance. The checked-in critical blockers intentionally prevent enforce-mode promotion until evidence review. Parsing now fails closed on malformed/unknown values but does not validate whether a TESTED/PROVED claim is true.
- **Lifecycle transition graph:** `app/kernel/agents/run_state.py` currently permits any transition between nonterminal states. Tightening it without a complete inventory/model of planner, direct-coder, resume, cancellation, and recovery paths could break legitimate flows; this task does not enforce a strict graph. Model it before narrowing.
- **Verifier independence:** persisted trace verification has a different implementation from trace generation, but shares the same Python process ecosystem, canonical JSON conventions, and unsigned hash format. It reduces correlated implementation errors but is not an independently verified kernel.
- **HTTP route integration:** syntax compiled, but no ASGI tests ran because FastAPI is unavailable. Client cookie flows and 401 handling need a full dependency environment and browser/security review before enforce.
- **All-repository regression risk:** pytest unavailable; the repository suite remains outstanding. No claim that the new route parameters preserve every external integration.
- **No transport spike:** Rattle, SCTP, and AnTT were not added; there is no measured need to justify a BEAST worker sidecar.

## 16. Before/after score per dimension; UNSETTLED

Scores are task-scope implementation coverage on a 0–5 engineering-readiness scale, **not probability of security** and not a proof. Baseline `0` means the requested Booster-specific mechanism was absent at task start; it does not discount existing BEAST hash chains, policy gates, or evidence code.

| Dimension | Before | After | Evidence / qualification |
| --- | ---: | ---: | --- |
| Ordered-history / idempotency assurance | 0 | 3 | Verifier integrated with AgentRun `verify_chain`, generated-history tests pass; process-local idempotency and broad producer coverage remain open. |
| Passport cookie admission | 0 | 3 | HMAC, audience/binding, expiry, one-use SQLite nonce, shadow/enforce/kill; route E2E and issuer trust unverified. |
| Deterministic trace replay | 0 | 3 | Seeded harness detected 1,000/1,000 mutations; finite model and live AgentRun source path not run against real runtime data. |
| Ledger / promotion control | 0 | 3 | Actual SkillTree promotion gate tested; evidence for remaining critical assumptions is absent by design. |
| Existing-system transplant / compatibility | 0 | 2 | Additive transplant at real mutating/allocating sites and no schema migration; full integration suite not run. |
| Operational readiness / rollback | 0 | 3 | Scripts, JSON receipts, shadow default, kill switch, explicit rollback are present; secure shared deployment operations are not validated. |

**UNSETTLED before enforce:** full pytest suite; FastAPI ASGI tests; real-browser secure-cookie/CSRF integration; key issuance and rotation; multi-host nonce-store strategy; end-to-end real AgentRun trace generation in a fully installed environment; coverage of every BEAST event producer; Evidence Bus immutability/authenticity; critical ledger evidence and independent review; stress/concurrency testing of durable event appends.

```

## `docs/proof_booster_systems_review.md`

```markdown
# BEAST weakness review against nine verification systems

Research scope: repository snapshots below were shallow-cloned and inspected during this task. The patterns are engineering references, not dependencies and not claims that BEAST itself is formally verified.

| System | Upstream idea inspected | Concrete BEAST weakness / applicability | Decision in this branch |
|---|---|---|---|
| Verus (`verus-lang/verus`, `5012ae9517d58b96d9501f62a9716379e73c9e8f`) | Preconditions, postconditions, loop invariants/decreases, state-machine transition invariants. | BEAST has durable run states, but `app/kernel/agents/run_state.py` currently allows every nonterminal state to transition to every state. Broad runtime call sites make tightening the graph risky without an inventory/model test. | Adopt the *invariant-first* discipline in the bounded trace verifier and confidence ledger. Do not change the runtime transition graph in this patch; retain as a named gap pending call-site migration. |
| RISC Zero (`risc0/risc0`, `31f6d18c3aac6032f2d1730f9886af3c2724ad6d`) | Host/guest boundary, image-ID-bound receipt verification, committed journal, explicit dev-mode caveats. | Current BEAST trace hashes are unsigned and there is no separately trusted verifier key or immutable anchor; a writer who can rewrite the bundle can recompute SHA-256. | Keep serialized receipt verification separate from generation and fail before Evidence Bus registration. Do not claim authenticity or zero-knowledge/proof receipt semantics. Signing and external anchoring remain gaps. |
| Lean 4 (`leanprover/lean4`, `952a7c95d34eb3f585da0b1c14c5d4c34e6d5e9a`) | Kernel checks declarations; bypass flags such as `debug.skipKernelTC` compromise the trust boundary. | BEAST had producer and persisted-artifact checks routed through the same implementation, making correlated verifier bugs more likely. | Add a separately implemented, standard-library checker in `app/kernel/proof_booster/independent_verifier.py`; the persisted verifier CLI uses it. It is implementation diversity, not an independent formal kernel. |
| Rocq (`rocq-prover/rocq`, `9d4a737ab0f26370eaa5fa2cac30464c0932f686`) | Typed proof terms/refinement are checked at a small trusted boundary; holes are explicit, not silently accepted. | Ledger parsing skipped non-object rules and treated any confidence other than ASSUMED/UNPROVED as effectively clear. Missing/unknown metadata could therefore weaken a gate. | Make malformed, duplicate, empty, and unknown-confidence ledger data block closed in `ledger.py::evaluate_promotion`; tests explicitly cover those cases. TESTED does not mean PROVED. |
| CompCert (`AbsInt/CompCert`, `a7ede204784011564b364e0562e708eb8d4a6ce5`) | Semantics are explicit and transformations are justified against those semantics. | An event hash chain needs a precise authenticated field set; accepted extension fields were not part of the event digest and could be semantically ambiguous. | Independent verifier requires the exact serialized event field set and validates sequence, global event ID uniqueness, run heads, order, count, event digests, and envelope digest. No compiler-correctness claim is made. |
| Dafny (`dafny-lang/dafny`, `44eac13fca9ae75e099c8580739ec3de4ce5234d`) | Contracts, loop invariants, termination and frame/read-write conditions. | `evaluate_promotion` relied on truthiness/coercion (`bool(rule["critical"])`) and a partial confidence denylist; malformed policy input had no explicit postcondition-like contract. | Validate rule IDs, strict boolean critical flags, confidence vocabulary, unique IDs, and non-empty rules; produce errors and blockers in the decision object. Regression tests validate the fail-closed contract. |
| LeanDojo (`lean-dojo/LeanDojo`, `7a9f600b250a89a62e991c05ffe81ba033018e6e`) | Structured proof-state interaction, bounded timeouts, trace/cache tooling, and documented limits. This checkout's README marks the version deprecated in favor of v2. | BEAST's trace workflow needs reproducible artifacts and clear failure receipts, but a heavyweight interactive theorem-proving bridge is not justified for current event invariants. | Retain deterministic, bounded mutation/recheck scripts and auditable JSON errors; do not integrate deprecated LeanDojo or claim generated proof search. |
| Z3 (`Z3Prover/z3`, `b79f20fc61d045371c3130208c5599d36b771be7`) | SMT solving and broad CI; useful for arithmetic/constraint-heavy models. | The immediate defects are concrete schema, fail-open parsing, and trust-boundary flaws; a solver would add dependency/operational complexity without closing signature or storage gaps. | No Z3 dependency. Encode the bounded invariants directly in stdlib Python and test valid/invalid cases. Future use requires a solver-backed formalization with independent checking, not solver output treated as proof. |
| TLA+ (`tlaplus/tlaplus`, `7c00e6c4f31e587b17fdd8a9a619ddd150d2bd6e`) | Explicit initial/action/invariant models; TLC checks invariants and deadlocks over finite state spaces. | BEAST's permissive lifecycle transition graph is a real risk, and the runtime has many direct transition callers. A correct strict graph requires modeling recovery/resume/cancellation before enforcement. | Do not narrow production transitions in this scoped patch. The gap is explicitly retained below; next work should model lifecycle actions and exhaustively check transitions before migrating callers. |

## Implemented improvements and exact regressions

1. **Persisted trace trust-boundary split** — `scripts/proof_booster/_runner.py` routes `verify-bundle` to `app/kernel/proof_booster/independent_verifier.py`, not `trace.verify_canonical_trace`. This checks event ordering/count, exact event schema, per-run chain and head, global IDs, event digests, and bundle digest. Regression coverage: `test_loophole_09_trace_artifact_tampering_is_rejected`, `test_independent_bundle_verifier_rejects_recomputed_duplicate_id`, `test_independent_bundle_verifier_rejects_unhashed_event_extensions`, `test_independent_bundle_verifier_rejects_boolean_count_and_sequence`.
2. **Fail-closed policy ledger** — `app/kernel/proof_booster/ledger.py::evaluate_promotion` now rejects malformed/empty ledgers, malformed rules, duplicate IDs, non-boolean criticality, unknown confidence values, and missing evidence references for TESTED/PROVED claims; critical confidence must be TESTED or PROVED. Regressions: `test_ledger_fails_closed_on_unknown_confidence_and_malformed_rules`, `test_ledger_blocks_critical_assumed_and_unproved`, plus the enforcement-path test.

## Remaining Holes (explicitly not closed)

- The independent checker and producer still share the same format specification and runtime language. It is not an independently verified kernel, cryptographic signature, or proof system.
- SHA-256 digests are unsigned. A principal able to rewrite the trace can recompute hashes and heads; use a signature/immutable anchor to protect against that attacker.
- A green TESTED confidence is evidence that a named test ran, not a machine-checked theorem. No proof status is inferred from tests.
- The lifecycle graph in `run_state.py` remains deliberately permissive; no strict transition enforcement is added. Model and migrate all production callers first.
- BEAST's event producer coverage, exactly-once durability, concurrent ordering, Evidence Bus cross-process integrity, route E2E behavior, and full repository suite remain open. The full pytest suite was not run where pytest/dependencies are absent.
- No Verus, RISC Zero, Lean, Rocq, CompCert, Dafny, LeanDojo, Z3, TLA+, Rattle, SCTP, or AnTT runtime dependency was introduced.

```

## `docs/proof_booster_rattle_review.md`

```markdown
# Rattle review and selected BEAST adaptations

## Source inspected

Reviewed `anthropics/rattle` at commit `3237c1496bb7566637d2bacf51c67d8c984d4e56` (shallow clone, GitHub `main` at inspection). This is Rattle the formally verified Rust-dialect compiler and proof toolchain—not a BEAST agent runtime or transport library. No Rattle, AnTT, SCTP, or Rattle source code was copied into BEAST or made a runtime/build dependency.

Files most relevant to this transplant:

- `rattle/bootstrap/recheck/README.md`: Rattle rechecks a verdict with AnTT and then compiles the proved MIR; documents `KERNEL=both`, fresh checkout/sandbox boundaries, and the fact that a checker can otherwise share risk with the producer.
- `rattle/tests/programs/README.md` (trusted-base section): theorem artifacts bind source/spec/interface inputs; stale artifacts are refused when those inputs change; checksums catch damage but explicitly do not prevent forgery.
- `rattle/docs/THREAT_MODEL.md` and `rattle/docs/THREAT_MODEL_DETAILS.md`: separate claims, specifications, trusted components, and known gaps instead of treating a successful verifier exit as universal proof.
- `rattle/tools/tracer/README.md`: exports trace data for inspection but warns that an instrumented executable is outside the theorem. This supported keeping BEAST trace tooling explicitly evidentiary rather than calling the traces a proof of runtime correctness.

## What is now adapted in BEAST

1. **Recheck generated proof artifacts after persistence.** `scripts/proof_booster/canonical_trace_generator.py` writes the canonical trace atomically, starts `scripts/proof_booster/verify_trace_bundle.py` as a separate process to reopen and validate the bytes from disk, and registers the Evidence Bus pointer only after that check succeeds. The verifier is a distinct stdlib-only implementation that checks the outer digest, event count, exact event schema, canonical ordering, each run's ordered event hashes, globally unique event IDs, and the head map. This reduces reliance on the serializer/producer's in-memory object and catches on-disk mutation or partial writes.
2. **Bind evidence to what was checked.** The trace envelope records `event_count`, a per-run `history_heads` map, and `trace_hash`; the Evidence Bus pointer carries the same digest and `rechecked` status. Multi-run traces validate each run independently. This is analogous to Rattle's freshness/content-binding discipline, adapted to BEAST event artifacts rather than theorem caches.
3. **Keep claims scoped.** The assumption/coverage ledger continues to label critical gaps ASSUMED or UNPROVED, and `SkillTree.promote_candidate` blocks them in enforce mode. The docs explicitly say what the checker did not establish.

## Important non-equivalence / remaining limitation

Rattle's recheck path has a separately implemented proof kernel (AnTT) checking formal proof terms against a theorem. BEAST's persisted-trace verifier is a separately implemented second checker and process, but shares the trace format/hash convention, Python runtime and deployment trust domain; it is **not** an independently verified formal kernel or proof that the agent's actions were correct. The SHA-256 envelope detects accidental or partial-write changes only if the trusted hash reference is not rewritten; it is not signed or authenticated. An attacker able to rewrite both the trace and Evidence Bus index can recompute hashes. The ledger and producer remain in the trust boundary. The added feature therefore improves reproducibility, artifact integrity checks, and auditability, but should not be described as Rattle-grade formal verification.

Rattle's tracer also has detailed performance/timeline reporting. That is useful for its multithreaded compiler, but BEAST does not yet have measured BEAST-to-BEAST worker traffic or an instrumentation need that justifies importing Rattle's toolchain or a transport sidecar. No Rattle-SCTP spike was added.

```

## `docs/proof_booster_test_receipts.json`

```json
{
  "note": "Receipts include the refreshed 22-test run, standalone persisted-verifier acceptance/rejection, and generator-to-independent-recheck-to-Evidence-Bus integration. The persisted verifier loads only independent_verifier.py (not the trace producer module). Repository-wide pytest remains NOT RUN because pytest is unavailable.",
  "runs": [
    {
      "actual_exit_code": 0,
      "command": [
        "/usr/bin/python3",
        "scripts/proof_booster/smoke.py",
        "--seed",
        "17"
      ],
      "expected_exit_code": 0,
      "expected_outcome_met": true,
      "name": "smoke",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "counts": {
          "checks": 2,
          "failed": 0,
          "passed": 2
        },
        "deterministic": true,
        "duration_seconds": 0.001365,
        "exit_code": 0,
        "history": {
          "errors": [],
          "events_checked": 20,
          "history_heads": {
            "synthetic": "sha256:6760de70177012589c24bedf9a183143d1ca9341e080412a8d923a7278d01472"
          },
          "ok": true
        },
        "ok": true,
        "seed": 17
      },
      "stderr": "",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"counts\": {\n    \"checks\": 2,\n    \"failed\": 0,\n    \"passed\": 2\n  },\n  \"deterministic\": true,\n  \"duration_seconds\": 0.001365,\n  \"exit_code\": 0,\n  \"history\": {\n    \"errors\": [],\n    \"events_checked\": 20,\n    \"history_heads\": {\n      \"synthetic\": \"sha256:6760de70177012589c24bedf9a183143d1ca9341e080412a8d923a7278d01472\"\n    },\n    \"ok\": true\n  },\n  \"ok\": true,\n  \"seed\": 17\n}\n"
    },
    {
      "actual_exit_code": 0,
      "command": [
        "/usr/bin/python3",
        "scripts/proof_booster/stress.py",
        "--seed",
        "2026",
        "--cases",
        "1000",
        "--count",
        "64"
      ],
      "expected_exit_code": 0,
      "expected_outcome_met": true,
      "name": "stress",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "counts": {
          "checks": 1001,
          "failed": 0,
          "passed": 1001
        },
        "duration_seconds": 0.850482,
        "exit_code": 0,
        "fuzzer": {
          "baseline": {
            "errors": [],
            "events_checked": 64,
            "history_heads": {
              "synthetic": "sha256:02c6bc26a63749710190f96ab90a48f34e689b4c111f37ce15e6171885d0b820"
            },
            "ok": true
          },
          "cases": 1000,
          "detected": 1000,
          "first_divergence": null,
          "mutations": [
            "swap",
            "drop",
            "payload",
            "previous_hash",
            "event_hash"
          ],
          "ok": true,
          "reference_event_count": 64,
          "reference_history_heads": {
            "synthetic": "sha256:02c6bc26a63749710190f96ab90a48f34e689b4c111f37ce15e6171885d0b820"
          },
          "seed": 2026,
          "shrunk": false
        },
        "history": {
          "errors": [],
          "events_checked": 64,
          "history_heads": {
            "synthetic": "sha256:02c6bc26a63749710190f96ab90a48f34e689b4c111f37ce15e6171885d0b820"
          },
          "ok": true
        },
        "ok": true,
        "seed": 2026
      },
      "stderr": "",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"counts\": {\n    \"checks\": 1001,\n    \"failed\": 0,\n    \"passed\": 1001\n  },\n  \"duration_seconds\": 0.850482,\n  \"exit_code\": 0,\n  \"fuzzer\": {\n    \"baseline\": {\n      \"errors\": [],\n      \"events_checked\": 64,\n      \"history_heads\": {\n        \"synthetic\": \"sha256:02c6bc26a63749710190f96ab90a48f34e689b4c111f37ce15e6171885d0b820\"\n      },\n      \"ok\": true\n    },\n    \"cases\": 1000,\n    \"detected\": 1000,\n    \"first_divergence\": null,\n    \"mutations\": [\n      \"swap\",\n      \"drop\",\n      \"payload\",\n      \"previous_hash\",\n      \"event_hash\"\n    ],\n    \"ok\": true,\n    \"reference_event_count\": 64,\n    \"reference_history_heads\": {\n      \"synthetic\": \"sha256:02c6bc26a63749710190f96ab90a48f34e689b4c111f37ce15e6171885d0b820\"\n    },\n    \"seed\": 2026,\n    \"shrunk\": false\n  },\n  \"history\": {\n    \"errors\": [],\n    \"events_checked\": 64,\n    \"history_heads\": {\n      \"synthetic\": \"sha256:02c6bc26a63749710190f96ab90a48f34e689b4c111f37ce15e6171885d0b820\"\n    },\n    \"ok\": true\n  },\n  \"ok\": true,\n  \"seed\": 2026\n}\n"
    },
    {
      "actual_exit_code": 1,
      "command": [
        "/usr/bin/python3",
        "scripts/proof_booster/run_all_tests.py"
      ],
      "expected_exit_code": 1,
      "expected_outcome_met": true,
      "name": "repository_all_tests",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "command": [
          "/usr/bin/python3",
          "-m",
          "pytest",
          "-q"
        ],
        "counts": {
          "checks": 0,
          "failed": 1,
          "passed": 0
        },
        "duration_seconds": 0.015173,
        "exit_code": 1,
        "ok": false,
        "pytest_counts": {},
        "pytest_exit_code": 1,
        "seed": 17,
        "stderr": "/usr/bin/python3: No module named pytest\n",
        "stdout": ""
      },
      "stderr": "/usr/bin/python3: No module named pytest\n",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"command\": [\n    \"/usr/bin/python3\",\n    \"-m\",\n    \"pytest\",\n    \"-q\"\n  ],\n  \"counts\": {\n    \"checks\": 0,\n    \"failed\": 1,\n    \"passed\": 0\n  },\n  \"duration_seconds\": 0.015173,\n  \"exit_code\": 1,\n  \"ok\": false,\n  \"pytest_counts\": {},\n  \"pytest_exit_code\": 1,\n  \"seed\": 17,\n  \"stderr\": \"/usr/bin/python3: No module named pytest\\n\",\n  \"stdout\": \"\"\n}\n"
    },
    {
      "actual_exit_code": 0,
      "command": [
        "/usr/bin/python3",
        "scripts/proof_booster/trace_replay_fuzzer.py",
        "--seed",
        "17",
        "--cases",
        "100"
      ],
      "expected_exit_code": 0,
      "expected_outcome_met": true,
      "name": "trace_replay_fuzzer",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "counts": {
          "checks": 100,
          "failed": 0,
          "passed": 100
        },
        "duration_seconds": 0.026979,
        "exit_code": 0,
        "fuzzer": {
          "baseline": {
            "errors": [],
            "events_checked": 20,
            "history_heads": {
              "synthetic": "sha256:6760de70177012589c24bedf9a183143d1ca9341e080412a8d923a7278d01472"
            },
            "ok": true
          },
          "cases": 100,
          "detected": 100,
          "first_divergence": null,
          "mutations": [
            "swap",
            "drop",
            "payload",
            "previous_hash",
            "event_hash"
          ],
          "ok": true,
          "reference_event_count": 20,
          "reference_history_heads": {
            "synthetic": "sha256:6760de70177012589c24bedf9a183143d1ca9341e080412a8d923a7278d01472"
          },
          "seed": 17,
          "shrunk": false
        },
        "ok": true,
        "output": "",
        "seed": 17
      },
      "stderr": "",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"counts\": {\n    \"checks\": 100,\n    \"failed\": 0,\n    \"passed\": 100\n  },\n  \"duration_seconds\": 0.026979,\n  \"exit_code\": 0,\n  \"fuzzer\": {\n    \"baseline\": {\n      \"errors\": [],\n      \"events_checked\": 20,\n      \"history_heads\": {\n        \"synthetic\": \"sha256:6760de70177012589c24bedf9a183143d1ca9341e080412a8d923a7278d01472\"\n      },\n      \"ok\": true\n    },\n    \"cases\": 100,\n    \"detected\": 100,\n    \"first_divergence\": null,\n    \"mutations\": [\n      \"swap\",\n      \"drop\",\n      \"payload\",\n      \"previous_hash\",\n      \"event_hash\"\n    ],\n    \"ok\": true,\n    \"reference_event_count\": 20,\n    \"reference_history_heads\": {\n      \"synthetic\": \"sha256:6760de70177012589c24bedf9a183143d1ca9341e080412a8d923a7278d01472\"\n    },\n    \"seed\": 17,\n    \"shrunk\": false\n  },\n  \"ok\": true,\n  \"output\": \"\",\n  \"seed\": 17\n}\n"
    },
    {
      "actual_exit_code": 0,
      "command": [
        "/usr/bin/python3",
        "scripts/proof_booster/canonical_trace_generator.py",
        "--root",
        "/tmp/tmppf16f8c7/workspace",
        "--events",
        "/tmp/tmppf16f8c7/events.json",
        "--output",
        "/tmp/tmppf16f8c7/trace.json"
      ],
      "evidence_bus_index_created": true,
      "expected_exit_code": 0,
      "expected_outcome_met": true,
      "name": "canonical_trace_generator",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "counts": {
          "checks": 8,
          "failed": 0,
          "passed": 8
        },
        "duration_seconds": 0.048728,
        "evidence_bus_receipt": {
          "artifact_hash": "sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def",
          "artifact_path": "/tmp/tmppf16f8c7/trace.json",
          "artifact_type": "beast_proof_canonical_trace",
          "beast_object_type": "beast_evidence_bus_receipt",
          "created_at": 1797845752,
          "first_seen": 1797845752,
          "metadata": {
            "event_count": 7,
            "rechecked": true,
            "trace_hash": "sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def"
          },
          "receipt_id": "evb_9f81b873e8e7230ab4",
          "relationships": {},
          "source": "proof_booster",
          "status": "canonicalized",
          "summary": "Canonical event trace with 7 event(s)",
          "task_id": "provided-events",
          "updated_at": 1797845752,
          "version": "1.0",
          "workspace_root": "/tmp/tmppf16f8c7/workspace"
        },
        "exit_code": 0,
        "ok": true,
        "output": "/tmp/tmppf16f8c7/trace.json",
        "recheck_receipt": {
          "beast_object_type": "proof_booster_script_receipt",
          "counts": {
            "checks": 11,
            "failed": 0,
            "passed": 11
          },
          "duration_seconds": 0.000462,
          "exit_code": 0,
          "ok": true,
          "output": "",
          "seed": 17,
          "source": "/tmp/tmppf16f8c7/trace.json",
          "verification": {
            "errors": [],
            "event_count": 7,
            "history_heads": {
              "synthetic": "sha256:d59e08b097c65c6e75459213d747a98df85ebf572dbc1251e73456635bc278f8"
            },
            "ok": true,
            "trace_hash": "sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def"
          }
        },
        "seed": 17,
        "trace_hash": "sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def"
      },
      "stderr": "",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"counts\": {\n    \"checks\": 8,\n    \"failed\": 0,\n    \"passed\": 8\n  },\n  \"duration_seconds\": 0.048728,\n  \"evidence_bus_receipt\": {\n    \"artifact_hash\": \"sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def\",\n    \"artifact_path\": \"/tmp/tmppf16f8c7/trace.json\",\n    \"artifact_type\": \"beast_proof_canonical_trace\",\n    \"beast_object_type\": \"beast_evidence_bus_receipt\",\n    \"created_at\": 1797845752,\n    \"first_seen\": 1797845752,\n    \"metadata\": {\n      \"event_count\": 7,\n      \"rechecked\": true,\n      \"trace_hash\": \"sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def\"\n    },\n    \"receipt_id\": \"evb_9f81b873e8e7230ab4\",\n    \"relationships\": {},\n    \"source\": \"proof_booster\",\n    \"status\": \"canonicalized\",\n    \"summary\": \"Canonical event trace with 7 event(s)\",\n    \"task_id\": \"provided-events\",\n    \"updated_at\": 1797845752,\n    \"version\": \"1.0\",\n    \"workspace_root\": \"/tmp/tmppf16f8c7/workspace\"\n  },\n  \"exit_code\": 0,\n  \"ok\": true,\n  \"output\": \"/tmp/tmppf16f8c7/trace.json\",\n  \"recheck_receipt\": {\n    \"beast_object_type\": \"proof_booster_script_receipt\",\n    \"counts\": {\n      \"checks\": 11,\n      \"failed\": 0,\n      \"passed\": 11\n    },\n    \"duration_seconds\": 0.000462,\n    \"exit_code\": 0,\n    \"ok\": true,\n    \"output\": \"\",\n    \"seed\": 17,\n    \"source\": \"/tmp/tmppf16f8c7/trace.json\",\n    \"verification\": {\n      \"errors\": [],\n      \"event_count\": 7,\n      \"history_heads\": {\n        \"synthetic\": \"sha256:d59e08b097c65c6e75459213d747a98df85ebf572dbc1251e73456635bc278f8\"\n      },\n      \"ok\": true,\n      \"trace_hash\": \"sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def\"\n    }\n  },\n  \"seed\": 17,\n  \"trace_hash\": \"sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def\"\n}\n",
      "trace_file_created": true
    },
    {
      "actual_exit_code": 0,
      "command": [
        "/usr/bin/python3",
        "scripts/proof_booster/verify_trace_bundle.py",
        "--events",
        "/tmp/tmppf16f8c7/trace.json"
      ],
      "expected_exit_code": 0,
      "expected_outcome_met": true,
      "name": "persisted_trace_verifier",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "counts": {
          "checks": 11,
          "failed": 0,
          "passed": 11
        },
        "duration_seconds": 0.000426,
        "exit_code": 0,
        "ok": true,
        "output": "",
        "seed": 17,
        "source": "/tmp/tmppf16f8c7/trace.json",
        "verification": {
          "errors": [],
          "event_count": 7,
          "history_heads": {
            "synthetic": "sha256:d59e08b097c65c6e75459213d747a98df85ebf572dbc1251e73456635bc278f8"
          },
          "ok": true,
          "trace_hash": "sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def"
        }
      },
      "stderr": "",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"counts\": {\n    \"checks\": 11,\n    \"failed\": 0,\n    \"passed\": 11\n  },\n  \"duration_seconds\": 0.000426,\n  \"exit_code\": 0,\n  \"ok\": true,\n  \"output\": \"\",\n  \"seed\": 17,\n  \"source\": \"/tmp/tmppf16f8c7/trace.json\",\n  \"verification\": {\n    \"errors\": [],\n    \"event_count\": 7,\n    \"history_heads\": {\n      \"synthetic\": \"sha256:d59e08b097c65c6e75459213d747a98df85ebf572dbc1251e73456635bc278f8\"\n    },\n    \"ok\": true,\n    \"trace_hash\": \"sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def\"\n  }\n}\n"
    },
    {
      "actual_exit_code": 1,
      "command": [
        "/usr/bin/python3",
        "scripts/proof_booster/verify_trace_bundle.py",
        "--events",
        "/tmp/tmppf16f8c7/trace.json"
      ],
      "expected_exit_code": 1,
      "expected_outcome_met": true,
      "name": "persisted_trace_tamper_rejection",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "counts": {
          "checks": 11,
          "failed": 1,
          "passed": 10
        },
        "duration_seconds": 0.000468,
        "exit_code": 1,
        "ok": false,
        "output": "",
        "seed": 17,
        "source": "/tmp/tmppf16f8c7/trace.json",
        "verification": {
          "errors": [
            {
              "index": 0,
              "reason": "event_hash_mismatch",
              "run_id": "synthetic",
              "sequence": 1
            },
            {
              "actual": "sha256:15db4d4732dd42bd8bd684c1b022bf2be7ade41189246cce389892c59ab9ed51",
              "expected": "sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def",
              "reason": "trace_hash_mismatch"
            }
          ],
          "event_count": 7,
          "history_heads": {
            "synthetic": "sha256:d59e08b097c65c6e75459213d747a98df85ebf572dbc1251e73456635bc278f8"
          },
          "ok": false,
          "trace_hash": "sha256:15db4d4732dd42bd8bd684c1b022bf2be7ade41189246cce389892c59ab9ed51"
        }
      },
      "stderr": "",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"counts\": {\n    \"checks\": 11,\n    \"failed\": 1,\n    \"passed\": 10\n  },\n  \"duration_seconds\": 0.000468,\n  \"exit_code\": 1,\n  \"ok\": false,\n  \"output\": \"\",\n  \"seed\": 17,\n  \"source\": \"/tmp/tmppf16f8c7/trace.json\",\n  \"verification\": {\n    \"errors\": [\n      {\n        \"index\": 0,\n        \"reason\": \"event_hash_mismatch\",\n        \"run_id\": \"synthetic\",\n        \"sequence\": 1\n      },\n      {\n        \"actual\": \"sha256:15db4d4732dd42bd8bd684c1b022bf2be7ade41189246cce389892c59ab9ed51\",\n        \"expected\": \"sha256:ea2e7691947fc56aa143e1142085e1abaa5ffc3f2a0889142894c249d2d24def\",\n        \"reason\": \"trace_hash_mismatch\"\n      }\n    ],\n    \"event_count\": 7,\n    \"history_heads\": {\n      \"synthetic\": \"sha256:d59e08b097c65c6e75459213d747a98df85ebf572dbc1251e73456635bc278f8\"\n    },\n    \"ok\": false,\n    \"trace_hash\": \"sha256:15db4d4732dd42bd8bd684c1b022bf2be7ade41189246cce389892c59ab9ed51\"\n  }\n}\n"
    },
    {
      "actual_exit_code": 0,
      "command": [
        "python3",
        "scripts/proof_booster/verify_trace_bundle.py",
        "--events",
        "/tmp/beast-proof-booster-independent.json"
      ],
      "expected_exit_code": 0,
      "expected_outcome_met": true,
      "name": "independent_persisted_verifier_valid_bundle",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "counts": {
          "checks": 5,
          "failed": 0,
          "passed": 5
        },
        "duration_seconds": 0.000222,
        "exit_code": 0,
        "ok": true,
        "output": "",
        "seed": 17,
        "source": "/tmp/beast-proof-booster-independent.json",
        "verification": {
          "errors": [],
          "events_checked": 1,
          "history_heads": {
            "receipt": "sha256:99166c8b074617ddf3de9e66db5456bbc55d405f402121c2bc6f769074b26ce2"
          },
          "ok": true,
          "trace_hash": "sha256:d380a95ef7e996010945d3dded749dd01bab0515832a79fb30f7898eb7800d2d"
        }
      },
      "stderr": "",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"counts\": {\n    \"checks\": 5,\n    \"failed\": 0,\n    \"passed\": 5\n  },\n  \"duration_seconds\": 0.000222,\n  \"exit_code\": 0,\n  \"ok\": true,\n  \"output\": \"\",\n  \"seed\": 17,\n  \"source\": \"/tmp/beast-proof-booster-independent.json\",\n  \"verification\": {\n    \"errors\": [],\n    \"events_checked\": 1,\n    \"history_heads\": {\n      \"receipt\": \"sha256:99166c8b074617ddf3de9e66db5456bbc55d405f402121c2bc6f769074b26ce2\"\n    },\n    \"ok\": true,\n    \"trace_hash\": \"sha256:d380a95ef7e996010945d3dded749dd01bab0515832a79fb30f7898eb7800d2d\"\n  }\n}\n"
    },
    {
      "actual_exit_code": 1,
      "command": [
        "python3",
        "scripts/proof_booster/verify_trace_bundle.py",
        "--events",
        "/tmp/beast-proof-booster-independent.json"
      ],
      "expected_exit_code": 1,
      "expected_outcome_met": true,
      "name": "independent_persisted_verifier_tamper_rejection",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "counts": {
          "checks": 5,
          "failed": 1,
          "passed": 4
        },
        "duration_seconds": 0.000189,
        "exit_code": 1,
        "ok": false,
        "output": "",
        "seed": 17,
        "source": "/tmp/beast-proof-booster-independent.json",
        "verification": {
          "errors": [
            {
              "reason": "event_digest_mismatch",
              "run_id": "receipt",
              "sequence": 1
            },
            {
              "actual": "sha256:76887b2eb60a4812e4c174899723573d84f720883be9bdc24710dbfc9b248189",
              "reason": "envelope_digest_mismatch",
              "recorded": "sha256:d380a95ef7e996010945d3dded749dd01bab0515832a79fb30f7898eb7800d2d"
            }
          ],
          "events_checked": 1,
          "history_heads": {
            "receipt": "sha256:99166c8b074617ddf3de9e66db5456bbc55d405f402121c2bc6f769074b26ce2"
          },
          "ok": false,
          "trace_hash": "sha256:76887b2eb60a4812e4c174899723573d84f720883be9bdc24710dbfc9b248189"
        }
      },
      "stderr": "",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"counts\": {\n    \"checks\": 5,\n    \"failed\": 1,\n    \"passed\": 4\n  },\n  \"duration_seconds\": 0.000189,\n  \"exit_code\": 1,\n  \"ok\": false,\n  \"output\": \"\",\n  \"seed\": 17,\n  \"source\": \"/tmp/beast-proof-booster-independent.json\",\n  \"verification\": {\n    \"errors\": [\n      {\n        \"reason\": \"event_digest_mismatch\",\n        \"run_id\": \"receipt\",\n        \"sequence\": 1\n      },\n      {\n        \"actual\": \"sha256:76887b2eb60a4812e4c174899723573d84f720883be9bdc24710dbfc9b248189\",\n        \"reason\": \"envelope_digest_mismatch\",\n        \"recorded\": \"sha256:d380a95ef7e996010945d3dded749dd01bab0515832a79fb30f7898eb7800d2d\"\n      }\n    ],\n    \"events_checked\": 1,\n    \"history_heads\": {\n      \"receipt\": \"sha256:99166c8b074617ddf3de9e66db5456bbc55d405f402121c2bc6f769074b26ce2\"\n    },\n    \"ok\": false,\n    \"trace_hash\": \"sha256:76887b2eb60a4812e4c174899723573d84f720883be9bdc24710dbfc9b248189\"\n  }\n}\n"
    },
    {
      "actual_exit_code": 1,
      "command": [
        "python3",
        "scripts/proof_booster/guard.py",
        "--seed",
        "17"
      ],
      "expected_exit_code": 1,
      "expected_outcome_met": true,
      "name": "guard",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "counts": {
          "checks": 2,
          "failed": 1,
          "passed": 1
        },
        "duration_seconds": 0.00079,
        "exit_code": 1,
        "history": {
          "errors": [],
          "events_checked": 20,
          "history_heads": {
            "synthetic": "sha256:6760de70177012589c24bedf9a183143d1ca9341e080412a8d923a7278d01472"
          },
          "ok": true
        },
        "ok": false,
        "promotion_gate": {
          "allowed": false,
          "blockers": [
            {
              "confidence": "ASSUMED",
              "rule_id": "PB-OPS-001",
              "scope": "production deployments set a stable secret, secure cookie transport, shared replay DB and enforce mode deliberately"
            },
            {
              "confidence": "UNPROVED",
              "rule_id": "PB-EVENT-001",
              "scope": "complete event sourcing, durable append idempotency and concurrent ordering across every BEAST producer"
            },
            {
              "confidence": "UNPROVED",
              "rule_id": "PB-EVID-001",
              "scope": "Evidence Bus artifact authenticity, external mutation resistance and cross-process atomic updates"
            }
          ],
          "errors": [],
          "ledger_version": "1",
          "rule_count": 8
        },
        "seed": 17
      },
      "stderr": "",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"counts\": {\n    \"checks\": 2,\n    \"failed\": 1,\n    \"passed\": 1\n  },\n  \"duration_seconds\": 0.00079,\n  \"exit_code\": 1,\n  \"history\": {\n    \"errors\": [],\n    \"events_checked\": 20,\n    \"history_heads\": {\n      \"synthetic\": \"sha256:6760de70177012589c24bedf9a183143d1ca9341e080412a8d923a7278d01472\"\n    },\n    \"ok\": true\n  },\n  \"ok\": false,\n  \"promotion_gate\": {\n    \"allowed\": false,\n    \"blockers\": [\n      {\n        \"confidence\": \"ASSUMED\",\n        \"rule_id\": \"PB-OPS-001\",\n        \"scope\": \"production deployments set a stable secret, secure cookie transport, shared replay DB and enforce mode deliberately\"\n      },\n      {\n        \"confidence\": \"UNPROVED\",\n        \"rule_id\": \"PB-EVENT-001\",\n        \"scope\": \"complete event sourcing, durable append idempotency and concurrent ordering across every BEAST producer\"\n      },\n      {\n        \"confidence\": \"UNPROVED\",\n        \"rule_id\": \"PB-EVID-001\",\n        \"scope\": \"Evidence Bus artifact authenticity, external mutation resistance and cross-process atomic updates\"\n      }\n    ],\n    \"errors\": [],\n    \"ledger_version\": \"1\",\n    \"rule_count\": 8\n  },\n  \"seed\": 17\n}\n"
    },
    {
      "actual_exit_code": 0,
      "command": [
        "/usr/bin/python3",
        "scripts/proof_booster/canonical_trace_generator.py",
        "--root",
        "/tmp/tmpa5qi55_9",
        "--events",
        "/tmp/tmpa5qi55_9/events.json",
        "--output",
        "/tmp/tmpa5qi55_9/bundle.json"
      ],
      "expected_exit_code": 0,
      "expected_outcome_met": true,
      "name": "canonical_generator_independent_recheck_and_evidence_registration",
      "receipt": {
        "beast_object_type": "proof_booster_script_receipt",
        "counts": {
          "checks": 2,
          "failed": 0,
          "passed": 2
        },
        "duration_seconds": 0.039884,
        "evidence_bus_receipt": {
          "artifact_hash": "sha256:bafd533b0e8a89026b07b04d82b10246e8e7374156911807dfebaad30eab9f46",
          "artifact_path": "bundle.json",
          "artifact_type": "beast_proof_canonical_trace",
          "beast_object_type": "beast_evidence_bus_receipt",
          "created_at": 1797854210,
          "first_seen": 1797854210,
          "metadata": {
            "event_count": 1,
            "rechecked": true,
            "trace_hash": "sha256:bafd533b0e8a89026b07b04d82b10246e8e7374156911807dfebaad30eab9f46"
          },
          "receipt_id": "evb_74e35085ab69566c55",
          "relationships": {},
          "source": "proof_booster",
          "status": "canonicalized",
          "summary": "Canonical event trace with 1 event(s)",
          "task_id": "provided-events",
          "updated_at": 1797854210,
          "version": "1.0",
          "workspace_root": "/tmp/tmpa5qi55_9"
        },
        "exit_code": 0,
        "ok": true,
        "output": "/tmp/tmpa5qi55_9/bundle.json",
        "recheck_receipt": {
          "beast_object_type": "proof_booster_script_receipt",
          "counts": {
            "checks": 5,
            "failed": 0,
            "passed": 5
          },
          "duration_seconds": 0.000212,
          "exit_code": 0,
          "ok": true,
          "output": "",
          "seed": 17,
          "source": "/tmp/tmpa5qi55_9/bundle.json",
          "verification": {
            "errors": [],
            "events_checked": 1,
            "history_heads": {
              "receipt-generator": "sha256:a8f10b8d06d1ff8ed5d71347b60493486c7e9bfcb321718bbb534d574fb58a72"
            },
            "ok": true,
            "trace_hash": "sha256:bafd533b0e8a89026b07b04d82b10246e8e7374156911807dfebaad30eab9f46"
          }
        },
        "seed": 17,
        "trace_hash": "sha256:bafd533b0e8a89026b07b04d82b10246e8e7374156911807dfebaad30eab9f46"
      },
      "stderr": "",
      "stdout": "{\n  \"beast_object_type\": \"proof_booster_script_receipt\",\n  \"counts\": {\n    \"checks\": 2,\n    \"failed\": 0,\n    \"passed\": 2\n  },\n  \"duration_seconds\": 0.039884,\n  \"evidence_bus_receipt\": {\n    \"artifact_hash\": \"sha256:bafd533b0e8a89026b07b04d82b10246e8e7374156911807dfebaad30eab9f46\",\n    \"artifact_path\": \"bundle.json\",\n    \"artifact_type\": \"beast_proof_canonical_trace\",\n    \"beast_object_type\": \"beast_evidence_bus_receipt\",\n    \"created_at\": 1797854210,\n    \"first_seen\": 1797854210,\n    \"metadata\": {\n      \"event_count\": 1,\n      \"rechecked\": true,\n      \"trace_hash\": \"sha256:bafd533b0e8a89026b07b04d82b10246e8e7374156911807dfebaad30eab9f46\"\n    },\n    \"receipt_id\": \"evb_74e35085ab69566c55\",\n    \"relationships\": {},\n    \"source\": \"proof_booster\",\n    \"status\": \"canonicalized\",\n    \"summary\": \"Canonical event trace with 1 event(s)\",\n    \"task_id\": \"provided-events\",\n    \"updated_at\": 1797854210,\n    \"version\": \"1.0\",\n    \"workspace_root\": \"/tmp/tmpa5qi55_9\"\n  },\n  \"exit_code\": 0,\n  \"ok\": true,\n  \"output\": \"/tmp/tmpa5qi55_9/bundle.json\",\n  \"recheck_receipt\": {\n    \"beast_object_type\": \"proof_booster_script_receipt\",\n    \"counts\": {\n      \"checks\": 5,\n      \"failed\": 0,\n      \"passed\": 5\n    },\n    \"duration_seconds\": 0.000212,\n    \"exit_code\": 0,\n    \"ok\": true,\n    \"output\": \"\",\n    \"seed\": 17,\n    \"source\": \"/tmp/tmpa5qi55_9/bundle.json\",\n    \"verification\": {\n      \"errors\": [],\n      \"events_checked\": 1,\n      \"history_heads\": {\n        \"receipt-generator\": \"sha256:a8f10b8d06d1ff8ed5d71347b60493486c7e9bfcb321718bbb534d574fb58a72\"\n      },\n      \"ok\": true,\n      \"trace_hash\": \"sha256:bafd533b0e8a89026b07b04d82b10246e8e7374156911807dfebaad30eab9f46\"\n    }\n  },\n  \"seed\": 17,\n  \"trace_hash\": \"sha256:bafd533b0e8a89026b07b04d82b10246e8e7374156911807dfebaad30eab9f46\"\n}\n"
    },
    {
      "actual_exit_code": 0,
      "command": [
        "python3",
        "-m",
        "unittest",
        "discover",
        "-s",
        "tests",
        "-p",
        "test_proof_booster.py",
        "-v"
      ],
      "expected_exit_code": 0,
      "expected_outcome_met": true,
      "name": "unittest",
      "receipt": {
        "result": "OK",
        "tests_passed": 22
      },
      "stderr": "test_canonical_trace_groups_multiple_runs_and_checks_each_chain (test_proof_booster.ProofBoosterTests.test_canonical_trace_groups_multiple_runs_and_checks_each_chain) ... ok\ntest_cookie_signature_binding_freshness_replay (test_proof_booster.ProofBoosterTests.test_cookie_signature_binding_freshness_replay) ... ok\ntest_empty_history_is_well_formed (test_proof_booster.ProofBoosterTests.test_empty_history_is_well_formed) ... ok\ntest_history_order_chain_and_idempotency (test_proof_booster.ProofBoosterTests.test_history_order_chain_and_idempotency) ... ok\ntest_independent_bundle_verifier_rejects_boolean_count_and_sequence (test_proof_booster.ProofBoosterTests.test_independent_bundle_verifier_rejects_boolean_count_and_sequence) ... ok\ntest_independent_bundle_verifier_rejects_recomputed_duplicate_id (test_proof_booster.ProofBoosterTests.test_independent_bundle_verifier_rejects_recomputed_duplicate_id) ... ok\ntest_independent_bundle_verifier_rejects_unhashed_event_extensions (test_proof_booster.ProofBoosterTests.test_independent_bundle_verifier_rejects_unhashed_event_extensions) ... ok\ntest_ledger_blocks_critical_assumed_and_unproved (test_proof_booster.ProofBoosterTests.test_ledger_blocks_critical_assumed_and_unproved) ... ok\ntest_ledger_fails_closed_on_unknown_confidence_and_malformed_rules (test_proof_booster.ProofBoosterTests.test_ledger_fails_closed_on_unknown_confidence_and_malformed_rules) ... ok\ntest_loophole_01_event_reordering_is_detected (test_proof_booster.ProofBoosterTests.test_loophole_01_event_reordering_is_detected) ... ok\ntest_loophole_02_event_tampering_is_detected (test_proof_booster.ProofBoosterTests.test_loophole_02_event_tampering_is_detected) ... ok\ntest_loophole_03_passport_forgery_is_rejected (test_proof_booster.ProofBoosterTests.test_loophole_03_passport_forgery_is_rejected) ... ok\ntest_loophole_04_passport_audience_mismatch_is_rejected (test_proof_booster.ProofBoosterTests.test_loophole_04_passport_audience_mismatch_is_rejected) ... ok\ntest_loophole_05_replayed_cookie_is_rejected (test_proof_booster.ProofBoosterTests.test_loophole_05_replayed_cookie_is_rejected) ... ok\ntest_loophole_06_critical_ledger_gap_blocks_promotion (test_proof_booster.ProofBoosterTests.test_loophole_06_critical_ledger_gap_blocks_promotion) ... ok\ntest_loophole_07_mutated_trace_is_divergent (test_proof_booster.ProofBoosterTests.test_loophole_07_mutated_trace_is_divergent) ... ok\ntest_loophole_08_kill_switch_returns_enforcement_to_shadow (test_proof_booster.ProofBoosterTests.test_loophole_08_kill_switch_returns_enforcement_to_shadow) ... ok\ntest_loophole_09_trace_artifact_tampering_is_rejected (test_proof_booster.ProofBoosterTests.test_loophole_09_trace_artifact_tampering_is_rejected) ... ok\ntest_loophole_10_duplicate_event_id_across_runs_is_rejected (test_proof_booster.ProofBoosterTests.test_loophole_10_duplicate_event_id_across_runs_is_rejected) ... ok\ntest_passport_binding_mismatch_is_rejected (test_proof_booster.ProofBoosterTests.test_passport_binding_mismatch_is_rejected) ... ok\ntest_promotion_path_blocks_critical_ledger_gaps_only_in_enforce (test_proof_booster.ProofBoosterTests.test_promotion_path_blocks_critical_ledger_gaps_only_in_enforce) ... ok\ntest_trace_mutations_detected (test_proof_booster.ProofBoosterTests.test_trace_mutations_detected) ... ok\n\n----------------------------------------------------------------------\nRan 22 tests in 0.045s\n\nOK\n",
      "stdout": ""
    }
  ]
}

```
