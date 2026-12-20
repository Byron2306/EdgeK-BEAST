"""Canonical seraph.advisory.v1 schema for the read-only Seraph behavioral sentinel (Wave 3, P6)."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

SCHEMA_SERAPH_ADVISORY = "seraph.advisory.v1"
ALLOWED_ACTIONS = frozenset({"annotate", "shorten_foedus_ttl", "add_deny_effects", "recommend_audit_escalation"})
FORBIDDEN_FIELDS = frozenset({
    "allow_effect_bits_add",
    "deny_effect_bits_remove",
    "clear_lockdown",
    "clear_redline",
    "extend_ttl_seconds",
    "override_crypto_veto",
    "override_policy_veto",
    "bypass_fsverity",
    "bypass_quorum",
})


def canonical_advisory_bytes(advisory: Dict[str, Any]) -> bytes:
    body = {k: v for k, v in advisory.items() if k != "signature_ed25519_b64"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def advisory_digest_sha256(advisory: Dict[str, Any]) -> str:
    return hashlib.sha256(canonical_advisory_bytes(advisory)).hexdigest()


def build_narrowing_advisory(
    *,
    advisory_id: str,
    ts_utc: str,
    target_cgroup_id: int,
    recommended_action: str,
    evidence_refs: List[str],
    confidence: float,
    max_ttl_seconds: Optional[int] = None,
    deny_effect_bits_add: Optional[List[str]] = None,
    annotation: Optional[str] = None,
    signer_key_id: str = "seraph-sentinel-ed25519-v1",
) -> Dict[str, Any]:
    adv: Dict[str, Any] = {
        "schema": SCHEMA_SERAPH_ADVISORY,
        "advisory_id": advisory_id,
        "ts_utc": ts_utc,
        "direction": "narrow_only",
        "can_override_crypto_veto": False,
        "can_override_policy_veto": False,
        "target_cgroup_id": int(target_cgroup_id),
        "recommended_action": recommended_action,
        "deny_effect_bits_add": list(deny_effect_bits_add or []),
        "evidence_refs": list(evidence_refs),
        "confidence": float(confidence),
        "signer_key_id": signer_key_id,
    }
    if max_ttl_seconds is not None:
        adv["max_ttl_seconds"] = int(max_ttl_seconds)
    if annotation is not None:
        adv["annotation"] = str(annotation)
    adv["payload_sha256"] = advisory_digest_sha256(adv)
    return adv
