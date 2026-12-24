"""Fail-closed confidence ledger and opt-in promotion enforcement."""
from __future__ import annotations
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_LEDGER = Path(__file__).with_name("assumption_ledger.json")
_VALID_CONFIDENCE = frozenset({"TESTED", "PROVED", "PARTIAL", "ASSUMED", "UNPROVED"})
_PROMOTABLE_CONFIDENCE = frozenset({"TESTED", "PROVED"})


def load_ledger(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path or os.environ.get("BEAST_PROOF_LEDGER", DEFAULT_LEDGER))
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise ValueError("ledger must be an object containing a rules list")
    return data


def evaluate_promotion(ledger: dict[str, Any] | None = None, *, path: str | Path | None = None) -> dict[str, Any]:
    """Evaluate ledger integrity and critical-rule confidence without fail-open coercion.

    This is a policy check, not a proof checker: TESTED means a named test ran;
    only the producer of a ledger may claim PROVED, and BEAST does not mint that
    status from tests. Unknown or malformed entries block promotion because their
    criticality cannot be safely inferred.
    """
    data = ledger if ledger is not None else load_ledger(path)
    blockers: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    rules = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(rules, list) or not rules:
        errors.append({"reason": "rules_missing_or_empty"})
        rules = []

    seen_ids: set[str] = set()
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict):
            errors.append({"index": index, "reason": "rule_not_object"})
            blockers.append({"rule_id": f"invalid-{index}", "confidence": "INVALID", "scope": "malformed rule entry"})
            continue
        rule_id = rule.get("id")
        confidence_raw = rule.get("confidence")
        critical = rule.get("critical")
        if not isinstance(rule_id, str) or not rule_id.strip():
            errors.append({"index": index, "reason": "rule_id_missing"})
        elif rule_id in seen_ids:
            errors.append({"index": index, "reason": "duplicate_rule_id", "rule_id": rule_id})
        else:
            seen_ids.add(rule_id)
        if not isinstance(critical, bool):
            errors.append({"index": index, "reason": "critical_not_boolean", "rule_id": rule_id})
        if not isinstance(confidence_raw, str):
            confidence = "INVALID"
            errors.append({"index": index, "reason": "confidence_missing_or_not_string", "rule_id": rule_id})
        else:
            confidence = confidence_raw.strip().upper()
            if confidence not in _VALID_CONFIDENCE:
                errors.append({"index": index, "reason": "unknown_confidence", "rule_id": rule_id, "confidence": confidence})
        evidence = rule.get("evidence")
        if confidence in _PROMOTABLE_CONFIDENCE and (not isinstance(evidence, str) or not evidence.strip()):
            errors.append({"index": index, "reason": "evidence_missing_for_promotable_confidence", "rule_id": rule_id})
        malformed = any(error.get("index") == index for error in errors)
        if malformed:
            blockers.append({"rule_id": rule_id if isinstance(rule_id, str) and rule_id else f"invalid-{index}", "confidence": confidence, "scope": str(rule.get("scope") or "malformed rule metadata")})
        elif critical and confidence not in _PROMOTABLE_CONFIDENCE:
            blockers.append({"rule_id": rule_id, "confidence": confidence, "scope": str(rule.get("scope") or "")})

    return {
        "allowed": not blockers and not errors,
        "blockers": blockers,
        "errors": errors,
        "rule_count": len(rules),
        "ledger_version": data.get("version", "1") if isinstance(data, dict) else "invalid",
    }


def enforcement_active() -> bool:
    return (os.environ.get("BEAST_PROOF_BOOSTER_MODE", "shadow").lower() == "enforce" and
            os.environ.get("BEAST_PROOF_BOOSTER_KILL_SWITCH", "0").lower() not in {"1", "true", "yes", "on"})
