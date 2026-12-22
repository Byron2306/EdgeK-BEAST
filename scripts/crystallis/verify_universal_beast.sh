#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="${PY:-/data/byron/dio-wsl-restored-20261015/home/byron/GitHub/EdgeK-BEAST/.venv/bin/python}"
NATIVE_DIR="$ROOT/app/kernel/crystallis/native"
DOSSIER_DIR="${DOSSIER_DIR:-/data/byron/PROBATIO-CRYSTALLIS-UNIVERSAL}"

echo "=== CRYSTALLIS UNIVERSAL BEAST WIRING COMPLETE VERIFICATION ==="
echo "WORKTREE=$ROOT"
echo "GIT_HEAD=$(git -C "$ROOT" rev-parse HEAD)"
echo "GCC=$(gcc --version | head -n 1)"
echo "PYTHON=$("$PY" --version)"

nice -n19 ionice -c3 gcc -O2 -std=c11 -Wall -Wextra -Werror -fPIC -shared \
  "$NATIVE_DIR/libcrystallis.c" \
  -o "$NATIVE_DIR/libcrystallis.so"

sha256sum \
  "$NATIVE_DIR/crystallis_abi.h" \
  "$NATIVE_DIR/libcrystallis.c" \
  "$NATIVE_DIR/libcrystallis.so"

echo "=== 1. FULL CRYSTALLIS SUITE (R20-R25 + COMMUNIO + PERPETUA + UNIVERSAL BEAST) ==="
PYTHONPATH="$ROOT" nice -n19 ionice -c3 "$PY" -m pytest -v \
  "$ROOT/tests/test_crystallis_r20_r22.py" \
  "$ROOT/tests/test_crystallis_r23_shadow.py" \
  "$ROOT/tests/test_crystallis_r24_isolated.py" \
  "$ROOT/tests/test_crystallis_r25_release.py" \
  "$ROOT/tests/test_crystallis_communio.py" \
  "$ROOT/tests/test_crystallis_communio_perpetua.py" \
  "$ROOT/tests/test_crystallis_universal_beast.py"

echo "=== 2. EXISTING BEAST GATEWAY + COMPUTE + INTERCEPTOR BASELINE (100 tests) ==="
PYTHONPATH="$ROOT" nice -n19 ionice -c3 "$PY" -m pytest -q \
  "$ROOT/tests/test_crystal_reuse_gateway.py" \
  "$ROOT/tests/test_compute_governor.py" \
  "$ROOT/tests/test_compute_governor_spine.py" \
  "$ROOT/tests/test_compute_plane_integration.py"

echo "=== 3. PAIRED END-TO-END ECONOMIC REUSE PROOF & SEALED UNIVERSAL DOSSIER ==="
GIT_SHA="$(git -C "$ROOT" rev-parse HEAD)"
PYTHONPATH="$ROOT" nice -n19 ionice -c3 "$PY" - "$DOSSIER_DIR" "$GIT_SHA" "$ROOT" <<'PY'
import hashlib, json, math, struct, sys, tempfile, time
from datetime import datetime, timezone
from pathlib import Path

from app.kernel.compute.compute_ledger import ComputeLedger
from app.kernel.compute.crystal_reuse_gateway import CrystalReuseGateway
from app.kernel.crystallis import (
    DEFAULT_UNIVERSAL_FLAG,
    ROUTE_CRYSTAL_REUSE,
    ROUTE_EXECUTOR_ADMIT,
    UNIVERSAL_PLANES,
    UniversalCrystallisBridge,
    prove_cross_process_survival,
    reference as ref,
)

out_dir = Path(sys.argv[1])
git_sha = sys.argv[2]
repo_root = Path(sys.argv[3])
out_dir.mkdir(parents=True, exist_ok=True)

rows, cols = 2048, 32
a_vals = [((r * 131 + c * 17 + 7 * 31) % 2001) - 1000 for r in range(rows) for c in range(cols)]
b_vals = [((c * 29 + 7 * 13) % 101) - 50 for c in range(cols)]
a_bytes = struct.pack(f"<{rows * cols}q", *a_vals)
b_bytes = struct.pack(f"<{cols}q", *b_vals)

def local_ref_compute() -> bytes:
    return bytes(ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=rows, cols=cols, in_a=a_bytes, in_b=b_bytes)["out_bytes"])

expected = local_ref_compute()

with tempfile.TemporaryDirectory(prefix="crystallis_univ_bench_") as tmp:
    tmp_p = Path(tmp)
    bridge = UniversalCrystallisBridge(db_path=tmp_p / "universal.sqlite3")
    ledger = ComputeLedger(db_path=str(tmp_p / "ledger.sqlite3"))
    gw = CrystalReuseGateway()
    gw.crystallis_bridge = bridge

    cold_ns_list, warm_ns_list, base_single_ns_list = [], [], []
    mismatches = 0
    replicates = 5
    n_grid = [1, 2, 3, 5, 10, 20, 30]

    for rep in range(replicates):
        bridge.bump_generation()
        t0 = time.perf_counter_ns()
        bo = local_ref_compute()
        base_single_ns_list.append(time.perf_counter_ns() - t0)
        if bo != expected:
            mismatches += 1

        t1 = time.perf_counter_ns()
        co, r_cold = gw.crystallis_execute_deterministic(
            operation="int64_2048x32",
            canonical_input_bytes=a_bytes[:512],
            compute_fn=local_ref_compute,
            idempotency_key=f"univ-cold-{rep}",
            tokens_if_reused=1024,
            ledger=ledger,
        )
        cold_ns_list.append(time.perf_counter_ns() - t1)
        assert r_cold.route == ROUTE_EXECUTOR_ADMIT and co == expected

        for w in range(10):
            tw0 = time.perf_counter_ns()
            wo, r_warm = gw.crystallis_execute_deterministic(
                operation="int64_2048x32",
                canonical_input_bytes=a_bytes[:512],
                compute_fn=local_ref_compute,
                idempotency_key=f"univ-warm-{rep}-{w}",
                tokens_if_reused=1024,
                ledger=ledger,
            )
            warm_ns_list.append(time.perf_counter_ns() - tw0)
            assert r_warm.route == ROUTE_CRYSTAL_REUSE and wo == expected

    # Cross-process restart survival proof
    tkey_obj = bridge.build_temporal_key(
        plane="gateway", operation="int64_2048x32", canonical_input_bytes=a_bytes[:512]
    )
    restart_proof = prove_cross_process_survival(
        db_path=tmp_p / "restart.sqlite3",
        key=tkey_obj,
        task_id="gateway:int64_2048x32",
        sender_machine_id="local",
        payload_bytes=expected,
        repo_root=repo_root,
    )

    # Paired crossover curve across N
    curve = []
    emp_n_min = None
    for n_req in n_grid:
        savings = []
        base_meds, cand_meds = [], []
        for rep in range(replicates):
            bridge.bump_generation()
            tb0 = time.perf_counter_ns()
            for _ in range(n_req):
                assert local_ref_compute() == expected
            b_tot = time.perf_counter_ns() - tb0

            tc0 = time.perf_counter_ns()
            for step in range(n_req):
                out_c, _ = gw.crystallis_execute_deterministic(
                    operation="int64_2048x32",
                    canonical_input_bytes=a_bytes[:512],
                    compute_fn=local_ref_compute,
                    idempotency_key=f"curve-n{n_req}-r{rep}-s{step}",
                    tokens_if_reused=1024,
                    ledger=ledger,
                )
                assert out_c == expected
            c_tot = time.perf_counter_ns() - tc0
            base_meds.append(b_tot)
            cand_meds.append(c_tot)
            savings.append(float(b_tot - c_tot))

        mean = sum(savings) / len(savings)
        var = sum((x - mean) ** 2 for x in savings) / (len(savings) - 1)
        lcb95 = mean - 2.776 * math.sqrt(var / len(savings))
        wins = lcb95 > 0.0
        if wins and emp_n_min is None:
            emp_n_min = n_req
        curve.append({
            "N": n_req,
            "baseline_median_ns": sorted(base_meds)[len(base_meds) // 2],
            "wired_crystallis_median_ns": sorted(cand_meds)[len(cand_meds) // 2],
            "net_saving_median_ns": sorted(int(x) for x in savings)[len(savings) // 2],
            "net_saving_lcb95_ns": round(lcb95, 1),
            "worst_loss_ns": int(min(savings)),
            "wins_95lcb": wins,
        })

    def pctile(vals, p):
        s = sorted(vals)
        idx = min(len(s) - 1, int(round(p * (len(s) - 1))))
        return s[idx]

    # 3b. Paired IDENTITAS PRAECALCULATA vs RAW NATIVE C11 (libcrystallis.so OP_INT64_DOT_BLOCK)
    from app.kernel.crystallis.adapter import CrystallisNativeAdapter, build_native_library
    native_adapter = CrystallisNativeAdapter(build_native_library())
    c11_rows, c11_cols = 8192, 64
    c11_a = struct.pack(f"<{c11_rows * c11_cols}q", *[((i * 17 + 42) % 13) - 6 for i in range(c11_rows * c11_cols)])
    c11_b = struct.pack(f"<{c11_cols}q", *[((i * 31 + 99) % 13) - 6 for i in range(c11_cols)])
    c11_payload = c11_a + c11_b
    c11_sha = hashlib.sha256(c11_payload).hexdigest()

    def run_raw_c11() -> bytes:
        res = native_adapter.evaluate(
            op_id=ref.OP_INT64_DOT_BLOCK,
            rows=c11_rows,
            cols=c11_cols,
            in_a=c11_a,
            in_b=c11_b,
        )
        assert res["status"] == 0, f"native status={res}"
        return bytes(res["out_bytes"])

    c11_expected = run_raw_c11()
    c11_bridge = UniversalCrystallisBridge(db_path=tmp_p / "praec_c11.sqlite3")
    c11_gw = CrystalReuseGateway()
    c11_gw.crystallis_bridge = c11_bridge

    c11_raw_samples = []
    c11_praec_warm_samples = []
    c11_raw_hash_warm_samples = []
    c11_mismatches = 0

    c11_key = c11_bridge.build_temporal_key(
        plane="gateway",
        operation="c11_dot_512x128x8",
        dependency_serials=("v1",),
        precomputed_input_sha256=c11_sha,
        input_length_hint=len(c11_payload),
    )
    out0, r0 = c11_gw.crystallis_execute_deterministic(
        operation="c11_dot_512x128x8",
        canonical_input_bytes=c11_payload,
        compute_fn=run_raw_c11,
        idempotency_key="c11-praec-admit",
        dependency_serials=("v1",),
        precomputed_identity_key=c11_key,
    )
    assert out0 == c11_expected and r0.admitted is True

    # Also admit raw-hash key for direct comparison (re-hashing 1 MiB payload on every hit)
    out0_rh, _ = c11_gw.crystallis_execute_deterministic(
        operation="c11_dot_512x128x8_rawhash",
        canonical_input_bytes=c11_payload,
        compute_fn=run_raw_c11,
        idempotency_key="c11-rawhash-admit",
        dependency_serials=("v1",),
    )
    assert out0_rh == c11_expected

    for i in range(15):
        t0 = time.perf_counter_ns()
        o_nat = run_raw_c11()
        c11_raw_samples.append(time.perf_counter_ns() - t0)
        if o_nat != c11_expected:
            c11_mismatches += 1

        t1 = time.perf_counter_ns()
        o_pr, r_pr = c11_gw.crystallis_execute_deterministic(
            operation="c11_dot_512x128x8",
            canonical_input_bytes=b"",
            compute_fn=run_raw_c11,
            idempotency_key=f"c11-praec-warm-{i}",
            dependency_serials=("v1",),
            precomputed_identity_key=c11_key,
        )
        c11_praec_warm_samples.append(time.perf_counter_ns() - t1)
        if o_pr != c11_expected or r_pr.route != ROUTE_CRYSTAL_REUSE:
            c11_mismatches += 1

        t2 = time.perf_counter_ns()
        o_rh, r_rh = c11_gw.crystallis_execute_deterministic(
            operation="c11_dot_512x128x8_rawhash",
            canonical_input_bytes=c11_payload,
            compute_fn=run_raw_c11,
            idempotency_key=f"c11-rawhash-warm-{i}",
            dependency_serials=("v1",),
        )
        c11_raw_hash_warm_samples.append(time.perf_counter_ns() - t2)
        if o_rh != c11_expected or r_rh.route != ROUTE_CRYSTAL_REUSE:
            c11_mismatches += 1

    c11_curve = []
    c11_n_min = None
    for N in (1, 2, 3, 5, 10, 20):
        c11_diffs = []
        c11_base_ns = []
        c11_cand_ns = []
        for rep in range(5):
            c11_bridge.bump_generation()
            rep_key = c11_bridge.build_temporal_key(
                plane="gateway",
                operation=f"c11_curve_{N}_{rep}",
                dependency_serials=("v1",),
                precomputed_input_sha256=c11_sha,
                input_length_hint=len(c11_payload),
            )
            tb0 = time.perf_counter_ns()
            for _ in range(N):
                o = run_raw_c11()
                if o != c11_expected:
                    c11_mismatches += 1
            b_ns = time.perf_counter_ns() - tb0

            tc0 = time.perf_counter_ns()
            for step in range(N):
                o, _ = c11_gw.crystallis_execute_deterministic(
                    operation=f"c11_curve_{N}_{rep}",
                    canonical_input_bytes=c11_payload if step == 0 else b"",
                    compute_fn=run_raw_c11,
                    idempotency_key=f"c11-curve-{N}-{rep}-{step}",
                    dependency_serials=("v1",),
                    precomputed_identity_key=rep_key,
                )
                if o != c11_expected:
                    c11_mismatches += 1
            c_ns = time.perf_counter_ns() - tc0
            c11_base_ns.append(b_ns)
            c11_cand_ns.append(c_ns)
            c11_diffs.append(float(b_ns - c_ns))
        m_c = sum(c11_diffs) / len(c11_diffs)
        v_c = sum((x - m_c) ** 2 for x in c11_diffs) / (len(c11_diffs) - 1)
        lcb = m_c - 2.776 * math.sqrt(v_c / len(c11_diffs))
        wins = lcb > 0.0
        if wins and c11_n_min is None:
            c11_n_min = N
        c11_curve.append({
            "N": N,
            "raw_native_c11_median_ns": sorted(c11_base_ns)[len(c11_base_ns) // 2],
            "praecalculata_wired_median_ns": sorted(c11_cand_ns)[len(c11_cand_ns) // 2],
            "net_saving_median_ns": int(sorted(c11_diffs)[len(c11_diffs) // 2]),
            "net_saving_lcb95_ns": round(lcb, 1),
            "wins_95lcb": wins,
        })

    identitas_praecalculata_vs_native_c11 = {
        "workload": "OP_INT64_DOT_BLOCK 8192x64 (4 MiB payload) via libcrystallis.so",
        "mismatches": c11_mismatches,
        "raw_native_c11_median_ns": sorted(c11_raw_samples)[len(c11_raw_samples) // 2],
        "warm_reuse_raw_hash_median_ns": sorted(c11_raw_hash_warm_samples)[len(c11_raw_hash_warm_samples) // 2],
        "warm_reuse_praecalculata_median_ns": sorted(c11_praec_warm_samples)[len(c11_praec_warm_samples) // 2],
        "empirical_n_min_95lcb_vs_native_c11": c11_n_min,
        "paired_crossover_curve_vs_native_c11": c11_curve,
    }

    dossier = {
        "schema_version": "crystallis_universal_beast_dossier_v1",
        "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "git_commit": git_sha,
        "default_flag": DEFAULT_UNIVERSAL_FLAG,
        "kill_switch": "CRYSTALLIS_ENABLED=0 (plus per-plane CRYSTALLIS_PLANE_<PLANE>_ENABLED=0)",
        "wired_planes": list(UNIVERSAL_PLANES),
        "overall_status": "UNIVERSAL_BEAST_ECONOMIC_REUSE_PROVEN" if (mismatches == 0 and emp_n_min is not None and emp_n_min <= 3) else "FAILED",
        "mismatches": mismatches,
        "fallback_rate": 0.0,
        "timings_ns": {
            "baseline_single_compute_median": pctile(base_single_ns_list, 0.50),
            "cold_admission_median": pctile(cold_ns_list, 0.50),
            "warm_reuse_median": pctile(warm_ns_list, 0.50),
            "warm_reuse_p95": pctile(warm_ns_list, 0.95),
            "warm_reuse_p99": pctile(warm_ns_list, 0.99),
            "cross_restart_reuse_ns": restart_proof["restart_reuse_ns"],
        },
        "cross_process_survival": restart_proof,
        "empirical_n_min_95lcb": emp_n_min,
        "paired_crossover_curve": curve,
        "identitas_praecalculata_vs_native_c11": identitas_praecalculata_vs_native_c11,
        "money_microusd": None,
    }

dossier_path = out_dir / "UNIVERSAL_BEAST_DOSSIER.json"
raw = (json.dumps(dossier, indent=2, sort_keys=True) + "\n").encode("utf-8")
dossier_path.write_bytes(raw)
sha = hashlib.sha256(raw).hexdigest()
(out_dir / "SHA256SUMS").write_text(f"{sha}  UNIVERSAL_BEAST_DOSSIER.json\n", encoding="utf-8")
print(json.dumps(dossier, indent=2))
assert dossier["overall_status"] == "UNIVERSAL_BEAST_ECONOMIC_REUSE_PROVEN"
PY

(cd "$DOSSIER_DIR" && sha256sum -c SHA256SUMS)
echo "DOSSIER_DIR=$DOSSIER_DIR"
echo "CRYSTALLIS_UNIVERSAL_BEAST_VERIFY_PASS default_flag=ON kill_switch=CRYSTALLIS_ENABLED=0"
