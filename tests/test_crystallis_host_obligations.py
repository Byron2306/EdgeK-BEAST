"""Adversarial tests closing Crystallis host-level proof-obligation Gaps 1, 2, and 3."""

from __future__ import annotations

import asyncio
import decimal
import hashlib
import sqlite3
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.kernel.crystallis import reference as ref
from app.kernel.crystallis.host_obligations import (
    DOMAIN_EXACT_INT_OR_BYTES,
    DOMAIN_IEEE754_BIT_EXACT_NO_REASSOC,
    compute_plane_bitmask_6,
    enforce_numeric_domain_guard,
    extract_canonical_with_witness,
    run_key_soundness_metamorphic_gate,
)
from app.kernel.crystallis.universal_bridge import (
    ROUTE_CRYSTAL_REUSE,
    ROUTE_EXECUTOR_ADMIT,
    UniversalCrystallisBridge,
)


def test_gap1_metamorphic_key_soundness_gate_zero_collisions() -> None:
    report = run_key_soundness_metamorphic_gate()
    assert report["passed"] is True
    assert report["collisions"] == []
    assert report["distinct_cases_tested"] >= 16
    assert report["envelope_and_dict_order_invariance_ok"] is True
    assert report["opaque_and_nan_fail_closed_ok"] is True


def test_gap1_transfer_witness_verified_on_warm_hit_and_opaque_bypasses_executor(tmp_path: Path, monkeypatch) -> None:
    from app.kernel.compute.compute_ir import DeterministicDisplacementProof
    from app.kernel.compute.compute_ledger import ComputeLedger
    from app.kernel.compute.inference_interceptor import InferenceComputeInterceptor
    from app.kernel.compute.perceive import EdgeKIR
    from app.kernel.execution import execute as execute_module
    from app.kernel.execution.execute import Executor
    from app.kernel.governance.compute_governor import ComputeGovernor
    from app.kernel.governance.deterministic_executor import DeterministicTransformExecutor
    from app.kernel.governance.reason import GovernanceDecision, GovernanceResult

    bridge = UniversalCrystallisBridge(db_path=tmp_path / "gap1.sqlite3")

    # 1. TransferWitness mismatch on warm hit MUST trip circuit breaker and fail closed
    ir_a = SimpleNamespace(messages=[{"role": "user", "content": "Validate"}], model="gpt-test", metadata={"x": 1})
    ir_b = SimpleNamespace(messages=[{"role": "user", "content": "Validate"}], model="gpt-test", metadata={"x": 2})
    raw_a, wit_a, ok_a, _ = extract_canonical_with_witness(ir_a, "openai")
    _, wit_b, ok_b, _ = extract_canonical_with_witness(ir_b, "openai")
    assert ok_a and ok_b and wit_a is not None and wit_b is not None

    out1, r1 = bridge.execute_with_reuse(
        plane="execute",
        operation="wit_test",
        canonical_input_bytes=raw_a,
        compute_fn=lambda: b"answer-a",
        idempotency_key="gap1-1",
        transfer_witness=wit_a,
    )
    assert out1 == b"answer-a" and r1.admitted is True

    # Same key bytes but mismatched TransferWitness -> MUST NOT reuse and MUST trip circuit breaker!
    out2, r2 = bridge.execute_with_reuse(
        plane="execute",
        operation="wit_test",
        canonical_input_bytes=raw_a,
        compute_fn=lambda: b"recomputed-safe",
        idempotency_key="gap1-2",
        transfer_witness=wit_b,
    )
    assert out2 == b"recomputed-safe"
    assert r2.route != ROUTE_CRYSTAL_REUSE
    assert bridge.circuit_open is True
    bridge.reset_circuit()

    # 2. Opaque unserializable object in Executor.execute -> fails closed (never admitted/reused)
    class _OpaqueHandle:
        pass

    tex = DeterministicTransformExecutor()
    work = {"schema_validation": {"instance": {"ok": True}, "schema": {"type": "object", "required": ["ok"]}, "expect_valid": True, "complete_task": True}}
    work["schema_validation"]["expected_output_sha256"] = tex.execute(["schema_validation"], work)[0].output_sha256
    proof = DeterministicDisplacementProof(
        candidate_name="schema_validation", task_class="contract", risk_class="low",
        allowed_transform="schema_validation", verifier_command="validate_json_schema",
        visible_tests_equal_or_better=True, hidden_tests_equal_or_better=True,
        scope_checks_equal_or_better=True, rollback_equal_or_better=True,
        security_checks_equal_or_better=True, paired_ablation_runs=3, confidence=0.99,
        approved_for_enforcement=True, policy_version="phase2_v1",
        impact_fingerprint={"state": "active", "reusable": True},
        expected_output_sha256=work["schema_validation"]["expected_output_sha256"],
        proof_id="p_opaque",
    )
    ci = InferenceComputeInterceptor(ComputeGovernor(mode="phase2_enforce"), ComputeLedger(str(tmp_path / "c.db")), tex)
    monkeypatch.setattr(execute_module, "compute_interceptor", ci)
    ex = Executor()
    ex.crystallis_bridge = bridge
    opaque_ir = EdgeKIR(
        messages=[{"role": "user", "content": "Validate schema"}],
        model="gpt-test",
        metadata={"request_id": "op1", "task_class": "contract", "displacement_proofs": [proof.to_dict()], "deterministic_work": work, "opaque_handle": _OpaqueHandle()},
    )
    resp = asyncio.run(ex.execute(opaque_ir, GovernanceResult(GovernanceDecision.ALLOW, reason="ok")))
    assert resp["crystallis_universal"]["admitted"] is False
    assert resp["crystallis_universal"]["route"] != ROUTE_CRYSTAL_REUSE


def test_gap2_out_of_band_sqlite_update_delete_insert_detected_and_fails_closed(tmp_path: Path) -> None:
    # Case A: Forged out-of-band UPDATE modifying BOTH payload_bytes AND payload_sha256!
    db_a = tmp_path / "oob_update.sqlite3"
    b_a = UniversalCrystallisBridge(db_path=db_a)
    out1, r1 = b_a.execute_with_reuse(
        plane="gateway", operation="oob_op", canonical_input_bytes=b"in-a",
        compute_fn=lambda: b"legit-payload", idempotency_key="oob-u1",
    )
    assert out1 == b"legit-payload" and r1.admitted is True
    forged = b"FORGED-PAYLOAD"
    forged_sha = hashlib.sha256(forged).hexdigest()
    with sqlite3.connect(str(db_a)) as conn:
        conn.execute("UPDATE memoria_crystals SET payload_bytes = ?, payload_sha256 = ? WHERE temporal_key = ?", (forged, forged_sha, r1.temporal_key))
        conn.commit()
    ok_chain, reason_chain, _ = b_a.event_chain.verify_chain_and_records()
    assert ok_chain is False and "OUT_OF_BAND_CHAIN_PAYLOAD_MISMATCH" in reason_chain
    out2, r2 = b_a.execute_with_reuse(
        plane="gateway", operation="oob_op", canonical_input_bytes=b"in-a",
        compute_fn=lambda: b"legit-payload", idempotency_key="oob-u2",
    )
    assert out2 == b"legit-payload"
    assert r2.route != ROUTE_CRYSTAL_REUSE
    assert b_a.circuit_open is True

    # Case B: Out-of-band SQLite DELETE of an admitted crystal row
    db_b = tmp_path / "oob_delete.sqlite3"
    b_b = UniversalCrystallisBridge(db_path=db_b)
    _, rb = b_b.execute_with_reuse(
        plane="gateway", operation="oob_del", canonical_input_bytes=b"in-b",
        compute_fn=lambda: b"keep-me", idempotency_key="oob-d1",
    )
    with sqlite3.connect(str(db_b)) as conn:
        conn.execute("DELETE FROM memoria_crystals WHERE temporal_key = ?", (rb.temporal_key,))
        conn.commit()
    ok_del, reason_del, _ = b_b.event_chain.verify_chain_and_records()
    assert ok_del is False and "OUT_OF_BAND_UNRECORDED_DELETE" in reason_del

    # Case C: Out-of-band SQLite INSERT bypassing event chain
    db_c = tmp_path / "oob_insert.sqlite3"
    b_c = UniversalCrystallisBridge(db_path=db_c)
    b_c.execute_with_reuse(
        plane="gateway", operation="oob_ins", canonical_input_bytes=b"in-c",
        compute_fn=lambda: b"real", idempotency_key="oob-i1",
    )
    rogue = b"rogue-crystal"
    with sqlite3.connect(str(db_c)) as conn:
        conn.execute(
            "INSERT INTO memoria_crystals (temporal_key, op_id, abi_version, lib_sha256, policy_epoch, generation, task_id, sender_machine_id, payload_sha256, payload_bytes, admitted_at_utc, revoked) VALUES (?, 2, 1, 'x', 1, 1, 'rogue', 'rogue', ?, ?, '2026-12-22T00:00:00Z', 0)",
            ("f" * 64, hashlib.sha256(rogue).hexdigest(), rogue),
        )
        conn.commit()
    ok_ins, reason_ins, _ = b_c.event_chain.verify_chain_and_records()
    assert ok_ins is False and "OUT_OF_BAND_UNRECORDED_INSERT" in reason_ins


def test_gap2_host_state_seal_6plane_bitmask_and_on_disk_so_drift(tmp_path: Path) -> None:
    mask_all, g_on, _ = compute_plane_bitmask_6({})
    assert g_on is True and mask_all == 0b111111
    mask_off, g_off, _ = compute_plane_bitmask_6({"CRYSTALLIS_ENABLED": "0"})
    assert g_off is False and mask_off == 0
    mask_no_exec, _, flags_no_exec = compute_plane_bitmask_6({"CRYSTALLIS_PLANE_EXECUTE_ENABLED": "0"})
    assert flags_no_exec["execute"] is False and (mask_no_exec & 1) == 0

    bridge = UniversalCrystallisBridge(db_path=tmp_path / "drift.sqlite3")
    fake_so = tmp_path / "libcrystallis_copy.so"
    fake_so.write_bytes(b"original-so-bytes")
    bridge._lib_so_path = fake_so
    bridge._lib_sha256 = hashlib.sha256(b"original-so-bytes").hexdigest()
    bridge._disk_sha_cache = None
    _, ok1, _ = bridge.capture_host_state_seal(verify_disk_binary=True)
    assert ok1 is True

    # Simulate silent on-disk replacement of libcrystallis.so!
    fake_so.write_bytes(b"TAMPERED-ON-DISK-SO-BYTES-CHANGED-LEN")
    bridge._disk_sha_cache = None
    _, ok2, reason2 = bridge.capture_host_state_seal(verify_disk_binary=True)
    assert ok2 is False and reason2 == "HOST_LIB_ON_DISK_SHA_DRIFT"
    assert bridge.circuit_open is True


def test_gap3_provenance_chain_tamper_and_epsilon_breach_block_reuse_and_theorem_f(tmp_path: Path) -> None:
    # Case A: Insufficient calibrated samples (< 5) -> theorem_f_certified MUST be False!
    db_p = tmp_path / "prov_tamper.sqlite3"
    bp = UniversalCrystallisBridge(db_path=db_p)
    bp.execute_with_reuse(
        plane="gateway", operation="prov_op", canonical_input_bytes=b"p-in",
        compute_fn=lambda: b"p-out", idempotency_key="prov-1",
    )
    ok_insuf, reason_insuf, info_insuf = bp.provenance.verify_empirical_epsilon_bound(require_certified=True)
    assert ok_insuf is False and reason_insuf == "INSUFFICIENT_CALIBRATED_FORECAST_SAMPLES"
    assert info_insuf["theorem_f_certified"] is False

    # Case B: Tampering with a chained provenance row -> detected, blocks Theorem F + trips circuit breaker
    with sqlite3.connect(str(db_p)) as conn:
        conn.execute("UPDATE crystallis_provenance_chain SET actual_cost_ns = 1 WHERE seq = 1")
        conn.commit()
    ok_post, reason_post, info_post = bp.provenance.verify_empirical_epsilon_bound()
    assert ok_post is False and (
        "PROVENANCE_RESIDUAL_ARITHMETIC_MISMATCH" in reason_post
        or "PROVENANCE_TAMPER_DETECTED" in reason_post
    )
    assert info_post["theorem_f_certified"] is False
    _, r_after = bp.execute_with_reuse(
        plane="gateway", operation="prov_op", canonical_input_bytes=b"p-in",
        compute_fn=lambda: b"p-out", idempotency_key="prov-2",
    )
    assert r_after.route != ROUTE_CRYSTAL_REUSE
    assert bp.circuit_open is True

    # Case C: Real forecast-error breach (|C_hat - C| / C > epsilon_bound) disables reuse & blocks Theorem F
    db_e = tmp_path / "eps_breach.sqlite3"
    be = UniversalCrystallisBridge(db_path=db_e)
    be._epsilon_bound_ppm = 100_000.0  # 10% bound
    be.execute_with_reuse(
        plane="gateway", operation="eps_op", canonical_input_bytes=b"e-in",
        compute_fn=lambda: b"e-out", idempotency_key="eps-1",
    )
    # Record 6 calibrated runs with a real 100% forecast miss (C_hat=2_000_000 vs C=1_000_000 -> 1,000,000 ppm!)
    for idx in range(6):
        fc = be.provenance.commit_forecast(
            plane="gateway", operation="eps_op", route_kind="warm_reuse",
            key_sha256="k", forecast_cost_ns=2_000_000, is_cold_prior=False,
        )
        be.provenance.record_run(
            commitment=fc, lib_sha256=be.lib_sha256, output_sha256="o", actual_cost_ns=1_000_000,
        )
    ok_eps, reason_eps, info_eps = be.provenance.verify_empirical_epsilon_bound(epsilon_bound_ppm=100_000.0)
    assert ok_eps is False and "EMPIRICAL_EPSILON_BREACH" in reason_eps
    assert info_eps["theorem_f_certified"] is False
    assert info_eps["median_residual_ppm"] == 1_000_000.0
    _, r_eps = be.execute_with_reuse(
        plane="gateway", operation="eps_op", canonical_input_bytes=b"e-in",
        compute_fn=lambda: b"e-out", idempotency_key="eps-2",
    )
    assert r_eps.route != ROUTE_CRYSTAL_REUSE
    assert be.circuit_open is True


def test_gap3_pre_execution_forecast_commitment_and_real_nonzero_residuals(tmp_path: Path) -> None:
    # 1. Verify ZERO hardcoded residual_error_ppm=0.0 calls exist in universal_bridge.py!
    ub_src = (Path(__file__).resolve().parents[1] / "app/kernel/crystallis/universal_bridge.py").read_text(encoding="utf-8")
    assert "residual_error_ppm=0.0" not in ub_src

    # 2. Run real warm hits & verify pre-execution commitment timestamps, causal order, and real non-zero residuals!
    db_r = tmp_path / "real_residuals.sqlite3"
    br = UniversalCrystallisBridge(db_path=db_r)
    for i in range(12):
        br.execute_with_reuse(
            plane="gateway",
            operation="real_res_op",
            canonical_input_bytes=b"real-in",
            compute_fn=lambda: b"real-out",
            idempotency_key=f"real-{i}",
        )
    chain_ok, chain_reason, count = br.provenance.verify_provenance_chain()
    assert chain_ok is True and chain_reason == "PROVENANCE_CHAIN_VERIFIED" and count == 12

    with sqlite3.connect(str(db_r)) as conn:
        rows = conn.execute(
            "SELECT committed_monotonic_ns, post_monotonic_ns, forecast_cost_ns, actual_cost_ns, abs_residual_ns, residual_error_ppm, forecast_commitment_sha256 FROM crystallis_provenance_chain"
        ).fetchall()
    assert len(rows) == 12
    for c_mono, p_mono, fc_ns, act_ns, abs_ns, rppm, csha in rows:
        assert p_mono >= c_mono
        assert fc_ns > 0 and act_ns > 0
        assert abs_ns == abs(fc_ns - act_ns)
        assert abs(rppm - (1_000_000.0 * abs_ns / act_ns)) < 1e-2
        assert len(csha) == 64

    _, _, summary = br.provenance.verify_empirical_epsilon_bound(epsilon_bound_ppm=2_000_000.0)
    assert summary["calibrated_entries"] >= 10
    assert summary["cold_prior_entries"] >= 1
    assert summary["median_residual_ppm"] > 0.0
    assert summary["p95_residual_ppm"] > 0.0
    assert summary["median_abs_residual_ns"] > 0


def test_gap3_exact_integer_guard_rejects_floats_and_tags_ieee754_no_reassoc(tmp_path: Path) -> None:
    ok_int, _ = enforce_numeric_domain_guard(512, 32, 0, b"\x01\x02")
    assert ok_int is True
    for bad in (1.5, float("nan"), float("inf"), decimal.Decimal("1.25"), [1, 2.0]):
        ok_f, reason_f = enforce_numeric_domain_guard(bad)
        assert ok_f is False and "REJECT_FLOAT_NON_ASSOCIATIVE" in reason_f

    bridge = UniversalCrystallisBridge(db_path=tmp_path / "num_guard.sqlite3")
    with pytest.raises(ValueError, match="REJECT_FLOAT_NON_ASSOCIATIVE"):
        bridge.execute_native_kernel(
            plane="execute", op_id=ref.OP_INT64_DOT_BLOCK, rows=4.0, cols=2,
            in_a=struct.pack("<8q", *range(8)), in_b=struct.pack("<2q", 1, 2),
            idempotency_key="float-reject-1",
        )

    # Python payload with finite IEEE-754 float is tagged IEEE754_BIT_EXACT_NO_REASSOC (never Theorem J!)
    ir_flt = SimpleNamespace(messages=[{"role": "user", "content": "calc"}], model="gpt-test", metadata={"alpha": 0.25})
    _, w_flt, ok_wf, _ = extract_canonical_with_witness(ir_flt, "openai")
    assert ok_wf and w_flt is not None and w_flt.numeric_domain == DOMAIN_IEEE754_BIT_EXACT_NO_REASSOC

    ir_int = SimpleNamespace(messages=[{"role": "user", "content": "calc"}], model="gpt-test", metadata={"alpha": 25})
    _, w_int, ok_wi, _ = extract_canonical_with_witness(ir_int, "openai")
    assert ok_wi and w_int is not None and w_int.numeric_domain == DOMAIN_EXACT_INT_OR_BYTES
