"""Universal Crystallis Runtime Bridge (Default ON, Fail-Closed, Kill-Switchable).

Wires the Corpus Mathematicum Crystallis theorems (A-K, Omega, Withdrawal/Retention,
IDENTITAS TEMPORALIS, MEMORIA IMMORTALIS) universally across BEAST's core systems:
- app/kernel/execution/execute.py                (plane: "execute")
- app/kernel/compute/crystal_reuse_gateway.py    (plane: "gateway")
- app/kernel/compute/compute_ledger.py           (plane: "ledger")
- app/kernel/compute/inference_interceptor.py    (plane: "interceptor")
- app/kernel/compute/crystal_commons.py          (plane: "commons")

Default-ON with strict fail-closed contracts:
- CRYSTALLIS_ENABLED defaults to "1" (ON); "0" is an instant global kill-switch.
- Per-plane kill-switches CRYSTALLIS_PLANE_<PLANE>_ENABLED default to "1".
- Denied requests stay denied; pending approvals stay paused (never bypassed).
- External side-effecting / non-deterministic actions are NEVER reused from cache.
- Stale generation, epoch drift, revoked capability, or corrupt evidence fails closed
  and trips the automatic circuit breaker rather than publishing stale results.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from app.kernel.crystallis import reference as ref
from app.kernel.crystallis.adapter import (
    CRYSTALLIS_ABI_VERSION,
    CrystallisNativeAdapter,
    build_native_library,
)
from app.kernel.crystallis.communio_perpetua import (
    MemoriaImmortalisStore,
    TemporalIdentityKey,
)
from app.kernel.crystallis.prudentia import (
    DECISION_STAY,
    DECISION_SWITCH,
    DECISION_UNAVAILABLE,
    EconomicDecision,
    FamilyContext,
    LimenComputationisScreen,
    PrudentiaMultiscalaForecaster,
    ScopedHalfOpenCircuitBreaker,
    current_load_bucket,
    justify_decision,
    size_to_bucket,
)
from app.kernel.crystallis.host_obligations import (
    DOMAIN_EXACT_INT_OR_BYTES,
    EmpiricalProvenanceLedger,
    HostStateSeal,
    TamperEvidentEventChain,
    TransferWitness,
    compute_plane_bitmask_6,
    enforce_numeric_domain_guard,
    extract_canonical_with_witness,
)
from app.kernel.crystallis.release_gate import file_sha256

DEFAULT_UNIVERSAL_FLAG = "ON"
UNIVERSAL_PLANES = ("execute", "gateway", "ledger", "interceptor", "commons")

ELIGIBLE_DETERMINISTIC = "ELIGIBLE_DETERMINISTIC"
BYPASS_DISABLED = "BYPASS_DISABLED"
BYPASS_DENIED = "BYPASS_DENIED"
BYPASS_APPROVAL_REQUIRED = "BYPASS_APPROVAL_REQUIRED"
BYPASS_SIDE_EFFECT = "BYPASS_SIDE_EFFECT"
BYPASS_NON_DETERMINISTIC = "BYPASS_NON_DETERMINISTIC"
BYPASS_FAIL_CLOSED = "BYPASS_FAIL_CLOSED"

ROUTE_CRYSTAL_REUSE = "CRYSTAL_REUSE_HIT"
ROUTE_NATIVE_COMPUTE = "NATIVE_C11_COMPUTE"
ROUTE_EXECUTOR_ADMIT = "EXECUTOR_COMPUTE_AND_ADMIT"
ROUTE_BYPASS_PASSTHROUGH = "BYPASS_PASSTHROUGH"
ROUTE_FALLBACK_FAIL_CLOSED = "FALLBACK_FAIL_CLOSED"


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_EPHEMERAL_META_KEYS = frozenset({
    "request_id",
    "trace_id",
    "correlation_id",
    "span_id",
    "timestamp",
    "created_at",
    "proof_id",
    "precomputed_input_sha256",
    "precomputed_identity_key",
})


def _canonicalize_value(val: Any) -> Any:
    """Deterministically canonicalize arbitrary computational inputs (bytes, dicts, dataclasses, enums)."""
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, (bytes, bytearray, memoryview)):
        raw = bytes(val)
        return {"__bytes_sha256__": _sha256_hex(raw), "__len__": len(raw)}
    if isinstance(val, Mapping):
        return {
            str(k): _canonicalize_value(v)
            for k, v in sorted(val.items(), key=lambda kv: str(kv[0]))
            if str(k) not in _EPHEMERAL_META_KEYS
        }
    if isinstance(val, (list, tuple)):
        return [_canonicalize_value(v) for v in val]
    if isinstance(val, (set, frozenset)):
        items = [_canonicalize_value(v) for v in val]
        return sorted(items, key=lambda x: json.dumps(x, sort_keys=True, default=str))
    if hasattr(val, "value") and not isinstance(val, type):
        try:
            return _canonicalize_value(val.value)
        except Exception:
            pass
    if hasattr(val, "model_dump") and callable(val.model_dump):
        try:
            return _canonicalize_value(val.model_dump())
        except Exception:
            pass
    if hasattr(val, "to_dict") and callable(val.to_dict):
        try:
            return _canonicalize_value(val.to_dict())
        except Exception:
            pass
    if hasattr(val, "__dataclass_fields__"):
        return {
            str(k): _canonicalize_value(getattr(val, k))
            for k in sorted(val.__dataclass_fields__.keys())
        }
    return repr(val)


def canonical_execution_input_bytes(ir: Any, provider_name: str) -> bytes:
    """Build type-tagged canonical computational identity bytes via extract_canonical_with_witness."""
    raw, _witness, ok, reason = extract_canonical_with_witness(ir, provider_name)
    if not ok:
        raise ValueError(reason)
    return raw

def is_universal_crystallis_enabled(
    *,
    env: Optional[Mapping[str, str]] = None,
    plane: Optional[str] = None,
) -> bool:
    """Default-ON universal Crystallis gate with instant global and per-plane kill-switches."""
    src = os.environ if env is None else env
    global_raw = str(src.get("CRYSTALLIS_ENABLED", "1")).strip().lower()
    if global_raw in {"0", "false", "no", "off"}:
        return False
    if plane:
        plane_key = f"CRYSTALLIS_PLANE_{plane.strip().upper()}_ENABLED"
        plane_raw = str(src.get(plane_key, "1")).strip().lower()
        if plane_raw in {"0", "false", "no", "off"}:
            return False
    return True


def classify_request_eligibility(
    *,
    plane: str,
    denied: bool = False,
    approval_required: bool = False,
    has_external_side_effects: bool = False,
    deterministic: bool = True,
    evidence_complete: bool = True,
    revoked: bool = False,
    circuit_open: bool = False,
    env: Optional[Mapping[str, str]] = None,
) -> Tuple[str, str]:
    """Classify request eligibility under strict fail-closed theorem contracts."""
    if denied:
        return BYPASS_DENIED, "REQUEST_DENIED_STAY_DENIED"
    if approval_required:
        return BYPASS_APPROVAL_REQUIRED, "APPROVAL_PAUSE_PRESERVED"
    if not is_universal_crystallis_enabled(env=env, plane=plane):
        return BYPASS_DISABLED, "KILL_SWITCH_OFF"
    if has_external_side_effects:
        return BYPASS_SIDE_EFFECT, "EXTERNAL_SIDE_EFFECT_NEVER_CACHED"
    if not deterministic:
        return BYPASS_NON_DETERMINISTIC, "NON_DETERMINISTIC_NEVER_CACHED"
    if circuit_open:
        return BYPASS_FAIL_CLOSED, "CIRCUIT_BREAKER_OPEN"
    if revoked:
        return BYPASS_FAIL_CLOSED, "CAPABILITY_REVOKED"
    if not evidence_complete:
        return BYPASS_FAIL_CLOSED, "UNKNOWN_OR_INCOMPLETE_EVIDENCE"
    return ELIGIBLE_DETERMINISTIC, "ELIGIBLE"


@dataclass(frozen=True)
class UniversalReceipt:
    idempotency_key: str
    plane: str
    operation: str
    temporal_key: str
    eligibility: str
    route: str
    reason: str
    policy_epoch: int
    generation: int
    time_ns: int
    screen_ns: int
    reuse_lookup_ns: int
    execute_ns: int
    tokens_avoided: int
    storage_bytes: int
    money_microusd: Optional[int]
    native_screen_eligible: int
    native_quote_advice: str
    admitted: bool
    observed_at_iso: str
    identity_mode: str = "RAW_CANONICAL_HASH"
    transfer_witness_sha256: str = ""
    numeric_domain: str = DOMAIN_EXACT_INT_OR_BYTES
    host_state_seal_sha256: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "idempotency_key": self.idempotency_key,
            "plane": self.plane,
            "operation": self.operation,
            "temporal_key": self.temporal_key,
            "eligibility": self.eligibility,
            "route": self.route,
            "reason": self.reason,
            "policy_epoch": self.policy_epoch,
            "generation": self.generation,
            "time_ns": self.time_ns,
            "screen_ns": self.screen_ns,
            "reuse_lookup_ns": self.reuse_lookup_ns,
            "execute_ns": self.execute_ns,
            "tokens_avoided": self.tokens_avoided,
            "storage_bytes": self.storage_bytes,
            "money_microusd": self.money_microusd,
            "native_screen_eligible": self.native_screen_eligible,
            "native_quote_advice": self.native_quote_advice,
            "admitted": self.admitted,
            "observed_at_iso": self.observed_at_iso,
        }


class UniversalCrystallisBridge:
    """Default-ON universal theorem bridge across all BEAST planes."""

    def __init__(
        self,
        *,
        db_path: Optional[Path] = None,
        policy_epoch: int = 1,
        generation: int = 1,
        adapter: Optional[CrystallisNativeAdapter] = None,
    ) -> None:
        if db_path is None:
            default_root = Path(tempfile.gettempdir()) / f"beast_crystallis_universal_{os.getuid()}"
            default_root.mkdir(parents=True, exist_ok=True)
            db_path = default_root / "universal_memoria.sqlite3"
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._policy_epoch = int(policy_epoch)
        self._generation = int(generation)
        self._revoked = False
        self._circuit_open = False
        self._circuit_reason = ""
        self.native_evaluate_calls: int = 0
        self._shared_wal_lock = threading.Lock()
        self._shared_wal_conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        self._shared_wal_conn.execute("PRAGMA journal_mode=WAL;")
        self._shared_wal_conn.execute("PRAGMA synchronous=NORMAL;")
        self.store = MemoriaImmortalisStore(
            self.db_path,
            shared_conn=self._shared_wal_conn,
            shared_lock=self._shared_wal_lock,
        )
        self.event_chain = TamperEvidentEventChain(self.db_path, shared_conn=self._shared_wal_conn, shared_lock=self._shared_wal_lock)
        self.provenance = EmpiricalProvenanceLedger(self.db_path, shared_conn=self._shared_wal_conn, shared_lock=self._shared_wal_lock)
        self._epsilon_bound_ppm: float = EmpiricalProvenanceLedger.DEFAULT_EPSILON_BOUND_PPM
        self._cost_history: Dict[Tuple[str, str, str], List[int]] = {}
        self.prudentia_forecaster = PrudentiaMultiscalaForecaster()
        self.scoped_breaker = ScopedHalfOpenCircuitBreaker(cooldown_s=15.0, half_open_probes_required=2)
        self.limen_screen = LimenComputationisScreen(self.prudentia_forecaster)
        self._lib_so_path: Optional[Path] = None
        self._disk_sha_cache: Optional[Tuple[int, int, str]] = None
        self._adapter: Optional[CrystallisNativeAdapter] = adapter
        self._lib_sha256 = ""
        self._init_native()
        self._init_receipt_table()

    def _init_native(self) -> None:
        if self._adapter is not None:
            self._lib_sha256 = file_sha256(self._adapter.library_path)
            return
        try:
            native_so = Path(__file__).resolve().parent / "native" / "libcrystallis.so"
            if not native_so.exists():
                native_so = build_native_library()
            self._adapter = CrystallisNativeAdapter(native_so)
            self._lib_sha256 = file_sha256(native_so)
        except Exception:
            self._adapter = None
            self._lib_sha256 = "reference_fallback_no_native_so"

    def _connect(self) -> sqlite3.Connection:
        if getattr(self, "_shared_wal_conn", None) is not None:
            return self._shared_wal_conn
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        self._shared_wal_conn = conn
        return conn

    def _init_receipt_table(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS universal_receipts (
                    idempotency_key TEXT PRIMARY KEY,
                    plane TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    temporal_key TEXT NOT NULL,
                    eligibility TEXT NOT NULL,
                    route TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    policy_epoch INTEGER NOT NULL,
                    generation INTEGER NOT NULL,
                    time_ns INTEGER NOT NULL,
                    tokens_avoided INTEGER NOT NULL,
                    storage_bytes INTEGER NOT NULL,
                    money_microusd INTEGER,
                    observed_at_iso TEXT NOT NULL
                )
                """
            )
            conn.commit()

    @property
    def policy_epoch(self) -> int:
        with self._lock:
            return self._policy_epoch

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def lib_sha256(self) -> str:
        return self._lib_sha256

    @property
    def circuit_open(self) -> bool:
        with self._lock:
            return self._circuit_open

    def bump_generation(self) -> int:
        with self._lock:
            self._generation += 1
            gen = self._generation
        self.event_chain.append_event(event_type="BUMP_GENERATION", entry_key_sha256=f"gen:{gen}")
        return gen

    def bump_policy_epoch(self) -> int:
        with self._lock:
            self._policy_epoch += 1
            ep = self._policy_epoch
        self.event_chain.append_event(event_type="BUMP_POLICY_EPOCH", entry_key_sha256=f"epoch:{ep}")
        return ep

    def set_revoked(self, revoked: bool) -> None:
        with self._lock:
            self._revoked = bool(revoked)
        self.event_chain.append_event(event_type="SET_REVOKED", entry_key_sha256=f"revoked:{int(bool(revoked))}")

    def trip_circuit(self, reason: str) -> None:
        with self._lock:
            self._circuit_open = True
            self._circuit_reason = reason
        self.event_chain.append_event(event_type="CIRCUIT_TRIP", entry_key_sha256=str(reason)[:128])

    def reset_circuit(self) -> None:
        with self._lock:
            self._circuit_open = False
            self._circuit_reason = ""

    def _forecast_cost_ns(
        self,
        *,
        plane: str,
        operation: str,
        route_kind: str,
        fallback_prior_ns: int,
    ) -> Tuple[int, bool]:
        """Strictly causal pre-execution cost forecast from prior completed observations only."""
        k = (str(plane), str(operation), str(route_kind))
        with self._lock:
            hist = list(self._cost_history.get(k, ()))
        if not hist:
            return max(1, int(fallback_prior_ns)), True
        s = sorted(hist)
        return max(1, int(s[len(s) // 2])), False

    def _update_cost_history(self, *, plane: str, operation: str, route_kind: str, actual_cost_ns: int) -> None:
        """Update online forecaster ONLY AFTER recording the forecast residual (no lookahead!)."""
        k = (str(plane), str(operation), str(route_kind))
        with self._lock:
            hist = self._cost_history.setdefault(k, [])
            hist.append(max(1, int(actual_cost_ns)))
            if len(hist) > 16:
                del hist[:-16]
        self.prudentia_forecaster.observe(
            route_kind=str(route_kind),
            ctx=FamilyContext(family=str(operation), shape_bucket=str(plane)),
            actual_cost_ns=actual_cost_ns,
        )

    def _current_on_disk_lib_sha256(self) -> str:
        if self._lib_so_path is None or not self._lib_so_path.exists():
            return self._lib_sha256
        st = self._lib_so_path.stat()
        cached = self._disk_sha_cache
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]
        digest = file_sha256(self._lib_so_path)
        self._disk_sha_cache = (st.st_mtime_ns, st.st_size, digest)
        return digest

    def capture_host_state_seal(
        self,
        *,
        env: Optional[Mapping[str, str]] = None,
        verify_disk_binary: bool = True,
    ) -> Tuple[HostStateSeal, bool, str]:
        """Seal the 6-plane bitmask, epoch/generation, live on-disk libcrystallis.so SHA-256, and chain head."""
        mask, g_on, flags = compute_plane_bitmask_6(env)
        disk_sha = self._current_on_disk_lib_sha256() if verify_disk_binary else self._lib_sha256
        head_sha = self.event_chain.head_sha256()
        with self._lock:
            ep = self._policy_epoch
            gen = self._generation
        seal_body = {
            "plane_bitmask_6": mask,
            "global_enabled": g_on,
            "per_plane_flags": flags,
            "policy_epoch": ep,
            "generation": gen,
            "lib_on_disk_sha256": disk_sha,
            "loaded_lib_sha256": self._lib_sha256,
            "loaded_abi_version": CRYSTALLIS_ABI_VERSION,
            "ledger_chain_head": head_sha,
        }
        seal_sha = _sha256_hex(json.dumps(seal_body, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        seal = HostStateSeal(seal_sha256=seal_sha, **seal_body)
        if verify_disk_binary and disk_sha != self._lib_sha256:
            self.trip_circuit("HOST_LIB_ON_DISK_SHA_DRIFT")
            return seal, False, "HOST_LIB_ON_DISK_SHA_DRIFT"
        return seal, True, "HOST_STATE_SEALED"

    def _verify_host_obligations_for_reuse(
        self,
        *,
        env: Optional[Mapping[str, str]] = None,
        temporal_key: Optional[str] = None,
        transfer_witness: Optional[TransferWitness] = None,
    ) -> Tuple[bool, str, str]:
        """Enforce Gaps 1, 2, and 3 before trusting any warm crystal reuse."""
        seal, seal_ok, seal_reason = self.capture_host_state_seal(env=env, verify_disk_binary=True)
        if not seal_ok:
            return False, seal_reason, seal.seal_sha256
        chain_ok, chain_reason, _ = self.event_chain.verify_fast_or_full()
        if not chain_ok:
            self.trip_circuit(chain_reason)
            return False, chain_reason, seal.seal_sha256
        eps_ok, eps_reason, _ = self.provenance.verify_empirical_epsilon_bound_fast(
            epsilon_bound_ppm=self._epsilon_bound_ppm
        )
        if not eps_ok:
            self.trip_circuit(eps_reason)
            return False, eps_reason, seal.seal_sha256
        if temporal_key and transfer_witness is not None:
            admitted_wit = self.event_chain.latest_admit_witness_sha(temporal_key)
            if admitted_wit and admitted_wit != transfer_witness.digest():
                self.trip_circuit("TRANSFER_WITNESS_MISMATCH")
                return False, "TRANSFER_WITNESS_MISMATCH", seal.seal_sha256
        return True, "HOST_OBLIGATIONS_VERIFIED", seal.seal_sha256

    def _native_screen_and_quote(
        self,
        *,
        generation: int,
        current_generation: int,
        revoked: bool,
        estimated_local_ns: int = 8_000_000,
        estimated_hit_ns: int = 500_000,
    ) -> Tuple[int, str, int]:
        """Run native C11 screen + quote (or fail-closed reference fallback)."""
        t0 = time.perf_counter_ns()
        try:
            if self._adapter is not None:
                scr = self._adapter.screen(
                    candidate_count=1,
                    generation=generation,
                    current_generation=current_generation,
                    global_revoked=revoked,
                    required=[1],
                    resident=[1],
                    verified=[1],
                    compatible=[1],
                    authorized=[1],
                    revoked=[1 if revoked else 0],
                )
                qt = self._adapter.quote(
                    tariff_version=1,
                    veto_active=revoked,
                    repetitions=5,
                    saved_checks=1,
                    setup_ns=1_000_000,
                    extra_ns=0,
                    hit_cost_ns=estimated_hit_ns,
                    check_cost_ns=estimated_local_ns,
                    paired_d1_ns=max(1, estimated_local_ns - estimated_hit_ns),
                    paired_d2_ns=max(1, estimated_local_ns - estimated_hit_ns),
                    probe_cost_ns=100_000,
                    migration_cost_ns=100_000,
                    margin_ns=100_000,
                    uncertainty_ns=100_000,
                    has_committed_history=True,
                )
            else:
                scr = ref.screen(
                    candidate_count=1,
                    generation=generation,
                    current_generation=current_generation,
                    global_revoked=revoked,
                    required=[1],
                    resident=[1],
                    verified=[1],
                    compatible=[1],
                    authorized=[1],
                    revoked=[1 if revoked else 0],
                )
                qt = ref.quote(
                    tariff_version=1,
                    veto_active=revoked,
                    repetitions=5,
                    saved_checks=1,
                    setup_ns=1_000_000,
                    extra_ns=0,
                    hit_cost_ns=estimated_hit_ns,
                    check_cost_ns=estimated_local_ns,
                    paired_d1_ns=max(1, estimated_local_ns - estimated_hit_ns),
                    paired_d2_ns=max(1, estimated_local_ns - estimated_hit_ns),
                    probe_cost_ns=100_000,
                    migration_cost_ns=100_000,
                    margin_ns=100_000,
                    uncertainty_ns=100_000,
                    has_committed_history=True,
                )
            eligible = int(scr.get("eligible_count", 0)) if scr.get("status") == ref.CRYSTALLIS_OK else 0
            adv_code = int(qt.get("advice", ref.ADVICE_UNAVAILABLE)) if qt.get("status") == ref.CRYSTALLIS_OK else ref.ADVICE_UNAVAILABLE
            adv_map = {ref.ADVICE_STAY: "STAY", ref.ADVICE_SWITCH: "SWITCH", ref.ADVICE_UNAVAILABLE: "UNAVAILABLE"}
            return eligible, adv_map.get(adv_code, "UNAVAILABLE"), time.perf_counter_ns() - t0
        except Exception:
            return 0, "UNAVAILABLE", time.perf_counter_ns() - t0

    def _record_receipt_idempotent(self, receipt: UniversalReceipt, ledger: Any = None) -> None:
        with self._shared_wal_lock:
            conn = self._connect()
            conn.execute(
                """
                INSERT OR IGNORE INTO universal_receipts (
                    idempotency_key, plane, operation, temporal_key, eligibility,
                    route, reason, policy_epoch, generation, time_ns,
                    tokens_avoided, storage_bytes, money_microusd, observed_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt.idempotency_key,
                    receipt.plane,
                    receipt.operation,
                    receipt.temporal_key,
                    receipt.eligibility,
                    receipt.route,
                    receipt.reason,
                    receipt.policy_epoch,
                    receipt.generation,
                    receipt.time_ns,
                    receipt.tokens_avoided,
                    receipt.storage_bytes,
                    receipt.money_microusd,
                    receipt.observed_at_iso,
                ),
            )
            conn.commit()
        if ledger is not None and hasattr(ledger, "record_crystallis_universal_receipt"):
            try:
                ledger.record_crystallis_universal_receipt(receipt.to_dict())
            except Exception:
                pass

    def causal_observations_before(self, request_started_iso: str, *, plane: Optional[str] = None) -> List[Dict[str, Any]]:
        """Step 6 causal learning: return ONLY committed observations prior to request_started_iso."""
        with self._connect() as conn:
            if plane:
                rows = conn.execute(
                    """
                    SELECT idempotency_key, plane, operation, route, time_ns, tokens_avoided, storage_bytes, observed_at_iso
                    FROM universal_receipts
                    WHERE observed_at_iso <= ? AND plane = ?
                    ORDER BY observed_at_iso DESC LIMIT 200
                    """,
                    (request_started_iso, plane),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT idempotency_key, plane, operation, route, time_ns, tokens_avoided, storage_bytes, observed_at_iso
                    FROM universal_receipts
                    WHERE observed_at_iso <= ?
                    ORDER BY observed_at_iso DESC LIMIT 200
                    """,
                    (request_started_iso,),
                ).fetchall()
        return [
            {
                "idempotency_key": r[0],
                "plane": r[1],
                "operation": r[2],
                "route": r[3],
                "time_ns": r[4],
                "tokens_avoided": r[5],
                "storage_bytes": r[6],
                "observed_at_iso": r[7],
            }
            for r in rows
        ]

    def build_temporal_key(
        self,
        *,
        plane: str,
        operation: str,
        canonical_input_bytes: bytes = b"",
        dependency_serials: Sequence[str] = (),
        policy_epoch: Optional[int] = None,
        generation: Optional[int] = None,
        precomputed_input_sha256: Optional[str] = None,
        input_length_hint: Optional[int] = None,
    ) -> TemporalIdentityKey:
        """Construct TemporalIdentityKey, optionally using IDENTITAS PRAECALCULATA (zero re-hash on warm hits)."""
        ep = self.policy_epoch if policy_epoch is None else int(policy_epoch)
        gen = self.generation if generation is None else int(generation)
        deps_bytes = ("|".join([plane, operation, *dependency_serials])).encode("utf-8")
        if precomputed_input_sha256:
            rows = max(1, int(input_length_hint if input_length_hint is not None else len(canonical_input_bytes)))
            return TemporalIdentityKey(
                op_id=ref.OP_INT64_DOT_BLOCK,
                abi_version=CRYSTALLIS_ABI_VERSION,
                lib_sha256=self._lib_sha256,
                rows=rows,
                cols=1,
                lane=0,
                repeat_passes=1,
                input_a_sha256=str(precomputed_input_sha256).strip().lower(),
                input_b_sha256=_sha256_hex(deps_bytes),
                policy_epoch=ep,
                generation=gen,
            )
        return TemporalIdentityKey.from_inputs(
            op_id=ref.OP_INT64_DOT_BLOCK,
            abi_version=CRYSTALLIS_ABI_VERSION,
            lib_sha256=self._lib_sha256,
            rows=max(1, len(canonical_input_bytes)),
            cols=1,
            lane=0,
            repeat_passes=1,
            in_a=canonical_input_bytes,
            in_b=deps_bytes,
            policy_epoch=ep,
            generation=gen,
        )

    def execute_with_reuse(
        self,
        *,
        plane: str,
        operation: str,
        canonical_input_bytes: bytes,
        compute_fn: Callable[[], bytes],
        idempotency_key: str,
        dependency_serials: Sequence[str] = (),
        denied: bool = False,
        approval_required: bool = False,
        has_external_side_effects: bool = False,
        deterministic: bool = True,
        evidence_complete: bool = True,
        tokens_if_reused: int = 0,
        env: Optional[Mapping[str, str]] = None,
        ledger: Any = None,
        precomputed_input_sha256: Optional[str] = None,
        precomputed_identity_key: Optional[TemporalIdentityKey] = None,
        input_length_hint: Optional[int] = None,
        transfer_witness: Optional[TransferWitness] = None,
        enable_limen_screen: bool = False,
        shape_bucket: str = "default",
    ) -> Tuple[Optional[bytes], UniversalReceipt]:
        """Run the full 6-step Universal Crystallis lifecycle with strict fail-closed guarantees."""
        t_start = time.perf_counter_ns()
        with self._lock:
            snap_epoch = self._policy_epoch
            snap_gen = self._generation
            snap_revoked = self._revoked
            snap_circuit = self._circuit_open

        elig, reason = classify_request_eligibility(
            plane=plane,
            denied=denied,
            approval_required=approval_required,
            has_external_side_effects=has_external_side_effects,
            deterministic=deterministic,
            evidence_complete=evidence_complete,
            revoked=snap_revoked,
            circuit_open=snap_circuit,
            env=env,
        )
        # PRUDENTIA LIMEN COMPUTATIONIS: Cheap O(1) preliminary economic screen before identity hashing/SQLite
        if enable_limen_screen and elig == ELIGIBLE_DETERMINISTIC:
            in_len = int(input_length_hint) if input_length_hint is not None else len(canonical_input_bytes)
            limen_dec, limen_ctx = self.limen_screen.screen(
                family=operation,
                shape_bucket=shape_bucket,
                input_size_bytes=in_len,
            )
            if limen_dec.decision == DECISION_STAY:
                t_exec0 = time.perf_counter_ns()
                out = compute_fn()
                exec_ns = max(1, time.perf_counter_ns() - t_exec0)
                self.prudentia_forecaster.observe(route_kind='cold_compute', ctx=limen_ctx, actual_cost_ns=exec_ns)
                receipt = UniversalReceipt(
                    idempotency_key=idempotency_key,
                    plane=plane,
                    operation=operation,
                    temporal_key='',
                    eligibility=elig,
                    route=ROUTE_BYPASS_PASSTHROUGH,
                    reason=f'PRUDENTIA_LIMEN_STAY:{limen_dec.reason}',
                    policy_epoch=snap_epoch,
                    generation=snap_gen,
                    time_ns=max(1, time.perf_counter_ns() - t_start),
                    screen_ns=0,
                    reuse_lookup_ns=0,
                    execute_ns=exec_ns,
                    tokens_avoided=0,
                    storage_bytes=0,
                    money_microusd=None,
                    native_screen_eligible=0,
                    native_quote_advice="STAY",
                    admitted=False,
                    observed_at_iso=_utcnow_iso(),
                )
                return out, receipt
        identity_mode = "RAW_CANONICAL_HASH"
        if precomputed_identity_key is not None:
            # IDENTITAS PRAECALCULATA: never trust stale authority fields in a caller-supplied key!
            if (
                precomputed_identity_key.abi_version == CRYSTALLIS_ABI_VERSION
                and precomputed_identity_key.lib_sha256 == self._lib_sha256
                and precomputed_identity_key.policy_epoch == snap_epoch
                and precomputed_identity_key.generation == snap_gen
            ):
                tkey_obj = precomputed_identity_key
            else:
                tkey_obj = TemporalIdentityKey(
                    op_id=precomputed_identity_key.op_id,
                    abi_version=CRYSTALLIS_ABI_VERSION,
                    lib_sha256=self._lib_sha256,
                    rows=precomputed_identity_key.rows,
                    cols=precomputed_identity_key.cols,
                    lane=precomputed_identity_key.lane,
                    repeat_passes=precomputed_identity_key.repeat_passes,
                    input_a_sha256=precomputed_identity_key.input_a_sha256,
                    input_b_sha256=precomputed_identity_key.input_b_sha256,
                    policy_epoch=snap_epoch,
                    generation=snap_gen,
                )
            identity_mode = "IDENTITAS_PRAECALCULATA"
        elif precomputed_input_sha256:
            tkey_obj = self.build_temporal_key(
                plane=plane,
                operation=operation,
                canonical_input_bytes=canonical_input_bytes,
                dependency_serials=dependency_serials,
                policy_epoch=snap_epoch,
                generation=snap_gen,
                precomputed_input_sha256=precomputed_input_sha256,
                input_length_hint=input_length_hint,
            )
            identity_mode = "IDENTITAS_PRAECALCULATA"
        else:
            tkey_obj = self.build_temporal_key(
                plane=plane,
                operation=operation,
                canonical_input_bytes=canonical_input_bytes,
                dependency_serials=dependency_serials,
                policy_epoch=snap_epoch,
                generation=snap_gen,
            )
        tkey = tkey_obj.digest()

        # Denied / Approval-required NEVER execute compute_fn or reuse cache!
        if elig in {BYPASS_DENIED, BYPASS_APPROVAL_REQUIRED}:
            rcpt = UniversalReceipt(
                idempotency_key=idempotency_key,
                plane=plane,
                operation=operation,
                temporal_key=tkey,
                eligibility=elig,
                route=ROUTE_BYPASS_PASSTHROUGH,
                reason=reason,
                policy_epoch=snap_epoch,
                generation=snap_gen,
                time_ns=time.perf_counter_ns() - t_start,
                screen_ns=0,
                reuse_lookup_ns=0,
                execute_ns=0,
                tokens_avoided=0,
                storage_bytes=0,
                money_microusd=None,
                native_screen_eligible=0,
                native_quote_advice="STAY",
                admitted=False,
                observed_at_iso=_utcnow_iso(),
                identity_mode=identity_mode,
            )
            self._record_receipt_idempotent(rcpt, ledger=ledger)
            return None, rcpt

        # Side-effecting / Non-deterministic / Kill-switched / Fail-closed -> execute directly, NEVER cache!
        if elig != ELIGIBLE_DETERMINISTIC:
            t_ex0 = time.perf_counter_ns()
            out = compute_fn()
            ex_ns = time.perf_counter_ns() - t_ex0
            rcpt = UniversalReceipt(
                idempotency_key=idempotency_key,
                plane=plane,
                operation=operation,
                temporal_key=tkey,
                eligibility=elig,
                route=ROUTE_BYPASS_PASSTHROUGH if elig != BYPASS_FAIL_CLOSED else ROUTE_FALLBACK_FAIL_CLOSED,
                reason=reason,
                policy_epoch=snap_epoch,
                generation=snap_gen,
                time_ns=time.perf_counter_ns() - t_start,
                screen_ns=0,
                reuse_lookup_ns=0,
                execute_ns=ex_ns,
                tokens_avoided=0,
                storage_bytes=0,
                money_microusd=None,
                native_screen_eligible=0,
                native_quote_advice="STAY",
                admitted=False,
                observed_at_iso=_utcnow_iso(),
                identity_mode=identity_mode,
            )
            self._record_receipt_idempotent(rcpt, ledger=ledger)
            return out, rcpt

        # Step 2: Native C11 screen & quote
        eligible_cnt, advice, screen_ns = self._native_screen_and_quote(
            generation=snap_gen,
            current_generation=self.generation,
            revoked=snap_revoked,
        )
        if eligible_cnt == 0:
            t_ex0 = time.perf_counter_ns()
            out = compute_fn()
            ex_ns = time.perf_counter_ns() - t_ex0
            rcpt = UniversalReceipt(
                idempotency_key=idempotency_key,
                plane=plane,
                operation=operation,
                temporal_key=tkey,
                eligibility=BYPASS_FAIL_CLOSED,
                route=ROUTE_FALLBACK_FAIL_CLOSED,
                reason="NATIVE_SCREEN_INELIGIBLE",
                policy_epoch=snap_epoch,
                generation=snap_gen,
                time_ns=time.perf_counter_ns() - t_start,
                screen_ns=screen_ns,
                reuse_lookup_ns=0,
                execute_ns=ex_ns,
                tokens_avoided=0,
                storage_bytes=0,
                money_microusd=None,
                native_screen_eligible=0,
                native_quote_advice=advice,
                admitted=False,
                observed_at_iso=_utcnow_iso(),
                identity_mode=identity_mode,
            )
            self._record_receipt_idempotent(rcpt, ledger=ledger)
            return out, rcpt

        # Step 3: Commit pre-execution warm-reuse forecast BEFORE lookup, then measure actual cost AFTER
        warm_fc_ns, warm_is_cold = self._forecast_cost_ns(
            plane=plane, operation=operation, route_kind="warm_reuse", fallback_prior_ns=500_000
        )
        warm_commit = self.provenance.commit_forecast(
            plane=plane,
            operation=operation,
            route_kind="warm_reuse",
            key_sha256=tkey,
            forecast_cost_ns=warm_fc_ns,
            is_cold_prior=warm_is_cold,
        )
        t_warm0 = time.perf_counter_ns()
        lk = self.store.lookup_verified(
            key=tkey_obj,
            current_policy_epoch=self.policy_epoch,
            current_generation=self.generation,
            current_abi_version=CRYSTALLIS_ABI_VERSION,
            current_lib_sha256=self._lib_sha256,
            env={"CRYSTALLIS_COMMUNIO_PERPETUA_ENABLED": "1"},
            require_flag_enabled=False,
        )
        warm_actual_ns = max(1, time.perf_counter_ns() - t_warm0)
        if lk.reason == "CORRUPT_PAYLOAD_DIGEST":
            self.trip_circuit("CORRUPT_MEMORIA_PAYLOAD_DIGEST")
        host_ok, host_reason, host_seal_sha = (True, "OK", "")
        if lk.hit and not self.circuit_open:
            host_ok, host_reason, host_seal_sha = self._verify_host_obligations_for_reuse(
                env=env, temporal_key=tkey, transfer_witness=transfer_witness
            )
        if lk.hit and host_ok and not self.circuit_open:
            self.provenance.record_run(
                commitment=warm_commit,
                lib_sha256=self._lib_sha256,
                output_sha256=_sha256_hex(lk.payload_bytes),
                actual_cost_ns=warm_actual_ns,
            )
            self._update_cost_history(
                plane=plane, operation=operation, route_kind="warm_reuse", actual_cost_ns=warm_actual_ns
            )
            rcpt = UniversalReceipt(
                idempotency_key=idempotency_key,
                plane=plane,
                operation=operation,
                temporal_key=tkey,
                eligibility=ELIGIBLE_DETERMINISTIC,
                route=ROUTE_CRYSTAL_REUSE,
                reason="MEMORIA_IMMORTALIS_HIT",
                policy_epoch=snap_epoch,
                generation=snap_gen,
                time_ns=time.perf_counter_ns() - t_start,
                screen_ns=screen_ns,
                reuse_lookup_ns=lk.lookup_ns,
                execute_ns=0,
                tokens_avoided=int(tokens_if_reused),
                storage_bytes=len(lk.payload_bytes),
                money_microusd=None,
                native_screen_eligible=eligible_cnt,
                native_quote_advice=advice,
                admitted=False,
                observed_at_iso=_utcnow_iso(),
                identity_mode=identity_mode,
            )
            self._record_receipt_idempotent(rcpt, ledger=ledger)
            return lk.payload_bytes, rcpt

        # Step 4: Commit pre-execution cold-compute forecast BEFORE compute_fn, then measure actual AFTER
        cold_fc_ns, cold_is_prior = self._forecast_cost_ns(
            plane=plane, operation=operation, route_kind="cold_compute", fallback_prior_ns=5_000_000
        )
        cold_commit = self.provenance.commit_forecast(
            plane=plane,
            operation=operation,
            route_kind="cold_compute",
            key_sha256=tkey,
            forecast_cost_ns=cold_fc_ns,
            is_cold_prior=cold_is_prior,
        )
        t_ex0 = time.perf_counter_ns()
        out = compute_fn()
        ex_ns = max(1, time.perf_counter_ns() - t_ex0)

        admitted = False
        admit_reason = "EXECUTED_AND_ADMITTED"
        with self._lock:
            still_fresh = (
                self._generation == snap_gen
                and self._policy_epoch == snap_epoch
                and not self._revoked
                and not self._circuit_open
            )
        precomputed_ok = True
        if identity_mode == "IDENTITAS_PRAECALCULATA" and canonical_input_bytes:
            actual_in_sha = _sha256_hex(canonical_input_bytes)
            if actual_in_sha != tkey_obj.input_a_sha256:
                precomputed_ok = False
                admit_reason = "PRECOMPUTED_DIGEST_MISMATCH"
        seal_admit, seal_admit_ok, seal_admit_reason = self.capture_host_state_seal(env=env, verify_disk_binary=True)
        wit_sha = transfer_witness.digest() if transfer_witness is not None else ""
        if still_fresh and precomputed_ok and seal_admit_ok and is_universal_crystallis_enabled(env=env, plane=plane):
            self.store.admit_verified(
                key=tkey_obj,
                task_id=f"{plane}:{operation}",
                sender_machine_id="local",
                payload_bytes=out,
            )
            self.event_chain.append_event(
                event_type="ADMIT",
                entry_key_sha256=tkey,
                payload_sha256=_sha256_hex(out),
                transfer_witness_sha256=wit_sha,
                host_state_sha256=seal_admit.seal_sha256,
            )
            self.provenance.record_run(
                commitment=cold_commit,
                lib_sha256=self._lib_sha256,
                output_sha256=_sha256_hex(out),
                actual_cost_ns=ex_ns,
            )
            self._update_cost_history(
                plane=plane, operation=operation, route_kind="cold_compute", actual_cost_ns=ex_ns
            )
            admitted = True
        elif not seal_admit_ok:
            admit_reason = seal_admit_reason
        elif precomputed_ok:
            admit_reason = "CAS_STALE_OR_REVOKED_NOT_PUBLISHED"

        rcpt = UniversalReceipt(
            idempotency_key=idempotency_key,
            plane=plane,
            operation=operation,
            temporal_key=tkey,
            eligibility=ELIGIBLE_DETERMINISTIC,
            route=ROUTE_EXECUTOR_ADMIT if admitted else ROUTE_FALLBACK_FAIL_CLOSED,
            reason=admit_reason,
            policy_epoch=snap_epoch,
            generation=snap_gen,
            time_ns=time.perf_counter_ns() - t_start,
            screen_ns=screen_ns,
            reuse_lookup_ns=lk.lookup_ns,
            execute_ns=ex_ns,
            tokens_avoided=0,
            storage_bytes=len(out) if admitted else 0,
            money_microusd=None,
            native_screen_eligible=eligible_cnt,
            native_quote_advice=advice,
            admitted=admitted,
            observed_at_iso=_utcnow_iso(),
            identity_mode=identity_mode,
        )
        self._record_receipt_idempotent(rcpt, ledger=ledger)
        return out, rcpt


    def try_warm_reuse(
        self,
        *,
        plane: str,
        operation: str,
        canonical_input_bytes: bytes,
        idempotency_key: str,
        dependency_serials: Sequence[str] = (),
        denied: bool = False,
        approval_required: bool = False,
        has_external_side_effects: bool = False,
        deterministic: bool = True,
        evidence_complete: bool = True,
        tokens_if_reused: int = 0,
        env: Optional[Mapping[str, str]] = None,
        ledger: Any = None,
        precomputed_input_sha256: Optional[str] = None,
        precomputed_identity_key: Optional[TemporalIdentityKey] = None,
        input_length_hint: Optional[int] = None,
        transfer_witness: Optional[TransferWitness] = None,
    ) -> Tuple[Optional[bytes], Optional[UniversalReceipt]]:
        """Early warm crystal lookup BEFORE Python schema validation / heavy compute.

        Returns (verified_payload_bytes, receipt) ONLY on a verified warm hit under live
        authorization (policy_epoch, generation, abi_version, lib_sha256, native C11 screen).
        Returns (None, None) on miss or bypass so the caller falls through cleanly.
        """
        t_start = time.perf_counter_ns()
        with self._lock:
            snap_epoch = self._policy_epoch
            snap_gen = self._generation
            snap_revoked = self._revoked
            snap_circuit = self._circuit_open

        elig, _reason = classify_request_eligibility(
            plane=plane,
            denied=denied,
            approval_required=approval_required,
            has_external_side_effects=has_external_side_effects,
            deterministic=deterministic,
            evidence_complete=evidence_complete,
            revoked=snap_revoked,
            circuit_open=snap_circuit,
            env=env,
        )
        if elig != ELIGIBLE_DETERMINISTIC:
            return None, None

        identity_mode = "RAW_CANONICAL_HASH"
        if precomputed_identity_key is not None:
            if (
                precomputed_identity_key.abi_version == CRYSTALLIS_ABI_VERSION
                and precomputed_identity_key.lib_sha256 == self._lib_sha256
                and precomputed_identity_key.policy_epoch == snap_epoch
                and precomputed_identity_key.generation == snap_gen
            ):
                tkey_obj = precomputed_identity_key
            else:
                tkey_obj = TemporalIdentityKey(
                    op_id=precomputed_identity_key.op_id,
                    abi_version=CRYSTALLIS_ABI_VERSION,
                    lib_sha256=self._lib_sha256,
                    rows=precomputed_identity_key.rows,
                    cols=precomputed_identity_key.cols,
                    lane=precomputed_identity_key.lane,
                    repeat_passes=precomputed_identity_key.repeat_passes,
                    input_a_sha256=precomputed_identity_key.input_a_sha256,
                    input_b_sha256=precomputed_identity_key.input_b_sha256,
                    policy_epoch=snap_epoch,
                    generation=snap_gen,
                )
            identity_mode = "IDENTITAS_PRAECALCULATA"
        elif precomputed_input_sha256:
            tkey_obj = self.build_temporal_key(
                plane=plane,
                operation=operation,
                canonical_input_bytes=canonical_input_bytes,
                dependency_serials=dependency_serials,
                policy_epoch=snap_epoch,
                generation=snap_gen,
                precomputed_input_sha256=precomputed_input_sha256,
                input_length_hint=input_length_hint,
            )
            identity_mode = "IDENTITAS_PRAECALCULATA"
        else:
            tkey_obj = self.build_temporal_key(
                plane=plane,
                operation=operation,
                canonical_input_bytes=canonical_input_bytes,
                dependency_serials=dependency_serials,
                policy_epoch=snap_epoch,
                generation=snap_gen,
            )
        tkey = tkey_obj.digest()

        eligible_cnt, advice, screen_ns = self._native_screen_and_quote(
            generation=snap_gen,
            current_generation=self.generation,
            revoked=snap_revoked,
        )
        if eligible_cnt == 0:
            return None, None

        warm_fc_ns, warm_is_cold = self._forecast_cost_ns(
            plane=plane, operation=operation, route_kind="warm_reuse", fallback_prior_ns=500_000
        )
        warm_commit = self.provenance.commit_forecast(
            plane=plane,
            operation=operation,
            route_kind="warm_reuse",
            key_sha256=tkey,
            forecast_cost_ns=warm_fc_ns,
            is_cold_prior=warm_is_cold,
        )
        t_warm0 = time.perf_counter_ns()
        lk = self.store.lookup_verified(
            key=tkey_obj,
            current_policy_epoch=self.policy_epoch,
            current_generation=self.generation,
            current_abi_version=CRYSTALLIS_ABI_VERSION,
            current_lib_sha256=self._lib_sha256,
            env={"CRYSTALLIS_COMMUNIO_PERPETUA_ENABLED": "1"},
            require_flag_enabled=False,
        )
        warm_actual_ns = max(1, time.perf_counter_ns() - t_warm0)
        if lk.reason == "CORRUPT_PAYLOAD_DIGEST":
            self.trip_circuit("CORRUPT_MEMORIA_PAYLOAD_DIGEST")
            return None, None
        if lk.hit and not self.circuit_open:
            host_ok, _host_reason, host_seal_sha = self._verify_host_obligations_for_reuse(
                env=env, temporal_key=tkey, transfer_witness=transfer_witness
            )
            if not host_ok:
                return None, None
            self.provenance.record_run(
                commitment=warm_commit,
                lib_sha256=self._lib_sha256,
                output_sha256=_sha256_hex(lk.payload_bytes),
                actual_cost_ns=warm_actual_ns,
            )
            self._update_cost_history(
                plane=plane, operation=operation, route_kind="warm_reuse", actual_cost_ns=warm_actual_ns
            )
            rcpt = UniversalReceipt(
                idempotency_key=idempotency_key,
                plane=plane,
                operation=operation,
                temporal_key=tkey,
                eligibility=ELIGIBLE_DETERMINISTIC,
                route=ROUTE_CRYSTAL_REUSE,
                reason="MEMORIA_IMMORTALIS_HIT",
                policy_epoch=snap_epoch,
                generation=snap_gen,
                time_ns=time.perf_counter_ns() - t_start,
                screen_ns=screen_ns,
                reuse_lookup_ns=lk.lookup_ns,
                execute_ns=0,
                tokens_avoided=int(tokens_if_reused),
                storage_bytes=len(lk.payload_bytes),
                money_microusd=None,
                native_screen_eligible=eligible_cnt,
                native_quote_advice=advice,
                admitted=False,
                observed_at_iso=_utcnow_iso(),
                identity_mode=identity_mode,
            )
            self._record_receipt_idempotent(rcpt, ledger=ledger)
            return lk.payload_bytes, rcpt
        return None, None

    def execute_native_kernel(
        self,
        *,
        plane: str,
        op_id: int,
        rows: int,
        cols: int,
        in_a: bytes,
        in_b: Optional[bytes] = None,
        lane: int = 0,
        idempotency_key: str,
        dependency_serials: Sequence[str] = (),
        denied: bool = False,
        approval_required: bool = False,
        has_external_side_effects: bool = False,
        env: Optional[Mapping[str, str]] = None,
        ledger: Any = None,
        precomputed_input_sha256: Optional[str] = None,
        precomputed_identity_key: Optional[TemporalIdentityKey] = None,
    ) -> Tuple[Optional[bytes], UniversalReceipt]:
        """Execute an allowlisted deterministic native C11 kernel via libcrystallis.so evaluate() with MEMORIA IMMORTALIS reuse."""
        if op_id not in (ref.OP_BYTE_LANE_PROJECT, ref.OP_INT64_DOT_BLOCK):
            raise ValueError(f"Unsupported native kernel op_id={op_id}")
        dom_ok, dom_reason = enforce_numeric_domain_guard(rows, cols, lane, in_a, in_b)
        if not dom_ok:
            raise ValueError(dom_reason)
        op_name = "int64_dot_block" if op_id == ref.OP_INT64_DOT_BLOCK else "byte_lane_project"
        canonical_in = (
            f"native:{op_id}:{rows}:{cols}:{lane}:".encode("utf-8")
            + in_a
            + (b"|" + in_b if in_b else b"")
        )

        def _eval_native() -> bytes:
            if self._adapter is not None:
                res = self._adapter.evaluate(
                    op_id=op_id,
                    rows=rows,
                    cols=cols,
                    in_a=in_a,
                    in_b=in_b,
                    lane=lane,
                )
                self.native_evaluate_calls += 1
                if int(res.get("status", -1)) == 0:
                    return bytes(res["out_bytes"])
                raise RuntimeError(f"native_evaluate_failed:status={res.get('status')}")
            ref_res = ref.evaluate(op_id=op_id, rows=rows, cols=cols, in_a=in_a, in_b=in_b, lane=lane)
            return bytes(ref_res["out_bytes"])

        return self.execute_with_reuse(
            plane=plane,
            operation=f"native:{op_name}",
            canonical_input_bytes=canonical_in,
            compute_fn=_eval_native,
            idempotency_key=idempotency_key,
            dependency_serials=dependency_serials,
            denied=denied,
            approval_required=approval_required,
            has_external_side_effects=has_external_side_effects,
            deterministic=True,
            env=env,
            ledger=ledger,
            precomputed_input_sha256=precomputed_input_sha256,
            precomputed_identity_key=precomputed_identity_key,
            input_length_hint=len(canonical_in),
        )


_GLOBAL_BRIDGE_LOCK = threading.Lock()
_GLOBAL_BRIDGE: Optional[UniversalCrystallisBridge] = None


def get_universal_crystallis_bridge(
    *,
    db_path: Optional[Path] = None,
) -> UniversalCrystallisBridge:
    """Return process-wide default-ON UniversalCrystallisBridge (or isolated instance if db_path given)."""
    if db_path is not None:
        return UniversalCrystallisBridge(db_path=db_path)
    global _GLOBAL_BRIDGE
    with _GLOBAL_BRIDGE_LOCK:
        if _GLOBAL_BRIDGE is None:
            _GLOBAL_BRIDGE = UniversalCrystallisBridge()
        return _GLOBAL_BRIDGE
