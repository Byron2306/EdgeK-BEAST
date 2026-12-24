"""Read-only Seraph sentinel correlating ARDA ringbuf denials into strictly narrowing advisories."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .advisory_schema import build_narrowing_advisory
from .landlock_jail import SeraphLandlockProfile
from .monotonic_guard import validate_seraph_advisory


class SeraphSentinel:
    def __init__(self, profile: Optional[SeraphLandlockProfile] = None) -> None:
        self.profile = profile or SeraphLandlockProfile()
        if not self.profile.verify_readonly_invariant():
            raise ValueError("seraph_profile_must_be_strictly_readonly")

    def evaluate_events(
        self,
        events: List[Dict[str, Any]],
        current_policy: Dict[str, Any],
        *,
        advisory_id: str,
        ts_utc: str,
    ) -> Dict[str, Any]:
        target_cg = int(current_policy.get("cgroup_id", 0))
        deny_count = sum(1 for e in events if e.get("deny_reason"))
        refs = [f"{e.get('schema', 'event')}:cpu{e.get('cpu', 0)}:seq{e.get('seq', 0)}" for e in events[:8]]
        if deny_count >= 3:
            cur_ttl = int(current_policy.get("ttl_seconds", 3600))
            adv = build_narrowing_advisory(
                advisory_id=advisory_id,
                ts_utc=ts_utc,
                target_cgroup_id=target_cg,
                recommended_action="shorten_foedus_ttl",
                max_ttl_seconds=max(60, min(cur_ttl, cur_ttl // 2)),
                deny_effect_bits_add=["NET_EGRESS_MODEL"],
                evidence_refs=refs,
                confidence=0.92,
                annotation=f"burst_denials:{deny_count}",
            )
        else:
            adv = build_narrowing_advisory(
                advisory_id=advisory_id,
                ts_utc=ts_utc,
                target_cgroup_id=target_cg,
                recommended_action="annotate",
                evidence_refs=refs,
                confidence=0.50,
                annotation=f"observed_denials:{deny_count}",
            )
        validate_seraph_advisory(adv, current_policy)
        return adv
