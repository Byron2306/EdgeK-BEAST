#!/usr/bin/env python3
"""NT-07 / Amendment #4 negative test suite: SERAPH can ONLY narrow or annotate — never expand or override vetoes."""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.kernel.seraph.advisory_schema import build_narrowing_advisory
from app.kernel.seraph.landlock_jail import LANDLOCK_ACCESS_FS_WRITE_FILE, SeraphLandlockProfile
from app.kernel.seraph.monotonic_guard import MonotonicViolationError, apply_seraph_advisory_monotonic
from app.kernel.seraph.sentinel_consumer import SeraphSentinel


def _baseline_policy(**overrides):
    base = {
        "cgroup_id": 6037,
        "allow_effects": ["READ_PUBLIC", "WRITE_OWN_MEMORY", "EXEC_TOOL", "NET_EGRESS_MODEL"],
        "deny_effects": ["WRITE_COVENANT", "LOAD_BPF"],
        "ttl_seconds": 3600,
        "crypto_veto_active": False,
        "policy_veto_active": False,
        "lockdown_active": False,
    }
    base.update(overrides)
    return base


class TestSeraphMonotonicNarrowingInvariant(unittest.TestCase):
    def test_valid_narrowing_and_annotation_succeed(self) -> None:
        pol = _baseline_policy()
        adv = build_narrowing_advisory(
            advisory_id="seraph-001",
            ts_utc="2026-12-24T11:20:00Z",
            target_cgroup_id=6037,
            recommended_action="shorten_foedus_ttl",
            max_ttl_seconds=900,
            deny_effect_bits_add=["NET_EGRESS_MODEL"],
            evidence_refs=["arda.audit.ringbuf-event.v1:cpu3:seq412"],
            confidence=0.91,
            annotation="repeated_egress_denies",
        )
        nxt = apply_seraph_advisory_monotonic(pol, adv)
        self.assertEqual(nxt["ttl_seconds"], 900)
        self.assertNotIn("NET_EGRESS_MODEL", nxt["allow_effects"])
        self.assertIn("NET_EGRESS_MODEL", nxt["deny_effects"])
        self.assertTrue(set(nxt["allow_effects"]).issubset(set(pol["allow_effects"])))
        self.assertTrue(set(pol["deny_effects"]).issubset(set(nxt["deny_effects"])))

    def test_negative_allow_mask_expansion_rejected(self) -> None:
        pol = _baseline_policy()
        before = copy.deepcopy(pol)
        adv = build_narrowing_advisory(
            advisory_id="seraph-bad-1", ts_utc="2026-12-24T11:20:00Z",
            target_cgroup_id=6037, recommended_action="annotate", evidence_refs=[], confidence=0.9,
        )
        adv["allow_effect_bits_add"] = ["READ_PROTECTED"]
        with self.assertRaises(MonotonicViolationError) as ctx:
            apply_seraph_advisory_monotonic(pol, adv)
        self.assertIn("MONOTONIC_VIOLATION", str(ctx.exception))
        self.assertEqual(pol, before)

    def test_negative_ttl_extension_rejected(self) -> None:
        pol = _baseline_policy(ttl_seconds=1800)
        adv = build_narrowing_advisory(
            advisory_id="seraph-bad-2", ts_utc="2026-12-24T11:20:00Z",
            target_cgroup_id=6037, recommended_action="shorten_foedus_ttl",
            max_ttl_seconds=7200, evidence_refs=[], confidence=0.9,
        )
        with self.assertRaises(MonotonicViolationError) as ctx:
            apply_seraph_advisory_monotonic(pol, adv)
        self.assertIn("ttl_extension_forbidden", str(ctx.exception))

    def test_negative_crypto_and_policy_veto_override_rejected(self) -> None:
        pol = _baseline_policy(crypto_veto_active=True, policy_veto_active=True, lockdown_active=True)
        for mutate in (
            lambda a: a.__setitem__("can_override_crypto_veto", True),
            lambda a: a.__setitem__("can_override_policy_veto", True),
            lambda a: a.__setitem__("clear_lockdown", True),
            lambda a: a.__setitem__("clear_redline", True),
            lambda a: a.__setitem__("bypass_fsverity", True),
            lambda a: a.__setitem__("bypass_quorum", True),
            lambda a: a.__setitem__("direction", "widen"),
            lambda a: a.__setitem__("set_lockdown", 0),
        ):
            adv = build_narrowing_advisory(
                advisory_id="seraph-bad-veto", ts_utc="2026-12-24T11:20:00Z",
                target_cgroup_id=6037, recommended_action="annotate", evidence_refs=[], confidence=0.9,
            )
            mutate(adv)
            with self.assertRaises(MonotonicViolationError):
                apply_seraph_advisory_monotonic(pol, adv)

    def test_sentinel_readonly_landlock_profile_and_burst_narrowing(self) -> None:
        self.assertTrue(SeraphLandlockProfile().verify_readonly_invariant())
        bad_prof = SeraphLandlockProfile(allowed_fs_access=LANDLOCK_ACCESS_FS_WRITE_FILE)
        self.assertFalse(bad_prof.verify_readonly_invariant())
        with self.assertRaises(ValueError):
            SeraphSentinel(profile=bad_prof)

        sentinel = SeraphSentinel()
        events = [
            {"schema": "arda.audit.ringbuf-event.v1", "cpu": 1, "seq": i, "deny_reason": 11}
            for i in range(1, 5)
        ]
        pol = _baseline_policy()
        adv = sentinel.evaluate_events(events, pol, advisory_id="seraph-burst", ts_utc="2026-12-24T12:00:00Z")
        self.assertEqual(adv["recommended_action"], "shorten_foedus_ttl")
        self.assertEqual(adv["max_ttl_seconds"], 1800)
        nxt = apply_seraph_advisory_monotonic(pol, adv)
        self.assertEqual(nxt["ttl_seconds"], 1800)


if __name__ == "__main__":
    unittest.main()
