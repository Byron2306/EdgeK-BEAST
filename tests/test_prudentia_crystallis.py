"""Unit & integration tests for PRUDENTIA CRYSTALLIS (5 improvements)."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

from app.kernel.crystallis import (
    BYPASS_APPROVAL_REQUIRED,
    BYPASS_DENIED,
    BYPASS_DISABLED,
    CostEstimate,
    DECISION_STAY,
    DECISION_SWITCH,
    DECISION_UNAVAILABLE,
    FamilyContext,
    LimenComputationisScreen,
    PrudentiaMultiscalaForecaster,
    ROUTE_BYPASS_PASSTHROUGH,
    ROUTE_CRYSTAL_REUSE,
    ROUTE_EXECUTOR_ADMIT,
    STRATEGY_FEDERATED_CRYSTAL,
    STRATEGY_FRESH_PYTHON,
    STRATEGY_INCREMENTAL_CRYSTAL,
    STRATEGY_LOCAL_CRYSTAL,
    STRATEGY_NATIVE_C11,
    ScopedHalfOpenCircuitBreaker,
    StrategyCandidate,
    TempusIncrementalDag,
    UniversalCrystallisBridge,
    WholeEconomyAccountant,
    evaluate_conservative_theorem_f,
    justify_decision,
    minimum_profitable_hit_rate,
    probe_rapl_energy_uj,
    select_conservative_strategy,
    theoretical_expected_cost_ns,
)


def test_prudentia_multiscala_forecaster_separate_histories_and_regime_shift() -> None:
    fc = PrudentiaMultiscalaForecaster(window=24, min_samples=4)
    ctx_a = FamilyContext(family="dot_small", shape_bucket="64x16", size_bucket="small_le4K")
    ctx_d = FamilyContext(family="dag_heavy", shape_bucket="8192x64", size_bucket="huge_gt1M")

    # Insufficient samples -> unavailable (explicit abstention)
    est0 = fc.forecast(route_kind="cold_compute", ctx=ctx_a)
    assert est0.available is False
    assert "INSUFFICIENT_SAMPLES" in est0.reason

    # Feed distinct populations into A and D + separate warm history for D
    for v in (80_000, 82_000, 79_000, 81_000, 80_500, 81_500):
        fc.observe(route_kind="cold_compute", ctx=ctx_a, actual_cost_ns=v)
    for v in (180_000_000, 182_000_000, 179_000_000, 181_000_000, 180_500_000, 181_500_000):
        fc.observe(route_kind="cold_compute", ctx=ctx_d, actual_cost_ns=v)
    for v in (400_000, 410_000, 395_000, 405_000, 402_000):
        fc.observe(route_kind="warm_reuse", ctx=ctx_d, actual_cost_ns=v)

    est_a = fc.forecast(route_kind="cold_compute", ctx=ctx_a)
    est_d_cold = fc.forecast(route_kind="cold_compute", ctx=ctx_d)
    est_d_warm = fc.forecast(route_kind="warm_reuse", ctx=ctx_d)

    assert est_a.available and 75_000 <= est_a.point_forecast_ns <= 85_000
    assert est_d_cold.available and 175_000_000 <= est_d_cold.point_forecast_ns <= 185_000_000
    assert est_d_warm.available and 390_000 <= est_d_warm.point_forecast_ns <= 420_000
    assert not est_d_cold.regime_shift

    # Inject abrupt regime shift (4x slower on recent 4 runs) -> must detect regime shift
    for _ in range(4):
        fc.observe(route_kind="cold_compute", ctx=ctx_d, actual_cost_ns=750_000_000)
    est_d_shifted = fc.forecast(route_kind="cold_compute", ctx=ctx_d)
    assert est_d_shifted.regime_shift is True
    assert est_d_shifted.reason == "ACTIVE_REGIME_SHIFT"


def test_scoped_half_open_circuit_breaker_recovery_and_global_tamper_lock() -> None:
    br = ScopedHalfOpenCircuitBreaker(cooldown_s=0.06, half_open_probes_required=2)

    # Trip only ("execute", "tier_b") -> ("execute", "tier_d") stays unaffected!
    br.trip_scope("execute", "tier_b", "CONTENTION_SPIKE")
    ok_b, r_b = br.allow_reuse("execute", "tier_b")
    ok_d, r_d = br.allow_reuse("execute", "tier_d")
    assert ok_b is False and "SCOPE_CIRCUIT_OPEN" in r_b
    assert ok_d is True and r_d == "CLOSED"

    # After cooldown -> HALF_OPEN -> 2 healthy probes -> CLOSED
    time.sleep(0.08)
    ok_probe, r_probe = br.allow_reuse("execute", "tier_b")
    assert ok_probe is True and r_probe == "HALF_OPEN_PROBE"
    br.record_healthy("execute", "tier_b")
    br.record_healthy("execute", "tier_b")
    ok_rec, r_rec = br.allow_reuse("execute", "tier_b")
    assert ok_rec is True and r_rec == "CLOSED"
    assert br.snapshot()["scopes"]["execute:tier_b"]["recovery_count"] == 1

    # Cryptographic tamper -> permanent global lock across ALL scopes
    br.trip_global_tamper("PROVENANCE_TAMPER_DETECTED")
    ok_all, r_all = br.allow_reuse("execute", "tier_d")
    assert ok_all is False and "GLOBAL_TAMPER_LOCK" in r_all


def test_conservative_theorem_f_switch_stay_unavailable_and_justification() -> None:
    unavail_est = CostEstimate(False, 2, 0, 0, 0, 0, 0, 0, False, "INSUFFICIENT_SAMPLES:2<4")
    fresh_fast = CostEstimate(True, 10, 80_000, 81_000, 80_300, 5_000, 8_000, 15_000, False, "QUALIFIED")
    fresh_heavy = CostEstimate(True, 10, 100_000_000, 101_000_000, 100_300_000, 2_000_000, 4_000_000, 6_000_000, False, "QUALIFIED")
    reuse_warm = CostEstimate(True, 10, 500_000, 510_000, 503_000, 20_000, 40_000, 60_000, False, "QUALIFIED")
    shifted_est = CostEstimate(True, 12, 100_000_000, 200_000_000, 130_000_000, 10_000_000, 20_000_000, 30_000_000, True, "ACTIVE_REGIME_SHIFT")

    # 1. UNAVAILABLE when evidence insufficient
    d_unavail = evaluate_conservative_theorem_f(fresh_est=unavail_est, reuse_est=reuse_warm)
    assert d_unavail.decision == DECISION_UNAVAILABLE

    # 2. UNAVAILABLE when active regime shift
    d_shift = evaluate_conservative_theorem_f(fresh_est=shifted_est, reuse_est=reuse_warm)
    assert d_shift.decision == DECISION_UNAVAILABLE and d_shift.regime_shift is True

    # 3. STAY when fresh (80 us) < reuse (500 us)
    d_stay = evaluate_conservative_theorem_f(fresh_est=fresh_fast, reuse_est=reuse_warm, probing_overhead_ns=25_000)
    assert d_stay.decision == DECISION_STAY and d_stay.predicted_margin_ns < 0

    # 4. SWITCH when fresh_lower (94.3 ms) > reuse_upper (0.588 ms)
    d_switch = evaluate_conservative_theorem_f(fresh_est=fresh_heavy, reuse_est=reuse_warm, probing_overhead_ns=25_000)
    assert d_switch.decision == DECISION_SWITCH and d_switch.predicted_margin_ns > 90_000_000

    j = justify_decision(d_switch, actual_chosen_cost_ns=520_000, reference_fresh_cost_ns=99_000_000)
    assert j["justified"] is True and j["realized_saving_ns"] > 98_000_000


def test_limen_computationis_skips_trivial_work_and_preserves_authorization(tmp_path: Path) -> None:
    bridge = UniversalCrystallisBridge(db_path=tmp_path / "limen.sqlite3")
    ctx = FamilyContext(family="tiny_hash", shape_bucket="tiny", size_bucket="tiny_le64B")
    # Seed qualified fresh history showing tiny_hash takes ~20 us (< 350 us verified reuse floor)
    for _ in range(6):
        bridge.prudentia_forecaster.observe(route_kind="cold_compute", ctx=ctx, actual_cost_ns=20_000)

    out, rec = bridge.execute_with_reuse(
        plane="execute",
        operation="tiny_hash",
        canonical_input_bytes=b"abc",
        compute_fn=lambda: hashlib.sha256(b"abc").digest(),
        idempotency_key="limen-1",
        enable_limen_screen=True,
        shape_bucket="tiny",
    )
    assert out == hashlib.sha256(b"abc").digest()
    assert rec.route == ROUTE_BYPASS_PASSTHROUGH
    assert rec.reason.startswith("PRUDENTIA_LIMEN_STAY:")

    # Authorization / denial / kill-switch MUST still be enforced even with enable_limen_screen=True
    out_den, rec_den = bridge.execute_with_reuse(
        plane="execute",
        operation="tiny_hash",
        canonical_input_bytes=b"abc",
        compute_fn=lambda: b"SHOULD_NOT_RUN",
        idempotency_key="limen-den",
        denied=True,
        enable_limen_screen=True,
        shape_bucket="tiny",
    )
    assert out_den is None and rec_den.eligibility == BYPASS_DENIED

    out_app, rec_app = bridge.execute_with_reuse(
        plane="execute",
        operation="tiny_hash",
        canonical_input_bytes=b"abc",
        compute_fn=lambda: b"SHOULD_NOT_RUN",
        idempotency_key="limen-app",
        approval_required=True,
        enable_limen_screen=True,
        shape_bucket="tiny",
    )
    assert out_app is None and rec_app.eligibility == BYPASS_APPROVAL_REQUIRED

    out_off, rec_off = bridge.execute_with_reuse(
        plane="execute",
        operation="tiny_hash",
        canonical_input_bytes=b"abc",
        compute_fn=lambda: b"off-val",
        idempotency_key="limen-off",
        env={"CRYSTALLIS_ENABLED": "0"},
        enable_limen_screen=True,
        shape_bucket="tiny",
    )
    assert out_off == b"off-val" and rec_off.eligibility == BYPASS_DISABLED


def test_tempus_incremental_dag_1000_nodes_bit_exact_and_temporal_restoration() -> None:
    dag = TempusIncrementalDag(num_nodes=1000, fanout=2, work_rounds_per_node=4)
    root0, full_ns = dag.compute_full()
    ckpt = dag.create_causal_checkpoint("v0_baseline")
    assert ckpt["root_digest"] == root0

    # Edit 2 nodes whose dirty closure is ~12 nodes out of 1,000
    edits = {0: 999999, 18: 888888}
    inc_rec = dag.apply_edits_and_recompute_incremental(edits)
    assert 1 <= inc_rec.dirty_nodes <= 20
    assert inc_rec.c_incremental_total_ns == (
        inc_rec.c_invalidation_ns
        + inc_rec.c_verification_ns
        + inc_rec.c_recompute_dirty_ns
        + inc_rec.c_assembly_ns
    )
    # Bit-exact check against independent full recomputation on the same edited inputs
    full_after_root, _ = dag.compute_full()
    assert inc_rec.root_digest_sha256 == full_after_root
    assert inc_rec.c_incremental_total_ns < full_ns

    # Temporal restoration back to v0_baseline must be bit-exact
    rest = dag.restore_causal_checkpoint("v0_baseline")
    assert rest["bit_exact_restoration"] is True
    assert rest["restored_root_digest"] == root0


def test_conservative_multi_strategy_selector_and_whole_economy_accountant() -> None:
    cands = [
        StrategyCandidate(STRATEGY_FRESH_PYTHON, True, True, CostEstimate(True, 10, 50_000_000, 50_000_000, 50_000_000, 1_000_000, 2_000_000, 3_000_000, False, "QUALIFIED")),
        StrategyCandidate(STRATEGY_NATIVE_C11, True, True, CostEstimate(True, 10, 8_000_000, 8_000_000, 8_000_000, 200_000, 400_000, 600_000, False, "QUALIFIED")),
        StrategyCandidate(STRATEGY_LOCAL_CRYSTAL, True, True, CostEstimate(True, 10, 500_000, 500_000, 500_000, 20_000, 40_000, 60_000, False, "QUALIFIED"), overhead_ns=25_000),
        StrategyCandidate(STRATEGY_INCREMENTAL_CRYSTAL, True, True, CostEstimate(True, 10, 1_200_000, 1_200_000, 1_200_000, 50_000, 100_000, 150_000, False, "QUALIFIED")),
        StrategyCandidate(STRATEGY_FEDERATED_CRYSTAL, False, True, CostEstimate(True, 10, 100_000, 100_000, 100_000, 10_000, 20_000, 30_000, False, "QUALIFIED")),  # unauthorized!
    ]
    sel = select_conservative_strategy(cands)
    # Unauthorized FEDERATED_CRYSTAL must be excluded even though it is cheapest!
    assert sel["selected_strategy"] == STRATEGY_LOCAL_CRYSTAL
    assert sel["decision"] == DECISION_SWITCH

    # Whole-economy formulas & LCB
    h_star = minimum_profitable_hit_rate(c_fresh_ns=10_000_000, w_warm_ns=500_000, a_admit_overhead_ns=1_000_000)
    assert 0.09 < h_star < 0.10
    e_t = theoretical_expected_cost_ns(h=0.5, c_fresh_ns=10_000_000, w_warm_ns=500_000, a_admit_overhead_ns=1_000_000)
    assert e_t == 5_750_000.0

    acc = WholeEconomyAccountant()
    for _ in range(12):
        acc.record_observation(
            adaptive_ns=600_000,
            fixed_baselines_ns={"fresh_python": 50_000_000, "native_c11": 8_000_000},
            cpu_ns=500_000,
            storage_bytes=128,
            network_bytes=0,
        )
    summary = acc.finalize_summary()
    assert summary["best_fixed_eligible_strategy"] == "native_c11"
    assert summary["lcb95_positive"] is True
    assert summary["net_speedup_vs_best_fixed_x"] > 10.0
    e_uj, e_src = probe_rapl_energy_uj()
    assert summary["separate_resource_accounting"]["energy_measurement_source"] == e_src
    if e_uj is None:
        assert summary["separate_resource_accounting"]["energy_uj"] is None


def test_whole_economy_accountant_dual_comparator_exact_reconciliation() -> None:
    acc = WholeEconomyAccountant()
    # Mix blocks where strategy A wins some blocks and strategy B wins other blocks!
    blocks = [
        (500_000, {"fixed_a": 1_000_000, "fixed_b": 1_200_000}),
        (520_000, {"fixed_a": 1_100_000, "fixed_b": 900_000}),
        (480_000, {"fixed_a": 950_000, "fixed_b": 1_300_000}),
        (510_000, {"fixed_a": 1_050_000, "fixed_b": 850_000}),
        (490_000, {"fixed_a": 1_000_000, "fixed_b": 1_100_000}),
    ]
    for adp, fixed in blocks:
        acc.record_observation(adaptive_ns=adp, fixed_baselines_ns=fixed)
    s = acc.finalize_summary()
    g = s["global_best_fixed_comparator"]
    o = s["per_block_best_fixed_oracle_comparator"]
    assert abs(g["aggregate_savings_ms"] - g["sum_of_per_block_savings_ms"]) < 1e-6
    assert abs(o["aggregate_savings_ms"] - o["sum_of_per_block_savings_ms"]) < 1e-6
    assert o["aggregate_savings_ms"] < g["aggregate_savings_ms"]  # oracle is strictly tighter!
    assert o["oracle_winner_counts"]["fixed_a"] == 3 and o["oracle_winner_counts"]["fixed_b"] == 2
    assert g["lcb95_positive"] is True and o["lcb95_positive"] is True
