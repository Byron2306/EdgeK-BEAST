"""Stage R24 tests: controlled native selection in isolation, SIGKILL recovery, and paired cost LCB."""

from __future__ import annotations

import sqlite3
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

from app.kernel.crystallis import (
    EXECUTION_MODE_ISOLATED,
    PRODUCTION_AUTHORITY,
    CrystallisEvidenceStore,
    CrystallisNativeAdapter,
    IsolatedNativeSelector,
    PairedCostBenchmark,
    build_native_library,
    reference as ref,
)


@pytest.fixture(scope="module")
def native_so(tmp_path_factory: pytest.TempPathFactory) -> Path:
    so_path = tmp_path_factory.mktemp("r24_native") / "libcrystallis.so"
    return build_native_library(so_path)


def test_r24_single_kernel_allowlist_and_happy_path(native_so: Path, tmp_path: Path) -> None:
    store = CrystallisEvidenceStore(tmp_path / "r24_allow.db")
    sel = IsolatedNativeSelector(adapter=CrystallisNativeAdapter(native_so), evidence_store=store)

    in_a = bytes([0x00, 0x02, 0xFF, 0x00])
    present_a = bytes([1, 1, 1, 0])

    # Allowlisted kernel: byte_lane_project -> native_isolated
    res = sel.execute(
        request_id="req-happy-1",
        op_name="byte_lane_project",
        in_a=in_a,
        present_a=present_a,
        rows=4,
        lane=1,
        serial=1,
    )
    assert res.selected_path == "native_isolated"
    assert res.reason == "isolated_native_verified"
    assert res.output_bytes == bytes([0, 1, 1, ref.BYTE_MISSING])
    assert res.missing_count == 1
    assert res.fallback_triggered is False
    assert res.execution_mode == EXECUTION_MODE_ISOLATED
    assert res.production_authority == PRODUCTION_AUTHORITY

    # Non-allowlisted kernels: byte_graph_op & int64_dot_block -> reference_only (KERNEL_NOT_ALLOWLISTED)
    res_graph = sel.execute(
        request_id="req-graph-1",
        op_name="byte_graph_op",
        in_a=in_a,
        in_b=bytes([0xFF, 0xFF, 0x00, 0xFF]),
        rows=4,
        lane=1,
        sub_op=ref.GRAPH_AND,
        serial=2,
    )
    assert res_graph.selected_path == "reference_only"
    assert res_graph.reason == "KERNEL_NOT_ALLOWLISTED"

    a_mat = struct.pack("<2q", 3, 4)
    b_vec = struct.pack("<2q", 5, 6)
    res_dot = sel.execute(
        request_id="req-dot-1",
        op_name="int64_dot_block",
        in_a=a_mat,
        in_b=b_vec,
        rows=1,
        cols=2,
        serial=3,
    )
    assert res_dot.selected_path == "reference_only"
    assert res_dot.reason == "KERNEL_NOT_ALLOWLISTED"
    assert struct.unpack("<1q", res_dot.output_bytes) == (39,)


def test_r24_automatic_fallback_kill_switch_and_quarantine(
    native_so: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    in_a = bytes([0x00, 0x02, 0xFF, 0x00])
    present_a = bytes([1, 1, 1, 0])
    expected_out = bytes([0, 1, 1, ref.BYTE_MISSING])

    # 1. Missing .so -> automatic reference fallback
    s_miss = IsolatedNativeSelector(
        adapter=CrystallisNativeAdapter(tmp_path / "missing.so"),
        evidence_store=CrystallisEvidenceStore(tmp_path / "miss.db"),
    )
    r_miss = s_miss.execute(
        request_id="r-miss", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1
    )
    assert r_miss.selected_path == "reference_fallback"
    assert r_miss.reason == "NATIVE_UNAVAILABLE"
    assert r_miss.output_bytes == expected_out

    # 2. Stale generation & mid-flight revocation -> automatic reference fallback
    s_live = IsolatedNativeSelector(
        adapter=CrystallisNativeAdapter(native_so),
        evidence_store=CrystallisEvidenceStore(tmp_path / "live.db"),
    )
    r_stale = s_live.execute(
        request_id="r-stale",
        op_name="byte_lane_project",
        in_a=in_a,
        present_a=present_a,
        rows=4,
        lane=1,
        generation=1,
        current_generation_fn=lambda: 2,
    )
    assert r_stale.selected_path == "reference_fallback"
    assert r_stale.reason == "STALE_GENERATION_OR_SERIAL"
    assert r_stale.output_bytes == expected_out

    calls = {"n": 0}

    def _revoke_mid() -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    r_rev = s_live.execute(
        request_id="r-rev",
        op_name="byte_lane_project",
        in_a=in_a,
        present_a=present_a,
        rows=4,
        lane=1,
        serial=2,
        revoked_fn=_revoke_mid,
    )
    assert r_rev.selected_path == "reference_fallback"
    assert r_rev.reason == "REVOKED_IN_FLIGHT"
    assert r_rev.output_bytes == expected_out

    # 3. Kill-switch CRYSTALLIS_ISOLATED_NATIVE_ENABLED=0
    monkeypatch.setenv("CRYSTALLIS_ISOLATED_NATIVE_ENABLED", "0")
    r_ks = s_live.execute(
        request_id="r-ks", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1, serial=3
    )
    assert r_ks.selected_path == "reference_only"
    assert r_ks.reason == "KILL_SWITCH_DISABLED"
    assert r_ks.output_bytes == expected_out
    monkeypatch.delenv("CRYSTALLIS_ISOLATED_NATIVE_ENABLED", raising=False)

    # 4. Native mismatch -> fallback returns exact reference output & quarantines family
    class _CorruptAdapter(CrystallisNativeAdapter):
        def evaluate(self, **kwargs: Any) -> Dict[str, Any]:
            r = super().evaluate(**kwargs)
            r["out_bytes"] = b"\x01\x01\x01\x01"
            return r

    q_store = CrystallisEvidenceStore(tmp_path / "quar.db")
    s_bad = IsolatedNativeSelector(adapter=_CorruptAdapter(native_so), evidence_store=q_store)
    r_mm = s_bad.execute(
        request_id="r-mm-1", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1, serial=1
    )
    assert r_mm.selected_path == "reference_fallback"
    assert r_mm.reason == "NATIVE_MISMATCH_QUARANTINED"
    assert r_mm.quarantined is True
    assert r_mm.output_bytes == expected_out
    assert q_store.is_family_disabled("byte_lane_project") is True

    r_after = s_bad.execute(
        request_id="r-mm-2", op_name="byte_lane_project", in_a=in_a, present_a=present_a, rows=4, lane=1, serial=2
    )
    assert r_after.selected_path == "reference_fallback"
    assert r_after.reason == "FAMILY_DISABLED"
    assert r_after.output_bytes == expected_out


def test_r24_duplicate_request_idempotency(native_so: Path, tmp_path: Path) -> None:
    db_path = tmp_path / "idem.db"
    sel = IsolatedNativeSelector(
        adapter=CrystallisNativeAdapter(native_so),
        evidence_store=CrystallisEvidenceStore(db_path),
    )
    in_a = bytes([0xAA, 0x55, 0x0F, 0xF0])

    first = sel.execute(request_id="dup-1", op_name="byte_lane_project", in_a=in_a, rows=4, lane=0, serial=1)
    second = sel.execute(request_id="dup-1", op_name="byte_lane_project", in_a=in_a, rows=4, lane=0, serial=1)

    assert first.selected_path == "native_isolated"
    assert first.idempotent_replay is False
    assert second.idempotent_replay is True
    assert second.reason == "IDEMPOTENT_REPLAY"
    assert second.output_bytes == first.output_bytes
    assert second.output_sha256 == first.output_sha256

    with sqlite3.connect(str(db_path)) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM crystallis_r24_executions").fetchone()[0]
    assert cnt == 1


def test_r24_real_sigkill_crash_recovery_before_and_after_commit(
    native_so: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "sigkill_wal.db"
    repo_root = str(Path(__file__).resolve().parents[1])

    worker_code = (
        "import os, signal, sys\n"
        "from pathlib import Path\n"
        "from app.kernel.crystallis import CrystallisEvidenceStore, CrystallisNativeAdapter, IsolatedNativeSelector\n"
        "mode, so_p, db_p, req_id = sys.argv[1:5]\n"
        "sel = IsolatedNativeSelector(\n"
        "    adapter=CrystallisNativeAdapter(Path(so_p)),\n"
        "    evidence_store=CrystallisEvidenceStore(Path(db_p)),\n"
        ")\n"
        "kill_self = lambda: os.kill(os.getpid(), signal.SIGKILL)\n"
        "sel.execute(\n"
        "    request_id=req_id,\n"
        "    op_name='byte_lane_project',\n"
        "    in_a=bytes([0x01, 0x02, 0x03, 0x04]),\n"
        "    rows=4, lane=0, serial=1,\n"
        "    before_commit_hook=kill_self if mode == 'before' else None,\n"
        "    after_commit_hook=kill_self if mode == 'after' else None,\n"
        ")\n"
    )
    env = {"PYTHONPATH": repo_root}

    # 1. SIGKILL BEFORE COMMIT -> WAL rolls back cleanly, 0 rows, recovery succeeds
    p1 = subprocess.run(
        [sys.executable, "-c", worker_code, "before", str(native_so), str(db_path), "kill-before-1"],
        env=env,
    )
    assert p1.returncode == -9  # SIGKILL

    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM crystallis_r24_executions").fetchone()[0] == 0

    sel = IsolatedNativeSelector(
        adapter=CrystallisNativeAdapter(native_so),
        evidence_store=CrystallisEvidenceStore(db_path),
    )
    rec1 = sel.execute(
        request_id="kill-before-1",
        op_name="byte_lane_project",
        in_a=bytes([0x01, 0x02, 0x03, 0x04]),
        rows=4,
        lane=0,
        serial=1,
    )
    assert rec1.selected_path == "native_isolated"
    assert rec1.idempotent_replay is False

    # 2. SIGKILL AFTER COMMIT -> committed row survives, retry returns idempotent_replay=True
    p2 = subprocess.run(
        [sys.executable, "-c", worker_code, "after", str(native_so), str(db_path), "kill-after-1"],
        env=env,
    )
    assert p2.returncode == -9  # SIGKILL

    with sqlite3.connect(str(db_path)) as conn:
        assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM crystallis_r24_executions").fetchone()[0] == 2

    rec2 = sel.execute(
        request_id="kill-after-1",
        op_name="byte_lane_project",
        in_a=bytes([0x01, 0x02, 0x03, 0x04]),
        rows=4,
        lane=0,
        serial=1,
    )
    assert rec2.idempotent_replay is True
    assert rec2.selected_path == "native_isolated"


def test_r24_paired_full_path_cost_qualification_lcb_positive(
    native_so: Path, tmp_path: Path
) -> None:
    bench = PairedCostBenchmark(adapter=CrystallisNativeAdapter(native_so), work_dir=tmp_path / "bench")
    report = bench.run_qualification(trials=40, large_rows=65536)

    assert report.status == "PASS"
    assert report.small_workload_rejected is True
    assert report.small_workload.native_selected_count == 0
    assert report.small_workload.mismatches == 0
    assert report.large_workload.mismatches == 0
    assert report.large_workload.native_selected_count == 40
    assert report.large_workload.lcb_95_net_ns > 0.0
    assert report.large_workload.ledgers["money_microusd"] is None
    assert report.large_workload.ledgers["tokens"] == 0
    assert report.large_workload.ledgers["storage_bytes"] == 40 * 65536
    assert report.production_authority == PRODUCTION_AUTHORITY
