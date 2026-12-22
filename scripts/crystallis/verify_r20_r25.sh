#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="${PY:-/data/byron/dio-wsl-restored-20261015/home/byron/GitHub/EdgeK-BEAST/.venv/bin/python}"
NATIVE_DIR="$ROOT/app/kernel/crystallis/native"
DOSSIER_DIR="${DOSSIER_DIR:-/data/byron/PROBATIO-CRYSTALLIS-R25}"

echo "=== CRYSTALLIS R20-R25 COMPLETE VERIFICATION ==="
echo "WORKTREE=$ROOT"
echo "GIT_HEAD=$(git -C "$ROOT" rev-parse HEAD)"
echo "GCC=$(gcc --version | head -n 1)"
echo "PYTHON=$("$PY" --version)"

gcc -O2 -std=c11 -Wall -Wextra -Werror -fPIC -shared \
  "$NATIVE_DIR/libcrystallis.c" \
  -o "$NATIVE_DIR/libcrystallis.so"

sha256sum \
  "$NATIVE_DIR/crystallis_abi.h" \
  "$NATIVE_DIR/libcrystallis.c" \
  "$NATIVE_DIR/libcrystallis.so"

echo "=== 1. CRYSTALLIS R20-R25 SUITE ==="
PYTHONPATH="$ROOT" "$PY" -m pytest -v \
  "$ROOT/tests/test_crystallis_r20_r22.py" \
  "$ROOT/tests/test_crystallis_r23_shadow.py" \
  "$ROOT/tests/test_crystallis_r24_isolated.py" \
  "$ROOT/tests/test_crystallis_r25_release.py"

echo "=== 2. FOCUSED COMPUTE & INTERCEPTOR BASELINE (90 tests) ==="
PYTHONPATH="$ROOT" "$PY" -m pytest -q \
  "$ROOT/tests/test_compute_governor.py" \
  "$ROOT/tests/test_compute_governor_spine.py" \
  "$ROOT/tests/test_compute_plane_integration.py"

echo "=== 3. GENERATE & VERIFY SEALED R25 RELEASE DOSSIER ==="
GIT_SHA="$(git -C "$ROOT" rev-parse HEAD)"
PYTHONPATH="$ROOT" "$PY" - "$DOSSIER_DIR" "$GIT_SHA" <<'PY'
import json, sys
from pathlib import Path
from app.kernel.crystallis import generate_r25_release_dossier
out_dir = Path(sys.argv[1])
git_sha = sys.argv[2]
dossier = generate_r25_release_dossier(output_dir=out_dir, git_commit=git_sha, trials=40, large_rows=65536)
print(json.dumps({
    'overall_status': dossier['overall_status'],
    'default_feature_flag': dossier['default_feature_flag'],
    'production_authority': dossier['production_authority'],
    'reversible_without_migration': dossier['reversible_without_migration'],
    'native_lib_sha256': dossier['native_library']['sha256'],
    'r20_sealed_retention': dossier['r20_sealed_retention'],
    'r25_rollback_drill': dossier['r25_rollback_drill'],
    'r24_large_workload': dossier['r24_paired_cost_qualification']['large_workload'],
}, indent=2))
assert dossier['overall_status'] == 'QUALIFIED_CANDIDATE_AWAITING_EXPLICIT_RELEASE'
PY

(cd "$DOSSIER_DIR" && sha256sum -c SHA256SUMS)
echo "DOSSIER_DIR=$DOSSIER_DIR"
echo "CRYSTALLIS_R20_R25_VERIFY_PASS abi_version=1 default_flag=OFF production_authority=NONE_UNTIL_EXPLICIT_OWNER_RELEASE"
