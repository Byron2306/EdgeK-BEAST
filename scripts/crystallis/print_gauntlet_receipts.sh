#!/usr/bin/env bash
set -euo pipefail

DOSSIER_DIR="${DOSSIER_DIR:-/data/byron/PROBATIO-CRYSTALLIS-GAUNTLET}"
PY="${PY:-/data/byron/dio-wsl-restored-20261015/home/byron/GitHub/EdgeK-BEAST/.venv/bin/python}"

echo "=== SHA-256 INTEGRITY CHECK ==="
(cd "$DOSSIER_DIR" && sha256sum -c SHA256SUMS)

echo ""
cat "$DOSSIER_DIR/GAUNTLET_30M_SUMMARY.txt"

echo "=== FULL DETAILED RECEIPTS (JSON) ==="
"$PY" - "$DOSSIER_DIR/GAUNTLET_30M_DOSSIER.json" <<'PY'
import json, sys
from pathlib import Path

d = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
print(json.dumps({
    "overall_status": d["overall_status"],
    "run_id": d["run_id"],
    "git_commit": d["git_commit"],
    "started_at_utc": d["started_at_utc"],
    "finished_at_utc": d["finished_at_utc"],
    "wall_clock_seconds": d["wall_clock_seconds"],
    "theorem_f_multiscale_tiers": d["theorem_f_multiscale_tiers"],
    "overall_provenance_audit": d["overall_provenance_audit"],
    "event_chain_audit": d["event_chain_audit"],
    "workload_breadth_and_adversarial": d["workload_breadth_and_adversarial"],
    "communio_acer_cross_arch_rounds": d["communio_acer_cross_arch_rounds"],
}, indent=2))
PY
