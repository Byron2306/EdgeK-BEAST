#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="${PY:-/data/byron/dio-wsl-restored-20261015/home/byron/GitHub/EdgeK-BEAST/.venv/bin/python}"
NATIVE_DIR="$ROOT/app/kernel/crystallis/native"
DOSSIER_DIR="${DOSSIER_DIR:-/data/byron/PROBATIO-CRYSTALLIS-COMMUNIO-PERPETUA}"
ACER_TARGET="${ACER_TARGET:-byron@100.100.171.61}"

echo "=== CRYSTALLIS COMMUNIO PERPETUA (VALINOR <-> ACER) COMPLETE VERIFICATION ==="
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

echo "=== 1. CRYSTALLIS R20-R25 + COMMUNIO + COMMUNIO PERPETUA SUITE ==="
PYTHONPATH="$ROOT" nice -n19 ionice -c3 "$PY" -m pytest -v \
  "$ROOT/tests/test_crystallis_r20_r22.py" \
  "$ROOT/tests/test_crystallis_r23_shadow.py" \
  "$ROOT/tests/test_crystallis_r24_isolated.py" \
  "$ROOT/tests/test_crystallis_r25_release.py" \
  "$ROOT/tests/test_crystallis_communio.py" \
  "$ROOT/tests/test_crystallis_communio_perpetua.py"

echo "=== 2. FOCUSED COMPUTE & INTERCEPTOR BASELINE (90 tests) ==="
PYTHONPATH="$ROOT" nice -n19 ionice -c3 "$PY" -m pytest -q \
  "$ROOT/tests/test_compute_governor.py" \
  "$ROOT/tests/test_compute_governor_spine.py" \
  "$ROOT/tests/test_compute_plane_integration.py"

echo "=== 3. LIVE VALINOR (LENOVO) <-> ACER COMMUNIO PERPETUA EXPERIMENT & SEALED DOSSIER ==="
GIT_SHA="$(git -C "$ROOT" rev-parse HEAD)"
PYTHONPATH="$ROOT" nice -n19 ionice -c3 "$PY" - "$DOSSIER_DIR" "$GIT_SHA" "$ACER_TARGET" <<'PY'
import json, sys
from pathlib import Path
from app.kernel.crystallis import (
    CommunioPersistentSshSession,
    CommunioSshPeerTransport,
    CrystallisNativeAdapter,
    build_native_library,
    generate_communio_perpetua_dossier,
)

out_dir = Path(sys.argv[1])
git_sha = sys.argv[2]
acer_target = sys.argv[3]

adapter = CrystallisNativeAdapter(build_native_library())
oneshot = CommunioSshPeerTransport(
    ssh_target=acer_target,
    peer_machine_id="acer",
    remote_dir="~/crystallis-communio-acer",
)
pre = oneshot.preflight()
print("ACER_PREFLIGHT:", json.dumps(pre))
if pre["status"] != "PEER_READY":
    raise SystemExit(f"Acer SSH preflight not ready: {pre}")

peer_info = oneshot.deploy_and_build_native()
print("ACER_NATIVE_BUILD:", json.dumps(peer_info, indent=2))

with CommunioPersistentSshSession(
    ssh_target=acer_target,
    peer_machine_id="acer",
    remote_dir="~/crystallis-communio-acer",
) as sess:
    dossier = generate_communio_perpetua_dossier(
        output_dir=out_dir,
        git_commit=git_sha,
        session=sess,
        oneshot_transport=oneshot,
        local_adapter=adapter,
        peer_info=peer_info,
        peer_mode="live_acer_ssh_persistent",
        trials=8,
        total_rows=2048,
        cols=32,
        heavy_cols=128,
        heavy_passes=40,
    )

print(json.dumps({
    "overall_status": dossier["overall_status"],
    "default_perpetua_flag": dossier["default_perpetua_flag"],
    "production_authority": dossier["production_authority"],
    "commons_federation_context": dossier["commons_federation_context"],
    "faculty_1_mercurius_hermes_transport": dossier["faculty_1_mercurius_hermes_transport"],
    "faculty_2_identitas_temporalis": dossier["faculty_2_identitas_temporalis"],
    "faculty_3_memoria_immortalis": dossier["faculty_3_memoria_immortalis"],
    "faculty_4_partitio_computationis": dossier["faculty_4_partitio_computationis"],
    "faculty_5_communio_crystallis_economics": dossier["faculty_5_communio_crystallis_economics"],
}, indent=2))
assert dossier["overall_status"] == "COMMUNIO_PERPETUA_QUALIFIED_AWAITING_EXPLICIT_RELEASE"
PY

(cd "$DOSSIER_DIR" && sha256sum -c SHA256SUMS)
echo "DOSSIER_DIR=$DOSSIER_DIR"
echo "CRYSTALLIS_COMMUNIO_PERPETUA_VERIFY_PASS abi_version=1 default_flag=OFF production_authority=NONE_UNTIL_EXPLICIT_OWNER_RELEASE"
