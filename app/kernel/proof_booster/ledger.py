"""Machine-readable rule confidence ledger and promotion enforcement."""
from __future__ import annotations
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_LEDGER = Path(__file__).with_name("assumption_ledger.json")

# Explicit confidence vocabulary. Only PROVED/TESTED are passing states for a
# critical rule; ASSUMED/UNPROVED block promotion when the rule is critical.
PASSING_CONFIDENCE = frozenset({"PROVED", "TESTED"})
BLOCKING_CONFIDENCE = frozenset({"ASSUMED", "UNPROVED"})
ALLOWED_CONFIDENCE = PASSING_CONFIDENCE | BLOCKING_CONFIDENCE


def load_ledger(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path or os.environ.get("BEAST_PROOF_LEDGER", DEFAULT_LEDGER))
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data.get("rules"), list):
        raise ValueError("ledger must contain rules list")
    return data


def _schema_blocker(rule_id: Any, reason: str, **details: Any) -> dict[str, Any]:
    return {"rule_id": str(rule_id) if isinstance(rule_id, str) and rule_id.strip() else "unknown", "reason": reason, "schema_error": True, **details}


def validate_ledger(ledger: Any) -> list[dict[str, Any]]:
    """Return structured schema errors; an empty list means the ledger is well-formed."""
    if not isinstance(ledger, dict):
        return [_schema_blocker("ledger", "ledger_not_object")]
    if "rules" not in ledger:
        return [_schema_blocker("ledger", "rules_missing")]
    rules = ledger.get("rules")
    if not isinstance(rules, list):
        return [_schema_blocker("ledger", "rules_not_list")]
    if not rules:
        return [_schema_blocker("ledger", "rules_empty")]
    errors: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict):
            errors.append(_schema_blocker("unknown", "rule_not_object", index=index))
            continue
        rule_id = rule.get("id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            errors.append(_schema_blocker("unknown", "rule_id_missing_or_invalid", index=index))
        elif rule_id in seen_ids:
            errors.append(_schema_blocker(rule_id, "rule_id_duplicate", index=index))
        else:
            seen_ids.add(rule_id)
        if "critical" not in rule:
            errors.append(_schema_blocker(rule_id, "critical_missing", index=index))
        elif not isinstance(rule.get("critical"), bool):
            errors.append(_schema_blocker(rule_id, "critical_not_boolean", index=index, actual_type=type(rule.get("critical")).__name__))
        if "confidence" not in rule:
            errors.append(_schema_blocker(rule_id, "confidence_missing", index=index))
        else:
            confidence = rule.get("confidence")
            if not isinstance(confidence, str):
                errors.append(_schema_blocker(rule_id, "confidence_not_string", index=index, actual_type=type(confidence).__name__))
            elif confidence.strip().upper() not in ALLOWED_CONFIDENCE:
                errors.append(_schema_blocker(rule_id, "confidence_unknown", index=index, confidence=confidence))
    return errors


def evaluate_promotion(ledger: dict[str, Any] | None = None, *, path: str | Path | None = None) -> dict[str, Any]:
    """Fail-closed promotion gate: malformed ledgers and critical unproved rules block."""
    if ledger is not None:
        data: Any = ledger
    else:
        try:
            data = load_ledger(path)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            blocker = _schema_blocker("ledger", "ledger_unloadable", error=type(exc).__name__)
            return {"allowed": False, "blockers": [blocker], "schema_errors": [blocker], "schema_valid": False, "rule_count": 0, "ledger_version": "1"}
    schema_errors = validate_ledger(data)
    if schema_errors:
        rules = data.get("rules") if isinstance(data, dict) else None
        return {"allowed": False, "blockers": schema_errors, "schema_errors": schema_errors, "schema_valid": False,
                "rule_count": len(rules) if isinstance(rules, list) else 0,
                "ledger_version": data.get("version", "1") if isinstance(data, dict) else "1"}
    blockers = []
    for rule in data["rules"]:
        confidence = rule["confidence"].strip().upper()
        if rule["critical"] is True and confidence not in PASSING_CONFIDENCE:
            blockers.append({"rule_id": rule["id"], "confidence": confidence, "scope": rule.get("scope", ""), "reason": "critical_rule_not_proved"})
    return {"allowed": not blockers, "blockers": blockers, "schema_errors": [], "schema_valid": True, "rule_count": len(data["rules"]), "ledger_version": data.get("version", "1")}


def enforcement_active() -> bool:
    return (os.environ.get("BEAST_PROOF_BOOSTER_MODE", "shadow").lower() == "enforce" and
            os.environ.get("BEAST_PROOF_BOOSTER_KILL_SWITCH", "0").lower() not in {"1", "true", "yes", "on"})
