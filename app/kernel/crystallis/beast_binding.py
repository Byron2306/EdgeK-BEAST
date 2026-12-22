"""Stage R22: Bind Crystallis theorem predicates to real BEAST state.

Implements the complete 6-step theorem-governed vertical slice from the
Engineering Review (Page 13) for allowlisted pure deterministic operations while
keeping the reference executor in full control (production_authority='NONE').
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from app.kernel.compute.compute_ir import ComputeGateDecision, ComputePlan
from app.kernel.compute.compute_ledger import ComputeLedger
from app.kernel.crystallis import reference as ref
from app.kernel.crystallis.adapter import CrystallisNativeAdapter, PRODUCTION_AUTHORITY

PREDICATE_PRODUCER_MAP: Dict[str, str] = {
    "request_fingerprint": "ComputePlan.request_fingerprint",
    "plan_id": "ComputePlan.plan_id",
    "operation_identity": "ComputePlan.deterministic_candidates + structured_work.op_name",
    "namespace_scope": "ir.metadata['crystallis_namespace'] / ComputePlan.task_class",
    "branch_id": "ir.metadata['crystallis_branch']",
    "generation": "ir.metadata['crystallis_generation']",
    "epoch": "ir.metadata['crystallis_epoch']",
    "serial": "ir.metadata['crystallis_serial']",
    "dependency_versions": "ir.metadata['crystallis_dependency_versions']",
    "policy_version": "ir.metadata['crystallis_policy_version']",
    "authority_gate": "ComputeGateDecision.allowed / decision / mode",
    "committed_timing_history": "ComputeLedger.recent_receipts() committed before request start",
}

OP_NAME_TO_ID: Dict[str, int] = {
    "byte_lane_project": ref.OP_BYTE_LANE_PROJECT,
    "byte_graph_op": ref.OP_BYTE_GRAPH_OP,
    "int64_dot_block": ref.OP_INT64_DOT_BLOCK,
}


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_hex(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _namespace_hash_u64(namespace: str, branch: str) -> int:
    digest = hashlib.sha256(f"{namespace}::{branch}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:8], "little")
    return val if val != 0 else 1


@dataclass(frozen=True)
class CrystallisRequestSnapshot:
    snapshot_id: str
    plan_id: str
    request_fingerprint: str
    op_name: str
    op_id: int
    op_version: str
    namespace: str
    branch: str
    namespace_hash: int
    generation: int
    epoch: int
    serial: int
    policy_version: str
    dependency_versions: Dict[str, str]
    rows: int
    cols: int
    lane: int
    sub_op: int
    input_a_sha256: str
    input_b_sha256: str
    byte_len: int
    max_byte_len: int
    canonical_json: str


@dataclass(frozen=True)
class CrystallisSliceOutcome:
    status: str
    advisory_only: bool = True
    production_authority: str = PRODUCTION_AUTHORITY
    reference_executor_in_control: bool = True
    snapshot_id: str = ""
    idempotency_key: str = ""
    reason: str = ""
    missing_or_corrupt_predicates: List[str] = field(default_factory=list)
    gate_decision: str = ""
    advice: int = ref.ADVICE_UNAVAILABLE
    native_verified: bool = False
    output_sha256: str = ""
    reference_output_sha256: str = ""
    missing_count: int = 0
    published: bool = False
    quarantined: bool = False
    ledgers: Dict[str, Optional[int]] = field(
        default_factory=lambda: {
            "time_ns": 0,
            "tokens": 0,
            "storage_bytes": 0,
            "money_microusd": None,
        }
    )
    resilience: Dict[str, object] = field(default_factory=dict)
    withdrawal: Dict[str, object] = field(default_factory=dict)


class CrystallisEvidenceStore:
    """Isolated SQLite evidence & quarantine store for R22 advisory receipts."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS crystallis_receipts (
                    idempotency_key TEXT PRIMARY KEY,
                    snapshot_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL,
                    op_name TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    branch TEXT NOT NULL,
                    epoch INTEGER NOT NULL,
                    serial INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    published INTEGER NOT NULL,
                    quarantined INTEGER NOT NULL,
                    output_sha256 TEXT NOT NULL,
                    time_ns INTEGER NOT NULL,
                    tokens INTEGER NOT NULL,
                    storage_bytes INTEGER NOT NULL,
                    money_microusd INTEGER,
                    production_authority TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS crystallis_disabled_families (
                    op_name TEXT PRIMARY KEY,
                    reason TEXT NOT NULL,
                    smallest_failing_input_json TEXT NOT NULL,
                    disabled_at TEXT NOT NULL
                );
                """
            )

    def is_family_disabled(self, op_name: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM crystallis_disabled_families WHERE op_name = ?",
                (op_name,),
            ).fetchone()
            return row is not None

    def disable_family(self, op_name: str, reason: str, smallest_input: Dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO crystallis_disabled_families
                (op_name, reason, smallest_failing_input_json, disabled_at)
                VALUES (?, ?, ?, ?)
                """,
                (op_name, reason, json.dumps(smallest_input, sort_keys=True), _utcnow()),
            )

    def get_receipt(self, idempotency_key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM crystallis_receipts WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return dict(row) if row is not None else None

    def record_receipt_idempotent(
        self,
        *,
        idempotency_key: str,
        snapshot: CrystallisRequestSnapshot,
        outcome: CrystallisSliceOutcome,
    ) -> Tuple[bool, Dict[str, Any]]:
        existing = self.get_receipt(idempotency_key)
        if existing is not None:
            return False, existing

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO crystallis_receipts (
                    idempotency_key, snapshot_id, plan_id, op_name, namespace, branch,
                    epoch, serial, status, published, quarantined, output_sha256,
                    time_ns, tokens, storage_bytes, money_microusd,
                    production_authority, created_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    snapshot.snapshot_id,
                    snapshot.plan_id,
                    snapshot.op_name,
                    snapshot.namespace,
                    snapshot.branch,
                    snapshot.epoch,
                    snapshot.serial,
                    outcome.status,
                    1 if outcome.published else 0,
                    1 if outcome.quarantined else 0,
                    outcome.output_sha256,
                    int(outcome.ledgers.get("time_ns") or 0),
                    int(outcome.ledgers.get("tokens") or 0),
                    int(outcome.ledgers.get("storage_bytes") or 0),
                    outcome.ledgers.get("money_microusd"),
                    PRODUCTION_AUTHORITY,
                    _utcnow(),
                    json.dumps(asdict(outcome), sort_keys=True),
                ),
            )
        return True, self.get_receipt(idempotency_key) or {}

    def max_published_serial(self, namespace: str, branch: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(MAX(serial), 0) AS m
                FROM crystallis_receipts
                WHERE namespace = ? AND branch = ? AND published = 1
                """,
                (namespace, branch),
            ).fetchone()
            return int(row["m"]) if row is not None else 0

    def lookup_published_hit(self, snapshot_id: str, epoch: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM crystallis_receipts
                WHERE snapshot_id = ? AND epoch = ? AND published = 1 AND quarantined = 0
                ORDER BY serial DESC LIMIT 1
                """,
                (snapshot_id, epoch),
            ).fetchone()
            return dict(row) if row is not None else None


class CrystallisVerticalSlice:
    """Complete 6-step theorem-governed vertical slice bound to real BEAST state."""

    def __init__(
        self,
        *,
        adapter: CrystallisNativeAdapter,
        evidence_store: CrystallisEvidenceStore,
        compute_ledger: Optional[ComputeLedger] = None,
        tariff_version: int = 1,
    ) -> None:
        self.adapter = adapter
        self.evidence_store = evidence_store
        self.compute_ledger = compute_ledger
        self.tariff_version = tariff_version

    def identify_request(
        self,
        *,
        plan: ComputePlan,
        metadata: Mapping[str, Any],
        work: Mapping[str, Any],
    ) -> Tuple[Optional[CrystallisRequestSnapshot], List[str]]:
        """Step 1: Canonicalize all request predicates into an immutable snapshot."""
        bad: List[str] = []
        if not isinstance(plan, ComputePlan) or not plan.plan_id:
            bad.append("plan_id")
        if not isinstance(plan, ComputePlan) or not plan.request_fingerprint:
            bad.append("request_fingerprint")

        op_name = str(work.get("op_name") or "").strip()
        op_id = OP_NAME_TO_ID.get(op_name, 0)
        if not op_name or op_id == 0:
            bad.append("operation_identity")

        op_version = str(work.get("op_version") or "").strip()
        if not op_version:
            bad.append("op_version")

        namespace = str(metadata.get("crystallis_namespace") or "").strip()
        if not namespace:
            bad.append("namespace_scope")

        branch = str(metadata.get("crystallis_branch") or "").strip()
        if not branch:
            bad.append("branch_id")

        policy_version = str(metadata.get("crystallis_policy_version") or "").strip()
        if not policy_version:
            bad.append("policy_version")

        dep_versions = metadata.get("crystallis_dependency_versions")
        if not isinstance(dep_versions, Mapping) or not dep_versions or not all(
            isinstance(k, str) and k and isinstance(v, str) and v for k, v in dep_versions.items()
        ):
            bad.append("dependency_versions")

        def _pos_int(val: Any, name: str) -> int:
            if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                bad.append(name)
                return 0
            return val

        generation = _pos_int(metadata.get("crystallis_generation"), "generation")
        epoch = _pos_int(metadata.get("crystallis_epoch"), "epoch")
        serial = _pos_int(metadata.get("crystallis_serial"), "serial")
        rows = _pos_int(work.get("rows"), "rows")
        cols = _pos_int(work.get("cols", 1), "cols")
        max_byte_len = _pos_int(work.get("max_byte_len", 1 << 20), "max_byte_len")

        lane = work.get("lane", 0)
        if isinstance(lane, bool) or not isinstance(lane, int) or lane < 0 or lane >= 8:
            bad.append("lane")
            lane = 0

        sub_op = work.get("sub_op", 0)
        if isinstance(sub_op, bool) or not isinstance(sub_op, int) or sub_op < 0:
            bad.append("sub_op")
            sub_op = 0

        in_a = work.get("in_a")
        if not isinstance(in_a, (bytes, bytearray)) or len(in_a) == 0:
            bad.append("in_a")
            in_a = b""
        else:
            in_a = bytes(in_a)

        in_b = work.get("in_b")
        if in_b is not None:
            if not isinstance(in_b, (bytes, bytearray)):
                bad.append("in_b")
                in_b = b""
            else:
                in_b = bytes(in_b)

        if bad:
            return None, sorted(set(bad))

        canonical_obj = {
            "plan_id": plan.plan_id,
            "request_fingerprint": plan.request_fingerprint,
            "op_name": op_name,
            "op_id": op_id,
            "op_version": op_version,
            "namespace": namespace,
            "branch": branch,
            "generation": generation,
            "epoch": epoch,
            "policy_version": policy_version,
            "dependency_versions": dict(sorted(dep_versions.items())),
            "rows": rows,
            "cols": cols,
            "lane": lane,
            "sub_op": sub_op,
            "input_a_sha256": _sha256_hex(in_a),
            "input_b_sha256": _sha256_hex(in_b) if in_b is not None else "",
        }
        canonical_json = json.dumps(canonical_obj, sort_keys=True, separators=(",", ":"))
        snapshot_id = _sha256_hex(canonical_json.encode("utf-8"))

        snap = CrystallisRequestSnapshot(
            snapshot_id=snapshot_id,
            plan_id=plan.plan_id,
            request_fingerprint=plan.request_fingerprint,
            op_name=op_name,
            op_id=op_id,
            op_version=op_version,
            namespace=namespace,
            branch=branch,
            namespace_hash=_namespace_hash_u64(namespace, branch),
            generation=generation,
            epoch=epoch,
            serial=serial,
            policy_version=policy_version,
            dependency_versions=dict(sorted(dep_versions.items())),
            rows=rows,
            cols=cols,
            lane=lane,
            sub_op=sub_op,
            input_a_sha256=canonical_obj["input_a_sha256"],
            input_b_sha256=canonical_obj["input_b_sha256"],
            byte_len=len(in_a),
            max_byte_len=max_byte_len,
            canonical_json=canonical_json,
        )
        return snap, []

    def _committed_timing_pairs(self, before_iso: str) -> Tuple[bool, int, int]:
        """Read ONLY previously committed ComputeLedger receipts (never current request)."""
        if self.compute_ledger is None:
            return False, 0, 0
        rows = self.compute_ledger.recent_receipts(limit=64)
        prior_ns: List[int] = []
        for r in rows:
            created = str(r.get("created_at") or "")
            if created and before_iso and created >= before_iso:
                continue
            lat_ms = r.get("latency_ms")
            if isinstance(lat_ms, (int, float)) and lat_ms > 0:
                prior_ns.append(int(round(float(lat_ms) * 1_000_000)))
        if len(prior_ns) < 2:
            return False, 0, 0
        return True, prior_ns[0], prior_ns[1]

    def run_vertical_slice(
        self,
        *,
        plan: ComputePlan,
        gate: ComputeGateDecision,
        metadata: Mapping[str, Any],
        work: Mapping[str, Any],
        current_epoch_fn: Callable[[], int],
        current_generation_fn: Callable[[], int],
        revoked_fn: Callable[[], bool],
        contributions_ns: Sequence[int] = (),
        withdrawal_k: int = 0,
        retention_pct: int = 50,
        probe_cost_ns: int = 0,
        migration_cost_ns: int = 0,
        request_started_iso: Optional[str] = None,
    ) -> CrystallisSliceOutcome:
        """Execute the full 6-step R22 vertical slice (advisory-only, fail-closed)."""
        started_iso = request_started_iso or _utcnow()

        # Step 2 (Authority first): denied stays denied, approval pause stays pending.
        if gate.decision in ("require_approval", "approval_required", "pending_approval", "paused"):
            return CrystallisSliceOutcome(
                status="approval_paused",
                reason="approval_pause_preserved",
                gate_decision=gate.decision,
            )
        if not gate.allowed or gate.decision in ("deny", "denied", "rejected"):
            return CrystallisSliceOutcome(
                status="denied",
                reason="policy_denied_preserved",
                gate_decision=gate.decision,
            )

        # Step 1: Identify & canonicalize request. Unknown evidence disables optimization.
        snap, bad_predicates = self.identify_request(plan=plan, metadata=metadata, work=work)
        if snap is None:
            return CrystallisSliceOutcome(
                status="unavailable",
                reason="missing_or_corrupt_predicates",
                missing_or_corrupt_predicates=bad_predicates,
                gate_decision=gate.decision,
            )

        idem_key = _sha256_hex(f"{snap.snapshot_id}:{snap.serial}:{snap.epoch}".encode("utf-8"))

        if self.evidence_store.is_family_disabled(snap.op_name):
            return CrystallisSliceOutcome(
                status="unavailable",
                snapshot_id=snap.snapshot_id,
                idempotency_key=idem_key,
                reason="candidate_family_disabled",
                gate_decision=gate.decision,
            )

        if not self.adapter.available:
            return CrystallisSliceOutcome(
                status="unavailable",
                snapshot_id=snap.snapshot_id,
                idempotency_key=idem_key,
                reason=f"native_adapter_unavailable:{self.adapter.load_error}",
                gate_decision=gate.decision,
            )

        # Step 3: Observe before choosing (pre-request committed evidence only).
        cur_epoch = current_epoch_fn()
        cur_gen = current_generation_fn()
        is_revoked = revoked_fn()

        snap_in = ref.SnapshotInput(
            op_id=snap.op_id,
            record_complete=True,
            namespace_hash=snap.namespace_hash,
            generation=snap.generation,
            current_generation=cur_gen,
            epoch=snap.epoch,
            current_epoch=cur_epoch,
            rows=snap.rows,
            cols=snap.cols,
            byte_len=snap.byte_len,
            max_byte_len=snap.max_byte_len,
            lane=snap.lane,
            revoked=is_revoked,
        )
        val_res = self.adapter.validate_snapshot(snap_in)
        if val_res["status"] != ref.CRYSTALLIS_OK:
            status = "discarded_revoked" if val_res["status"] == ref.CRYSTALLIS_ERR_REVOKED else "discarded_stale"
            return CrystallisSliceOutcome(
                status=status if val_res["status"] in (ref.CRYSTALLIS_ERR_STALE_GENERATION, ref.CRYSTALLIS_ERR_REVOKED) else "unavailable",
                snapshot_id=snap.snapshot_id,
                idempotency_key=idem_key,
                reason=f"snapshot_validation_failed:{val_res['status']}",
                gate_decision=gate.decision,
            )

        scr = self.adapter.screen(
            candidate_count=1,
            generation=snap.generation,
            current_generation=cur_gen,
            global_revoked=is_revoked,
            required=[1],
            resident=[1],
            verified=[1],
            compatible=[1],
            authorized=[1 if gate.allowed else 0],
            revoked=[1 if is_revoked else 0],
        )
        if scr["status"] != ref.CRYSTALLIS_OK or scr["eligible_count"] != 1:
            return CrystallisSliceOutcome(
                status="unavailable",
                snapshot_id=snap.snapshot_id,
                idempotency_key=idem_key,
                reason=f"screen_ineligible:{scr['status']}:{scr.get('reason_mask')}",
                gate_decision=gate.decision,
            )

        has_hist, d1_ns, d2_ns = self._committed_timing_pairs(started_iso)
        q_res = self.adapter.quote(
            tariff_version=self.tariff_version,
            has_committed_history=has_hist,
            veto_active=False,
            repetitions=1,
            saved_checks=1,
            setup_ns=0,
            extra_ns=0,
            hit_cost_ns=1_000,
            check_cost_ns=max(d1_ns, 2_000) if has_hist else 0,
            paired_d1_ns=d1_ns,
            paired_d2_ns=d2_ns,
            probe_cost_ns=probe_cost_ns,
            migration_cost_ns=migration_cost_ns,
            margin_ns=0,
            uncertainty_ns=0,
            tokens_avoided=0,
            storage_bytes_delta=snap.byte_len,
            money_microusd=0,
            money_observed=False,
        )

        resil_res: Dict[str, object] = {}
        withdraw_res: Dict[str, object] = {}
        if contributions_ns:
            net_ns = sum(contributions_ns)
            max_w = max(contributions_ns)
            resil_res = self.adapter.resilience_gate(
                active_count=len(contributions_ns),
                net_ns=net_ns,
                probe_cost_ns=probe_cost_ns,
                migration_cost_ns=migration_cost_ns,
                max_active_gross_ns=max_w,
            )
            withdraw_res = self.adapter.withdrawal_retention(
                contributions_ns=contributions_ns,
                k=min(withdrawal_k, len(contributions_ns)),
                pct=retention_pct,
            )

        # Step 4: Verify independently (native vs pure-Python reference)
        in_a = bytes(work["in_a"])
        in_b = bytes(work["in_b"]) if work.get("in_b") is not None else None
        present_a = bytes(work["present_a"]) if work.get("present_a") is not None else None
        present_b = bytes(work["present_b"]) if work.get("present_b") is not None else None

        native_eval = self.adapter.evaluate(
            op_id=snap.op_id,
            rows=snap.rows,
            cols=snap.cols,
            lane=snap.lane,
            sub_op=snap.sub_op,
            in_a=in_a,
            in_b=in_b,
            present_a=present_a,
            present_b=present_b,
        )
        ref_eval = ref.evaluate(
            op_id=snap.op_id,
            rows=snap.rows,
            cols=snap.cols,
            lane=snap.lane,
            sub_op=snap.sub_op,
            in_a=in_a,
            in_b=in_b,
            present_a=present_a,
            present_b=present_b,
        )

        mismatch = (
            native_eval["status"] != ref_eval["status"]
            or native_eval["out_bytes"] != ref_eval["out_bytes"]
            or native_eval["missing_count"] != ref_eval["missing_count"]
        )
        if mismatch or native_eval["status"] != ref.CRYSTALLIS_OK:
            self.evidence_store.disable_family(
                snap.op_name,
                reason="native_reference_mismatch",
                smallest_input={
                    "op_name": snap.op_name,
                    "rows": snap.rows,
                    "cols": snap.cols,
                    "lane": snap.lane,
                    "native_status": native_eval["status"],
                    "ref_status": ref_eval["status"],
                },
            )
            outcome = CrystallisSliceOutcome(
                status="quarantined_mismatch",
                snapshot_id=snap.snapshot_id,
                idempotency_key=idem_key,
                reason="native_reference_mismatch",
                gate_decision=gate.decision,
                advice=int(q_res.get("advice", ref.ADVICE_UNAVAILABLE)),
                native_verified=False,
                output_sha256=_sha256_hex(bytes(native_eval.get("out_bytes", b""))),
                reference_output_sha256=_sha256_hex(bytes(ref_eval.get("out_bytes", b""))),
                published=False,
                quarantined=True,
                ledgers=dict(q_res.get("ledgers", {})),
                resilience=resil_res,
                withdrawal=withdraw_res,
            )
            self.evidence_store.record_receipt_idempotent(
                idempotency_key=idem_key, snapshot=snap, outcome=outcome
            )
            return outcome

        # Step 5: Commit or discard (recheck epoch, generation, revocation, serial)
        post_epoch = current_epoch_fn()
        post_gen = current_generation_fn()
        post_revoked = revoked_fn()
        prior_max_serial = self.evidence_store.max_published_serial(snap.namespace, snap.branch)

        if post_revoked:
            outcome = CrystallisSliceOutcome(
                status="discarded_revoked",
                snapshot_id=snap.snapshot_id,
                idempotency_key=idem_key,
                reason="capability_revoked_in_flight",
                gate_decision=gate.decision,
                advice=int(q_res.get("advice", ref.ADVICE_UNAVAILABLE)),
                native_verified=True,
                output_sha256=_sha256_hex(bytes(native_eval["out_bytes"])),
                reference_output_sha256=_sha256_hex(bytes(ref_eval["out_bytes"])),
                missing_count=int(native_eval["missing_count"]),
                published=False,
                quarantined=False,
                ledgers=dict(q_res.get("ledgers", {})),
                resilience=resil_res,
                withdrawal=withdraw_res,
            )
            self.evidence_store.record_receipt_idempotent(
                idempotency_key=idem_key, snapshot=snap, outcome=outcome
            )
            return outcome

        if post_epoch != snap.epoch or post_gen != snap.generation or snap.serial < prior_max_serial:
            outcome = CrystallisSliceOutcome(
                status="discarded_stale",
                snapshot_id=snap.snapshot_id,
                idempotency_key=idem_key,
                reason="stale_epoch_generation_or_serial",
                gate_decision=gate.decision,
                advice=int(q_res.get("advice", ref.ADVICE_UNAVAILABLE)),
                native_verified=True,
                output_sha256=_sha256_hex(bytes(native_eval["out_bytes"])),
                reference_output_sha256=_sha256_hex(bytes(ref_eval["out_bytes"])),
                missing_count=int(native_eval["missing_count"]),
                published=False,
                quarantined=False,
                ledgers=dict(q_res.get("ledgers", {})),
                resilience=resil_res,
                withdrawal=withdraw_res,
            )
            self.evidence_store.record_receipt_idempotent(
                idempotency_key=idem_key, snapshot=snap, outcome=outcome
            )
            return outcome

        # Step 6: Persist auditable advisory receipt idempotently
        out_sha = _sha256_hex(bytes(native_eval["out_bytes"]))
        outcome = CrystallisSliceOutcome(
            status="verified_advisory",
            snapshot_id=snap.snapshot_id,
            idempotency_key=idem_key,
            reason="verified_advisory_recorded",
            gate_decision=gate.decision,
            advice=int(q_res.get("advice", ref.ADVICE_UNAVAILABLE)),
            native_verified=True,
            output_sha256=out_sha,
            reference_output_sha256=out_sha,
            missing_count=int(native_eval["missing_count"]),
            published=True,
            quarantined=False,
            ledgers=dict(q_res.get("ledgers", {})),
            resilience=resil_res,
            withdrawal=withdraw_res,
        )
        inserted, stored = self.evidence_store.record_receipt_idempotent(
            idempotency_key=idem_key, snapshot=snap, outcome=outcome
        )
        if not inserted and not bool(stored.get("published")):
            return CrystallisSliceOutcome(
                status=str(stored.get("status") or "discarded_stale"),
                snapshot_id=snap.snapshot_id,
                idempotency_key=idem_key,
                reason="idempotent_prior_rejection_preserved",
                gate_decision=gate.decision,
                published=False,
            )
        return outcome
