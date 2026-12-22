"""Stage R24: Controlled native selection in a disposable isolated environment.

Production execution authority remains 'NONE'. Controlled native selection is
strictly gated to:
  - execution_mode == 'ISOLATED_NATIVE'
  - single-kernel allowlist: {'byte_lane_project'}
  - explicit kill-switch (CRYSTALLIS_ISOLATED_NATIVE_ENABLED != '0')
  - full theorem chain: snapshot -> Theorem G 6-plane screen -> Theorem E/F + R13
    quote -> R16/R17 resilience -> R18-R20 retention -> generation/revocation recheck
  - automatic fail-closed fallback to the reference executor on any fault/mismatch.
"""

from __future__ import annotations

import hashlib
import math
import os
import random
import sqlite3
import statistics
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from app.kernel.crystallis import reference as ref
from app.kernel.crystallis.adapter import CrystallisNativeAdapter, PRODUCTION_AUTHORITY
from app.kernel.crystallis.beast_binding import CrystallisEvidenceStore

EXECUTION_MODE_ISOLATED = "ISOLATED_NATIVE"
ISOLATED_ALLOWLIST = frozenset({"byte_lane_project"})


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _ns_hash(namespace: str, branch: str) -> int:
    digest = hashlib.sha256(f"{namespace}::{branch}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:8], "little")
    return val if val != 0 else 1


def is_isolated_native_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    source = env if env is not None else os.environ
    raw = str(source.get("CRYSTALLIS_ISOLATED_NATIVE_ENABLED", "1")).strip().lower()
    return raw not in ("0", "false", "off", "no", "disabled")


@dataclass(frozen=True)
class IsolatedExecutionResult:
    request_id: str
    idempotency_key: str
    op_name: str
    selected_path: str  # "native_isolated" | "reference_fallback" | "reference_only"
    reason: str
    output_bytes: bytes = field(repr=False)
    output_sha256: str = ""
    missing_count: int = 0
    idempotent_replay: bool = False
    quarantined: bool = False
    fallback_triggered: bool = False
    wall_time_ns: int = 0
    ledgers: Dict[str, Optional[int]] = field(
        default_factory=lambda: {
            "time_ns": 0,
            "tokens": 0,
            "storage_bytes": 0,
            "money_microusd": None,
        }
    )
    execution_mode: str = EXECUTION_MODE_ISOLATED
    production_authority: str = PRODUCTION_AUTHORITY

    def to_audit_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d.pop("output_bytes", None)
        return d


@dataclass(frozen=True)
class PairedBenchmarkSummary:
    workload_label: str
    rows: int
    trials: int
    mismatches: int
    native_selected_count: int
    reference_fallback_count: int
    mean_ref_ns: float
    mean_native_full_path_ns: float
    mean_net_ns: float
    median_net_ns: float
    p95_net_ns: float
    worst_loss_ns: float
    std_net_ns: float
    lcb_95_net_ns: float
    ledgers: Dict[str, Optional[int]]


@dataclass(frozen=True)
class R24QualificationReport:
    status: str  # "PASS" | "FAIL"
    small_workload_rejected: bool
    small_workload: PairedBenchmarkSummary
    large_workload: PairedBenchmarkSummary
    execution_mode: str = EXECUTION_MODE_ISOLATED
    production_authority: str = PRODUCTION_AUTHORITY

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class IsolatedNativeSelector:
    """Single-kernel controlled native selector strictly for isolated R24 qualification."""

    def __init__(
        self,
        *,
        adapter: CrystallisNativeAdapter,
        evidence_store: CrystallisEvidenceStore,
        allowlist: frozenset[str] = ISOLATED_ALLOWLIST,
        tariff_version: int = 1,
    ) -> None:
        self.adapter = adapter
        self.evidence_store = evidence_store
        self.allowlist = allowlist
        self.tariff_version = tariff_version
        self._init_r24_table()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.evidence_store.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        return conn

    def _init_r24_table(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS crystallis_r24_executions (
                    idempotency_key TEXT PRIMARY KEY,
                    request_id TEXT NOT NULL,
                    op_name TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    branch TEXT NOT NULL,
                    epoch INTEGER NOT NULL,
                    serial INTEGER NOT NULL,
                    selected_path TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    output_sha256 TEXT NOT NULL,
                    output_blob BLOB NOT NULL,
                    missing_count INTEGER NOT NULL,
                    quarantined INTEGER NOT NULL,
                    fallback_triggered INTEGER NOT NULL,
                    wall_time_ns INTEGER NOT NULL,
                    time_ns INTEGER NOT NULL,
                    tokens INTEGER NOT NULL,
                    storage_bytes INTEGER NOT NULL,
                    money_microusd INTEGER,
                    execution_mode TEXT NOT NULL,
                    production_authority TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def get_execution(self, idempotency_key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM crystallis_r24_executions WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return dict(row) if row is not None else None

    def max_settled_serial(self, namespace: str, branch: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(MAX(serial), 0) AS m
                FROM crystallis_r24_executions
                WHERE namespace = ? AND branch = ? AND selected_path = 'native_isolated'
                """,
                (namespace, branch),
            ).fetchone()
            return int(row["m"]) if row is not None else 0

    def _persist_execution(
        self,
        *,
        idempotency_key: str,
        request_id: str,
        op_name: str,
        namespace: str,
        branch: str,
        epoch: int,
        serial: int,
        result: IsolatedExecutionResult,
        before_commit_hook: Optional[Callable[[], None]] = None,
        after_commit_hook: Optional[Callable[[], None]] = None,
    ) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT OR IGNORE INTO crystallis_r24_executions (
                    idempotency_key, request_id, op_name, namespace, branch,
                    epoch, serial, selected_path, reason, output_sha256, output_blob,
                    missing_count, quarantined, fallback_triggered, wall_time_ns,
                    time_ns, tokens, storage_bytes, money_microusd,
                    execution_mode, production_authority, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    request_id,
                    op_name,
                    namespace,
                    branch,
                    epoch,
                    serial,
                    result.selected_path,
                    result.reason,
                    result.output_sha256,
                    sqlite3.Binary(result.output_bytes),
                    result.missing_count,
                    1 if result.quarantined else 0,
                    1 if result.fallback_triggered else 0,
                    result.wall_time_ns,
                    int(result.ledgers.get("time_ns") or 0),
                    int(result.ledgers.get("tokens") or 0),
                    int(result.ledgers.get("storage_bytes") or 0),
                    result.ledgers.get("money_microusd"),
                    EXECUTION_MODE_ISOLATED,
                    PRODUCTION_AUTHORITY,
                    _utcnow(),
                ),
            )
            if before_commit_hook is not None:
                before_commit_hook()
            conn.commit()
            if after_commit_hook is not None:
                after_commit_hook()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _run_reference(
        self,
        *,
        op_id: int,
        rows: int,
        cols: int,
        lane: int,
        sub_op: int,
        in_a: bytes,
        in_b: Optional[bytes],
        present_a: Optional[bytes],
        present_b: Optional[bytes],
    ) -> Tuple[bytes, int]:
        r = ref.evaluate(
            op_id=op_id,
            rows=rows,
            cols=cols,
            lane=lane,
            sub_op=sub_op,
            in_a=in_a,
            in_b=in_b,
            present_a=present_a,
            present_b=present_b,
        )
        if r["status"] != ref.CRYSTALLIS_OK:
            raise ValueError(f"reference evaluation failed: {r['status']}")
        return bytes(r["out_bytes"]), int(r["missing_count"])

    def execute(
        self,
        *,
        request_id: str,
        op_name: str,
        in_a: bytes,
        rows: int,
        cols: int = 1,
        lane: int = 0,
        sub_op: int = 0,
        in_b: Optional[bytes] = None,
        present_a: Optional[bytes] = None,
        present_b: Optional[bytes] = None,
        namespace: str = "beast.r24.isolated",
        branch: str = "isolated",
        generation: int = 1,
        epoch: int = 1,
        serial: int = 1,
        current_epoch_fn: Callable[[], int] = lambda: 1,
        current_generation_fn: Callable[[], int] = lambda: 1,
        revoked_fn: Callable[[], bool] = lambda: False,
        authorized: bool = True,
        paired_d1_ns: int = 500_000,
        paired_d2_ns: int = 500_000,
        setup_ns: int = 0,
        hit_cost_ns: int = 50_000,
        check_cost_ns: int = 500_000,
        probe_cost_ns: int = 1_000,
        migration_cost_ns: int = 1_000,
        contributions_ns: Sequence[int] = (500_000, 400_000, 300_000),
        withdrawal_k: int = 1,
        retention_pct: int = 50,
        r20_table: Optional[bytes] = None,
        r20_row: int = 0,
        verify_against_reference: bool = True,
        before_commit_hook: Optional[Callable[[], None]] = None,
        after_commit_hook: Optional[Callable[[], None]] = None,
    ) -> IsolatedExecutionResult:
        """Execute one request in isolated R24 mode with fail-closed fallback."""
        t0 = time.perf_counter_ns()
        op_map = {
            "byte_lane_project": ref.OP_BYTE_LANE_PROJECT,
            "byte_graph_op": ref.OP_BYTE_GRAPH_OP,
            "int64_dot_block": ref.OP_INT64_DOT_BLOCK,
        }
        op_id = op_map.get(op_name, 0)
        idem_key = _sha256_hex(f"{request_id}:{namespace}:{branch}:{epoch}:{serial}".encode("utf-8"))

        # Idempotent replay check: return previously settled result without double-accounting
        prior = self.get_execution(idem_key)
        if prior is not None:
            blob = bytes(prior["output_blob"])
            return IsolatedExecutionResult(
                request_id=str(prior["request_id"]),
                idempotency_key=idem_key,
                op_name=str(prior["op_name"]),
                selected_path=str(prior["selected_path"]),
                reason="IDEMPOTENT_REPLAY",
                output_bytes=blob,
                output_sha256=str(prior["output_sha256"]),
                missing_count=int(prior["missing_count"]),
                idempotent_replay=True,
                quarantined=bool(prior["quarantined"]),
                fallback_triggered=bool(prior["fallback_triggered"]),
                wall_time_ns=time.perf_counter_ns() - t0,
                ledgers={
                    "time_ns": int(prior["time_ns"]),
                    "tokens": int(prior["tokens"]),
                    "storage_bytes": int(prior["storage_bytes"]),
                    "money_microusd": prior["money_microusd"],
                },
            )

        def _fallback(reason: str, *, quarantined: bool = False, is_fallback: bool = True) -> IsolatedExecutionResult:
            out_b, miss = self._run_reference(
                op_id=op_id,
                rows=rows,
                cols=cols,
                lane=lane,
                sub_op=sub_op,
                in_a=in_a,
                in_b=in_b,
                present_a=present_a,
                present_b=present_b,
            )
            elapsed = time.perf_counter_ns() - t0
            res = IsolatedExecutionResult(
                request_id=request_id,
                idempotency_key=idem_key,
                op_name=op_name,
                selected_path="reference_fallback" if is_fallback else "reference_only",
                reason=reason,
                output_bytes=out_b,
                output_sha256=_sha256_hex(out_b),
                missing_count=miss,
                idempotent_replay=False,
                quarantined=quarantined,
                fallback_triggered=is_fallback,
                wall_time_ns=elapsed,
                ledgers={
                    "time_ns": elapsed,
                    "tokens": 0,
                    "storage_bytes": len(out_b),
                    "money_microusd": None,
                },
            )
            self._persist_execution(
                idempotency_key=idem_key,
                request_id=request_id,
                op_name=op_name,
                namespace=namespace,
                branch=branch,
                epoch=epoch,
                serial=serial,
                result=res,
                before_commit_hook=before_commit_hook,
                after_commit_hook=after_commit_hook,
            )
            return res

        # Gate 1: Single-kernel allowlist
        if op_name not in self.allowlist or op_id == 0:
            return _fallback("KERNEL_NOT_ALLOWLISTED", is_fallback=False)

        # Gate 2: Kill-switch
        if not is_isolated_native_enabled():
            return _fallback("KILL_SWITCH_DISABLED", is_fallback=False)

        # Gate 3: Quarantine family check
        if self.evidence_store.is_family_disabled(op_name):
            return _fallback("FAMILY_DISABLED", is_fallback=True)

        # Gate 4: Native library availability
        if not self.adapter.available:
            return _fallback("NATIVE_UNAVAILABLE", is_fallback=True)

        # Gate 5: Snapshot validation & Theorem G 6-plane screening
        cur_epoch = current_epoch_fn()
        cur_gen = current_generation_fn()
        is_rev = revoked_fn()

        snap = ref.SnapshotInput(
            op_id=op_id,
            record_complete=True,
            namespace_hash=_ns_hash(namespace, branch),
            generation=generation,
            current_generation=cur_gen,
            epoch=epoch,
            current_epoch=cur_epoch,
            rows=rows,
            cols=cols,
            byte_len=len(in_a),
            max_byte_len=max(len(in_a), 1 << 20),
            lane=lane,
            revoked=is_rev,
        )
        v_res = self.adapter.validate_snapshot(snap)
        if v_res["status"] != ref.CRYSTALLIS_OK:
            if v_res["status"] == ref.CRYSTALLIS_ERR_STALE_GENERATION:
                return _fallback("STALE_GENERATION_OR_SERIAL", is_fallback=True)
            if v_res["status"] == ref.CRYSTALLIS_ERR_REVOKED:
                return _fallback("REVOKED_IN_FLIGHT", is_fallback=True)
            return _fallback("SNAPSHOT_INVALID", is_fallback=True)

        scr = self.adapter.screen(
            candidate_count=1,
            generation=generation,
            current_generation=cur_gen,
            global_revoked=is_rev,
            required=[1],
            resident=[1],
            verified=[1],
            compatible=[1],
            authorized=[1 if authorized else 0],
            revoked=[1 if is_rev else 0],
        )
        if scr["status"] != ref.CRYSTALLIS_OK or scr["eligible_count"] != 1:
            return _fallback("SCREEN_INELIGIBLE", is_fallback=True)

        # Gate 6: Theorem E/F + R13 paired differential quote
        q_res = self.adapter.quote(
            tariff_version=self.tariff_version,
            has_committed_history=True,
            veto_active=False,
            repetitions=1,
            saved_checks=1,
            setup_ns=setup_ns,
            extra_ns=0,
            hit_cost_ns=hit_cost_ns,
            check_cost_ns=check_cost_ns,
            paired_d1_ns=paired_d1_ns,
            paired_d2_ns=paired_d2_ns,
            probe_cost_ns=probe_cost_ns,
            migration_cost_ns=migration_cost_ns,
            margin_ns=0,
            uncertainty_ns=0,
            tokens_avoided=0,
            storage_bytes_delta=len(in_a),
            money_microusd=0,
            money_observed=False,
        )
        if q_res["status"] != ref.CRYSTALLIS_OK or q_res["advice"] != ref.ADVICE_SWITCH:
            return _fallback("QUOTE_UNPROFITABLE", is_fallback=False)

        # Gate 7: R16/R17 resilience gate
        if contributions_ns:
            r_res = self.adapter.resilience_gate(
                active_count=len(contributions_ns),
                net_ns=sum(contributions_ns),
                probe_cost_ns=probe_cost_ns,
                migration_cost_ns=migration_cost_ns,
                max_active_gross_ns=max(contributions_ns),
            )
            if r_res["status"] != ref.CRYSTALLIS_OK or not r_res["resilient"]:
                return _fallback("RESILIENCE_FAILED", is_fallback=True)

            # Gate 8: R18/R19 withdrawal retention
            w_res = self.adapter.withdrawal_retention(
                contributions_ns=contributions_ns,
                k=min(withdrawal_k, len(contributions_ns)),
                pct=retention_pct,
            )
            if w_res["status"] != ref.CRYSTALLIS_OK or not w_res["qualified"]:
                return _fallback("RETENTION_FAILED", is_fallback=True)

        if r20_table is not None:
            r20_rc = self.adapter.retention_lookup(
                data=r20_table,
                row=r20_row,
                pct=retention_pct,
                k=withdrawal_k,
                epoch=epoch,
                current=cur_epoch,
                revoked=1 if is_rev else 0,
            )
            if r20_rc != ref.R20_QUALIFIED:
                return _fallback("RETENTION_FAILED", is_fallback=True)

        # Execute native kernel inside fault-isolation barrier
        try:
            nat = self.adapter.evaluate(
                op_id=op_id,
                rows=rows,
                cols=cols,
                lane=lane,
                sub_op=sub_op,
                in_a=in_a,
                in_b=in_b,
                present_a=present_a,
                present_b=present_b,
            )
            if nat["status"] != ref.CRYSTALLIS_OK:
                return _fallback("NATIVE_FAULT_FALLBACK", is_fallback=True)
            nat_bytes = bytes(nat["out_bytes"])
            nat_miss = int(nat["missing_count"])
        except Exception:
            return _fallback("NATIVE_FAULT_FALLBACK", is_fallback=True)

        # Optional inline differential verification against reference
        if verify_against_reference:
            ref_bytes, ref_miss = self._run_reference(
                op_id=op_id,
                rows=rows,
                cols=cols,
                lane=lane,
                sub_op=sub_op,
                in_a=in_a,
                in_b=in_b,
                present_a=present_a,
                present_b=present_b,
            )
            if nat_bytes != ref_bytes or nat_miss != ref_miss:
                self.evidence_store.disable_family(
                    op_name,
                    reason="r24_native_reference_mismatch",
                    smallest_input={"op_name": op_name, "rows": rows, "lane": lane},
                )
                return _fallback("NATIVE_MISMATCH_QUARANTINED", quarantined=True, is_fallback=True)

        # Pre-commit recheck: epoch, generation, revocation, serial monotonicity
        prior_max_serial = self.max_settled_serial(namespace, branch)
        if revoked_fn():
            return _fallback("REVOKED_IN_FLIGHT", is_fallback=True)
        if (
            current_epoch_fn() != epoch
            or current_generation_fn() != generation
            or serial < prior_max_serial
        ):
            return _fallback("STALE_GENERATION_OR_SERIAL", is_fallback=True)

        elapsed = time.perf_counter_ns() - t0
        res = IsolatedExecutionResult(
            request_id=request_id,
            idempotency_key=idem_key,
            op_name=op_name,
            selected_path="native_isolated",
            reason="isolated_native_verified",
            output_bytes=nat_bytes,
            output_sha256=_sha256_hex(nat_bytes),
            missing_count=nat_miss,
            idempotent_replay=False,
            quarantined=False,
            fallback_triggered=False,
            wall_time_ns=elapsed,
            ledgers={
                "time_ns": elapsed,
                "tokens": 0,
                "storage_bytes": len(nat_bytes),
                "money_microusd": None,
            },
        )
        self._persist_execution(
            idempotency_key=idem_key,
            request_id=request_id,
            op_name=op_name,
            namespace=namespace,
            branch=branch,
            epoch=epoch,
            serial=serial,
            result=res,
            before_commit_hook=before_commit_hook,
            after_commit_hook=after_commit_hook,
        )
        return res


class PairedCostBenchmark:
    """Paired full-path cost benchmark (Page 14 protocol) with isolated stores."""

    def __init__(self, *, adapter: CrystallisNativeAdapter, work_dir: Path, seed: int = 20261222) -> None:
        self.adapter = adapter
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.rng = random.Random(seed)

    def _run_workload(
        self,
        *,
        label: str,
        rows: int,
        trials: int,
        hit_cost_ns: int,
        check_cost_ns: int,
        paired_d1_ns: int,
        paired_d2_ns: int,
    ) -> PairedBenchmarkSummary:
        store = CrystallisEvidenceStore(self.work_dir / f"{label}_ev.db")
        selector = IsolatedNativeSelector(adapter=self.adapter, evidence_store=store)

        in_a = bytes((i * 37 + 13) & 0xFF for i in range(rows))
        present_a = bytes(0 if (i % 17 == 0) else 1 for i in range(rows))

        ref_times: List[int] = []
        nat_times: List[int] = []
        diffs: List[int] = []
        mismatches = 0
        native_selected = 0
        ref_fallback = 0
        total_storage = 0

        for i in range(1, trials + 1):
            native_first = bool(self.rng.randint(0, 1))

            def _do_ref() -> Tuple[int, bytes, int]:
                t0 = time.perf_counter_ns()
                r = ref.evaluate(
                    op_id=ref.OP_BYTE_LANE_PROJECT,
                    rows=rows,
                    lane=i % 8,
                    in_a=in_a,
                    present_a=present_a,
                )
                return time.perf_counter_ns() - t0, bytes(r["out_bytes"]), int(r["missing_count"])

            def _do_nat() -> Tuple[int, IsolatedExecutionResult]:
                t0 = time.perf_counter_ns()
                res = selector.execute(
                    request_id=f"{label}-trial-{i}",
                    op_name="byte_lane_project",
                    in_a=in_a,
                    present_a=present_a,
                    rows=rows,
                    lane=i % 8,
                    serial=i,
                    hit_cost_ns=hit_cost_ns,
                    check_cost_ns=check_cost_ns,
                    paired_d1_ns=paired_d1_ns,
                    paired_d2_ns=paired_d2_ns,
                    verify_against_reference=False,  # verified immediately against paired ref run
                )
                return time.perf_counter_ns() - t0, res

            if native_first:
                n_ns, n_res = _do_nat()
                r_ns, r_bytes, r_miss = _do_ref()
            else:
                r_ns, r_bytes, r_miss = _do_ref()
                n_ns, n_res = _do_nat()

            if n_res.output_bytes != r_bytes or n_res.missing_count != r_miss:
                mismatches += 1
            if n_res.selected_path == "native_isolated":
                native_selected += 1
            else:
                ref_fallback += 1

            ref_times.append(r_ns)
            nat_times.append(n_ns)
            diffs.append(r_ns - n_ns)
            total_storage += len(n_res.output_bytes)

        mean_ref = statistics.fmean(ref_times)
        mean_nat = statistics.fmean(nat_times)
        mean_net = statistics.fmean(diffs)
        median_net = statistics.median(diffs)
        sorted_d = sorted(diffs)
        p95_idx = max(0, min(len(sorted_d) - 1, int(0.95 * (len(sorted_d) - 1))))
        p95_net = float(sorted_d[p95_idx])
        worst_loss = float(sorted_d[0])
        std_net = statistics.stdev(diffs) if len(diffs) > 1 else 0.0
        # Conservative t-multiplier for df >= 39 (95% two-sided -> 97.5% one-sided)
        t_crit = 2.023
        lcb_95 = mean_net - t_crit * (std_net / math.sqrt(len(diffs)))

        return PairedBenchmarkSummary(
            workload_label=label,
            rows=rows,
            trials=trials,
            mismatches=mismatches,
            native_selected_count=native_selected,
            reference_fallback_count=ref_fallback,
            mean_ref_ns=mean_ref,
            mean_native_full_path_ns=mean_nat,
            mean_net_ns=mean_net,
            median_net_ns=median_net,
            p95_net_ns=p95_net,
            worst_loss_ns=worst_loss,
            std_net_ns=std_net,
            lcb_95_net_ns=lcb_95,
            ledgers={
                "time_ns": int(round(sum(diffs))),
                "tokens": 0,
                "storage_bytes": total_storage,
                "money_microusd": None,
            },
        )

    def run_qualification(self, *, trials: int = 40, large_rows: int = 65536) -> R24QualificationReport:
        # 1. Small unprofitable workload: check_cost (5 us) < hit_cost (50 us) -> quote rejects!
        small = self._run_workload(
            label="small_unprofitable_4B",
            rows=4,
            trials=10,
            hit_cost_ns=50_000,
            check_cost_ns=5_000,
            paired_d1_ns=1_000,
            paired_d2_ns=1_000,
        )
        small_rejected = small.native_selected_count == 0 and small.mismatches == 0

        # 2. Large profitable workload: 64 KB byte_lane_project, full-path C vs pure-Python ref
        large = self._run_workload(
            label=f"large_profitable_{large_rows}B",
            rows=large_rows,
            trials=trials,
            hit_cost_ns=200_000,
            check_cost_ns=3_000_000,
            paired_d1_ns=2_500_000,
            paired_d2_ns=2_500_000,
        )
        passed = (
            small_rejected
            and large.mismatches == 0
            and large.native_selected_count == trials
            and large.lcb_95_net_ns > 0.0
        )
        return R24QualificationReport(
            status="PASS" if passed else "FAIL",
            small_workload_rejected=small_rejected,
            small_workload=small,
            large_workload=large,
        )
