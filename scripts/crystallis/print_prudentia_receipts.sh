#!/usr/bin/env bash
set -euo pipefail

DOSSIER_DIR="${DOSSIER_DIR:-/data/byron/PROBATIO-PRUDENTIA-CRYSTALLIS}"
PY="${PY:-/data/byron/dio-wsl-restored-20261015/home/byron/GitHub/EdgeK-BEAST/.venv/bin/python}"

echo "=== SHA-256 INTEGRITY CHECK ==="
(cd "$DOSSIER_DIR" && sha256sum -c SHA256SUMS)

echo ""
cat "$DOSSIER_DIR/PRUDENTIA_CRYSTALLIS_SUMMARY.txt"

echo "=== FULL DETAILED R1-R8 RECEIPTS (JSON) ==="
"$PY" - "$DOSSIER_DIR/PRUDENTIA_CRYSTALLIS_R1_R8_DOSSIER.json" <<'PY'
import json, sys
from pathlib import Path
d = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
print(json.dumps(d, indent=2))
PY
