#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="${PY:-/data/byron/dio-wsl-restored-20261015/home/byron/GitHub/EdgeK-BEAST/.venv/bin/python}"
NATIVE_DIR="$ROOT/app/kernel/crystallis/native"
DOSSIER_DIR="${DOSSIER_DIR:-/data/byron/PROBATIO-CRYSTALLIS-COMMUNIO-ACER}"
ACER_TARGET="${ACER_TARGET:-byron@100.100.171.61}"

echo "=== CRYSTALLIS COMMUNIO (VALINOR <-> ACER) COMPLETE VERIFICATION ==="
echo "WORKTREE=$ROOT"
echo "GIT_HEAD=$(git -C "$ROOT" rev-parse HEAD)"
echo "LENOVO_GCC=$(gcc --version | head -n 1)"
echo "LENOVO_PYTHON=$("$PY" --version)"

nice -n19 ionice -c3 gcc -O2 -std=c11 -Wall -Wextra -Werror -fPIC -shared \
  "$NATIVE_DIR/libcrystallis.c" \
  -o "$NATIVE_DIR/libcrystallis.so"

sha256sum \
  "$NATIVE_DIR/crystallis_abi.h" \
  "$NATIVE_DIR/libcrystallis.c" \
  "$NATIVE_DIR/libcrystallis.so"

echo "=== 1. CRYSTALLIS R20-R25 + COMMUNIO SUITE ==="
PYTHONPATH="$ROOT" nice -n19 ionice -c3 "$PY" -m pytest -v \
  "$ROOT/tests/test_crystallis_r20_r22.py" \
  "$ROOT/tests/test_crystallis_r23_shadow.py" \
  "$ROOT/tests/test_crystallis_r24_isolated.py" \
  "$ROOT/tests/test_crystallis_r25_release.py" \
  "$ROOT/tests/test_crystallis_communio.py"

echo "=== 2. FOCUSED COMPUTE & INTERCEPTOR BASELINE (90 tests) ==="
PYTHONPATH="$ROOT" nice -n19 ionice -c3 "$PY" -m pytest -q \
  "$ROOT/tests/test_compute_governor.py" \
  "$ROOT/tests/test_compute_governor_spine.py" \
  "$ROOT/tests/test_compute_plane_integration.py"

echo "=== 3. LIVE VALINOR (LENOVO) <-> ACER COMMUNIO QUALIFICATION & SEALED DOSSIER ==="
GIT_SHA="$(git -C "$ROOT" rev-parse HEAD)"
PYTHONPATH="$ROOT" nice -n19 ionice -c3 "$PY" - "$DOSSIER_DIR" "$GIT_SHA" "$ACER_TARGET" <<'PY'
import json, sys
from pathlib import Path
from app.kernel.crystallis import (
    CommunioSshPeerTransport,
    CrystallisNativeAdapter,
    build_native_library,
    generate_communio_dossier,
)

out_dir = Path(sys.argv[1])
git_sha = sys.argv[2]
acer_target = sys.argv[3]

adapter = CrystallisNativeAdapter(build_native_library())
transport = CommunioSshPeerTransport(
    ssh_target=acer_target,
    peer_machine_id="acer",
    remote_dir="~/crystallis-communio-acer",
)
pre = transport.preflight()
print("ACER_PREFLIGHT:", json.dumps(pre))
if pre["status"] != "PEER_READY":
    raise SystemExit(f"Acer SSH preflight not ready: {pre}")

peer_info = transport.deploy_and_build_native()
print("ACER_NATIVE_BUILD:", json.dumps(peer_info, indent=2))

dossier = generate_communio_dossier(
    output_dir=out_dir,
    git_commit=git_sha,
    peer_transport=transport,
    local_adapter=adapter,
    peer_info=peer_info,
    peer_mode="live_acer_ssh",
    trials=8,
    total_rows=2048,
    cols=32,
)
print(json.dumps({
    "overall_status": dossier["overall_status"],
    "default_communio_flag": dossier["default_communio_flag"],
    "production_authority": dossier["production_authority"],
    "peer_mode": dossier["peer_mode"],
    "commons_federation_context": dossier["commons_federation_context"],
    "local_machine": dossier["local_machine"],
    "peer_machine": dossier["peer_machine"],
    "exact_integer_block_parity": dossier["exact_integer_block_parity"],
    "independent_measurements_summary": dossier["independent_measurements_summary"],
    "receiver_isolation_negative_controls": dossier["receiver_isolation_negative_controls"],
    "withdrawal_and_retention": {
        k: (v["outcome"] if isinstance(v, dict) and "outcome" in v else v)
        for k, v in dossier["withdrawal_and_retention"].items()
    },
}, indent=2))
assert dossier["overall_status"] == "COMMUNIO_QUALIFIED_AWAITING_EXPLICIT_RELEASE"
PY

(cd "$DOSSIER_DIR" && sha256sum -c SHA256SUMS)
echo "DOSSIER_DIR=$DOSSIER_DIR"
echo "CRYSTALLIS_COMMUNIO_ACER_VERIFY_PASS abi_version=1 default_flag=OFF production_authority=NONE_UNTIL_EXPLICIT_OWNER_RELEASE"
