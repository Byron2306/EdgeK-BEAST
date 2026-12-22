#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="${PY:-/data/byron/dio-wsl-restored-20261015/home/byron/GitHub/EdgeK-BEAST/.venv/bin/python}"
NATIVE_DIR="$ROOT/app/kernel/crystallis/native"

echo "=== CRYSTALLIS R20-R22 VERIFICATION ==="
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

PYTHONPATH="$ROOT" "$PY" -m pytest -v "$ROOT/tests/test_crystallis_r20_r22.py"

echo "CRYSTALLIS_R20_R22_VERIFY_PASS abi_version=1 production_authority=NONE"
