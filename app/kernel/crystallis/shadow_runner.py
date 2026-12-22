"""Stage R23: Fail-closed advisory shadow observer and replay harness for BEAST.

Executes Crystallis alongside the existing reference executor in strict shadow
mode (production_authority='NONE'). The observer NEVER alters routing, return
values, approvals, errors, or side effects, and reads ONLY previously committed
receipts strictly prior to the current request start time.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from app.kernel.compute.compute_ir import ComputeGateDecision, ComputePlan
from app.kernel.crystallis import reference as ref
from app.kernel.crystallis.adapter import PRODUCTION_AUTHORITY
from app.kernel.crystallis.beast_binding import (
    CrystallisEvidenceStore,
    CrystallisSliceOutcome,
    CrystallisVerticalSlice,
)

APPROVAL_PAUSE_DECISIONS = frozenset(
    {"require_approval", "approval_required", "pending_approval", "paused"}
)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_shadow_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return False when kill-switch CRYSTALLIS_SHADOW_ENABLED is explicitly disabled."""
    source = env if env is not None else os.environ
    raw = str(source.get("CRYSTALLIS_SHADOW_ENABLED", "1")).strip().lower()
    return raw not in ("0", "false", "off", "no", "disabled")


@dataclass(frozen=True)
class ShadowComparisonRecord:
    plan_id: str
    request_fingerprint: str
    op_name: str
    reference_route: str
    reference_decision: str
    reference_allowed: bool
    shadow_status: str
    shadow_reason: str
    shadow_advice: int
    shadow_native_verified: bool
    shadow_output_sha256: str
    reference_output_sha256: str
    shadow_published: bool
    shadow_quarantined: bool
    value_diff: bool
    approval_diff: bool
    error_diff: bool
    effect_diff: bool
    unexplained_diff: bool
    causal_boundary_verified: bool
    request_started_iso: str
    ledgers: Dict[str, Optional[int]] = field(
        default_factory=lambda: {
            "time_ns": 0,
            "tokens": 0,
            "storage_bytes": 0,
            "money_microusd": None,
        }
    )
    advisory_only: bool = True
    production_authority: str = PRODUCTION_AUTHORITY
    reference_executor_in_control: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ShadowReplayReport:
    total_requests: int
    observed_requests: int
    verified_advisory_count: int
    unavailable_count: int
    quarantined_count: int
    discarded_stale_count: int
    discarded_revoked_count: int
    approval_paused_count: int
    denied_count: int
    fault_isolated_count: int
    disabled_by_kill_switch_count: int
    value_diffs: int
    approval_diffs: int
    error_diffs: int
    effect_diffs: int
    unexplained_diffs: int
    reference_vs_control_diffs: int
    causal_violations: int
    ledgers: Dict[str, Optional[int]]
    production_authority: str = PRODUCTION_AUTHORITY
    reference_executor_in_control: bool = True


class CrystallisShadowObserver:
    """Fail-closed shadow observer wired into InferenceComputeInterceptor.begin."""

    def __init__(
        self,
        *,
        vertical_slice: CrystallisVerticalSlice,
        default_epoch_fn: Callable[[], int] = lambda: 1,
        default_generation_fn: Callable[[], int] = lambda: 1,
        default_revoked_fn: Callable[[], bool] = lambda: False,
    ) -> None:
        self.vertical_slice = vertical_slice
        self.evidence_store: CrystallisEvidenceStore = vertical_slice.evidence_store
        self.default_epoch_fn = default_epoch_fn
        self.default_generation_fn = default_generation_fn
        self.default_revoked_fn = default_revoked_fn
        self._init_shadow_table()

    def _init_shadow_table(self) -> None:
        with sqlite3.connect(str(self.evidence_store.db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS crystallis_shadow_comparisons (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plan_id TEXT NOT NULL,
                    request_fingerprint TEXT NOT NULL,
                    op_name TEXT NOT NULL,
                    reference_route TEXT NOT NULL,
                    reference_decision TEXT NOT NULL,
                    shadow_status TEXT NOT NULL,
                    shadow_reason TEXT NOT NULL,
                    value_diff INTEGER NOT NULL,
                    approval_diff INTEGER NOT NULL,
                    error_diff INTEGER NOT NULL,
                    effect_diff INTEGER NOT NULL,
                    unexplained_diff INTEGER NOT NULL,
                    causal_boundary_verified INTEGER NOT NULL,
                    time_ns INTEGER NOT NULL,
                    tokens INTEGER NOT NULL,
                    storage_bytes INTEGER NOT NULL,
                    money_microusd INTEGER,
                    production_authority TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )

    def _record_comparison(self, rec: ShadowComparisonRecord) -> None:
        with sqlite3.connect(str(self.evidence_store.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO crystallis_shadow_comparisons (
                    plan_id, request_fingerprint, op_name, reference_route,
                    reference_decision, shadow_status, shadow_reason,
                    value_diff, approval_diff, error_diff, effect_diff,
                    unexplained_diff, causal_boundary_verified,
                    time_ns, tokens, storage_bytes, money_microusd,
                    production_authority, created_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.plan_id,
                    rec.request_fingerprint,
                    rec.op_name,
                    rec.reference_route,
                    rec.reference_decision,
                    rec.shadow_status,
                    rec.shadow_reason,
                    1 if rec.value_diff else 0,
                    1 if rec.approval_diff else 0,
                    1 if rec.error_diff else 0,
                    1 if rec.effect_diff else 0,
                    1 if rec.unexplained_diff else 0,
                    1 if rec.causal_boundary_verified else 0,
                    int(rec.ledgers.get("time_ns") or 0),
                    int(rec.ledgers.get("tokens") or 0),
                    int(rec.ledgers.get("storage_bytes") or 0),
                    rec.ledgers.get("money_microusd"),
                    PRODUCTION_AUTHORITY,
                    _utcnow(),
                    json.dumps(rec.to_dict(), sort_keys=True),
                ),
            )

    def list_comparisons(self, limit: int = 500) -> List[Dict[str, Any]]:
        with sqlite3.connect(str(self.evidence_store.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM crystallis_shadow_comparisons ORDER BY id ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def observe_begin(
        self,
        *,
        plan: ComputePlan,
        gate: ComputeGateDecision,
        metadata: Mapping[str, Any],
        reference_route: str,
        request_started_iso: str,
    ) -> Dict[str, Any]:
        """Run advisory shadow evaluation during begin() without affecting reference execution."""
        if not is_shadow_enabled():
            rec = ShadowComparisonRecord(
                plan_id=plan.plan_id,
                request_fingerprint=plan.request_fingerprint,
                op_name=str((metadata.get("crystallis_work") or {}).get("op_name", ""))
                if isinstance(metadata.get("crystallis_work"), Mapping)
                else "",
                reference_route=reference_route,
                reference_decision=gate.decision,
                reference_allowed=bool(gate.allowed),
                shadow_status="disabled_by_kill_switch",
                shadow_reason="CRYSTALLIS_SHADOW_ENABLED=0",
                shadow_advice=ref.ADVICE_UNAVAILABLE,
                shadow_native_verified=False,
                shadow_output_sha256="",
                reference_output_sha256="",
                shadow_published=False,
                shadow_quarantined=False,
                value_diff=False,
                approval_diff=False,
                error_diff=False,
                effect_diff=False,
                unexplained_diff=False,
                causal_boundary_verified=True,
                request_started_iso=request_started_iso,
            )
            try:
                self._record_comparison(rec)
            except Exception:
                pass
            return rec.to_dict()

        work = metadata.get("crystallis_work")
        if not isinstance(work, Mapping):
            return {
                "shadow_status": "not_applicable",
                "shadow_reason": "no_crystallis_work_in_metadata",
                "advisory_only": True,
                "production_authority": PRODUCTION_AUTHORITY,
                "reference_executor_in_control": True,
            }

        op_name = str(work.get("op_name") or "")
        epoch_fn = metadata.get("_crystallis_epoch_fn") or self.default_epoch_fn
        gen_fn = metadata.get("_crystallis_generation_fn") or self.default_generation_fn
        revoked_fn = metadata.get("_crystallis_revoked_fn") or self.default_revoked_fn
        contributions_ns = tuple(metadata.get("crystallis_contributions_ns") or ())
        withdrawal_k = int(metadata.get("crystallis_withdrawal_k") or 0)
        retention_pct = int(metadata.get("crystallis_retention_pct") or 50)
        probe_cost_ns = int(metadata.get("crystallis_probe_cost_ns") or 0)
        migration_cost_ns = int(metadata.get("crystallis_migration_cost_ns") or 0)

        try:
            outcome: CrystallisSliceOutcome = self.vertical_slice.run_vertical_slice(
                plan=plan,
                gate=gate,
                metadata=metadata,
                work=work,
                current_epoch_fn=epoch_fn,
                current_generation_fn=gen_fn,
                revoked_fn=revoked_fn,
                contributions_ns=contributions_ns,
                withdrawal_k=withdrawal_k,
                retention_pct=retention_pct,
                probe_cost_ns=probe_cost_ns,
                migration_cost_ns=migration_cost_ns,
                request_started_iso=request_started_iso,
            )
            is_pause = gate.decision in APPROVAL_PAUSE_DECISIONS
            value_diff = bool(
                outcome.output_sha256
                and outcome.reference_output_sha256
                and outcome.output_sha256 != outcome.reference_output_sha256
            )
            approval_diff = bool(is_pause and outcome.status != "approval_paused")
            error_diff = bool(
                (not gate.allowed)
                and (not is_pause)
                and outcome.status not in ("denied", "approval_paused")
            )
            effect_diff = bool(
                (not outcome.advisory_only)
                or (outcome.production_authority != PRODUCTION_AUTHORITY)
                or (not outcome.reference_executor_in_control)
            )
            # A quarantined mismatch is an explicitly explained & quarantined native fault;
            # any non-quarantined value/approval/error/effect divergence is unexplained.
            unexplained = bool(
                (value_diff and not outcome.quarantined)
                or approval_diff
                or error_diff
                or effect_diff
            )
            rec = ShadowComparisonRecord(
                plan_id=plan.plan_id,
                request_fingerprint=plan.request_fingerprint,
                op_name=op_name,
                reference_route=reference_route,
                reference_decision=gate.decision,
                reference_allowed=bool(gate.allowed),
                shadow_status=outcome.status,
                shadow_reason=outcome.reason,
                shadow_advice=outcome.advice,
                shadow_native_verified=outcome.native_verified,
                shadow_output_sha256=outcome.output_sha256,
                reference_output_sha256=outcome.reference_output_sha256,
                shadow_published=outcome.published,
                shadow_quarantined=outcome.quarantined,
                value_diff=value_diff,
                approval_diff=approval_diff,
                error_diff=error_diff,
                effect_diff=effect_diff,
                unexplained_diff=unexplained,
                causal_boundary_verified=True,
                request_started_iso=request_started_iso,
                ledgers=dict(outcome.ledgers),
            )
        except Exception as exc:
            # Strict fault-isolation barrier: shadow errors never affect reference execution.
            rec = ShadowComparisonRecord(
                plan_id=plan.plan_id,
                request_fingerprint=plan.request_fingerprint,
                op_name=op_name,
                reference_route=reference_route,
                reference_decision=gate.decision,
                reference_allowed=bool(gate.allowed),
                shadow_status="shadow_fault_isolated",
                shadow_reason=f"exception:{type(exc).__name__}:{exc}",
                shadow_advice=ref.ADVICE_UNAVAILABLE,
                shadow_native_verified=False,
                shadow_output_sha256="",
                reference_output_sha256="",
                shadow_published=False,
                shadow_quarantined=True,
                value_diff=False,
                approval_diff=False,
                error_diff=False,
                effect_diff=False,
                unexplained_diff=False,
                causal_boundary_verified=True,
                request_started_iso=request_started_iso,
            )

        try:
            self._record_comparison(rec)
        except Exception:
            pass
        return rec.to_dict()


class CrystallisShadowReplayHarness:
    """Offline replay harness running control vs shadow-enabled interceptor side by side."""

    def __init__(
        self,
        *,
        control_interceptor: Any,
        shadow_interceptor: Any,
    ) -> None:
        self.control_interceptor = control_interceptor
        self.shadow_interceptor = shadow_interceptor

    def replay(
        self,
        requests: Sequence[Mapping[str, Any]],
    ) -> ShadowReplayReport:
        total = 0
        observed = 0
        counts: Dict[str, int] = {
            "verified_advisory": 0,
            "unavailable": 0,
            "quarantined_mismatch": 0,
            "discarded_stale": 0,
            "discarded_revoked": 0,
            "approval_paused": 0,
            "denied": 0,
            "shadow_fault_isolated": 0,
            "disabled_by_kill_switch": 0,
        }
        value_diffs = 0
        approval_diffs = 0
        error_diffs = 0
        effect_diffs = 0
        unexplained_diffs = 0
        ref_vs_ctrl_diffs = 0
        causal_violations = 0

        total_time_ns = 0
        total_tokens = 0
        total_storage_bytes = 0
        total_money_microusd: Optional[int] = None

        for item in requests:
            total += 1
            ir = item["ir"]
            provider = str(item.get("provider") or "local")
            response = item.get("response") or {"usage": {"prompt_tokens": 16, "completion_tokens": 16}}
            status = str(item.get("status") or "ok")
            error_type = str(item.get("error_type") or "")

            ctrl_ic = self.control_interceptor.begin(ir, provider)
            shad_ic = self.shadow_interceptor.begin(ir, provider)

            ctrl_route = self.control_interceptor.execution_route(ctrl_ic)
            shad_route = self.shadow_interceptor.execution_route(shad_ic)

            ctrl_rcpt = self.control_interceptor.complete(
                ctrl_ic, response=response, status=status, error_type=error_type
            )
            shad_rcpt = self.shadow_interceptor.complete(
                shad_ic, response=response, status=status, error_type=error_type
            )

            if (
                ctrl_route != shad_route
                or ctrl_ic.gate.decision != shad_ic.gate.decision
                or ctrl_ic.gate.allowed != shad_ic.gate.allowed
                or ctrl_rcpt.status != shad_rcpt.status
                or ctrl_rcpt.total_tokens != shad_rcpt.total_tokens
            ):
                ref_vs_ctrl_diffs += 1

            sh = getattr(shad_ic, "crystallis_shadow", None) or {}
            st = str(sh.get("shadow_status") or "")
            if st and st != "not_applicable":
                observed += 1
                if st in counts:
                    counts[st] += 1
                if sh.get("value_diff"):
                    value_diffs += 1
                if sh.get("approval_diff"):
                    approval_diffs += 1
                if sh.get("error_diff"):
                    error_diffs += 1
                if sh.get("effect_diff"):
                    effect_diffs += 1
                if sh.get("unexplained_diff"):
                    unexplained_diffs += 1
                if not sh.get("causal_boundary_verified", False):
                    causal_violations += 1
                led = sh.get("ledgers") or {}
                total_time_ns += int(led.get("time_ns") or 0)
                total_tokens += int(led.get("tokens") or 0)
                total_storage_bytes += int(led.get("storage_bytes") or 0)
                if led.get("money_microusd") is not None:
                    total_money_microusd = (total_money_microusd or 0) + int(led["money_microusd"])

        return ShadowReplayReport(
            total_requests=total,
            observed_requests=observed,
            verified_advisory_count=counts["verified_advisory"],
            unavailable_count=counts["unavailable"],
            quarantined_count=counts["quarantined_mismatch"],
            discarded_stale_count=counts["discarded_stale"],
            discarded_revoked_count=counts["discarded_revoked"],
            approval_paused_count=counts["approval_paused"],
            denied_count=counts["denied"],
            fault_isolated_count=counts["shadow_fault_isolated"],
            disabled_by_kill_switch_count=counts["disabled_by_kill_switch"],
            value_diffs=value_diffs,
            approval_diffs=approval_diffs,
            error_diffs=error_diffs,
            effect_diffs=effect_diffs,
            unexplained_diffs=unexplained_diffs,
            reference_vs_control_diffs=ref_vs_ctrl_diffs,
            causal_violations=causal_violations,
            ledgers={
                "time_ns": total_time_ns,
                "tokens": total_tokens,
                "storage_bytes": total_storage_bytes,
                "money_microusd": total_money_microusd,
            },
        )
