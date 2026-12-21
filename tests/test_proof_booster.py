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
