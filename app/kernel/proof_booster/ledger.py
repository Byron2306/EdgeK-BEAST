"""Machine-readable rule confidence ledger and promotion enforcement."""
from __future__ import annotations
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_LEDGER = Path(__file__).with_name("assumption_ledger.json")


def load_ledger(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path or os.environ.get("BEAST_PROOF_LEDGER", DEFAULT_LEDGER))
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data.get("rules"), list):
        raise ValueError("ledger must contain rules list")
    return data


def evaluate_promotion(ledger: dict[str, Any] | None = None, *, path: str | Path | None = None) -> dict[str, Any]:
    data = ledger if ledger is not None else load_ledger(path)
    blockers = []
    for rule in data.get("rules", []):
        if not isinstance(rule, dict):
            continue
        confidence = str(rule.get("confidence", "UNPROVED")).upper()
        if bool(rule.get("critical")) and confidence in {"ASSUMED", "UNPROVED"}:
            blockers.append({"rule_id": rule.get("id", "unknown"), "confidence": confidence, "scope": rule.get("scope", "")})
    return {"allowed": not blockers, "blockers": blockers, "rule_count": len(data.get("rules", [])), "ledger_version": data.get("version", "1")}


def enforcement_active() -> bool:
    return (os.environ.get("BEAST_PROOF_BOOSTER_MODE", "shadow").lower() == "enforce" and
            os.environ.get("BEAST_PROOF_BOOSTER_KILL_SWITCH", "0").lower() not in {"1", "true", "yes", "on"})
