"""Comprehensive test suite for Crystallis Stages R20, R21, and R22."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any, Dict

import pytest

from app.kernel.compute.compute_ir import ComputeGateDecision, ComputePlan, ComputeReceipt
from app.kernel.compute.compute_ledger import ComputeLedger
from app.kernel.crystallis import (
    CRYSTALLIS_ABI_VERSION,
    PREDICATE_PRODUCER_MAP,
    PRODUCTION_AUTHORITY,
    CrystallisEvidenceStore,
    CrystallisNativeAdapter,
    CrystallisVerticalSlice,
    build_native_library,
    reference as ref,
)


@pytest.fixture(scope="module")
def native_adapter(tmp_path_factory: pytest.TempPathFactory) -> CrystallisNativeAdapter:
    so_path = tmp_path_factory.mktemp("crystallis_native") / "libcrystallis.so"
    build_native_library(so_path)
    adapter = CrystallisNativeAdapter(so_path)
    assert adapter.available, f"Failed to load native library: {adapter.load_error}"
    return adapter


def test_r20_retention_lookup_synthetic_and_negative_controls(native_adapter: CrystallisNativeAdapter) -> None:
    table = bytearray(ref.R20_TABLE_BYTES)
    table[0 * 100 + 50 - 1] = 4
    table[0 * 100 + 90 - 1] = 0
    table[21 * 100 + 25 - 1] = 1
    raw = bytes(table)

    cases = [
        (0, 50, 0, 1, 1, 0, ref.R20_QUALIFIED),
        (0, 50, 3, 1, 1, 0, ref.R20_QUALIFIED),
        (0, 50, 4, 1, 1, 0, ref.R20_INSUFFICIENT),
        (0, 90, 0, 1, 1, 0, ref.R20_UNAVAILABLE),
        (21, 25, 0, 1, 1, 0, ref.R20_QUALIFIED),
        (21, 25, 1, 1, 1, 0, ref.R20_INSUFFICIENT),
        (42, 50, 0, 1, 1, 0, ref.R20_INVALID),
        (0, 0, 0, 1, 1, 0, ref.R20_INVALID),
        (0, 101, 0, 1, 1, 0, ref.R20_INVALID),
        (0, 50, 181, 1, 1, 0, ref.R20_INVALID),
        (21, 25, 129, 1, 1, 0, ref.R20_INVALID),
        (0, 50, 0, 0, 0, 0, ref.R20_INVALID),
        (0, 50, 0, 1, 2, 0, ref.R20_INVALID),
        (0, 50, 0, 2, 1, 0, ref.R20_INVALID),
        (0, 50, 0, 1, 1, 1, ref.R20_INVALID),
    ]
    for row, pct, k, epoch, current, revoked, expected in cases:
        got_c = native_adapter.retention_lookup(
            data=raw, row=row, pct=pct, k=k, epoch=epoch, current=current, revoked=revoked
        )
        got_py = ref.retention_lookup(
            data=raw, row=row, pct=pct, k=k, epoch=epoch, current=current, revoked=revoked
        )
        assert got_c == got_py == expected

    assert native_adapter.retention_lookup(data=raw[:-1], row=0, pct=50, k=0, epoch=1, current=1, revoked=0) == ref.R20_INVALID
    assert native_adapter.retention_lookup(data=None, row=0, pct=50, k=0, epoch=1, current=1, revoked=0) == ref.R20_INVALID
    bad_table = bytearray(raw)
    bad_table[0] = 255
    assert native_adapter.retention_lookup(data=bytes(bad_table), row=0, pct=1, k=0, epoch=1, current=1, revoked=0) == ref.R20_INVALID


def test_r20_live_valinor_sealed_table_if_present(native_adapter: CrystallisNativeAdapter) -> None:
    r20_dirs = sorted(Path("/home/byron").glob("MACHINA-R20.*"))
    if not r20_dirs:
        pytest.skip("No sealed MACHINA-R20.* directory on host")
    bin_path = r20_dirs[-1] / "retention.bin"
    if not bin_path.is_file():
        pytest.skip("retention.bin not found")
    raw = bin_path.read_bytes()
    assert len(raw) == ref.R20_TABLE_BYTES

    assert native_adapter.retention_lookup(data=raw, row=20, pct=50, k=3, epoch=1, current=1, revoked=0) == ref.R20_QUALIFIED
    assert native_adapter.retention_lookup(data=raw, row=20, pct=50, k=4, epoch=1, current=1, revoked=0) == ref.R20_INSUFFICIENT
    assert native_adapter.retention_lookup(data=raw, row=20, pct=25, k=10, epoch=1, current=1, revoked=0) == ref.R20_QUALIFIED
    assert native_adapter.retention_lookup(data=raw, row=20, pct=25, k=11, epoch=1, current=1, revoked=0) == ref.R20_INSUFFICIENT
    assert native_adapter.retention_lookup(data=raw, row=41, pct=50, k=0, epoch=1, current=1, revoked=0) == ref.R20_UNAVAILABLE

    for row in range(42):
        n = 180 if row < 21 else 128
        for pct in (1, 25, 50, 75, 90, 100):
            for k in (0, 1, 3, 4, 10, 11, n):
                c_val = native_adapter.retention_lookup(data=raw, row=row, pct=pct, k=k, epoch=7, current=7, revoked=0)
                p_val = ref.retention_lookup(data=raw, row=row, pct=pct, k=k, epoch=7, current=7, revoked=0)
                assert c_val == p_val


def test_r21_validate_snapshot_parity(native_adapter: CrystallisNativeAdapter) -> None:
    base = ref.SnapshotInput(
        op_id=ref.OP_BYTE_LANE_PROJECT,
        record_complete=True,
        namespace_hash=0x123456789ABCDEF0,
        generation=5,
        current_generation=5,
        epoch=2,
        current_epoch=2,
        rows=16,
        cols=1,
        byte_len=16,
        max_byte_len=1024,
        lane=3,
        revoked=False,
    )
    variants = [
        base,
        ref.SnapshotInput(**{**base.__dict__, "abi_version": 99}),
        ref.SnapshotInput(**{**base.__dict__, "record_complete": False}),
        ref.SnapshotInput(**{**base.__dict__, "op_id": 999}),
        ref.SnapshotInput(**{**base.__dict__, "namespace_hash": 0}),
        ref.SnapshotInput(**{**base.__dict__, "generation": 4}),
        ref.SnapshotInput(**{**base.__dict__, "epoch": 1}),
        ref.SnapshotInput(**{**base.__dict__, "revoked": True}),
        ref.SnapshotInput(**{**base.__dict__, "lane": 8}),
        ref.SnapshotInput(**{**base.__dict__, "byte_len": 15}),
        ref.SnapshotInput(**{**base.__dict__, "rows": (1 << 40), "cols": (1 << 30)}),
        ref.SnapshotInput(
            op_id=ref.OP_INT64_DOT_BLOCK,
            record_complete=True,
            namespace_hash=1,
            generation=1,
            current_generation=1,
            epoch=1,
            current_epoch=1,
            rows=4,
            cols=3,
            byte_len=4 * 3 * 8,
            max_byte_len=1024,
            lane=0,
        ),
    ]
    for s in variants:
        c_res = native_adapter.validate_snapshot(s)
        py_rc = ref.validate_snapshot(s)
        assert c_res["status"] == py_rc
        assert c_res["production_authority"] == PRODUCTION_AUTHORITY


def test_r21_screen_six_planes_and_trailing_mask(native_adapter: CrystallisNativeAdapter) -> None:
    full = (1 << 64) - 1
    req = [full, full, full]
    res = [full ^ (1 << 3), full, full]
    ver = [full ^ (1 << 7), full, full]
    cmp_ = [full, full ^ (1 << 1), full]
    aut = [full, full, full ^ (1 << 1)]
    rev = [(1 << 10), 0, 0]

    c_out = native_adapter.screen(
        candidate_count=130,
        generation=9,
        current_generation=9,
        global_revoked=False,
        required=req,
        resident=res,
        verified=ver,
        compatible=cmp_,
        authorized=aut,
        revoked=rev,
    )
    py_out = ref.screen(
        candidate_count=130,
        generation=9,
        current_generation=9,
        global_revoked=False,
        required=req,
        resident=res,
        verified=ver,
        compatible=cmp_,
        authorized=aut,
        revoked=rev,
    )
    assert c_out["status"] == py_out["status"] == ref.CRYSTALLIS_OK
    assert c_out["eligible_count"] == py_out["eligible_count"] == 130 - 5
    assert c_out["reason_mask"] == py_out["reason_mask"]
    assert c_out["out_mask"] == py_out["out_mask"]
    assert c_out["out_mask"][2] == 0b01
    assert c_out["generation_read"] == 9
    assert c_out["production_authority"] == PRODUCTION_AUTHORITY

    stale = native_adapter.screen(
        candidate_count=1, generation=8, current_generation=9, global_revoked=False,
        required=[1], resident=[1], verified=[1], compatible=[1], authorized=[1], revoked=[0],
    )
    assert stale["status"] == ref.CRYSTALLIS_ERR_STALE_GENERATION
    revoked = native_adapter.screen(
        candidate_count=1, generation=9, current_generation=9, global_revoked=True,
        required=[1], resident=[1], verified=[1], compatible=[1], authorized=[1], revoked=[0],
    )
    assert revoked["status"] == ref.CRYSTALLIS_ERR_REVOKED


def test_r21_evaluate_byte_lane_graph_and_dot_block(native_adapter: CrystallisNativeAdapter) -> None:
    in_a = bytes([0x00, 0x00, 0xFF, 0xA5, 0x5A])
    present_a = bytes([1, 0, 1, 1, 0])
    for lane in range(8):
        c_res = native_adapter.evaluate(
            op_id=ref.OP_BYTE_LANE_PROJECT, rows=len(in_a), lane=lane, in_a=in_a, present_a=present_a
        )
        py_res = ref.evaluate(
            op_id=ref.OP_BYTE_LANE_PROJECT, rows=len(in_a), lane=lane, in_a=in_a, present_a=present_a
        )
        assert c_res["status"] == py_res["status"] == ref.CRYSTALLIS_OK
        assert c_res["out_bytes"] == py_res["out_bytes"]
        assert c_res["missing_count"] == py_res["missing_count"] == 2
        assert c_res["out_bytes"][0] == 0
        assert c_res["out_bytes"][1] == ref.BYTE_MISSING

    in_b = bytes([0x0F, 0xF0, 0x3C, 0xC3, 0xFF])
    for sub_op in (ref.GRAPH_AND, ref.GRAPH_OR, ref.GRAPH_XOR):
        c_res = native_adapter.evaluate(
            op_id=ref.OP_BYTE_GRAPH_OP,
            rows=len(in_a),
            lane=2,
            sub_op=sub_op,
            in_a=in_a,
            in_b=in_b,
            present_a=present_a,
        )
        py_res = ref.evaluate(
            op_id=ref.OP_BYTE_GRAPH_OP,
            rows=len(in_a),
            lane=2,
            sub_op=sub_op,
            in_a=in_a,
            in_b=in_b,
            present_a=present_a,
        )
        assert c_res["status"] == py_res["status"] == ref.CRYSTALLIS_OK
        assert c_res["out_bytes"] == py_res["out_bytes"]
        assert c_res["missing_count"] == py_res["missing_count"] == 2

    a_mat = struct.pack("<6q", 1, -2, 3, 4, 5, -6)
    b_vec = struct.pack("<3q", 7, 8, 9)
    c_dot = native_adapter.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=2, cols=3, in_a=a_mat, in_b=b_vec)
    py_dot = ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=2, cols=3, in_a=a_mat, in_b=b_vec)
    assert c_dot["status"] == py_dot["status"] == ref.CRYSTALLIS_OK
    assert c_dot["out_bytes"] == py_dot["out_bytes"]
    assert struct.unpack("<2q", c_dot["out_bytes"]) == (18, 14)

    big = struct.pack("<1q", (1 << 62))
    c_ovf = native_adapter.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=1, cols=1, in_a=big, in_b=big)
    py_ovf = ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=1, cols=1, in_a=big, in_b=big)
    assert c_ovf["status"] == py_ovf["status"] == ref.CRYSTALLIS_ERR_OVERFLOW


def test_r21_quote_resilience_and_withdrawal_parity(native_adapter: CrystallisNativeAdapter) -> None:
    q_args = dict(
        tariff_version=1,
        has_committed_history=True,
        veto_active=False,
        repetitions=10,
        saved_checks=5,
        setup_ns=1000,
        extra_ns=50,
        hit_cost_ns=20,
        check_cost_ns=500,
        paired_d1_ns=10_000,
        paired_d2_ns=8_000,
        probe_cost_ns=1_000,
        migration_cost_ns=1_000,
        margin_ns=500,
        uncertainty_ns=500,
        tokens_avoided=120,
        storage_bytes_delta=64,
        money_microusd=0,
        money_observed=False,
    )
    c_q = native_adapter.quote(**q_args)
    py_q = ref.quote(**q_args)
    assert c_q["status"] == py_q["status"] == ref.CRYSTALLIS_OK
    assert c_q["advice"] == py_q["advice"] == ref.ADVICE_SWITCH
    assert c_q["net_advantage_ns"] == py_q["net_advantage_ns"] == 22_500
    assert c_q["max_extra_setup_ns"] == py_q["max_extra_setup_ns"] == 22_499
    assert c_q["ledgers"] == py_q["ledgers"]
    assert c_q["ledgers"]["money_microusd"] is None

    assert native_adapter.quote(**{**q_args, "veto_active": True})["advice"] == ref.ADVICE_STAY
    assert native_adapter.quote(**{**q_args, "has_committed_history": False})["advice"] == ref.ADVICE_UNAVAILABLE

    for active, net, p, m, w, exp in [
        (3, 1000, 100, 50, 600, True),
        (1, 1000, 100, 50, 600, False),
        (3, 0, 100, 50, 0, False),
        (3, 500, 50, 50, 600, False),
        (3, 501, 50, 50, 600, True),
    ]:
        c_r = native_adapter.resilience_gate(
            active_count=active, net_ns=net, probe_cost_ns=p, migration_cost_ns=m, max_active_gross_ns=w
        )
        py_r = ref.resilience_gate(
            active_count=active, net_ns=net, probe_cost_ns=p, migration_cost_ns=m, max_active_gross_ns=w
        )
        assert c_r["status"] == py_r["status"] == ref.CRYSTALLIS_OK
        assert c_r["resilient"] == py_r["resilient"] is exp
        assert c_r["worst_single_deletion_ns"] == py_r["worst_single_deletion_ns"]

    xs = [100, -40, 80, 30, -10, 20]
    for k in range(len(xs) + 1):
        for pct in (1, 25, 50, 75, 100):
            c_w = native_adapter.withdrawal_retention(contributions_ns=xs, k=k, pct=pct)
            py_w = ref.withdrawal_retention(contributions_ns=xs, k=k, pct=pct)
            assert c_w["status"] == py_w["status"] == ref.CRYSTALLIS_OK
            assert c_w["available"] == py_w["available"] is True
            assert c_w["qualified"] == py_w["qualified"]
            assert c_w["worst_removable_ns"] == py_w["worst_removable_ns"]
            assert c_w["worst_remaining_ns"] == py_w["worst_remaining_ns"]
            assert c_w["max_safe_k"] == py_w["max_safe_k"]

    neg_w = native_adapter.withdrawal_retention(contributions_ns=[-50, 20], k=1, pct=50)
    assert neg_w["available"] is False and neg_w["qualified"] is False and neg_w["max_safe_k"] == -1


def test_r21_adapter_fails_closed_when_library_missing(tmp_path: Path) -> None:
    missing = CrystallisNativeAdapter(tmp_path / "does_not_exist.so")
    assert missing.available is False
    assert missing.retention_lookup(data=bytes(4200), row=0, pct=50, k=0, epoch=1, current=1, revoked=0) == ref.R20_INVALID
    q = missing.quote(tariff_version=1, has_committed_history=True)
    assert q["status"] == ref.CRYSTALLIS_ERR_UNAVAILABLE
    assert q["production_authority"] == PRODUCTION_AUTHORITY


def _sample_plan() -> ComputePlan:
    return ComputePlan(
        plan_id="plan-r22-001",
        request_fingerprint="fp-r22-abc123",
        mode="shadow",
        task_class="deterministic_byte_graph",
        provider="local",
        model="crystallis-ref",
        message_count=1,
        input_chars=64,
        estimated_input_tokens=16,
        requested_output_tokens=16,
        deterministic_candidates=["byte_lane_project"],
    )


def _sample_gate(*, allowed: bool = True, decision: str = "allow") -> ComputeGateDecision:
    return ComputeGateDecision(
        gate_id="gate-r22-001",
        plan_id="plan-r22-001",
        mode="shadow",
        decision=decision,
        candidate_decision=decision,
        allowed=allowed,
        enforced=False,
        confidence=1.0,
        ambiguous=False,
        tiebreaker_policy="fail_closed",
        selected_rung="reference",
        recommended_rung="reference",
        reason="r22_test",
    )


def _sample_metadata() -> Dict[str, Any]:
    return {
        "crystallis_namespace": "beast.kernel.deterministic",
        "crystallis_branch": "main",
        "crystallis_generation": 10,
        "crystallis_epoch": 3,
        "crystallis_serial": 1,
        "crystallis_policy_version": "policy-v1",
        "crystallis_dependency_versions": {"dep_a": "1.0.0", "dep_b": "2.1.0"},
    }


def _sample_work() -> Dict[str, Any]:
    return {
        "op_name": "byte_lane_project",
        "op_version": "1.0.0",
        "rows": 4,
        "cols": 1,
        "lane": 1,
        "in_a": bytes([0x00, 0x02, 0xFF, 0x00]),
        "present_a": bytes([1, 1, 1, 0]),
    }


def _seed_prior_ledger_receipts(ledger: ComputeLedger) -> None:
    for idx, lat_ms in enumerate((12.5, 11.0), start=1):
        ledger.record_receipt(
            ComputeReceipt(
                receipt_id=f"prior-rcpt-{idx}",
                plan_id=f"prior-plan-{idx}",
                gate_id=f"prior-gate-{idx}",
                runtime_attempt_id=f"att-{idx}",
                mode="shadow",
                provider="local",
                model="crystallis-ref",
                status="ok",
                provider_execution_requested=False,
                selected_rung="reference",
                recommended_rung="reference",
                input_tokens=16,
                output_tokens=16,
                total_tokens=32,
                latency_ms=lat_ms,
                cost_usd=None,
                early_stopped=False,
            )
        )


def test_r22_acceptance_example_full_lifecycle(
    native_adapter: CrystallisNativeAdapter, tmp_path: Path
) -> None:
    ledger = ComputeLedger(str(tmp_path / "compute_ledger.db"))
    _seed_prior_ledger_receipts(ledger)
    store = CrystallisEvidenceStore(tmp_path / "crystallis_evidence.db")
    vs = CrystallisVerticalSlice(adapter=native_adapter, evidence_store=store, compute_ledger=ledger)

    plan = _sample_plan()
    gate = _sample_gate()
    meta = _sample_metadata()
    work = _sample_work()

    out1 = vs.run_vertical_slice(
        plan=plan,
        gate=gate,
        metadata=meta,
        work=work,
        current_epoch_fn=lambda: 3,
        current_generation_fn=lambda: 10,
        revoked_fn=lambda: False,
        contributions_ns=[500_000, 400_000, 300_000],
        withdrawal_k=1,
        retention_pct=50,
        request_started_iso="2099-01-01T00:00:00+00:00",
    )
    assert out1.status == "verified_advisory"
    assert out1.published is True
    assert out1.native_verified is True
    assert out1.production_authority == PRODUCTION_AUTHORITY
    assert out1.reference_executor_in_control is True
    assert out1.advice == ref.ADVICE_SWITCH
    assert out1.resilience["resilient"] is True
    assert out1.withdrawal["qualified"] is True

    hit = store.lookup_published_hit(out1.snapshot_id, epoch=3)
    assert hit is not None and hit["output_sha256"] == out1.output_sha256

    meta_dep_edited = {
        **meta,
        "crystallis_serial": 2,
        "crystallis_dependency_versions": {"dep_a": "1.0.1", "dep_b": "2.1.0"},
    }
    out2 = vs.run_vertical_slice(
        plan=plan,
        gate=gate,
        metadata=meta_dep_edited,
        work=work,
        current_epoch_fn=lambda: 3,
        current_generation_fn=lambda: 10,
        revoked_fn=lambda: False,
        request_started_iso="2099-01-01T00:00:00+00:00",
    )
    assert out2.status == "verified_advisory"
    assert out2.snapshot_id != out1.snapshot_id

    meta_old_serial = {**meta_dep_edited, "crystallis_serial": 1}
    out_stale = vs.run_vertical_slice(
        plan=plan,
        gate=gate,
        metadata=meta_old_serial,
        work=work,
        current_epoch_fn=lambda: 3,
        current_generation_fn=lambda: 10,
        revoked_fn=lambda: False,
    )
    assert out_stale.status == "discarded_stale"
    assert out_stale.published is False

    revoked_calls = {"n": 0}

    def revoke_mid_flight() -> bool:
        revoked_calls["n"] += 1
        return revoked_calls["n"] >= 2

    out_rev = vs.run_vertical_slice(
        plan=plan,
        gate=gate,
        metadata={**meta_dep_edited, "crystallis_serial": 3},
        work=work,
        current_epoch_fn=lambda: 3,
        current_generation_fn=lambda: 10,
        revoked_fn=revoke_mid_flight,
    )
    assert out_rev.status == "discarded_revoked"
    assert out_rev.published is False

    out_pause = vs.run_vertical_slice(
        plan=plan,
        gate=_sample_gate(allowed=False, decision="approval_required"),
        metadata=meta,
        work=work,
        current_epoch_fn=lambda: 3,
        current_generation_fn=lambda: 10,
        revoked_fn=lambda: False,
    )
    assert out_pause.status == "approval_paused"
    assert out_pause.published is False

    out_deny = vs.run_vertical_slice(
        plan=plan,
        gate=_sample_gate(allowed=False, decision="deny"),
        metadata=meta,
        work=work,
        current_epoch_fn=lambda: 3,
        current_generation_fn=lambda: 10,
        revoked_fn=lambda: False,
    )
    assert out_deny.status == "denied"
    assert out_deny.published is False


def test_r22_unknown_or_corrupt_predicate_disables_optimization(
    native_adapter: CrystallisNativeAdapter, tmp_path: Path
) -> None:
    assert "operation_identity" in PREDICATE_PRODUCER_MAP
    assert "committed_timing_history" in PREDICATE_PRODUCER_MAP

    store = CrystallisEvidenceStore(tmp_path / "pred_test.db")
    vs = CrystallisVerticalSlice(adapter=native_adapter, evidence_store=store)
    plan = _sample_plan()
    gate = _sample_gate()

    meta_corruptions = [
        ("crystallis_namespace", ""),
        ("crystallis_branch", ""),
        ("crystallis_generation", 0),
        ("crystallis_epoch", -1),
        ("crystallis_serial", None),
        ("crystallis_policy_version", ""),
        ("crystallis_dependency_versions", {}),
    ]
    for key, bad_val in meta_corruptions:
        m = _sample_metadata()
        m[key] = bad_val
        res = vs.run_vertical_slice(
            plan=plan,
            gate=gate,
            metadata=m,
            work=_sample_work(),
            current_epoch_fn=lambda: 3,
            current_generation_fn=lambda: 10,
            revoked_fn=lambda: False,
        )
        assert res.status == "unavailable", f"Expected unavailable for corrupt {key}"
        assert res.published is False
        assert res.production_authority == PRODUCTION_AUTHORITY

    work_corruptions = [
        ("op_name", "open_ended_llm_generation"),
        ("op_version", ""),
        ("rows", 0),
        ("lane", 9),
        ("in_a", b""),
    ]
    for key, bad_val in work_corruptions:
        w = _sample_work()
        w[key] = bad_val
        res = vs.run_vertical_slice(
            plan=plan,
            gate=gate,
            metadata=_sample_metadata(),
            work=w,
            current_epoch_fn=lambda: 3,
            current_generation_fn=lambda: 10,
            revoked_fn=lambda: False,
        )
        assert res.status == "unavailable", f"Expected unavailable for corrupt work.{key}"
        assert res.published is False


def test_r22_mismatch_quarantines_and_disables_candidate_family(
    native_adapter: CrystallisNativeAdapter, tmp_path: Path
) -> None:
    class _CorruptedNativeAdapter(CrystallisNativeAdapter):
        def evaluate(self, **kwargs: Any) -> Dict[str, Any]:
            res = super().evaluate(**kwargs)
            res["out_bytes"] = b"\x01\x01\x01\x01"
            return res

    bad_adapter = _CorruptedNativeAdapter(native_adapter.library_path)
    store = CrystallisEvidenceStore(tmp_path / "quarantine.db")
    vs = CrystallisVerticalSlice(adapter=bad_adapter, evidence_store=store)

    res1 = vs.run_vertical_slice(
        plan=_sample_plan(),
        gate=_sample_gate(),
        metadata=_sample_metadata(),
        work=_sample_work(),
        current_epoch_fn=lambda: 3,
        current_generation_fn=lambda: 10,
        revoked_fn=lambda: False,
    )
    assert res1.status == "quarantined_mismatch"
    assert res1.quarantined is True
    assert res1.published is False
    assert store.is_family_disabled("byte_lane_project") is True

    res2 = vs.run_vertical_slice(
        plan=_sample_plan(),
        gate=_sample_gate(),
        metadata={**_sample_metadata(), "crystallis_serial": 2},
        work=_sample_work(),
        current_epoch_fn=lambda: 3,
        current_generation_fn=lambda: 10,
        revoked_fn=lambda: False,
    )
    assert res2.status == "unavailable"
    assert res2.reason == "candidate_family_disabled"
    assert res2.published is False
