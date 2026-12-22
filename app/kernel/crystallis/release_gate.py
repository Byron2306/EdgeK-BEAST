"""Stage R25: Limited, reversible production release gate, circuit breaker, rollback drill, and dossier.

Defaults strictly to OFF (CRYSTALLIS_RELEASE_ENABLED=0) with
production_authority='NONE_UNTIL_EXPLICIT_OWNER_RELEASE'.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from app.kernel.crystallis import reference as ref
from app.kernel.crystallis.adapter import (
    CRYSTALLIS_ABI_VERSION,
    CrystallisNativeAdapter,
)
from app.kernel.crystallis.beast_binding import CrystallisEvidenceStore
from app.kernel.crystallis.isolated_selector import (
    ISOLATED_ALLOWLIST,
    IsolatedNativeSelector,
    PairedCostBenchmark,
)

DEFAULT_RELEASE_FLAG = "OFF"
RELEASE_PRODUCTION_AUTHORITY = "NONE_UNTIL_EXPLICIT_OWNER_RELEASE"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _utcnow_iso() -> str:
    return _utcnow().isoformat()


def _parse_iso(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> str:
    return _sha256_hex(Path(path).read_bytes())


def is_release_flag_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Default strictly OFF (0). Requires explicit CRYSTALLIS_RELEASE_ENABLED=1."""
    source = env if env is not None else os.environ
    raw = str(source.get("CRYSTALLIS_RELEASE_ENABLED", "0")).strip().lower()
    return raw in ("1", "true", "on", "yes", "enabled")


@dataclass(frozen=True)
class ReleaseAuthorizationRecord:
    authorization_id: str
    authorized_by: str
    issued_utc: str
    expires_utc: str
    git_commit: str
    native_lib_sha256: str
    abi_version: int = CRYSTALLIS_ABI_VERSION
    allowed_kernels: Tuple[str, ...] = ("byte_lane_project",)
    max_tail_latency_ns: int = 20_000_000
    max_consecutive_fallbacks: int = 3
    revocation_epoch: int = 1
    record_sha256: str = ""

    def canonical_payload(self) -> bytes:
        d = asdict(self)
        d.pop("record_sha256", None)
        d["allowed_kernels"] = list(self.allowed_kernels)
        return json.dumps(d, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def compute_digest(self) -> str:
        return _sha256_hex(self.canonical_payload())

    def verify_digest(self) -> bool:
        return bool(self.record_sha256) and self.record_sha256 == self.compute_digest()


def create_release_authorization(
    *,
    authorization_id: str,
    authorized_by: str,
    git_commit: str,
    native_lib_sha256: str,
    ttl_hours: int = 24,
    issued_dt: Optional[datetime] = None,
    expires_dt: Optional[datetime] = None,
    abi_version: int = CRYSTALLIS_ABI_VERSION,
    allowed_kernels: Sequence[str] = ("byte_lane_project",),
    max_tail_latency_ns: int = 20_000_000,
    max_consecutive_fallbacks: int = 3,
    revocation_epoch: int = 1,
) -> ReleaseAuthorizationRecord:
    now = issued_dt or _utcnow()
    exp = expires_dt or (now + timedelta(hours=ttl_hours))
    base = ReleaseAuthorizationRecord(
        authorization_id=authorization_id,
        authorized_by=authorized_by,
        issued_utc=now.isoformat(),
        expires_utc=exp.isoformat(),
        git_commit=git_commit,
        native_lib_sha256=native_lib_sha256,
        abi_version=abi_version,
        allowed_kernels=tuple(allowed_kernels),
        max_tail_latency_ns=max_tail_latency_ns,
        max_consecutive_fallbacks=max_consecutive_fallbacks,
        revocation_epoch=revocation_epoch,
        record_sha256="",
    )
    return ReleaseAuthorizationRecord(
        **{**asdict(base), "allowed_kernels": base.allowed_kernels, "record_sha256": base.compute_digest()}
    )


@dataclass(frozen=True)
class CircuitBreakerState:
    state: str  # "CLOSED" | "OPEN"
    trip_reason: str
    consecutive_fallbacks: int
    consecutive_tail_breaches: int
    mismatch_count: int
    updated_at: str


@dataclass(frozen=True)
class ReleaseExecutionResult:
    request_id: str
    op_name: str
    selected_path: str
    reason: str
    output_bytes: bytes = field(repr=False)
    output_sha256: str = ""
    missing_count: int = 0
    wall_time_ns: int = 0
    circuit_state: str = "CLOSED"
    authorization_id: str = ""
    default_feature_flag: str = DEFAULT_RELEASE_FLAG
    production_authority: str = RELEASE_PRODUCTION_AUTHORITY


class CrystallisReleaseGate:
    """Narrowly scoped, reversible Stage R25 release gate with persistent circuit breaker."""

    def __init__(
        self,
        *,
        selector: IsolatedNativeSelector,
        authorization: Optional[ReleaseAuthorizationRecord] = None,
    ) -> None:
        self.selector = selector
        self.adapter: CrystallisNativeAdapter = selector.adapter
        self.evidence_store: CrystallisEvidenceStore = selector.evidence_store
        self.authorization = authorization
        self._init_r25_tables()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.evidence_store.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        return conn

    def _init_r25_tables(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS crystallis_r25_circuit_breaker (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    state TEXT NOT NULL,
                    trip_reason TEXT NOT NULL,
                    consecutive_fallbacks INTEGER NOT NULL,
                    consecutive_tail_breaches INTEGER NOT NULL,
                    mismatch_count INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );
                INSERT OR IGNORE INTO crystallis_r25_circuit_breaker
                (id, state, trip_reason, consecutive_fallbacks, consecutive_tail_breaches, mismatch_count, updated_at)
                VALUES (1, 'CLOSED', '', 0, 0, 0, '');

                CREATE TABLE IF NOT EXISTS crystallis_r25_release_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT NOT NULL,
                    op_name TEXT NOT NULL,
                    selected_path TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    circuit_state TEXT NOT NULL,
                    authorization_id TEXT NOT NULL,
                    output_sha256 TEXT NOT NULL,
                    wall_time_ns INTEGER NOT NULL,
                    production_authority TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def get_circuit_state(self) -> CircuitBreakerState:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM crystallis_r25_circuit_breaker WHERE id = 1").fetchone()
            return CircuitBreakerState(
                state=str(row["state"]),
                trip_reason=str(row["trip_reason"]),
                consecutive_fallbacks=int(row["consecutive_fallbacks"]),
                consecutive_tail_breaches=int(row["consecutive_tail_breaches"]),
                mismatch_count=int(row["mismatch_count"]),
                updated_at=str(row["updated_at"]),
            )

    def _save_circuit_state(self, st: CircuitBreakerState) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE crystallis_r25_circuit_breaker
                SET state = ?, trip_reason = ?, consecutive_fallbacks = ?,
                    consecutive_tail_breaches = ?, mismatch_count = ?, updated_at = ?
                WHERE id = 1
                """,
                (
                    st.state,
                    st.trip_reason,
                    st.consecutive_fallbacks,
                    st.consecutive_tail_breaches,
                    st.mismatch_count,
                    st.updated_at or _utcnow_iso(),
                ),
            )

    def trip_circuit_breaker(self, reason: str, *, mismatch: bool = False) -> CircuitBreakerState:
        cur = self.get_circuit_state()
        nxt = CircuitBreakerState(
            state="OPEN",
            trip_reason=reason,
            consecutive_fallbacks=cur.consecutive_fallbacks,
            consecutive_tail_breaches=cur.consecutive_tail_breaches,
            mismatch_count=cur.mismatch_count + (1 if mismatch else 0),
            updated_at=_utcnow_iso(),
        )
        self._save_circuit_state(nxt)
        return nxt

    def reset_circuit_breaker(self, *, operator: str, reason: str) -> CircuitBreakerState:
        nxt = CircuitBreakerState(
            state="CLOSED",
            trip_reason="",
            consecutive_fallbacks=0,
            consecutive_tail_breaches=0,
            mismatch_count=0,
            updated_at=_utcnow_iso(),
        )
        self._save_circuit_state(nxt)
        self._log_audit(
            request_id=f"operator-reset:{operator}",
            op_name="circuit_breaker_reset",
            selected_path="operator_control",
            reason=reason,
            circuit_state="CLOSED",
            authorization_id=self.authorization.authorization_id if self.authorization else "",
            output_sha256="",
            wall_time_ns=0,
        )
        return nxt

    def _log_audit(
        self,
        *,
        request_id: str,
        op_name: str,
        selected_path: str,
        reason: str,
        circuit_state: str,
        authorization_id: str,
        output_sha256: str,
        wall_time_ns: int,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO crystallis_r25_release_audit (
                    request_id, op_name, selected_path, reason, circuit_state,
                    authorization_id, output_sha256, wall_time_ns, production_authority, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    op_name,
                    selected_path,
                    reason,
                    circuit_state,
                    authorization_id,
                    output_sha256,
                    wall_time_ns,
                    RELEASE_PRODUCTION_AUTHORITY,
                    _utcnow_iso(),
                ),
            )

    def list_audit_rows(self, limit: int = 500) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM crystallis_r25_release_audit ORDER BY id ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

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
        serial: int = 1,
        epoch: int = 1,
        generation: int = 1,
        current_epoch_fn: Callable[[], int] = lambda: 1,
        current_generation_fn: Callable[[], int] = lambda: 1,
        revoked_fn: Callable[[], bool] = lambda: False,
        env: Optional[Mapping[str, str]] = None,
        now_utc: Optional[datetime] = None,
        simulated_wall_ns: Optional[int] = None,
        **selector_kwargs: Any,
    ) -> ReleaseExecutionResult:
        t0 = time.perf_counter_ns()
        auth = self.authorization
        auth_id = auth.authorization_id if auth is not None else ""
        op_map = {
            "byte_lane_project": ref.OP_BYTE_LANE_PROJECT,
            "byte_graph_op": ref.OP_BYTE_GRAPH_OP,
            "int64_dot_block": ref.OP_INT64_DOT_BLOCK,
        }
        op_id = op_map.get(op_name, 0)

        def _ref_only(reason: str, circuit_state: str) -> ReleaseExecutionResult:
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
            out_b = bytes(r["out_bytes"])
            miss = int(r["missing_count"])
            out_sha = _sha256_hex(out_b)
            elapsed = time.perf_counter_ns() - t0
            self._log_audit(
                request_id=request_id,
                op_name=op_name,
                selected_path="reference_only",
                reason=reason,
                circuit_state=circuit_state,
                authorization_id=auth_id,
                output_sha256=out_sha,
                wall_time_ns=elapsed,
            )
            return ReleaseExecutionResult(
                request_id=request_id,
                op_name=op_name,
                selected_path="reference_only",
                reason=reason,
                output_bytes=out_b,
                output_sha256=out_sha,
                missing_count=miss,
                wall_time_ns=elapsed,
                circuit_state=circuit_state,
                authorization_id=auth_id,
            )

        # 1. Default-OFF feature flag
        cb = self.get_circuit_state()
        if not is_release_flag_enabled(env):
            return _ref_only("RELEASE_FLAG_OFF", cb.state)

        # 2. Persistent circuit breaker
        if cb.state == "OPEN":
            return _ref_only(f"CIRCUIT_BREAKER_OPEN:{cb.trip_reason}", "OPEN")

        # 3. Authorization record integrity
        if auth is None or not auth.verify_digest():
            return _ref_only("AUTH_MISSING_OR_TAMPERED", cb.state)

        # 4. ABI version match
        if auth.abi_version != CRYSTALLIS_ABI_VERSION:
            return _ref_only("AUTH_ABI_MISMATCH", cb.state)

        # 5. Validity window
        now = now_utc or _utcnow()
        if not (_parse_iso(auth.issued_utc) <= now < _parse_iso(auth.expires_utc)):
            return _ref_only("AUTH_EXPIRED_OR_NOT_YET_VALID", cb.state)

        # 6. Revocation epoch
        if auth.revocation_epoch != current_epoch_fn():
            return _ref_only("AUTH_EPOCH_MISMATCH", cb.state)

        # 7. Narrow single-kernel release allowlist
        if op_name not in auth.allowed_kernels or op_name not in ISOLATED_ALLOWLIST:
            return _ref_only("KERNEL_NOT_IN_RELEASE_ALLOWLIST", cb.state)

        # 8. Live native .so SHA-256 verification (trips breaker on drift!)
        if not self.adapter.library_path.is_file() or file_sha256(self.adapter.library_path) != auth.native_lib_sha256:
            tripped = self.trip_circuit_breaker("NATIVE_LIB_HASH_DRIFT")
            return _ref_only("NATIVE_LIB_HASH_DRIFT", tripped.state)

        # Delegate to theorem-governed IsolatedNativeSelector
        iso_res = self.selector.execute(
            request_id=request_id,
            op_name=op_name,
            in_a=in_a,
            rows=rows,
            cols=cols,
            lane=lane,
            sub_op=sub_op,
            in_b=in_b,
            present_a=present_a,
            present_b=present_b,
            serial=serial,
            epoch=epoch,
            generation=generation,
            current_epoch_fn=current_epoch_fn,
            current_generation_fn=current_generation_fn,
            revoked_fn=revoked_fn,
            **selector_kwargs,
        )
        wall_ns = simulated_wall_ns if simulated_wall_ns is not None else iso_res.wall_time_ns

        # Update persistent circuit breaker based on outcome
        if iso_res.quarantined:
            cb = self.trip_circuit_breaker("VALUE_MISMATCH_QUARANTINED", mismatch=True)
        elif iso_res.fallback_triggered:
            nxt_fb = cb.consecutive_fallbacks + 1
            if nxt_fb >= auth.max_consecutive_fallbacks:
                cb = CircuitBreakerState(
                    state="OPEN",
                    trip_reason="CONSECUTIVE_FALLBACK_THRESHOLD",
                    consecutive_fallbacks=nxt_fb,
                    consecutive_tail_breaches=cb.consecutive_tail_breaches,
                    mismatch_count=cb.mismatch_count,
                    updated_at=_utcnow_iso(),
                )
            else:
                cb = CircuitBreakerState(
                    state="CLOSED",
                    trip_reason="",
                    consecutive_fallbacks=nxt_fb,
                    consecutive_tail_breaches=cb.consecutive_tail_breaches,
                    mismatch_count=cb.mismatch_count,
                    updated_at=_utcnow_iso(),
                )
            self._save_circuit_state(cb)
        elif iso_res.selected_path == "native_isolated":
            nxt_tail = (cb.consecutive_tail_breaches + 1) if wall_ns > auth.max_tail_latency_ns else 0
            if nxt_tail >= 2:
                cb = CircuitBreakerState(
                    state="OPEN",
                    trip_reason="TAIL_LATENCY_SLA_BREACH",
                    consecutive_fallbacks=0,
                    consecutive_tail_breaches=nxt_tail,
                    mismatch_count=cb.mismatch_count,
                    updated_at=_utcnow_iso(),
                )
            else:
                cb = CircuitBreakerState(
                    state="CLOSED",
                    trip_reason="",
                    consecutive_fallbacks=0,
                    consecutive_tail_breaches=nxt_tail,
                    mismatch_count=cb.mismatch_count,
                    updated_at=_utcnow_iso(),
                )
            self._save_circuit_state(cb)

        self._log_audit(
            request_id=request_id,
            op_name=op_name,
            selected_path=iso_res.selected_path,
            reason=iso_res.reason,
            circuit_state=cb.state,
            authorization_id=auth_id,
            output_sha256=iso_res.output_sha256,
            wall_time_ns=wall_ns,
        )
        return ReleaseExecutionResult(
            request_id=request_id,
            op_name=op_name,
            selected_path=iso_res.selected_path,
            reason=iso_res.reason,
            output_bytes=iso_res.output_bytes,
            output_sha256=iso_res.output_sha256,
            missing_count=iso_res.missing_count,
            wall_time_ns=wall_ns,
            circuit_state=cb.state,
            authorization_id=auth_id,
        )


def run_rollback_drill(*, adapter: CrystallisNativeAdapter, work_dir: Path) -> Dict[str, Any]:
    """Prove instant application rollback independent of data migration."""
    db_path = Path(work_dir) / "rollback_drill.db"
    store = CrystallisEvidenceStore(db_path)
    sel = IsolatedNativeSelector(adapter=adapter, evidence_store=store)
    auth = create_release_authorization(
        authorization_id="drill-auth-001",
        authorized_by="rollback-drill",
        git_commit="HEAD",
        native_lib_sha256=file_sha256(adapter.library_path),
    )
    gate = CrystallisReleaseGate(selector=sel, authorization=auth)
    in_a = bytes([0x00, 0x02, 0xFF, 0x00])
    present_a = bytes([1, 1, 1, 0])

    # Phase 1: Flag ON -> 3 authorized native executions
    pre_paths: List[str] = []
    for i in range(1, 4):
        r = gate.execute(
            request_id=f"drill-on-{i}",
            op_name="byte_lane_project",
            in_a=in_a,
            present_a=present_a,
            rows=4,
            lane=1,
            serial=i,
            env={"CRYSTALLIS_RELEASE_ENABLED": "1"},
        )
        pre_paths.append(r.selected_path)

    # Phase 2: Flip flag OFF mid-stream -> 3 reference executions, zero migration
    post_paths: List[str] = []
    post_reasons: List[str] = []
    for i in range(4, 7):
        r = gate.execute(
            request_id=f"drill-off-{i}",
            op_name="byte_lane_project",
            in_a=in_a,
            present_a=present_a,
            rows=4,
            lane=1,
            serial=i,
            env={"CRYSTALLIS_RELEASE_ENABLED": "0"},
        )
        post_paths.append(r.selected_path)
        post_reasons.append(r.reason)

    # Verify SQLite integrity and full readability of all pre- and post-rollback rows
    with sqlite3.connect(str(db_path)) as conn:
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
        r24_count = conn.execute("SELECT COUNT(*) FROM crystallis_r24_executions").fetchone()[0]
        r25_count = conn.execute("SELECT COUNT(*) FROM crystallis_r25_release_audit").fetchone()[0]

    passed = (
        pre_paths == ["native_isolated"] * 3
        and post_paths == ["reference_only"] * 3
        and post_reasons == ["RELEASE_FLAG_OFF"] * 3
        and integrity == "ok"
        and r24_count == 3
        and r25_count == 6
    )
    return {
        "status": "PASS" if passed else "FAIL",
        "pre_rollback_paths": pre_paths,
        "post_rollback_paths": post_paths,
        "post_rollback_reasons": post_reasons,
        "sqlite_integrity": integrity,
        "r24_rows_intact": r24_count,
        "r25_audit_rows_intact": r25_count,
        "reversible_without_migration": passed,
    }


def generate_r25_release_dossier(
    *,
    output_dir: Path,
    adapter: Optional[CrystallisNativeAdapter] = None,
    git_commit: str = "HEAD",
    r20_evidence_dir: Optional[Path] = None,
    trials: int = 40,
    large_rows: int = 65536,
) -> Dict[str, Any]:
    """Generate and SHA-256-seal the Stage R25 limited release candidate dossier."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ad = adapter or CrystallisNativeAdapter()
    if not ad.available:
        raise RuntimeError(f"native library unavailable: {ad.load_error}")

    # Check R20 sealed evidence if present
    r20_status = "NOT_PRESENT_ON_HOST"
    r20_master_sha = ""
    r20_dir = r20_evidence_dir
    if r20_dir is None:
        candidates = sorted(Path("/home/byron").glob("MACHINA-R20.*"))
        r20_dir = candidates[-1] if candidates else None
    if r20_dir is not None and (r20_dir / "MASTER.sha256").is_file():
        chk = subprocess.run(
            ["sha256sum", "--strict", "--quiet", "-c", "MASTER.sha256"],
            cwd=str(r20_dir),
            capture_output=True,
        )
        r20_status = "VERIFIED" if chk.returncode == 0 else "FAILED"
        r20_master_sha = file_sha256(r20_dir / "MASTER.sha256")

    with tempfile.TemporaryDirectory(prefix="r25-dossier-") as tmp:
        tmp_p = Path(tmp)
        bench = PairedCostBenchmark(adapter=ad, work_dir=tmp_p / "bench")
        r24_rep = bench.run_qualification(trials=trials, large_rows=large_rows)
        rollback_rep = run_rollback_drill(adapter=ad, work_dir=tmp_p / "rollback")

    overall_ok = r24_rep.status == "PASS" and rollback_rep["status"] == "PASS" and r20_status != "FAILED"
    dossier: Dict[str, Any] = {
        "schema": "beast.crystallis.r25_release_dossier.v1",
        "generated_utc": _utcnow_iso(),
        "git_commit": git_commit,
        "default_feature_flag": DEFAULT_RELEASE_FLAG,
        "production_authority": RELEASE_PRODUCTION_AUTHORITY,
        "reversible_without_migration": True,
        "allowed_kernels": list(ISOLATED_ALLOWLIST),
        "native_library": {
            "path": str(ad.library_path),
            "sha256": file_sha256(ad.library_path),
            "abi_version": CRYSTALLIS_ABI_VERSION,
        },
        "r20_sealed_retention": {
            "status": r20_status,
            "evidence_dir": str(r20_dir) if r20_dir else "",
            "master_sha256": r20_master_sha,
        },
        "r24_paired_cost_qualification": r24_rep.to_dict(),
        "r25_rollback_drill": rollback_rep,
        "overall_status": (
            "QUALIFIED_CANDIDATE_AWAITING_EXPLICIT_RELEASE" if overall_ok else "QUALIFICATION_FAILED"
        ),
    }

    dossier_path = out_dir / "R25_RELEASE_DOSSIER.json"
    dossier_path.write_text(json.dumps(dossier, indent=2, sort_keys=True) + "\n")

    sums_path = out_dir / "SHA256SUMS"
    sums_path.write_text(f"{file_sha256(dossier_path)}  {dossier_path.name}\n")

    verify_proc = subprocess.run(
        ["sha256sum", "--strict", "--quiet", "-c", "SHA256SUMS"],
        cwd=str(out_dir),
        capture_output=True,
    )
    if verify_proc.returncode != 0:
        raise RuntimeError("SHA256SUMS verification failed on R25 dossier")

    return dossier
