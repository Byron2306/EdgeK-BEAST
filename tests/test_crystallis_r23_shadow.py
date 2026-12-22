"""Stage R23 Shadow Mode tests: interceptor integration, causal isolation, fault isolation, and replay."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

import pytest

from app.kernel.compute.compute_ledger import ComputeLedger
from app.kernel.compute.inference_interceptor import InferenceComputeInterceptor
from app.kernel.crystallis import (
    PRODUCTION_AUTHORITY,
    CrystallisEvidenceStore,
    CrystallisNativeAdapter,
    CrystallisShadowObserver,
    CrystallisShadowReplayHarness,
    CrystallisVerticalSlice,
    build_native_library,
    reference as ref,
)


@dataclass
class _DummyIR:
    prompt: str = "deterministic shadow verification"
    model: str = "crystallis-ref"
    max_tokens: int = 64
    messages: List[Dict[str, str]] = field(
        default_factory=lambda: [{"role": "user", "content": "deterministic shadow verification"}]
    )
    metadata: Dict[str, Any] = field(default_factory=dict)


@pytest.fixture(scope="module")
def native_so(tmp_path_factory: pytest.TempPathFactory) -> Path:
    so_path = tmp_path_factory.mktemp("r23_native") / "libcrystallis.so"
    return build_native_library(so_path)


def _crystallis_meta(serial: int = 1, dep_a: str = "1.0.0", **extra: Any) -> Dict[str, Any]:
    meta: Dict[str, Any] = {
        "crystallis_namespace": "beast.r23.shadow",
        "crystallis_branch": "main",
        "crystallis_generation": 1,
        "crystallis_epoch": 1,
        "crystallis_serial": serial,
        "crystallis_policy_version": "policy-r23-v1",
        "crystallis_dependency_versions": {"dep_a": dep_a},
        "crystallis_work": {
            "op_name": "byte_lane_project",
            "op_version": "1.0.0",
            "rows": 4,
            "cols": 1,
            "lane": 1,
            "in_a": bytes([0x00, 0x02, 0xFF, 0x00]),
            "present_a": bytes([1, 1, 1, 0]),
        },
        "crystallis_contributions_ns": [500_000, 400_000, 300_000],
        "crystallis_withdrawal_k": 1,
        "crystallis_retention_pct": 50,
    }
    meta.update(extra)
    return meta


def test_r23_strict_causal_isolation_no_same_request_complete_leak(
    native_so: Path, tmp_path: Path
) -> None:
    ledger = ComputeLedger(str(tmp_path / "causal_ledger.db"))
    store = CrystallisEvidenceStore(tmp_path / "causal_evidence.db")
    adapter = CrystallisNativeAdapter(native_so)
    vs = CrystallisVerticalSlice(adapter=adapter, evidence_store=store, compute_ledger=ledger)
    observer = CrystallisShadowObserver(vertical_slice=vs)
    ic_engine = InferenceComputeInterceptor(ledger=ledger, crystallis_shadow_observer=observer)

    # Request 1: 0 prior committed receipts -> advice MUST be UNAVAILABLE
    ic1 = ic_engine.begin(_DummyIR(metadata=_crystallis_meta(serial=1)), provider="local")
    assert ic1.crystallis_shadow["shadow_status"] == "verified_advisory"
    assert ic1.crystallis_shadow["shadow_advice"] == ref.ADVICE_UNAVAILABLE
    assert ic1.crystallis_shadow["production_authority"] == PRODUCTION_AUTHORITY
    ic_engine.complete(ic1, response={"usage": {"prompt_tokens": 10, "completion_tokens": 10}}, status="ok")

    # Request 2: only 1 prior committed receipt (< 2 needed for R13 paired floor) -> still UNAVAILABLE
    ic2 = ic_engine.begin(_DummyIR(metadata=_crystallis_meta(serial=2)), provider="local")
    assert ic2.crystallis_shadow["shadow_status"] == "verified_advisory"
    assert ic2.crystallis_shadow["shadow_advice"] == ref.ADVICE_UNAVAILABLE
    ic_engine.complete(ic2, response={"usage": {"prompt_tokens": 10, "completion_tokens": 10}}, status="ok")

    # Request 3: 2 strictly prior committed receipts now exist -> R13 paired floor evaluates -> ADVICE_SWITCH
    ic3 = ic_engine.begin(_DummyIR(metadata=_crystallis_meta(serial=3)), provider="local")
    assert ic3.crystallis_shadow["shadow_status"] == "verified_advisory"
    assert ic3.crystallis_shadow["shadow_advice"] == ref.ADVICE_SWITCH
    assert ic3.crystallis_shadow["unexplained_diff"] is False
    ic_engine.complete(ic3, response={"usage": {"prompt_tokens": 10, "completion_tokens": 10}}, status="ok")


def test_r23_fault_isolation_and_kill_switch(
    native_so: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Crashing observer never affects reference interceptor
    class _CrashingObserver:
        def observe_begin(self, **kwargs: Any) -> Dict[str, Any]:
            raise RuntimeError("simulated native segfault")

    ctrl = InferenceComputeInterceptor(ledger=ComputeLedger(str(tmp_path / "ctrl.db")))
    faulty = InferenceComputeInterceptor(
        ledger=ComputeLedger(str(tmp_path / "faulty.db")),
        crystallis_shadow_observer=_CrashingObserver(),
    )
    ir = _DummyIR(metadata=_crystallis_meta(serial=1))
    c_ic = ctrl.begin(ir, "local")
    f_ic = faulty.begin(ir, "local")
    assert ctrl.execution_route(c_ic) == faulty.execution_route(f_ic)
    assert c_ic.gate.decision == f_ic.gate.decision
    assert f_ic.crystallis_shadow["shadow_status"] == "shadow_fault_isolated"
    assert f_ic.crystallis_shadow["production_authority"] == PRODUCTION_AUTHORITY
    assert f_ic.crystallis_shadow["reference_executor_in_control"] is True

    # 2. Missing .so fails closed in shadow without affecting reference route
    missing_store = CrystallisEvidenceStore(tmp_path / "missing_ev.db")
    missing_vs = CrystallisVerticalSlice(
        adapter=CrystallisNativeAdapter(tmp_path / "nope.so"),
        evidence_store=missing_store,
    )
    missing_engine = InferenceComputeInterceptor(
        ledger=ComputeLedger(str(tmp_path / "missing_led.db")),
        crystallis_shadow_observer=CrystallisShadowObserver(vertical_slice=missing_vs),
    )
    m_ic = missing_engine.begin(ir, "local")
    assert missing_engine.execution_route(m_ic) == ctrl.execution_route(c_ic)
    assert m_ic.crystallis_shadow["shadow_status"] == "unavailable"
    assert m_ic.crystallis_shadow["unexplained_diff"] is False

    # 3. Kill-switch CRYSTALLIS_SHADOW_ENABLED=0 disables shadow cleanly
    monkeypatch.setenv("CRYSTALLIS_SHADOW_ENABLED", "0")
    ks_store = CrystallisEvidenceStore(tmp_path / "ks_ev.db")
    ks_vs = CrystallisVerticalSlice(
        adapter=CrystallisNativeAdapter(native_so),
        evidence_store=ks_store,
    )
    ks_engine = InferenceComputeInterceptor(
        ledger=ComputeLedger(str(tmp_path / "ks_led.db")),
        crystallis_shadow_observer=CrystallisShadowObserver(vertical_slice=ks_vs),
    )
    k_ic = ks_engine.begin(ir, "local")
    assert ks_engine.execution_route(k_ic) == ctrl.execution_route(c_ic)
    assert k_ic.crystallis_shadow["shadow_status"] == "disabled_by_kill_switch"
    assert k_ic.crystallis_shadow["unexplained_diff"] is False


def test_r23_mismatch_quarantine_leaves_reference_unaffected(
    native_so: Path, tmp_path: Path
) -> None:
    class _MismatchAdapter(CrystallisNativeAdapter):
        def evaluate(self, **kwargs: Any) -> Dict[str, Any]:
            res = super().evaluate(**kwargs)
            res["out_bytes"] = b"\x01\x01\x01\x01"
            return res

    store = CrystallisEvidenceStore(tmp_path / "mm_ev.db")
    vs = CrystallisVerticalSlice(adapter=_MismatchAdapter(native_so), evidence_store=store)
    obs = CrystallisShadowObserver(vertical_slice=vs)
    ctrl = InferenceComputeInterceptor(ledger=ComputeLedger(str(tmp_path / "mm_ctrl.db")))
    shad = InferenceComputeInterceptor(
        ledger=ComputeLedger(str(tmp_path / "mm_shad.db")),
        crystallis_shadow_observer=obs,
    )

    ir1 = _DummyIR(metadata=_crystallis_meta(serial=1))
    c1 = ctrl.begin(ir1, "local")
    s1 = shad.begin(ir1, "local")
    assert ctrl.execution_route(c1) == shad.execution_route(s1)
    assert s1.crystallis_shadow["shadow_status"] == "quarantined_mismatch"
    assert s1.crystallis_shadow["shadow_quarantined"] is True
    assert s1.crystallis_shadow["unexplained_diff"] is False
    assert store.is_family_disabled("byte_lane_project") is True

    # Subsequent request sees family disabled, reference still unaffected
    ir2 = _DummyIR(metadata=_crystallis_meta(serial=2))
    c2 = ctrl.begin(ir2, "local")
    s2 = shad.begin(ir2, "local")
    assert ctrl.execution_route(c2) == shad.execution_route(s2)
    assert s2.crystallis_shadow["shadow_status"] == "unavailable"
    assert s2.crystallis_shadow["shadow_reason"] == "candidate_family_disabled"


def test_r23_shadow_replay_harness_zero_unexplained_diffs(
    native_so: Path, tmp_path: Path
) -> None:
    ctrl_ledger = ComputeLedger(str(tmp_path / "replay_ctrl.db"))
    shad_ledger = ComputeLedger(str(tmp_path / "replay_shad.db"))
    store = CrystallisEvidenceStore(tmp_path / "replay_ev.db")
    adapter = CrystallisNativeAdapter(native_so)
    vs = CrystallisVerticalSlice(adapter=adapter, evidence_store=store, compute_ledger=shad_ledger)
    observer = CrystallisShadowObserver(vertical_slice=vs)

    ctrl = InferenceComputeInterceptor(ledger=ctrl_ledger)
    shad = InferenceComputeInterceptor(ledger=shad_ledger, crystallis_shadow_observer=observer)
    harness = CrystallisShadowReplayHarness(control_interceptor=ctrl, shadow_interceptor=shad)

    revoked_calls = {"n": 0}

    def _revoke_mid_flight() -> bool:
        revoked_calls["n"] += 1
        return revoked_calls["n"] >= 2

    stream = [
        {"ir": _DummyIR(metadata=_crystallis_meta(serial=1)), "provider": "local"},
        {"ir": _DummyIR(metadata=_crystallis_meta(serial=2)), "provider": "local"},
        {"ir": _DummyIR(metadata=_crystallis_meta(serial=3, dep_a="1.0.1")), "provider": "local"},
        # Stale serial (< 3)
        {"ir": _DummyIR(metadata=_crystallis_meta(serial=1, dep_a="1.0.1")), "provider": "local"},
        # Mid-flight revocation
        {
            "ir": _DummyIR(
                metadata=_crystallis_meta(serial=4, _crystallis_revoked_fn=_revoke_mid_flight)
            ),
            "provider": "local",
        },
        # Non-crystallis normal request (must pass through untouched)
        {"ir": _DummyIR(metadata={}), "provider": "local"},
    ]

    report = harness.replay(stream)
    assert report.total_requests == 6
    assert report.observed_requests == 5
    assert report.verified_advisory_count == 3
    assert report.discarded_stale_count == 1
    assert report.discarded_revoked_count == 1
    assert report.value_diffs == 0
    assert report.approval_diffs == 0
    assert report.error_diffs == 0
    assert report.effect_diffs == 0
    assert report.unexplained_diffs == 0
    assert report.reference_vs_control_diffs == 0
    assert report.causal_violations == 0
    assert report.ledgers["money_microusd"] is None
    assert report.ledgers["storage_bytes"] > 0
    assert report.production_authority == PRODUCTION_AUTHORITY
    assert report.reference_executor_in_control is True
    assert len(observer.list_comparisons()) == 5
