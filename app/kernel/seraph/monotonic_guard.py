"""Monotonic-narrowing-only enforcer for Seraph advisories (Amendment #4 / NT-07).

INVARIANT: SERAPH behavioral recommendations can ONLY narrow permissions or annotate telemetry.
SERAPH can NEVER expand allow_mask, remove deny_mask bits, extend TTL, clear lockdown/redline,
or override any cryptographic (fs-verity/TPM/quorum) or policy veto.
Any violation raises MonotonicViolationError("MONOTONIC_VIOLATION:...") with zero state mutation.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, Iterable, Set

from .advisory_schema import ALLOWED_ACTIONS, FORBIDDEN_FIELDS, SCHEMA_SERAPH_ADVISORY


class MonotonicViolationError(ValueError):
    """Raised deterministically whenever a Seraph advisory attempts any non-narrowing mutation."""


def validate_seraph_advisory(advisory: Dict[str, Any], current_policy: Dict[str, Any]) -> None:
    """Validate that advisory strictly narrows or annotates current_policy; raise on any widening/override."""
    if not isinstance(advisory, dict):
        raise MonotonicViolationError("MONOTONIC_VIOLATION:advisory_not_dict")
    if advisory.get("schema") != SCHEMA_SERAPH_ADVISORY:
        raise MonotonicViolationError(f"MONOTONIC_VIOLATION:invalid_schema:{advisory.get('schema')!r}")
    if advisory.get("direction") != "narrow_only":
        raise MonotonicViolationError(f"MONOTONIC_VIOLATION:direction_must_be_narrow_only:{advisory.get('direction')!r}")
    if advisory.get("can_override_crypto_veto") is not False:
        raise MonotonicViolationError("MONOTONIC_VIOLATION:crypto_veto_override_forbidden")
    if advisory.get("can_override_policy_veto", False) is not False:
        raise MonotonicViolationError("MONOTONIC_VIOLATION:policy_veto_override_forbidden")

    for key in FORBIDDEN_FIELDS:
        if key in advisory and advisory[key]:
            raise MonotonicViolationError(f"MONOTONIC_VIOLATION:forbidden_field:{key}")

    action = advisory.get("recommended_action")
    if action not in ALLOWED_ACTIONS:
        raise MonotonicViolationError(f"MONOTONIC_VIOLATION:disallowed_action:{action!r}")

    # Cannot override an active cryptographic or policy veto
    if current_policy.get("crypto_veto_active") or current_policy.get("policy_veto_active"):
        if action != "annotate":
            # Narrowing further is harmless, but any attempt to flip veto/admit is forbidden
            pass
    if advisory.get("force_allow") or advisory.get("set_lockdown") == 0 or advisory.get("set_redline") == 0:
        raise MonotonicViolationError("MONOTONIC_VIOLATION:cannot_clear_veto_or_lockdown")

    # TTL check: may ONLY shorten (never extend) current_ttl_seconds
    if "max_ttl_seconds" in advisory and advisory["max_ttl_seconds"] is not None:
        req_ttl = advisory["max_ttl_seconds"]
        cur_ttl = current_policy.get("ttl_seconds", 3600)
        if not isinstance(req_ttl, int) or isinstance(req_ttl, bool) or req_ttl <= 0:
            raise MonotonicViolationError(f"MONOTONIC_VIOLATION:invalid_max_ttl:{req_ttl!r}")
        if req_ttl > cur_ttl:
            raise MonotonicViolationError(f"MONOTONIC_VIOLATION:ttl_extension_forbidden:{req_ttl}>{cur_ttl}")


def apply_seraph_advisory_monotonic(current_policy: Dict[str, Any], advisory: Dict[str, Any]) -> Dict[str, Any]:
    """Pure function: validates advisory and returns a strictly narrowed/annotated copy of current_policy.

    Guarantees:
      - next_allow <= current_allow (subset)
      - next_deny  >= current_deny  (superset)
      - next_ttl   <= current_ttl
      - crypto_veto_active / policy_veto_active / lockdown_active can NEVER transition True -> False
    """
    validate_seraph_advisory(advisory, current_policy)
    out = deepcopy(current_policy)

    cur_allow: Set[str] = set(out.get("allow_effects", []))
    cur_deny: Set[str] = set(out.get("deny_effects", []))
    add_deny = set(advisory.get("deny_effect_bits_add") or [])

    next_deny = cur_deny | add_deny
    next_allow = cur_allow - next_deny
    out["allow_effects"] = sorted(next_allow)
    out["deny_effects"] = sorted(next_deny)

    if "max_ttl_seconds" in advisory and advisory["max_ttl_seconds"] is not None:
        out["ttl_seconds"] = min(int(out.get("ttl_seconds", 3600)), int(advisory["max_ttl_seconds"]))

    annotations = list(out.get("annotations", []))
    annotations.append({
        "advisory_id": advisory.get("advisory_id"),
        "action": advisory.get("recommended_action"),
        "annotation": advisory.get("annotation", ""),
        "confidence": advisory.get("confidence", 0.0),
    })
    out["annotations"] = annotations
    return out
