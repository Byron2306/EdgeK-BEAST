"""Stage R25 tests: default-OFF release gate, authorization verification, circuit breaker, rollback drill, and dossier."""

from __future__ import annotations

import subprocess
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

import pytest

from app.kernel.crystallis import (
    DEFAULT_RELEASE_FLAG,
    RELEASE_PRODUCTION_AUTHORITY,
    CrystallisEvidenceStore,
    CrystallisNativeAdapter,
    CrystallisReleaseGate,
    IsolatedNativeSelector,
    ReleaseAuthorizationRecord,
    build_native_library,
    create_release_authorization,
    file_sha256,
    generate_r25_release_dossier,
    is_release_flag_enabled,
    reference as ref,
    run_rollback_drill,
)


@pytest.fixture(scope="module")
def native_so(tmp_path_factory: pytest.TempPathFactory) -> Path:
    so_path = tmp_path_factory.mktemp("r25_native") / "libcrystallis.so"
    return build_native_library(so_path)


def _valid_auth(so_path: Path, **overrides: Any) -> ReleaseAuthorizationRecord:
    kwargs: Dict[str, Any] = dict(
        authorization_id="auth-r25-001",
        authorized_by="Byron Bunt",
        git_commit="f05331cf",
        native_lib_sha256=file_sha256(so_path),
        ttl_hours=24,
        max_tail_latency_ns=20_000_000,
        max_consecutive_fallbacks=3,
        revocation_epoch=1,
    )
    kwargs.update(overrides)
    return create_release_authorization(**kwargs)


def test_r25_default_off_and_authorization_failures(native_so: Path, tmp_path: Path) -> None:
    assert is_release_flag_enabled({}) is False
    assert DEFAULT_RELEASE_FLAG == "OFF"

    in_a = bytes([0x00, 0x02, 0xFF, 0x00])
    present_a = bytes([1, 1, 1, 0])
    expected = bytes([0, 1, 1, ref.BYTE_MISSING])

    def _mk_gate(name: str, auth: Any) -> CrystallisReleaseGate:
        sel = IsolatedNativeSelector(
            adapter=CrystallisNativeAdapter(native_so),
            evidence_store=CrystallisEvidenceStore(tmp_path / f"{name}.db"),
        )
        return CrystallisReleaseGate(selector=sel, authorization=auth)

    # 1. Default OFF (even with valid authorization) -> reference_only
    g_off = _mk_gate("off", _valid_auth(native_so))
    r_off = g_off.execute(
        request_id="off-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1, env={}
    )
    assert r_off.selected_path == "reference_only"
    assert r_off.reason == "RELEASE_FLAG_OFF"
    assert r_off.output_bytes == expected
    assert r_off.production_authority == RELEASE_PRODUCTION_AUTHORITY

    # 2. Missing authorization -> AUTH_MISSING_OR_TAMPERED
    g_none = _mk_gate("none", None)
    r_none = g_none.execute(
        request_id="none-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1,
        env={"CRYSTALLIS_RELEASE_ENABLED": "1"},
    )
    assert r_none.selected_path == "reference_only"
    assert r_none.reason == "AUTH_MISSING_OR_TAMPERED"

    # 3. Tampered authorization digest -> AUTH_MISSING_OR_TAMPERED
    good = _valid_auth(native_so)
    tampered = ReleaseAuthorizationRecord(**{**asdict(good), "authorized_by": "Mallory"})
    g_tamp = _mk_gate("tamp", tampered)
    r_tamp = g_tamp.execute(
        request_id="tamp-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1,
        env={"CRYSTALLIS_RELEASE_ENABLED": "1"},
    )
    assert r_tamp.reason == "AUTH_MISSING_OR_TAMPERED"

    # 4. Expired authorization -> AUTH_EXPIRED_OR_NOT_YET_VALID
    past = datetime.now(timezone.utc) - timedelta(hours=48)
    expired = _valid_auth(native_so, issued_dt=past, expires_dt=past + timedelta(hours=1))
    g_exp = _mk_gate("exp", expired)
    r_exp = g_exp.execute(
        request_id="exp-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1,
        env={"CRYSTALLIS_RELEASE_ENABLED": "1"},
    )
    assert r_exp.reason == "AUTH_EXPIRED_OR_NOT_YET_VALID"

    # 5. Wrong ABI & wrong epoch & non-allowlisted kernel
    g_abi = _mk_gate("abi", _valid_auth(native_so, abi_version=99))
    assert g_abi.execute(
        request_id="abi-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1,
        env={"CRYSTALLIS_RELEASE_ENABLED": "1"},
    ).reason == "AUTH_ABI_MISMATCH"

    g_ep = _mk_gate("ep", _valid_auth(native_so, revocation_epoch=1))
    assert g_ep.execute(
        request_id="ep-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1,
        current_epoch_fn=lambda: 2, env={"CRYSTALLIS_RELEASE_ENABLED": "1"},
    ).reason == "AUTH_EPOCH_MISMATCH"

    g_ok = _mk_gate("ok", _valid_auth(native_so))
    r_non = g_ok.execute(
        request_id="non-1", op_name="byte_graph_op", in_a=in_a, in_b=in_a, rows=4, lane=1, sub_op=ref.GRAPH_AND,
        env={"CRYSTALLIS_RELEASE_ENABLED": "1"},
    )
    assert r_non.selected_path == "reference_only"
    assert r_non.reason == "KERNEL_NOT_IN_RELEASE_ALLOWLIST"

    # 6. Authorized narrow happy path
    r_ok = g_ok.execute(
        request_id="ok-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1,
        env={"CRYSTALLIS_RELEASE_ENABLED": "1"},
    )
    assert r_ok.selected_path == "native_isolated"
    assert r_ok.circuit_state == "CLOSED"
    assert r_ok.output_bytes == expected
    assert len(g_ok.list_audit_rows()) == 2


def test_r25_circuit_breaker_trips_on_all_four_conditions_and_resets(
    native_so: Path, tmp_path: Path
) -> None:
    in_a = bytes([0x00, 0x02, 0xFF, 0x00])
    present_a = bytes([1, 1, 1, 0])
    on_env = {"CRYSTALLIS_RELEASE_ENABLED": "1"}

    # (a) 1 value mismatch -> immediate OPEN
    class _MismatchAdapter(CrystallisNativeAdapter):
        def evaluate(self, **kwargs: Any) -> Dict[str, Any]:
            r = super().evaluate(**kwargs)
            r["out_bytes"] = b"\x01\x01\x01\x01"
            return r

    g_mm = CrystallisReleaseGate(
        selector=IsolatedNativeSelector(
            adapter=_MismatchAdapter(native_so),
            evidence_store=CrystallisEvidenceStore(tmp_path / "cb_mm.db"),
        ),
        authorization=_valid_auth(native_so),
    )
    r1 = g_mm.execute(request_id="mm-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1, env=on_env)
    assert r1.circuit_state == "OPEN"
    assert g_mm.get_circuit_state().trip_reason == "VALUE_MISMATCH_QUARANTINED"
    r2 = g_mm.execute(request_id="mm-2", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1, serial=2, env=on_env)
    assert r2.selected_path == "reference_only"
    assert r2.reason.startswith("CIRCUIT_BREAKER_OPEN:")

    # (b) Consecutive fallback threshold (3 stale generation fallbacks -> OPEN)
    g_fb = CrystallisReleaseGate(
        selector=IsolatedNativeSelector(
            adapter=CrystallisNativeAdapter(native_so),
            evidence_store=CrystallisEvidenceStore(tmp_path / "cb_fb.db"),
        ),
        authorization=_valid_auth(native_so, max_consecutive_fallbacks=3),
    )
    for i in range(1, 4):
        rf = g_fb.execute(
            request_id=f"fb-{i}", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1,
            serial=i, generation=1, current_generation_fn=lambda: 99, env=on_env,
        )
    assert rf.circuit_state == "OPEN"
    assert g_fb.get_circuit_state().trip_reason == "CONSECUTIVE_FALLBACK_THRESHOLD"

    # (c) 2 consecutive tail-latency SLA breaches -> OPEN, then explicit operator reset -> CLOSED
    g_tail = CrystallisReleaseGate(
        selector=IsolatedNativeSelector(
            adapter=CrystallisNativeAdapter(native_so),
            evidence_store=CrystallisEvidenceStore(tmp_path / "cb_tail.db"),
        ),
        authorization=_valid_auth(native_so, max_tail_latency_ns=1_000_000),
    )
    t1 = g_tail.execute(
        request_id="tail-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1,
        serial=1, simulated_wall_ns=5_000_000, env=on_env,
    )
    assert t1.circuit_state == "CLOSED"
    t2 = g_tail.execute(
        request_id="tail-2", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1,
        serial=2, simulated_wall_ns=5_000_000, env=on_env,
    )
    assert t2.circuit_state == "OPEN"
    assert g_tail.get_circuit_state().trip_reason == "TAIL_LATENCY_SLA_BREACH"

    # Explicit operator reset re-closes breaker
    g_tail.reset_circuit_breaker(operator="byron", reason="latency_resolved")
    assert g_tail.get_circuit_state().state == "CLOSED"
    t3 = g_tail.execute(
        request_id="tail-3", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1,
        serial=3, simulated_wall_ns=100_000, env=on_env,
    )
    assert t3.selected_path == "native_isolated"
    assert t3.circuit_state == "CLOSED"

    # (d) .so SHA-256 hash drift -> immediate OPEN
    g_drift = CrystallisReleaseGate(
        selector=IsolatedNativeSelector(
            adapter=CrystallisNativeAdapter(native_so),
            evidence_store=CrystallisEvidenceStore(tmp_path / "cb_drift.db"),
        ),
        authorization=_valid_auth(native_so, native_lib_sha256="0" * 64),
    )
    rd = g_drift.execute(
        request_id="drift-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1, env=on_env
    )
    assert rd.selected_path == "reference_only"
    assert rd.reason == "NATIVE_LIB_HASH_DRIFT"
    assert rd.circuit_state == "OPEN"


def test_r25_rollback_drill_and_sealed_dossier(native_so: Path, tmp_path: Path) -> None:
    ad = CrystallisNativeAdapter(native_so)
    drill = run_rollback_drill(adapter=ad, work_dir=tmp_path / "drill")
    assert drill["status"] == "PASS"
    assert drill["reversible_without_migration"] is True
    assert drill["sqlite_integrity"] == "ok"

    dossier_dir = tmp_path / "dossier"
    dossier = generate_r25_release_dossier(
        output_dir=dossier_dir,
        adapter=ad,
        git_commit="test-sha",
        trials=40,
        large_rows=65536,
    )
    assert dossier["overall_status"] == "QUALIFIED_CANDIDATE_AWAITING_EXPLICIT_RELEASE"
    assert dossier["default_feature_flag"] == "OFF"
    assert dossier["production_authority"] == RELEASE_PRODUCTION_AUTHORITY
    assert dossier["reversible_without_migration"] is True
    assert (dossier_dir / "R25_RELEASE_DOSSIER.json").is_file()
    assert (dossier_dir / "SHA256SUMS").is_file()

    chk = subprocess.run(
        ["sha256sum", "--strict", "--quiet", "-c", "SHA256SUMS"],
        cwd=str(dossier_dir),
        capture_output=True,
    )
    assert chk.returncode == 0
