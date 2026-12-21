# Proof Booster complete new-code bundle

Generated source snapshot. Authoritative editable files are listed by path below. No source bodies are abbreviated. Includes the persisted-artifact rechecker and full Rattle source review.


## `app/kernel/proof_booster/__init__.py`

```python
"""Additive, opt-in proof assurance utilities for BEAST."""
from .history import OrderedHistory, verify_history
from .passport import issue_passport, admit_passport
from .ledger import evaluate_promotion

__all__ = ["OrderedHistory", "verify_history", "issue_passport", "admit_passport", "evaluate_promotion"]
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


## `app/kernel/proof_booster/ledger.py`

```python
"""Machine-readable rule confidence ledger and promotion enforcement."""
from __future__ import annotations
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_LEDGER = Path(__file__).with_name("assumption_ledger.json")


def load_ledger(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path or os.environ.get("BEAST_PROOF_LEDGER", DEFAULT_LEDGER))
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data.get("rules"), list):
        raise ValueError("ledger must contain rules list")
    return data


def evaluate_promotion(ledger: dict[str, Any] | None = None, *, path: str | Path | None = None) -> dict[str, Any]:
    data = ledger if ledger is not None else load_ledger(path)
    blockers = []
    for rule in data.get("rules", []):
        if not isinstance(rule, dict):
            continue
        confidence = str(rule.get("confidence", "UNPROVED")).upper()
        if bool(rule.get("critical")) and confidence in {"ASSUMED", "UNPROVED"}:
            blockers.append({"rule_id": rule.get("id", "unknown"), "confidence": confidence, "scope": rule.get("scope", "")})
    return {"allowed": not blockers, "blockers": blockers, "rule_count": len(data.get("rules", [])), "ledger_version": data.get("version", "1")}


def enforcement_active() -> bool:
    return (os.environ.get("BEAST_PROOF_BOOSTER_MODE", "shadow").lower() == "enforce" and
            os.environ.get("BEAST_PROOF_BOOSTER_KILL_SWITCH", "0").lower() not in {"1", "true", "yes", "on"})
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
    {"id":"PB-EVID-001","critical":true,"confidence":"UNPROVED","scope":"Evidence Bus artifact authenticity, external mutation resistance and cross-process atomic updates","evidence":"requires signed artifact design and concurrency audit"}
  ]
}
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
        result=evaluate_promotion({"version":"1","rules":[{"id":"ok","critical":True,"confidence":"TESTED"},{"id":"gap","critical":True,"confidence":"ASSUMED"}]})
        self.assertFalse(result["allowed"]); self.assertEqual(result["blockers"][0]["rule_id"],"gap")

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
        trace["events"][0]["payload"]["i"]=999
        result=verify_canonical_trace(trace)
        self.assertFalse(result["ok"])
        self.assertIn("trace_hash_mismatch",[item["reason"] for item in result["errors"]])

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


## `scripts/proof_booster/_runner.py`

```python
#!/usr/bin/env python3
"""Shared standard-library CLI implementation for Proof Booster tools."""
from __future__ import annotations
import argparse, importlib.util, json, os, random, re, shutil, sqlite3, subprocess, sys, tempfile, time, traceback
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from app.kernel.proof_booster.trace import canonical_trace, fuzz_trace, verify_canonical_trace, verify_event_histories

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
        if kind=="verify-bundle":
            if not args.events: raise ValueError("--events must point to a canonical trace JSON bundle")
            bundle=json.loads(Path(args.events).read_text(encoding="utf-8"))
            result=verify_canonical_trace(bundle)
            if args.output: atomic_write_text(args.output,json.dumps(result,indent=2,sort_keys=True)+chr(10))
            checks=max(1,int(result.get("event_count") or 0)+4); failed=int(not result.get("ok"))
            return receipt(args.seed,started,checks,checks-failed,failed,verification=result,source=args.events,output=args.output)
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


## `scripts/proof_booster/verify_trace_bundle.py`

```python
#!/usr/bin/env python3
"""Recheck a persisted canonical trace bundle independently of its generator process."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("verify-bundle"))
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


## `docs/proof_booster.md`

```markdown
# BEAST Proof Booster (additive, opt-in)

Proof Booster is a bolt-on beside SourcePlan, Policy Gates, Evidence Bus, and the existing durable AgentRun store. It does not replace them and introduces no Rattle, SCTP, or AnTT dependency. Runtime imports use only Python's standard library plus BEAST's existing modules. The trace exporter now writes atomically, then launches a separate `verify_trace_bundle.py` process to re-open and re-check the persisted bytes before it registers the Evidence Bus pointer. This is an integrity recheck, not a separate formal proof kernel. The Rattle source review, selected adaptations, and non-equivalence limits are recorded in [`proof_booster_rattle_review.md`](proof_booster_rattle_review.md).

## Rollout / trust boundaries

* `BEAST_PROOF_BOOSTER_MODE=shadow` is the default. IDE session creation, durable AgentRun creation, worktree mission creation, and Zero Desktop Review creation validate/report passport admission but do not block when it fails. A supplied valid cookie nonce is still consumed, so issue separate one-use cookies for each resource-creation request.
* `BEAST_PROOF_BOOSTER_MODE=enforce` rejects those creates with HTTP 401 unless a valid one-use HMAC passport is present. `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` immediately returns behavior to shadow. Any value other than exact `enforce` is non-blocking.
* Set `BEAST_PASSPORT_HMAC_KEY` to at least 32 unpredictable bytes, through the deployment secret manager. Do not use a committed/default key. `scripts/proof_booster/issue_passport.py` prints a short-lived cookie value; transport only over HTTPS, set `HttpOnly; Secure; SameSite=Strict`, and do not log it. `agent_session_create` is bound to `agent_id`, else objective/task; the `agent_run_create` passport is bound to the exact session ID. The signed audience, binding, `iat`, `exp`, version, and random `jti` are validated. Nonces are consumed with SQLite uniqueness at `<workspace>/.beast/proof_booster/passport_replay.sqlite3`.
* Passport issuance is an operator/admin trust boundary; this subsystem does not authenticate the issuer, establish user identity, or set cookies in the browser. The cookie is a proof of possession, not a replacement for upstream authentication/CSRF defenses. Distributed deployments must provide a shared, durable replay DB with appropriate locking; local workspace SQLite has not been proven cross-host safe.
* SkillTree `promote_candidate` consults the machine ledger only in enforce mode. Critical `ASSUMED`/`UNPROVED` rules block promotion. The checked-in ledger intentionally contains unresolved production/deployment and complete-producer-history critical rules, so **enforce-mode promotion remains blocked until reviewers update the ledger with scoped evidence**. Do not relabel a rule merely to bypass the gate.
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
| Persisted trace verifier | `python3 scripts/proof_booster/verify_trace_bundle.py --events trace-bundle.json` | Reopens an exported bundle and verifies envelope hash, count/order, each run's event chain and recorded head map; nonzero on any mismatch. It is a separate process using the same checker implementation, not an independent proof kernel. |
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

1. **Recheck generated proof artifacts after persistence.** `scripts/proof_booster/canonical_trace_generator.py` writes the canonical trace atomically, starts `scripts/proof_booster/verify_trace_bundle.py` as a separate process to reopen and validate the bytes from disk, and registers the Evidence Bus pointer only after that check succeeds. The verifier checks the outer canonical hash, event count, canonical ordering, each run's ordered event hashes, and the head map. This reduces reliance on the serializer/producer's in-memory object and catches on-disk mutation or partial writes.
2. **Bind evidence to what was checked.** The trace envelope records `event_count`, a per-run `history_heads` map, and `trace_hash`; the Evidence Bus pointer carries the same digest and `rechecked` status. Multi-run traces validate each run independently. This is analogous to Rattle's freshness/content-binding discipline, adapted to BEAST event artifacts rather than theorem caches.
3. **Keep claims scoped.** The assumption/coverage ledger continues to label critical gaps ASSUMED or UNPROVED, and `SkillTree.promote_candidate` blocks them in enforce mode. The docs explicitly say what the checker did not establish.

## Important non-equivalence / remaining limitation

Rattle's recheck path has a separately implemented proof kernel (AnTT) checking formal proof terms against a theorem. BEAST's persisted-trace verifier is a second process but deliberately reuses the same Python checker implementation; it is **not** an independent verifier implementation, formal proof kernel, or proof that the agent's actions were correct. The SHA-256 envelope detects accidental/tampering changes only if the trusted hash reference is not rewritten; it is not signed or authenticated. An attacker able to rewrite both the trace and Evidence Bus index can recompute hashes. The ledger and producer remain in the trust boundary. The added feature therefore improves reproducibility, artifact integrity checks, and auditability, but should not be described as Rattle-grade formal verification.

Rattle's tracer also has detailed performance/timeline reporting. That is useful for its multithreaded compiler, but BEAST does not yet have measured BEAST-to-BEAST worker traffic or an instrumentation need that justifies importing Rattle's toolchain or a transport sidecar. No Rattle-SCTP spike was added.
```
