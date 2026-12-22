#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="${PY:-/data/byron/dio-wsl-restored-20261015/home/byron/GitHub/EdgeK-BEAST/.venv/bin/python}"
NATIVE_DIR="$ROOT/app/kernel/crystallis/native"

echo "=== CRYSTALLIS R20-R24 FULL VERIFICATION ==="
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

echo "=== 1. CRYSTALLIS R20-R24 SUITE ==="
PYTHONPATH="$ROOT" "$PY" -m pytest -v \
  "$ROOT/tests/test_crystallis_r20_r22.py" \
  "$ROOT/tests/test_crystallis_r23_shadow.py" \
  "$ROOT/tests/test_crystallis_r24_isolated.py"

echo "=== 2. FOCUSED COMPUTE & INTERCEPTOR BASELINE (90 tests) ==="
PYTHONPATH="$ROOT" "$PY" -m pytest -q \
  "$ROOT/tests/test_compute_governor.py" \
  "$ROOT/tests/test_compute_governor_spine.py" \
  "$ROOT/tests/test_compute_plane_integration.py"

echo "=== 3. LIVE R24 PAIRED FULL-PATH COST RECEIPT ==="
PYTHONPATH="$ROOT" "$PY" - <<'PY'
import json, tempfile
from pathlib import Path
from app.kernel.crystallis import CrystallisNativeAdapter, PairedCostBenchmark
with tempfile.TemporaryDirectory(prefix='r24-receipt-') as d:
    bench = PairedCostBenchmark(adapter=CrystallisNativeAdapter(), work_dir=Path(d))
    rep = bench.run_qualification(trials=40, large_rows=65536)
    print(json.dumps(rep.to_dict(), indent=2))
    assert rep.status == 'PASS', 'R24 qualification failed'
PY

echo "CRYSTALLIS_R20_R24_VERIFY_PASS abi_version=1 execution_mode=ISOLATED_NATIVE production_authority=NONE"
