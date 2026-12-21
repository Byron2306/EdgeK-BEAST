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

# ---------------------------------------------------------------------------
# Regression tests for PR #21 review findings 1-4 (fix/pr21-proof-booster-findings)
# ---------------------------------------------------------------------------
import sqlite3
from unittest import mock

from app.kernel.proof_booster import trace as trace_module
from app.kernel.proof_booster.ledger import load_ledger, validate_ledger
from app.kernel.proof_booster.trace import _accepted_as_original, _shrink_counterexample


class _EnvGuard:
    KEYS = ("BEAST_PROOF_BOOSTER_MODE", "BEAST_PROOF_BOOSTER_KILL_SWITCH", "BEAST_PASSPORT_HMAC_KEY", "BEAST_PROOF_LEDGER")

    def __enter__(self):
        self.saved = {k: os.environ.get(k) for k in self.KEYS}
        return self

    def set(self, **values):
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def __exit__(self, *exc):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return False


def _nonce_rows(root):
    db_path = Path(root) / ".beast" / "proof_booster" / "passport_replay.sqlite3"
    if not db_path.exists():
        return 0
    db = sqlite3.connect(str(db_path))
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='consumed_passports'").fetchone():
            return 0
        return int(db.execute("SELECT COUNT(*) FROM consumed_passports").fetchone()[0])
    finally:
        db.close()


class _CookieRequest:
    def __init__(self, token):
        self.cookies = {"beast_passport": token} if token else {}


class Finding1ShadowDoesNotConsumeNonces(unittest.TestCase):
    SECRET = "k" * 40

    def _run_twice(self, root, token, mode, kill):
        with _EnvGuard() as env:
            env.set(BEAST_PASSPORT_HMAC_KEY=self.SECRET)
            env.set(BEAST_PROOF_BOOSTER_MODE=mode, BEAST_PROOF_BOOSTER_KILL_SWITCH=kill)
            first = admission_decision(_CookieRequest(token), root, "agent_run_create", binding="s1")
            second = admission_decision(_CookieRequest(token), root, "agent_run_create", binding="s1")
        return first, second

    def _enforce_twice(self, root, token):
        with _EnvGuard() as env:
            env.set(BEAST_PASSPORT_HMAC_KEY=self.SECRET, BEAST_PROOF_BOOSTER_MODE="enforce", BEAST_PROOF_BOOSTER_KILL_SWITCH="0")
            first = admission_decision(_CookieRequest(token), root, "agent_run_create", binding="s1")
            second = admission_decision(_CookieRequest(token), root, "agent_run_create", binding="s1")
        return first, second

    def test_non_enforcing_modes_never_write_nonces_and_passport_survives_until_enforce(self):
        scenarios = [
            ("unset", None, None),
            ("shadow", "shadow", None),
            ("shadow-explicit-kill-off", "shadow", "0"),
            ("enforce+kill-1", "enforce", "1"),
            ("enforce+kill-true", "enforce", "true"),
            ("enforce+kill-YES", "enforce", "YES"),
            ("enforce+kill-on", "enforce", "on"),
            ("unknown-mode", "observe", "0"),
        ]
        for label, mode, kill in scenarios:
            with self.subTest(scenario=label), tempfile.TemporaryDirectory() as root:
                token = issue_passport("operator", "agent_run_create", binding="s1", secret=self.SECRET)
                first, second = self._run_twice(root, token, mode, kill)
                for result in (first, second):
                    self.assertTrue(result["ok"], result)
                    self.assertTrue(result["allowed"])
                    self.assertFalse(result["enforced"])
                    self.assertFalse(result["nonce_consumed"])
                self.assertEqual(_nonce_rows(root), 0)
                # Enabling enforcement later: the passport is still unspent.
                enforced_first, enforced_second = self._enforce_twice(root, token)
                self.assertTrue(enforced_first["ok"], enforced_first)
                self.assertTrue(enforced_first["allowed"])
                self.assertTrue(enforced_first["nonce_consumed"])
                self.assertEqual(_nonce_rows(root), 1)
                self.assertFalse(enforced_second["ok"])
                self.assertEqual(enforced_second["reason"], "replay")
                self.assertFalse(enforced_second["allowed"])
                self.assertEqual(_nonce_rows(root), 1)

    def test_shadow_after_other_shadow_calls_still_zero_rows(self):
        with tempfile.TemporaryDirectory() as root:
            token = issue_passport("operator", "agent_run_create", binding="s1", secret=self.SECRET)
            for _ in range(5):
                self._run_twice(root, token, "shadow", "0")
            self.assertEqual(_nonce_rows(root), 0)
            self.assertFalse((Path(root) / ".beast" / "proof_booster" / "passport_replay.sqlite3").exists())

    def test_active_enforce_consumes_once_then_replay(self):
        with tempfile.TemporaryDirectory() as root:
            token = issue_passport("operator", "agent_run_create", binding="s1", secret=self.SECRET)
            first, second = self._enforce_twice(root, token)
            self.assertTrue(first["ok"]); self.assertTrue(first["allowed"]); self.assertTrue(first["enforced"])
            self.assertEqual(second["reason"], "replay"); self.assertFalse(second["allowed"])
            self.assertEqual(_nonce_rows(root), 1)

    def test_shadow_still_validates_read_only(self):
        with tempfile.TemporaryDirectory() as root, _EnvGuard() as env:
            env.set(BEAST_PASSPORT_HMAC_KEY=self.SECRET, BEAST_PROOF_BOOSTER_MODE="shadow", BEAST_PROOF_BOOSTER_KILL_SWITCH="0")
            forged = issue_passport("a", "agent_run_create", binding="s1", secret="z" * 40)
            self.assertEqual(admission_decision(_CookieRequest(forged), root, "agent_run_create", binding="s1")["reason"], "bad_signature")
            wrong_aud = issue_passport("a", "agent_session_create", binding="s1", secret=self.SECRET)
            self.assertEqual(admission_decision(_CookieRequest(wrong_aud), root, "agent_run_create", binding="s1")["reason"], "audience_or_version_mismatch")
            wrong_bind = issue_passport("a", "agent_run_create", binding="other", secret=self.SECRET)
            self.assertEqual(admission_decision(_CookieRequest(wrong_bind), root, "agent_run_create", binding="s1")["reason"], "binding_mismatch")
            expired = issue_passport("a", "agent_run_create", binding="s1", secret=self.SECRET, ttl_seconds=1, now=100)
            self.assertEqual(admission_decision(_CookieRequest(expired), root, "agent_run_create", binding="s1")["reason"], "expired_or_not_yet_valid")
            self.assertEqual(_nonce_rows(root), 0)

    def test_shadow_reports_replay_of_nonce_already_consumed_by_enforce(self):
        with tempfile.TemporaryDirectory() as root:
            token = issue_passport("operator", "agent_run_create", binding="s1", secret=self.SECRET)
            self._enforce_twice(root, token)
            self.assertEqual(_nonce_rows(root), 1)
            first, _ = self._run_twice(root, token, "shadow", "0")
            self.assertEqual(first["reason"], "replay")
            self.assertTrue(first["allowed"])  # shadow never blocks
            self.assertEqual(_nonce_rows(root), 1)

    def test_admit_passport_consume_false_is_read_only_and_default_still_consumes(self):
        with tempfile.TemporaryDirectory() as d:
            db_path = Path(d) / "nested" / "r.db"
            token = issue_passport("a", "agent_run_create", secret="a" * 32)
            for _ in range(3):
                result = admit_passport(token, "agent_run_create", secret="a" * 32, replay_db=db_path, consume=False)
                self.assertTrue(result["ok"]); self.assertFalse(result["nonce_consumed"])
            self.assertFalse(db_path.exists())
            self.assertTrue(admit_passport(token, "agent_run_create", secret="a" * 32, replay_db=db_path)["ok"])
            self.assertEqual(admit_passport(token, "agent_run_create", secret="a" * 32, replay_db=db_path, consume=False)["reason"], "replay")


class Finding2LedgerSchemaValidation(unittest.TestCase):
    def assertBlockedSchema(self, ledger, reason=None):
        result = evaluate_promotion(ledger)
        self.assertFalse(result["allowed"], result)
        self.assertFalse(result["schema_valid"], result)
        self.assertTrue(result["blockers"], result)
        self.assertTrue(all("rule_id" in b for b in result["blockers"]))
        if reason is not None:
            self.assertIn(reason, [b["reason"] for b in result["blockers"]], result)
        return result

    def test_checked_in_ledger_is_schema_valid_and_still_blocks_on_critical_gaps(self):
        data = load_ledger()
        self.assertEqual(validate_ledger(data), [])
        result = evaluate_promotion()
        self.assertFalse(result["allowed"]); self.assertTrue(result["schema_valid"])
        self.assertEqual({b["rule_id"] for b in result["blockers"]}, {"PB-OPS-001", "PB-EVENT-001", "PB-EVID-001"})

    def test_valid_ledgers_are_allowed(self):
        for confidence in ("PROVED", "TESTED", "tested", " TESTED "):
            with self.subTest(confidence=confidence):
                result = evaluate_promotion({"version": "1", "rules": [{"id": "a", "critical": True, "confidence": confidence},
                                                                       {"id": "b", "critical": False, "confidence": "UNPROVED"}]})
                self.assertTrue(result["allowed"], result); self.assertTrue(result["schema_valid"])
        # Existing fixtures keep their behaviour.
        result = evaluate_promotion({"version": "1", "rules": [{"id": "ok", "critical": True, "confidence": "TESTED"}, {"id": "gap", "critical": True, "confidence": "ASSUMED"}]})
        self.assertFalse(result["allowed"]); self.assertEqual(result["blockers"][0]["rule_id"], "gap")
        self.assertFalse(evaluate_promotion({"rules": [{"id": "critical", "critical": True, "confidence": "UNPROVED"}]})["allowed"])

    def test_ledger_shape_errors_fail_closed(self):
        for ledger in ([], "rules", 3, True):
            with self.subTest(ledger=ledger):
                self.assertBlockedSchema(ledger, "ledger_not_object")
        self.assertBlockedSchema({}, "rules_missing")
        self.assertBlockedSchema({"version": "1"}, "rules_missing")
        for rules in ({}, "abc", None, 5):
            with self.subTest(rules=rules):
                self.assertBlockedSchema({"rules": rules}, "rules_not_list")
        self.assertBlockedSchema({"rules": []}, "rules_empty")

    def test_non_object_rules_fail_closed(self):
        for bad in ("PB-1", 7, None, ["nested"], True):
            with self.subTest(bad=bad):
                self.assertBlockedSchema({"rules": [{"id": "ok", "critical": True, "confidence": "TESTED"}, bad]}, "rule_not_object")
        self.assertBlockedSchema({"rules": ["only-a-string"]}, "rule_not_object")

    def test_rule_id_required(self):
        for bad_id in (None, "", "   ", 5, ["x"]):
            rule = {"critical": True, "confidence": "TESTED"}
            if bad_id is not None:
                rule["id"] = bad_id
            with self.subTest(bad_id=bad_id):
                self.assertBlockedSchema({"rules": [rule]}, "rule_id_missing_or_invalid")
        self.assertBlockedSchema({"rules": [{"id": "dup", "critical": False, "confidence": "TESTED"}, {"id": "dup", "critical": False, "confidence": "TESTED"}]}, "rule_id_duplicate")

    def test_critical_must_be_real_boolean(self):
        self.assertBlockedSchema({"rules": [{"id": "a", "confidence": "TESTED"}]}, "critical_missing")
        for bad in ("false", "true", "", 0, 1, None, [], {}):
            with self.subTest(bad=bad):
                self.assertBlockedSchema({"rules": [{"id": "a", "critical": bad, "confidence": "ASSUMED"}]}, "critical_not_boolean")

    def test_confidence_must_be_known_string(self):
        self.assertBlockedSchema({"rules": [{"id": "a", "critical": True}]}, "confidence_missing")
        for bad in (None, 1, True, ["TESTED"]):
            with self.subTest(bad=bad):
                self.assertBlockedSchema({"rules": [{"id": "a", "critical": True, "confidence": bad}]}, "confidence_not_string")
        for bad in ("TESTD", "TOTALLY_BOGUS", "", "PROVEN"):
            with self.subTest(bad=bad):
                self.assertBlockedSchema({"rules": [{"id": "a", "critical": True, "confidence": bad}]}, "confidence_unknown")
                # Unknown confidence is rejected even on non-critical rules.
                self.assertBlockedSchema({"rules": [{"id": "a", "critical": False, "confidence": bad}]}, "confidence_unknown")

    def test_multiple_schema_errors_are_all_reported(self):
        result = self.assertBlockedSchema({"rules": [{"critical": "false", "confidence": "TESTD"}, "x", {"id": "ok", "critical": True, "confidence": "TESTED"}]})
        reasons = {b["reason"] for b in result["blockers"]}
        self.assertTrue({"rule_id_missing_or_invalid", "critical_not_boolean", "confidence_unknown", "rule_not_object"} <= reasons, reasons)

    def test_unloadable_ledger_file_fails_closed(self):
        with tempfile.TemporaryDirectory() as d, _EnvGuard() as env:
            missing = Path(d) / "missing.json"
            env.set(BEAST_PROOF_LEDGER=str(missing))
            result = evaluate_promotion()
            self.assertFalse(result["allowed"]); self.assertEqual(result["blockers"][0]["reason"], "ledger_unloadable")
            bad = Path(d) / "bad.json"; bad.write_text("{not json", encoding="utf-8")
            env.set(BEAST_PROOF_LEDGER=str(bad))
            self.assertFalse(evaluate_promotion()["allowed"])
            listy = Path(d) / "list.json"; listy.write_text("[]", encoding="utf-8")
            env.set(BEAST_PROOF_LEDGER=str(listy))
            self.assertFalse(evaluate_promotion()["allowed"])

    def test_skill_tree_promotion_blocks_on_malformed_ledger_in_enforce(self):
        from app.kernel.capability.skill_tree import SkillTree
        with tempfile.TemporaryDirectory() as d, _EnvGuard() as env:
            bad = Path(d) / "ledger.json"
            bad.write_text(json.dumps({"rules": [{"id": "a", "critical": "false", "confidence": "TOTALLY_BOGUS"}]}), encoding="utf-8")
            env.set(BEAST_PROOF_BOOSTER_MODE="enforce", BEAST_PROOF_BOOSTER_KILL_SWITCH="0", BEAST_PROOF_LEDGER=str(bad))
            with self.assertRaisesRegex(ValueError, "proof_booster_critical_assumptions_block_promotion"):
                SkillTree(data_dir=d).promote_candidate("not-present")


def _multi_run_history():
    a = OrderedHistory("a"); b = OrderedHistory("b")
    for i in range(3):
        a.append("a%d" % i, "step", {"i": i}, created_at=float(i))
        b.append("b%d" % i, "step", {"i": i}, created_at=float(i))
    return sorted([*a.events, *b.events], key=lambda e: (e["run_id"], e["sequence"]))


class Finding3EmptyReplayCampaign(unittest.TestCase):
    def test_empty_baseline_is_not_success(self):
        for cases in (100, 1, 0):
            with self.subTest(cases=cases):
                result = fuzz_trace([], seed=1, cases=cases)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["reason"], "empty_baseline")
                self.assertEqual(result["executed_cases"], 0)
                self.assertEqual(result["cases"], 0)
                self.assertEqual(result["detected"], 0)

    def test_zero_requested_cases_is_insufficient_coverage(self):
        for cases in (0, -5):
            with self.subTest(cases=cases):
                result = fuzz_trace(history(), seed=1, cases=cases)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["reason"], "insufficient_coverage")
                self.assertEqual(result["executed_cases"], 0)

    def test_real_campaign_reports_executed_cases(self):
        for events in (history(), history(1), _multi_run_history()):
            with self.subTest(n=len(events)):
                result = fuzz_trace(events, seed=13, cases=50)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["executed_cases"], 50)
                self.assertEqual(result["detected"], 50)
                self.assertEqual(result["reason"], "all_mutations_detected")

    def test_invalid_baseline_still_fails_with_zero_executed(self):
        events = history(); events[0]["payload"]["i"] = 42
        result = fuzz_trace(events, seed=1, cases=10)
        self.assertFalse(result["ok"]); self.assertEqual(result["reason"], "baseline_invalid")
        self.assertEqual(result["executed_cases"], 0)


class Finding4ShrinkUsesMissedMutationPredicate(unittest.TestCase):
    def _reference(self, events):
        return len(events), verify_event_histories(events)["history_heads"]

    def test_predicate_matches_mutation_loop_definition(self):
        events = history(4)
        count, heads = self._reference(events)
        self.assertTrue(_accepted_as_original([dict(e) for e in events], reference_event_count=count, reference_history_heads=heads))
        # Valid prefix after tail truncation: verifies, but differs in length/head.
        self.assertTrue(verify_history(events[:-1])["ok"])
        self.assertFalse(_accepted_as_original(events[:-1], reference_event_count=count, reference_history_heads=heads))
        tampered = [dict(e) for e in events]; tampered[1] = dict(tampered[1], event_hash="sha256:forged")
        self.assertFalse(_accepted_as_original(tampered, reference_event_count=count, reference_history_heads=heads))
        reordered = [events[1], events[0], *events[2:]]
        self.assertFalse(_accepted_as_original(reordered, reference_event_count=count, reference_history_heads=heads))

    def test_shrinker_never_keeps_candidate_rejected_by_predicate(self):
        events = history(6)
        count, heads = self._reference(events)
        predicate = lambda c: _accepted_as_original(c, reference_event_count=count, reference_history_heads=heads)
        shrunk, checks = _shrink_counterexample(events, predicate)
        # Deleting any event changes length/heads, so nothing can be removed.
        self.assertEqual(shrunk, events)
        self.assertTrue(predicate(shrunk))
        self.assertLessEqual(checks, len(events))
        # The old (wrong) predicate kept invalid candidates instead.
        old_style, _ = _shrink_counterexample(events, lambda c: not verify_history(c)["ok"])
        self.assertNotEqual(old_style, events)

    def test_shrinker_is_deterministic_bounded_and_predicate_preserving(self):
        counterexample = list(range(12))
        predicate = lambda c: 3 in c and 7 in c
        runs = [_shrink_counterexample(counterexample, predicate) for _ in range(3)]
        self.assertEqual(runs[0], runs[1]); self.assertEqual(runs[1], runs[2])
        self.assertEqual(runs[0][0], [3, 7])
        self.assertTrue(predicate(runs[0][0]))
        calls = {"n": 0}
        def counted(c):
            calls["n"] += 1
            return True
        shrunk, checks = _shrink_counterexample(list(range(50)), counted, max_checks=20)
        self.assertLessEqual(calls["n"], 20); self.assertEqual(checks, 20)
        self.assertGreater(len(shrunk), 1)

    def _forced_miss(self, events, seed=5, cases=20):
        """Simulate a broken verifier that accepts every mutation as the original."""
        heads = verify_event_histories(events)["history_heads"]
        always_ok = lambda candidate: {"ok": True, "events_checked": len(candidate), "history_heads": dict(heads), "errors": []}
        with mock.patch.object(trace_module, "verify_event_histories", side_effect=always_ok):
            result = fuzz_trace(events, seed=seed, cases=cases)
            # Evaluate with the same (patched) verifier view the campaign used.
            first = result.get("first_divergence") or {}
            first["_trace_still_failing"] = _accepted_as_original(first.get("trace", []), reference_event_count=len(events), reference_history_heads=heads)
            first["_minimal_still_failing"] = _accepted_as_original(first.get("minimal_counterexample", []), reference_event_count=len(events), reference_history_heads=heads)
            return result, heads

    def test_missed_mutation_counterexample_shrinks_only_while_still_missed(self):
        for events in (history(5), _multi_run_history()):
            with self.subTest(n=len(events)):
                result, heads = self._forced_miss(events)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["reason"], "missed_mutation")
                first = result["first_divergence"]
                self.assertTrue(first["_trace_still_failing"])
                minimal = first["minimal_counterexample"]
                # Every reported minimal counterexample must still be a missed mutation.
                self.assertTrue(first["_minimal_still_failing"], minimal)
                self.assertTrue(first["minimal_counterexample_still_failing"])
                self.assertEqual(len(minimal), len(events))

    def test_shrink_result_is_deterministic_across_runs(self):
        events = history(5)
        a, _ = self._forced_miss(events)
        b, _ = self._forced_miss(events)
        self.assertEqual(a["first_divergence"], b["first_divergence"])


if __name__ == "__main__":
    unittest.main()
