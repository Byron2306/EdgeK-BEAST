"""Comprehensive tests & paired economic-reuse proof for Universal Crystallis BEAST Wiring."""

from __future__ import annotations

import hashlib
import math
import sqlite3
import struct
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.kernel.compute.compute_ledger import ComputeLedger
from app.kernel.compute.crystal_commons import CommonsCrystalImporter
from app.kernel.compute.crystal_reuse_gateway import CrystalReuseGateway
from app.kernel.compute.inference_interceptor import InferenceComputeInterceptor
from app.kernel.crystallis import (
    BYPASS_APPROVAL_REQUIRED,
    BYPASS_DENIED,
    BYPASS_DISABLED,
    BYPASS_FAIL_CLOSED,
    BYPASS_NON_DETERMINISTIC,
    BYPASS_SIDE_EFFECT,
    DEFAULT_UNIVERSAL_FLAG,
    ELIGIBLE_DETERMINISTIC,
    ROUTE_BYPASS_PASSTHROUGH,
    ROUTE_CRYSTAL_REUSE,
    ROUTE_EXECUTOR_ADMIT,
    ROUTE_FALLBACK_FAIL_CLOSED,
    UNIVERSAL_PLANES,
    UniversalCrystallisBridge,
    is_universal_crystallis_enabled,
    prove_cross_process_survival,
    reference as ref,
)
from app.kernel.execution.execute import Executor


def _make_workload(rows: int = 1024, cols: int = 32, seed: int = 11) -> tuple[bytes, bytes]:
    a_vals = [((r * 73 + c * 19 + seed * 11) % 501) - 250 for r in range(rows) for c in range(cols)]
    b_vals = [((c * 23 + seed * 7) % 41) - 20 for c in range(cols)]
    return struct.pack(f"<{rows * cols}q", *a_vals), struct.pack(f"<{cols}q", *b_vals)


def test_default_on_and_kill_switches() -> None:
    assert DEFAULT_UNIVERSAL_FLAG == "ON"
    assert UNIVERSAL_PLANES == ("execute", "gateway", "ledger", "interceptor", "commons")
    assert is_universal_crystallis_enabled(env={}) is True
    for plane in UNIVERSAL_PLANES:
        assert is_universal_crystallis_enabled(env={}, plane=plane) is True
        assert is_universal_crystallis_enabled(env={"CRYSTALLIS_ENABLED": "0"}, plane=plane) is False
        assert is_universal_crystallis_enabled(env={f"CRYSTALLIS_PLANE_{plane.upper()}_ENABLED": "0"}, plane=plane) is False


def test_all_fail_closed_safety_contracts(tmp_path: Path) -> None:
    bridge = UniversalCrystallisBridge(db_path=tmp_path / "universal.sqlite3")
    ledger = ComputeLedger(db_path=str(tmp_path / "ledger.sqlite3"))
    calls = 0

    def compute() -> bytes:
        nonlocal calls
        calls += 1
        return b"exact-deterministic-result"

    # 1. Denied stays denied (compute_fn NEVER runs!)
    out_d, rcpt_d = bridge.execute_with_reuse(
        plane="execute",
        operation="op_denied",
        canonical_input_bytes=b"in1",
        compute_fn=compute,
        idempotency_key="idem-denied",
        denied=True,
        ledger=ledger,
    )
    assert out_d is None and calls == 0
    assert rcpt_d.eligibility == BYPASS_DENIED and rcpt_d.route == ROUTE_BYPASS_PASSTHROUGH

    # 2. Approval pause stays paused (compute_fn NEVER runs!)
    out_a, rcpt_a = bridge.execute_with_reuse(
        plane="execute",
        operation="op_approval",
        canonical_input_bytes=b"in1",
        compute_fn=compute,
        idempotency_key="idem-approval",
        approval_required=True,
        ledger=ledger,
    )
    assert out_a is None and calls == 0
    assert rcpt_a.eligibility == BYPASS_APPROVAL_REQUIRED

    # 3. External side-effecting action executes fresh EVERY time, NEVER cached/reused
    out_s1, rcpt_s1 = bridge.execute_with_reuse(
        plane="execute",
        operation="op_side_effect",
        canonical_input_bytes=b"in_se",
        compute_fn=compute,
        idempotency_key="idem-se-1",
        has_external_side_effects=True,
        ledger=ledger,
    )
    out_s2, rcpt_s2 = bridge.execute_with_reuse(
        plane="execute",
        operation="op_side_effect",
        canonical_input_bytes=b"in_se",
        compute_fn=compute,
        idempotency_key="idem-se-2",
        has_external_side_effects=True,
        ledger=ledger,
    )
    assert out_s1 == b"exact-deterministic-result" and out_s2 == b"exact-deterministic-result"
    assert calls == 2
    assert rcpt_s1.eligibility == BYPASS_SIDE_EFFECT and rcpt_s1.admitted is False
    assert rcpt_s2.eligibility == BYPASS_SIDE_EFFECT and rcpt_s2.admitted is False

    # 4. Non-deterministic action NEVER cached
    _, rcpt_nd = bridge.execute_with_reuse(
        plane="gateway",
        operation="op_nondet",
        canonical_input_bytes=b"in_nd",
        compute_fn=compute,
        idempotency_key="idem-nd",
        deterministic=False,
    )
    assert rcpt_nd.eligibility == BYPASS_NON_DETERMINISTIC and rcpt_nd.admitted is False

    # 5. Stale generation in-flight (CAS check) NEVER publishes!
    def mutate_gen_inflight() -> bytes:
        bridge.bump_generation()
        return b"stale-inflight-output"

    out_stale, rcpt_stale = bridge.execute_with_reuse(
        plane="gateway",
        operation="op_stale_cas",
        canonical_input_bytes=b"in_cas",
        compute_fn=mutate_gen_inflight,
        idempotency_key="idem-cas",
    )
    assert out_stale == b"stale-inflight-output"
    assert rcpt_stale.admitted is False
    assert rcpt_stale.route == ROUTE_FALLBACK_FAIL_CLOSED
    assert rcpt_stale.reason == "CAS_STALE_OR_REVOKED_NOT_PUBLISHED"

    # 6. Corrupt SQLite payload trips automatic circuit breaker & fails closed
    out_ok, rcpt_ok = bridge.execute_with_reuse(
        plane="commons",
        operation="op_corrupt_test",
        canonical_input_bytes=b"in_corrupt",
        compute_fn=lambda: b"clean-bytes",
        idempotency_key="idem-clean-1",
    )
    assert out_ok == b"clean-bytes" and rcpt_ok.admitted is True
    with sqlite3.connect(str(tmp_path / "universal.sqlite3")) as conn:
        conn.execute("UPDATE memoria_crystals SET payload_bytes = ? WHERE temporal_key = ?", (b"TAMPERED!", rcpt_ok.temporal_key))
        conn.commit()
    out_rec, rcpt_rec = bridge.execute_with_reuse(
        plane="commons",
        operation="op_corrupt_test",
        canonical_input_bytes=b"in_corrupt",
        compute_fn=lambda: b"clean-bytes",
        idempotency_key="idem-clean-2",
    )
    assert out_rec == b"clean-bytes"
    assert bridge.circuit_open is True
    assert rcpt_rec.admitted is False
    bridge.reset_circuit()
    assert bridge.circuit_open is False

    # 7. Ledger idempotency deduplication
    r_dup = ledger.record_crystallis_universal_receipt(rcpt_d.to_dict())
    assert r_dup["deduplicated"] is True
    assert len(ledger.recent_crystallis_receipts()) >= 3


def test_all_five_beast_systems_wired_default_on_and_kill_switchable(tmp_path: Path) -> None:
    bridge = UniversalCrystallisBridge(db_path=tmp_path / "wired5.sqlite3")
    ledger = ComputeLedger(db_path=str(tmp_path / "wired5_ledger.sqlite3"))

    # 1. Gateway plane
    gw = CrystalReuseGateway()
    gw.crystallis_bridge = bridge
    out1, r1 = gw.crystallis_execute_deterministic(
        operation="gw_op",
        canonical_input_bytes=b"gw-payload",
        compute_fn=lambda: b"gw-answer",
        idempotency_key="gw-1",
        tokens_if_reused=128,
        ledger=ledger,
    )
    out2, r2 = gw.crystallis_execute_deterministic(
        operation="gw_op",
        canonical_input_bytes=b"gw-payload",
        compute_fn=lambda: b"SHOULD_NOT_RUN",
        idempotency_key="gw-2",
        tokens_if_reused=128,
        ledger=ledger,
    )
    assert out1 == b"gw-answer" and r1.route == ROUTE_EXECUTOR_ADMIT
    assert out2 == b"gw-answer" and r2.route == ROUTE_CRYSTAL_REUSE and r2.tokens_avoided == 128

    # Kill-switch disables gateway reuse immediately
    out3, r3 = gw.crystallis_execute_deterministic(
        operation="gw_op",
        canonical_input_bytes=b"gw-payload",
        compute_fn=lambda: b"fresh-when-off",
        idempotency_key="gw-3",
        env={"CRYSTALLIS_ENABLED": "0"},
    )
    assert out3 == b"fresh-when-off" and r3.eligibility == BYPASS_DISABLED

    # 2. Commons plane
    importer = CommonsCrystalImporter(transport=None, registry=None)
    importer.crystallis_bridge = bridge
    c1, cr1 = importer.verify_and_admit_local_crystal(
        crystal_id="cryst-1", payload_bytes=b"commons-verified-bytes", sender_machine_id="acer", ledger=ledger
    )
    c2, cr2 = importer.verify_and_admit_local_crystal(
        crystal_id="cryst-1", payload_bytes=b"DIFF", sender_machine_id="acer", idempotency_key="commons-2", ledger=ledger
    )
    assert c1 == b"commons-verified-bytes" and cr1.route == ROUTE_EXECUTOR_ADMIT
    assert c2 == b"commons-verified-bytes" and cr2.route == ROUTE_CRYSTAL_REUSE

    # 3. Ledger plane recorded receipts from both planes with separate units
    recents = ledger.recent_crystallis_receipts()
    planes_seen = {row["plane"] for row in recents}
    assert {"gateway", "commons"}.issubset(planes_seen)
    assert all(row["money_microusd"] is None for row in recents)

    # 4. Execute plane attribute wired
    ex = Executor()
    assert hasattr(ex, "crystallis_bridge")

    # 5. Interceptor plane default-ON hook wired
    interceptor = InferenceComputeInterceptor(ledger=ledger, universal_crystallis_bridge=bridge)
    ir = SimpleNamespace(
        request_id="req-int-1",
        prompt="deterministic check",
        model="local",
        messages=[{"role": "user", "content": "deterministic check"}],
        metadata={},
    )
    interception = interceptor.begin(ir, "local")
    assert interception.crystallis_universal.get("enabled") is True
    assert interception.crystallis_universal.get("plane") == "interceptor"


def test_paired_economic_reuse_proof_across_wired_stack(tmp_path: Path) -> None:
    """Prove statistically positive 95% LCB net savings through the wired BEAST stack."""
    bridge = UniversalCrystallisBridge(db_path=tmp_path / "econ.sqlite3")
    ledger = ComputeLedger(db_path=str(tmp_path / "econ_ledger.sqlite3"))
    gw = CrystalReuseGateway()
    gw.crystallis_bridge = bridge

    a_bytes, b_bytes = _make_workload(rows=2048, cols=32, seed=77)
    expected = bytes(ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=2048, cols=32, in_a=a_bytes, in_b=b_bytes)["out_bytes"])

    def heavy_local_compute() -> bytes:
        return bytes(ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=2048, cols=32, in_a=a_bytes, in_b=b_bytes)["out_bytes"])

    # Paired trials: Baseline (N=10 fresh computes) vs Wired Crystallis (1 cold admit + 9 warm reuses)
    net_savings: list[float] = []
    mismatches = 0
    for rep in range(5):
        # Fresh generation per replicate so each replicate pays a real cold admission!
        bridge.bump_generation()
        t_b0 = time.perf_counter_ns()
        for _ in range(10):
            b_out = heavy_local_compute()
            if b_out != expected:
                mismatches += 1
        base_ns = time.perf_counter_ns() - t_b0

        t_c0 = time.perf_counter_ns()
        for step in range(10):
            c_out, rcpt = gw.crystallis_execute_deterministic(
                operation="int64_1024x32",
                canonical_input_bytes=a_bytes[:256],
                compute_fn=heavy_local_compute,
                idempotency_key=f"econ-r{rep}-s{step}",
                tokens_if_reused=512,
                ledger=ledger,
            )
            if c_out != expected:
                mismatches += 1
            if step == 0:
                assert rcpt.route == ROUTE_EXECUTOR_ADMIT
            else:
                assert rcpt.route == ROUTE_CRYSTAL_REUSE
        cand_ns = time.perf_counter_ns() - t_c0
        net_savings.append(float(base_ns - cand_ns))

    mean = sum(net_savings) / len(net_savings)
    var = sum((x - mean) ** 2 for x in net_savings) / (len(net_savings) - 1)
    lcb95 = mean - 2.776 * math.sqrt(var / len(net_savings))

    assert mismatches == 0
    assert lcb95 > 0.0, f"expected 95% LCB net savings > 0, got {lcb95}"


def test_identitas_praecalculata_fast_path_fail_closed_and_beats_native_c11(tmp_path: Path) -> None:
    """IDENTITAS PRAECALCULATA skips payload re-hashing on warm hits, fails closed on forged/stale keys, and beats native C11."""
    from app.kernel.crystallis.adapter import CrystallisNativeAdapter, build_native_library

    bridge = UniversalCrystallisBridge(db_path=tmp_path / "praecalculata.sqlite3")
    gw = CrystalReuseGateway()
    gw.crystallis_bridge = bridge

    adapter = CrystallisNativeAdapter(build_native_library())
    rows, cols = 4096, 64
    a_bytes, b_bytes = _make_workload(rows=rows, cols=cols, seed=42)
    in_payload = a_bytes + b_bytes
    precomputed_sha = hashlib.sha256(in_payload).hexdigest()

    def run_native_c11() -> bytes:
        res = adapter.evaluate(
            op_id=ref.OP_INT64_DOT_BLOCK,
            rows=rows,
            cols=cols,
            in_a=a_bytes,
            in_b=b_bytes,
        )
        assert res["status"] == 0
        return bytes(res["out_bytes"])

    # 1. Forged precomputed digest on cold admission MUST fail closed (never admitted!)
    out_bad, rcpt_bad = gw.crystallis_execute_deterministic(
        operation="c11_dot_forged",
        canonical_input_bytes=in_payload,
        compute_fn=run_native_c11,
        idempotency_key="praec-forged-1",
        precomputed_input_sha256="0" * 64,
        input_length_hint=len(in_payload),
    )
    assert out_bad is not None and len(out_bad) == rows * 8
    assert rcpt_bad.admitted is False
    assert rcpt_bad.reason == "PRECOMPUTED_DIGEST_MISMATCH"
    assert rcpt_bad.identity_mode == "IDENTITAS_PRAECALCULATA"

    # 2. Valid IDENTITAS PRAECALCULATA cold admission -> verified warm hit without re-hashing
    pre_key = bridge.build_temporal_key(
        plane="gateway",
        operation="c11_dot_block",
        dependency_serials=("v1",),
        precomputed_input_sha256=precomputed_sha,
        input_length_hint=len(in_payload),
    )
    out_cold, rcpt_cold = gw.crystallis_execute_deterministic(
        operation="c11_dot_block",
        canonical_input_bytes=in_payload,
        compute_fn=run_native_c11,
        idempotency_key="praec-cold-1",
        dependency_serials=("v1",),
        precomputed_identity_key=pre_key,
    )
    assert rcpt_cold.admitted is True
    assert rcpt_cold.identity_mode == "IDENTITAS_PRAECALCULATA"

    # Warm hit carrying ONLY precomputed_identity_key (empty canonical_input_bytes -> zero re-hashing!)
    out_warm, rcpt_warm = gw.crystallis_execute_deterministic(
        operation="c11_dot_block",
        canonical_input_bytes=b"",
        compute_fn=run_native_c11,
        idempotency_key="praec-warm-1",
        dependency_serials=("v1",),
        precomputed_identity_key=pre_key,
    )
    assert out_warm == out_cold
    assert rcpt_warm.route == ROUTE_CRYSTAL_REUSE
    assert rcpt_warm.reason == "MEMORIA_IMMORTALIS_HIT"
    assert rcpt_warm.identity_mode == "IDENTITAS_PRAECALCULATA"

    # 3. Stale precomputed_identity_key after generation bump MUST NOT hit old crystal!
    bridge.bump_generation()
    out_stale, rcpt_stale = gw.crystallis_execute_deterministic(
        operation="c11_dot_block",
        canonical_input_bytes=in_payload,
        compute_fn=run_native_c11,
        idempotency_key="praec-stale-gen",
        dependency_serials=("v1",),
        precomputed_identity_key=pre_key,
    )
    assert out_stale == out_cold
    assert rcpt_stale.route == ROUTE_EXECUTOR_ADMIT
    assert rcpt_stale.generation == bridge.generation

    # 4. Paired benchmark vs RAW NATIVE C11: IDENTITAS PRAECALCULATA warm reuse beats raw C11!
    fresh_key = bridge.build_temporal_key(
        plane="gateway",
        operation="c11_dot_block",
        dependency_serials=("v1",),
        precomputed_input_sha256=precomputed_sha,
        input_length_hint=len(in_payload),
    )
    native_samples = []
    warm_samples = []
    for i in range(10):
        t0 = time.perf_counter_ns()
        ref_out = run_native_c11()
        native_samples.append(time.perf_counter_ns() - t0)

        t1 = time.perf_counter_ns()
        got_out, got_rcpt = gw.crystallis_execute_deterministic(
            operation="c11_dot_block",
            canonical_input_bytes=b"",
            compute_fn=run_native_c11,
            idempotency_key=f"praec-bench-{i}",
            dependency_serials=("v1",),
            precomputed_identity_key=fresh_key,
        )
        warm_samples.append(time.perf_counter_ns() - t1)
        assert got_out == ref_out
        assert got_rcpt.route == ROUTE_CRYSTAL_REUSE
    assert sorted(warm_samples)[5] < sorted(native_samples)[5], (
        f"warm median {sorted(warm_samples)[5]} not < native C11 median {sorted(native_samples)[5]}"
    )


def test_r3_twelve_executor_scenarios_early_displacement_and_native_evaluate(tmp_path: Path, monkeypatch) -> None:
    """Prove all 12 R3 real Executor.execute scenarios, WARM_PYTHON_SCHEMA_CALLS == 0, and TOTAL_NATIVE_EVALUATE_CALLS >= 1."""
    import asyncio
    from app.kernel.compute.compute_ir import DeterministicDisplacementProof
    from app.kernel.compute.compute_ledger import ComputeLedger
    from app.kernel.compute.inference_interceptor import InferenceComputeInterceptor
    from app.kernel.compute.perceive import EdgeKIR
    from app.kernel.execution import execute as execute_module
    from app.kernel.execution.execute import Executor
    from app.kernel.governance.compute_governor import ComputeGovernor
    from app.kernel.governance.deterministic_executor import DeterministicTransformExecutor
    from app.kernel.governance.reason import GovernanceDecision, GovernanceResult

    schema_calls = {"total": 0, "warm": 0}
    in_warm_phase = {"flag": False}

    class InstrumentedTransformExecutor(DeterministicTransformExecutor):
        def execute(self, candidates, work):
            schema_calls["total"] += 1
            if in_warm_phase["flag"]:
                schema_calls["warm"] += 1
            return super().execute(candidates, work)

    transform_executor = InstrumentedTransformExecutor()
    schema = {"type": "object", "required": ["ok"]}
    work_valid = {
        "schema_validation": {
            "instance": {"ok": True},
            "schema": schema,
            "expect_valid": True,
            "complete_task": True,
        }
    }
    work_valid["schema_validation"]["expected_output_sha256"] = transform_executor.execute(["schema_validation"], work_valid)[0].output_sha256

    work_invalid = {
        "schema_validation": {
            "instance": {"missing_ok": 1},
            "schema": schema,
            "expect_valid": False,
            "complete_task": True,
        }
    }
    work_invalid["schema_validation"]["expected_output_sha256"] = transform_executor.execute(["schema_validation"], work_invalid)[0].output_sha256
    schema_calls["total"] = 0

    def make_ir(req_id: str, work: dict, extra_meta: dict | None = None) -> EdgeKIR:
        proof = DeterministicDisplacementProof(
            candidate_name="schema_validation",
            task_class="contract",
            risk_class="low",
            allowed_transform="schema_validation",
            verifier_command="validate_json_schema",
            visible_tests_equal_or_better=True,
            hidden_tests_equal_or_better=True,
            scope_checks_equal_or_better=True,
            rollback_equal_or_better=True,
            security_checks_equal_or_better=True,
            paired_ablation_runs=3,
            confidence=0.99,
            approved_for_enforcement=True,
            policy_version="phase2_v1",
            impact_fingerprint={"state": "active", "reusable": True},
            expected_output_sha256=work["schema_validation"]["expected_output_sha256"],
            proof_id=f"proof_{req_id}",
        )
        meta = {
            "request_id": req_id,
            "task_class": "contract",
            "displacement_proofs": [proof.to_dict()],
            "deterministic_work": work,
        }
        if extra_meta:
            meta.update(extra_meta)
        return EdgeKIR(
            messages=[{"role": "user", "content": "Validate schema"}],
            model="gpt-test",
            metadata=meta,
        )

    interceptor = InferenceComputeInterceptor(
        ComputeGovernor(mode="phase2_enforce"),
        ComputeLedger(str(tmp_path / "r3_compute.db")),
        transform_executor,
    )
    monkeypatch.setattr(execute_module, "compute_interceptor", interceptor)

    bridge = UniversalCrystallisBridge(db_path=tmp_path / "r3_universal.sqlite3")
    executor = Executor()
    executor.crystallis_bridge = bridge

    async def _run() -> None:
        # 1. Governance denial -> stays denied
        r1 = await executor.execute(make_ir("s1", work_valid), GovernanceResult(GovernanceDecision.DENY, reason="blocked"))
        assert r1["error"]["code"].lower() == "request_denied"

        # 2. Approval requirement -> stays paused
        r2 = await executor.execute(
            make_ir("s2", work_valid, {"approval_required": True}),
            GovernanceResult(GovernanceDecision.ALLOW, reason="ok"),
        )
        assert r2["error"]["code"].lower() == "approval_required"

        # 3. Cold computation -> EXECUTOR_COMPUTE_AND_ADMIT, valid=True
        r3 = await executor.execute(make_ir("s3", work_valid), GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        assert r3["result"]["valid"] is True
        assert r3["crystallis_universal"]["route"] == ROUTE_EXECUTOR_ADMIT
        assert schema_calls["total"] == 1

        # 4. Warm reuse -> CRYSTAL_REUSE_HIT AND WARM_PYTHON_SCHEMA_CALLS == 0!
        in_warm_phase["flag"] = True
        r4 = await executor.execute(make_ir("s4", work_valid), GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        in_warm_phase["flag"] = False
        assert r4["result"]["valid"] is True
        assert r4["crystallis_universal"]["route"] == ROUTE_CRYSTAL_REUSE
        assert schema_calls["warm"] == 0, f"expected 0 warm Python schema calls, got {schema_calls['warm']}"

        # 5. Changed computational input (SAME linguistic message, DIFFERENT payload -> valid=False!)
        r5 = await executor.execute(make_ir("s5", work_invalid), GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        assert r5["result"]["valid"] is False, f"expected False got {r5['result']['valid']} MISMATCH"
        assert r5["crystallis_universal"]["route"] == ROUTE_EXECUTOR_ADMIT

        # 6. Policy epoch invalidation -> misses old valid crystal and recomputes
        bridge.bump_policy_epoch()
        r6 = await executor.execute(make_ir("s6", work_valid), GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        assert r6["result"]["valid"] is True
        assert r6["crystallis_universal"]["route"] == ROUTE_EXECUTOR_ADMIT

        # 7. Repeat changed input (under new epoch: cold admit then warm hit with WARM_PYTHON_SCHEMA_CALLS == 0)
        r7a = await executor.execute(make_ir("s7a", work_invalid), GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        assert r7a["result"]["valid"] is False
        assert r7a["crystallis_universal"]["route"] == ROUTE_EXECUTOR_ADMIT
        in_warm_phase["flag"] = True
        r7b = await executor.execute(make_ir("s7b", work_invalid), GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        in_warm_phase["flag"] = False
        assert r7b["result"]["valid"] is False
        assert r7b["crystallis_universal"]["route"] == ROUTE_CRYSTAL_REUSE
        assert schema_calls["warm"] == 0

        # 8. Generation invalidation -> misses and recomputes
        bridge.bump_generation()
        r8 = await executor.execute(make_ir("s8", work_valid), GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        assert r8["result"]["valid"] is True
        assert r8["crystallis_universal"]["route"] == ROUTE_EXECUTOR_ADMIT

        # 9. External side effects -> bypassed, NEVER admitted/reused
        r9 = await executor.execute(
            make_ir("s9", work_valid, {"has_external_side_effects": True}),
            GovernanceResult(GovernanceDecision.ALLOW, reason="ok"),
        )
        assert r9["crystallis_universal"]["admitted"] is False
        assert r9["crystallis_universal"]["route"] == ROUTE_BYPASS_PASSTHROUGH

        # 10. Revocation -> fails closed, does NOT reuse or admit
        bridge.set_revoked(True)
        r10 = await executor.execute(make_ir("s10", work_valid), GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        assert r10["crystallis_universal"]["admitted"] is False
        assert r10["crystallis_universal"]["route"] != ROUTE_CRYSTAL_REUSE
        bridge.set_revoked(False)

        # 11. Plane disable (CRYSTALLIS_PLANE_EXECUTE_ENABLED=0) -> bypassed
        monkeypatch.setenv("CRYSTALLIS_PLANE_EXECUTE_ENABLED", "0")
        r11 = await executor.execute(make_ir("s11", work_valid), GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        assert r11["crystallis_universal"]["route"] == ROUTE_BYPASS_PASSTHROUGH
        monkeypatch.delenv("CRYSTALLIS_PLANE_EXECUTE_ENABLED", raising=False)

        # 12. Global rollback (CRYSTALLIS_ENABLED=0) -> bypassed
        monkeypatch.setenv("CRYSTALLIS_ENABLED", "0")
        r12 = await executor.execute(make_ir("s12", work_valid), GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        assert r12["crystallis_universal"]["route"] == ROUTE_BYPASS_PASSTHROUGH
        monkeypatch.delenv("CRYSTALLIS_ENABLED", raising=False)

        # 13. Real native C11 evaluate() displacement under Executor.execute (TOTAL_NATIVE_EVALUATE_CALLS >= 1!)
        a_nat, b_nat = _make_workload(rows=512, cols=32, seed=123)
        expected_nat = bytes(ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=512, cols=32, in_a=a_nat, in_b=b_nat)["out_bytes"])
        nat_ir_cold = EdgeKIR(
            messages=[{"role": "user", "content": "Native dot block"}],
            model="gpt-test",
            metadata={
                "request_id": "nat-cold",
                "crystallis_native_kernel": {
                    "op_id": ref.OP_INT64_DOT_BLOCK,
                    "rows": 512,
                    "cols": 32,
                    "in_a": a_nat,
                    "in_b": b_nat,
                },
            },
        )
        r_nat_cold = await executor.execute(nat_ir_cold, GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        assert bytes.fromhex(r_nat_cold["out_bytes_hex"]) == expected_nat
        assert r_nat_cold["crystallis_universal"]["route"] == ROUTE_EXECUTOR_ADMIT
        assert bridge.native_evaluate_calls >= 1

        # Warm native hit -> does NOT re-call native evaluate() AND 0 Python schema calls!
        calls_before = bridge.native_evaluate_calls
        in_warm_phase["flag"] = True
        nat_ir_warm = EdgeKIR(
            messages=[{"role": "user", "content": "Native dot block"}],
            model="gpt-test",
            metadata={
                "request_id": "nat-warm",
                "crystallis_native_kernel": {
                    "op_id": ref.OP_INT64_DOT_BLOCK,
                    "rows": 512,
                    "cols": 32,
                    "in_a": a_nat,
                    "in_b": b_nat,
                },
            },
        )
        r_nat_warm = await executor.execute(nat_ir_warm, GovernanceResult(GovernanceDecision.ALLOW, reason="ok"))
        in_warm_phase["flag"] = False
        assert bytes.fromhex(r_nat_warm["out_bytes_hex"]) == expected_nat
        assert r_nat_warm["crystallis_universal"]["route"] == ROUTE_CRYSTAL_REUSE
        assert bridge.native_evaluate_calls == calls_before
        assert schema_calls["warm"] == 0

    asyncio.run(_run())
