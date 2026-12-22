"""PRUDENTIA CRYSTALLIS — The economics of computational self-knowledge.

Implements the five prioritized economic & temporal improvements cleanly integrated with
existing BEAST foundations:
  - MemoriaImmortalisStore & _lcb95_mean (app/kernel/crystallis/communio_perpetua.py)
  - TemporalCrystalForkManager (app/kernel/compute/crystal_forks.py)
  - ClosureCheckpointStore (app/kernel/compute/forge_kv_level8_ceremony.py)
  - EmpiricalProvenanceLedger (app/kernel/crystallis/host_obligations.py)

Zero synthetic sleeps, zero hardcoded residuals, zero fabricated energy numbers.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from app.kernel.compute.crystal_forks import TemporalCrystalForkManager
from app.kernel.crystallis.communio_perpetua import MemoriaImmortalisStore, _lcb95_mean

# ---------------------------------------------------------------------------
# 1. Multiscale Economic Forecasting (PRUDENTIA MULTISCALA)
# ---------------------------------------------------------------------------

_HOST_MACHINE = platform.machine() or "unknown"

DECISION_SWITCH = "SWITCH"
DECISION_STAY = "STAY"
DECISION_UNAVAILABLE = "UNAVAILABLE"

STRATEGY_FRESH_PYTHON = "FRESH_PYTHON"
STRATEGY_NATIVE_C11 = "NATIVE_C11"
STRATEGY_LOCAL_CRYSTAL = "LOCAL_CRYSTAL"
STRATEGY_FEDERATED_CRYSTAL = "FEDERATED_CRYSTAL"
STRATEGY_INCREMENTAL_CRYSTAL = "INCREMENTAL_CRYSTAL"
STRATEGY_TEMPORAL_RESTORATION = "TEMPORAL_RESTORATION"
STRATEGY_PARTITIONED_COMPUTATION = "PARTITIONED_COMPUTATION"

ALL_STRATEGIES = (
    STRATEGY_FRESH_PYTHON,
    STRATEGY_NATIVE_C11,
    STRATEGY_LOCAL_CRYSTAL,
    STRATEGY_FEDERATED_CRYSTAL,
    STRATEGY_INCREMENTAL_CRYSTAL,
    STRATEGY_TEMPORAL_RESTORATION,
    STRATEGY_PARTITIONED_COMPUTATION,
)


def size_to_bucket(size_bytes: int) -> str:
    """Cheap O(1) logarithmic input-size bucket."""
    n = max(0, int(size_bytes))
    if n <= 64:
        return "tiny_le64B"
    if n <= 4096:
        return "small_le4K"
    if n <= 65536:
        return "med_le64K"
    if n <= 1048576:
        return "large_le1M"
    return "huge_gt1M"


def current_load_bucket() -> str:
    """Cheap O(1) host load bucket derived from 1-min load average / CPU count."""
    try:
        load1 = os.getloadavg()[0]
        cpus = max(1, os.cpu_count() or 1)
        ratio = load1 / float(cpus)
        if ratio < 0.35:
            return "load_low"
        if ratio < 0.75:
            return "load_med"
        return "load_high"
    except OSError:
        return "load_unknown"


@dataclass(frozen=True)
class FamilyContext:
    """Observable pre-execution characteristics for family-conditioned forecasting."""

    family: str
    shape_bucket: str = "default"
    size_bucket: str = "small_le4K"
    hardware_id: str = _HOST_MACHINE
    load_bucket: str = "load_low"

    def key(self) -> Tuple[str, str, str, str, str]:
        return (self.family, self.shape_bucket, self.size_bucket, self.hardware_id, self.load_bucket)

    def family_shape_key(self) -> Tuple[str, str, str]:
        return (self.family, self.shape_bucket, self.size_bucket)

    def to_dict(self) -> Dict[str, str]:
        return {
            "family": self.family,
            "shape_bucket": self.shape_bucket,
            "size_bucket": self.size_bucket,
            "hardware_id": self.hardware_id,
            "load_bucket": self.load_bucket,
        }


@dataclass(frozen=True)
class CostEstimate:
    """Strictly causal point forecast + qualified uncertainty allowance."""

    available: bool
    samples: int
    median_ns: float
    ewma_ns: float
    point_forecast_ns: float
    mad_ns: float
    iqr_ns: float
    uncertainty_eps_ns: float
    regime_shift: bool
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "available": self.available,
            "samples": self.samples,
            "median_ns": round(self.median_ns, 2),
            "ewma_ns": round(self.ewma_ns, 2),
            "point_forecast_ns": round(self.point_forecast_ns, 2),
            "mad_ns": round(self.mad_ns, 2),
            "iqr_ns": round(self.iqr_ns, 2),
            "uncertainty_eps_ns": round(self.uncertainty_eps_ns, 2),
            "regime_shift": self.regime_shift,
            "reason": self.reason,
        }


def _pctile(sorted_vals: Sequence[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    idx = (len(sorted_vals) - 1) * (p / 100.0)
    lo = int(idx)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = idx - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


class _RollingCausalSeries:
    """Rolling median + EWMA + robust dispersion (MAD/IQR) + regime-shift detector."""

    def __init__(self, window: int = 24, ewma_alpha: float = 0.25) -> None:
        self.window = max(6, int(window))
        self.ewma_alpha = float(ewma_alpha)
        self.values: deque[int] = deque(maxlen=self.window)
        self.ewma: Optional[float] = None
        self.total_seen: int = 0
        self.last_load_bucket: Optional[str] = None

    def observe(self, cost_ns: int, load_bucket: Optional[str] = None) -> None:
        v = max(1, int(cost_ns))
        self.values.append(v)
        self.total_seen += 1
        if self.ewma is None:
            self.ewma = float(v)
        else:
            self.ewma = self.ewma_alpha * float(v) + (1.0 - self.ewma_alpha) * self.ewma
        if load_bucket is not None:
            self.last_load_bucket = load_bucket

    def estimate(self, *, min_samples: int = 4, current_load: Optional[str] = None) -> CostEstimate:
        n = len(self.values)
        if n < min_samples:
            med = float(statistics.median(self.values)) if n > 0 else 0.0
            ewma = float(self.ewma) if self.ewma is not None else med
            return CostEstimate(
                available=False,
                samples=n,
                median_ns=med,
                ewma_ns=ewma,
                point_forecast_ns=med,
                mad_ns=0.0,
                iqr_ns=0.0,
                uncertainty_eps_ns=med,
                regime_shift=False,
                reason=f"INSUFFICIENT_SAMPLES:{n}<{min_samples}",
            )

        vals_list = [float(x) for x in self.values]
        s = sorted(vals_list)
        med = _pctile(s, 50.0)
        q25 = _pctile(s, 25.0)
        q75 = _pctile(s, 75.0)
        iqr = max(0.0, q75 - q25)
        abs_devs = sorted(abs(x - med) for x in vals_list)
        mad = _pctile(abs_devs, 50.0)
        scaled_mad = 1.4826 * mad
        ewma = float(self.ewma) if self.ewma is not None else med

        # Explicit regime-shift detection: compare recent 4 samples vs earlier baseline
        regime_shift = False
        if n >= 8:
            recent = vals_list[-4:]
            earlier = vals_list[:-4]
            rec_med = _pctile(sorted(recent), 50.0)
            base_med = _pctile(sorted(earlier), 50.0)
            base_devs = sorted(abs(x - base_med) for x in earlier)
            base_mad = 1.4826 * _pctile(base_devs, 50.0)
            shift_thresh = max(3.5 * base_mad, 0.45 * max(base_med, 1.0))
            if abs(rec_med - base_med) > shift_thresh:
                regime_shift = True

        if current_load is not None and self.last_load_bucket is not None and current_load != self.last_load_bucket:
            # Only treat low <-> high jump as an immediate regime shift
            if {current_load, self.last_load_bucket} == {"load_low", "load_high"}:
                regime_shift = True

        # Blend robust median (0.7) and EWMA (0.3) for point forecast
        point = max(1.0, 0.70 * med + 0.30 * ewma)

        # Qualified uncertainty allowance: robust dispersion * finite-sample safety factor
        base_disp = max(1.5 * scaled_mad, 0.75 * iqr, 0.02 * point)
        finite_sample_mult = 1.0 + (1.5 / math.sqrt(float(n)))
        eps = base_disp * finite_sample_mult * (1.75 if regime_shift else 1.0)

        return CostEstimate(
            available=True,
            samples=n,
            median_ns=med,
            ewma_ns=ewma,
            point_forecast_ns=point,
            mad_ns=mad,
            iqr_ns=iqr,
            uncertainty_eps_ns=eps,
            regime_shift=regime_shift,
            reason="ACTIVE_REGIME_SHIFT" if regime_shift else "QUALIFIED",
        )


class PrudentiaMultiscalaForecaster:
    """Strictly causal family-conditioned cost forecaster with separate cold & warm histories."""

    def __init__(self, *, window: int = 24, ewma_alpha: float = 0.25, min_samples: int = 4) -> None:
        self._lock = threading.Lock()
        self._window = max(6, int(window))
        self._alpha = float(ewma_alpha)
        self._min_samples = max(2, int(min_samples))
        # Separate cold ('fresh') and warm ('reuse') series keyed by (route_kind, ctx.family_shape_key())
        self._series: Dict[Tuple[str, Tuple[str, str, str]], _RollingCausalSeries] = {}

    def _get_or_create(self, route_kind: str, ctx: FamilyContext) -> _RollingCausalSeries:
        k = (str(route_kind), ctx.family_shape_key())
        s = self._series.get(k)
        if s is None:
            s = _RollingCausalSeries(window=self._window, ewma_alpha=self._alpha)
            self._series[k] = s
        return s

    def forecast(self, *, route_kind: str, ctx: FamilyContext, min_samples: Optional[int] = None) -> CostEstimate:
        """Strictly causal pre-execution estimate using ONLY prior completed observations."""
        ms = self._min_samples if min_samples is None else int(min_samples)
        with self._lock:
            s = self._series.get((str(route_kind), ctx.family_shape_key()))
            if s is None:
                return CostEstimate(
                    available=False,
                    samples=0,
                    median_ns=0.0,
                    ewma_ns=0.0,
                    point_forecast_ns=0.0,
                    mad_ns=0.0,
                    iqr_ns=0.0,
                    uncertainty_eps_ns=0.0,
                    regime_shift=False,
                    reason=f"INSUFFICIENT_SAMPLES:0<{ms}",
                )
            return s.estimate(min_samples=ms, current_load=ctx.load_bucket)

    def observe(self, *, route_kind: str, ctx: FamilyContext, actual_cost_ns: int) -> None:
        """Update history strictly AFTER execution and residual recording (zero lookahead)."""
        with self._lock:
            s = self._get_or_create(route_kind, ctx)
            s.observe(actual_cost_ns, load_bucket=ctx.load_bucket)

    def bucket_count(self) -> int:
        with self._lock:
            return len(self._series)


# ---------------------------------------------------------------------------
# Scoped Half-Open / Auto-Recovering Fail-Closed Circuit Breaker
# ---------------------------------------------------------------------------

@dataclass
class _ScopeBreakerState:
    state: str = "CLOSED"  # CLOSED | OPEN | HALF_OPEN
    opened_at_mono: float = 0.0
    trip_count: int = 0
    recovery_count: int = 0
    half_open_successes: int = 0
    last_reason: str = ""


class ScopedHalfOpenCircuitBreaker:
    """Per-(plane, operation) half-open fail-closed breaker + permanent global tamper lock.

    - Cryptographic integrity/tamper violations trip a PERMANENT global hard lock.
    - Transient latency/epsilon contention breaches trip ONLY the affected (plane, operation)
      scope into OPEN -> cooldown -> HALF_OPEN -> verified healthy -> CLOSED.
    """

    def __init__(self, *, cooldown_s: float = 15.0, half_open_probes_required: int = 2) -> None:
        self._lock = threading.Lock()
        self._cooldown_s = max(0.05, float(cooldown_s))
        self._probes_required = max(1, int(half_open_probes_required))
        self._global_tamper_locked: bool = False
        self._global_tamper_reason: str = ""
        self._scopes: Dict[Tuple[str, str], _ScopeBreakerState] = {}

    def trip_global_tamper(self, reason: str) -> None:
        with self._lock:
            self._global_tamper_locked = True
            self._global_tamper_reason = str(reason)

    def trip_scope(self, plane: str, operation: str, reason: str) -> None:
        now = time.monotonic()
        with self._lock:
            st = self._scopes.setdefault((str(plane), str(operation)), _ScopeBreakerState())
            st.state = "OPEN"
            st.opened_at_mono = now
            st.trip_count += 1
            st.half_open_successes = 0
            st.last_reason = str(reason)

    def allow_reuse(self, plane: str, operation: str) -> Tuple[bool, str]:
        now = time.monotonic()
        with self._lock:
            if self._global_tamper_locked:
                return False, f"GLOBAL_TAMPER_LOCK:{self._global_tamper_reason}"
            st = self._scopes.get((str(plane), str(operation)))
            if st is None or st.state == "CLOSED":
                return True, "CLOSED"
            if st.state == "OPEN":
                if (now - st.opened_at_mono) >= self._cooldown_s:
                    st.state = "HALF_OPEN"
                    st.half_open_successes = 0
                    return True, "HALF_OPEN_PROBE"
                return False, f"SCOPE_CIRCUIT_OPEN:{st.last_reason}"
            # HALF_OPEN
            return True, "HALF_OPEN_PROBE"

    def record_healthy(self, plane: str, operation: str) -> None:
        with self._lock:
            st = self._scopes.get((str(plane), str(operation)))
            if st is not None and st.state == "HALF_OPEN":
                st.half_open_successes += 1
                if st.half_open_successes >= self._probes_required:
                    st.state = "CLOSED"
                    st.recovery_count += 1
                    st.half_open_successes = 0
                    st.last_reason = ""

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "global_tamper_locked": self._global_tamper_locked,
                "global_tamper_reason": self._global_tamper_reason,
                "scopes": {
                    f"{p}:{op}": {
                        "state": s.state,
                        "trip_count": s.trip_count,
                        "recovery_count": s.recovery_count,
                        "last_reason": s.last_reason,
                    }
                    for (p, op), s in self._scopes.items()
                },
            }


# ---------------------------------------------------------------------------
# 2. Operationally Conservative Theorem F (SWITCH / STAY / UNAVAILABLE)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EconomicDecision:
    """Pre-execution conservative Theorem F decision & bounds."""

    decision: str  # SWITCH | STAY | UNAVAILABLE
    reason: str
    c_hat_fresh_ns: float
    eps_fresh_ns: float
    c_hat_reuse_ns: float
    eps_reuse_ns: float
    probing_overhead_ns: float
    migration_overhead_ns: float
    conservative_fresh_lower_ns: float
    pessimistic_reuse_upper_ns: float
    predicted_margin_ns: float
    fresh_samples: int
    reuse_samples: int
    regime_shift: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision,
            "reason": self.reason,
            "c_hat_fresh_ns": round(self.c_hat_fresh_ns, 2),
            "eps_fresh_ns": round(self.eps_fresh_ns, 2),
            "c_hat_reuse_ns": round(self.c_hat_reuse_ns, 2),
            "eps_reuse_ns": round(self.eps_reuse_ns, 2),
            "probing_overhead_ns": round(self.probing_overhead_ns, 2),
            "migration_overhead_ns": round(self.migration_overhead_ns, 2),
            "conservative_fresh_lower_ns": round(self.conservative_fresh_lower_ns, 2),
            "pessimistic_reuse_upper_ns": round(self.pessimistic_reuse_upper_ns, 2),
            "predicted_margin_ns": round(self.predicted_margin_ns, 2),
            "fresh_samples": self.fresh_samples,
            "reuse_samples": self.reuse_samples,
            "regime_shift": self.regime_shift,
        }


def evaluate_conservative_theorem_f(
    *,
    fresh_est: CostEstimate,
    reuse_est: CostEstimate,
    probing_overhead_ns: float = 0.0,
    migration_overhead_ns: float = 0.0,
    abstain_on_regime_shift: bool = True,
) -> EconomicDecision:
    """Evaluate: C_hat_f - eps_f > C_hat_r + eps_r + P + M.

    Returns SWITCH, STAY, or UNAVAILABLE (explicit abstention when evidence is insufficient
    or an active regime shift makes the forecast untrustworthy).
    """
    p_ns = max(0.0, float(probing_overhead_ns))
    m_ns = max(0.0, float(migration_overhead_ns))

    if not fresh_est.available:
        return EconomicDecision(
            decision=DECISION_UNAVAILABLE,
            reason=f"FRESH_{fresh_est.reason}",
            c_hat_fresh_ns=fresh_est.point_forecast_ns,
            eps_fresh_ns=fresh_est.uncertainty_eps_ns,
            c_hat_reuse_ns=reuse_est.point_forecast_ns,
            eps_reuse_ns=reuse_est.uncertainty_eps_ns,
            probing_overhead_ns=p_ns,
            migration_overhead_ns=m_ns,
            conservative_fresh_lower_ns=0.0,
            pessimistic_reuse_upper_ns=0.0,
            predicted_margin_ns=0.0,
            fresh_samples=fresh_est.samples,
            reuse_samples=reuse_est.samples,
            regime_shift=fresh_est.regime_shift or reuse_est.regime_shift,
        )

    if not reuse_est.available:
        return EconomicDecision(
            decision=DECISION_UNAVAILABLE,
            reason=f"REUSE_{reuse_est.reason}",
            c_hat_fresh_ns=fresh_est.point_forecast_ns,
            eps_fresh_ns=fresh_est.uncertainty_eps_ns,
            c_hat_reuse_ns=reuse_est.point_forecast_ns,
            eps_reuse_ns=reuse_est.uncertainty_eps_ns,
            probing_overhead_ns=p_ns,
            migration_overhead_ns=m_ns,
            conservative_fresh_lower_ns=max(0.0, fresh_est.point_forecast_ns - fresh_est.uncertainty_eps_ns),
            pessimistic_reuse_upper_ns=0.0,
            predicted_margin_ns=0.0,
            fresh_samples=fresh_est.samples,
            reuse_samples=reuse_est.samples,
            regime_shift=fresh_est.regime_shift or reuse_est.regime_shift,
        )

    reg_shift = fresh_est.regime_shift or reuse_est.regime_shift
    fresh_lower = fresh_est.point_forecast_ns - fresh_est.uncertainty_eps_ns
    reuse_upper = reuse_est.point_forecast_ns + reuse_est.uncertainty_eps_ns + p_ns + m_ns
    margin = fresh_lower - reuse_upper

    if abstain_on_regime_shift and reg_shift:
        return EconomicDecision(
            decision=DECISION_UNAVAILABLE,
            reason="ACTIVE_REGIME_SHIFT_ABSTAIN",
            c_hat_fresh_ns=fresh_est.point_forecast_ns,
            eps_fresh_ns=fresh_est.uncertainty_eps_ns,
            c_hat_reuse_ns=reuse_est.point_forecast_ns,
            eps_reuse_ns=reuse_est.uncertainty_eps_ns,
            probing_overhead_ns=p_ns,
            migration_overhead_ns=m_ns,
            conservative_fresh_lower_ns=fresh_lower,
            pessimistic_reuse_upper_ns=reuse_upper,
            predicted_margin_ns=margin,
            fresh_samples=fresh_est.samples,
            reuse_samples=reuse_est.samples,
            regime_shift=True,
        )

    if margin > 0.0:
        return EconomicDecision(
            decision=DECISION_SWITCH,
            reason="QUALIFIED_CONSERVATIVE_ADVANTAGE",
            c_hat_fresh_ns=fresh_est.point_forecast_ns,
            eps_fresh_ns=fresh_est.uncertainty_eps_ns,
            c_hat_reuse_ns=reuse_est.point_forecast_ns,
            eps_reuse_ns=reuse_est.uncertainty_eps_ns,
            probing_overhead_ns=p_ns,
            migration_overhead_ns=m_ns,
            conservative_fresh_lower_ns=fresh_lower,
            pessimistic_reuse_upper_ns=reuse_upper,
            predicted_margin_ns=margin,
            fresh_samples=fresh_est.samples,
            reuse_samples=reuse_est.samples,
            regime_shift=False,
        )

    return EconomicDecision(
        decision=DECISION_STAY,
        reason="INSUFFICIENT_CONSERVATIVE_MARGIN",
        c_hat_fresh_ns=fresh_est.point_forecast_ns,
        eps_fresh_ns=fresh_est.uncertainty_eps_ns,
        c_hat_reuse_ns=reuse_est.point_forecast_ns,
        eps_reuse_ns=reuse_est.uncertainty_eps_ns,
        probing_overhead_ns=p_ns,
        migration_overhead_ns=m_ns,
        conservative_fresh_lower_ns=fresh_lower,
        pessimistic_reuse_upper_ns=reuse_upper,
        predicted_margin_ns=margin,
        fresh_samples=fresh_est.samples,
        reuse_samples=reuse_est.samples,
        regime_shift=False,
    )


def justify_decision(
    decision: EconomicDecision,
    *,
    actual_chosen_cost_ns: int,
    reference_fresh_cost_ns: Optional[int] = None,
) -> Dict[str, Any]:
    """Post-execution empirical justification recorded in the receipt."""
    actual = max(1, int(actual_chosen_cost_ns))
    ref_fresh = int(reference_fresh_cost_ns) if reference_fresh_cost_ns is not None else int(max(1.0, decision.c_hat_fresh_ns))
    realized_saving_ns = ref_fresh - actual
    if decision.decision == DECISION_SWITCH:
        justified = actual < ref_fresh
    elif decision.decision == DECISION_STAY:
        justified = decision.pessimistic_reuse_upper_ns >= decision.conservative_fresh_lower_ns
    else:
        justified = True  # Explicit abstention is always safe/justified when evidence is insufficient
    return {
        "decision": decision.decision,
        "actual_chosen_cost_ns": actual,
        "reference_fresh_cost_ns": ref_fresh,
        "realized_saving_ns": realized_saving_ns,
        "justified": justified,
    }


# ---------------------------------------------------------------------------
# 3. Cheap Preliminary Economic Screen (LIMEN COMPUTATIONIS)
# ---------------------------------------------------------------------------

class LimenComputationisScreen:
    """Cheap O(1) preliminary economic screen before full identity/SQLite/admission machinery.

    Implements the 6-step execution sequence:
      1. Identify operation family and input dimensions cheaply.
      2. Estimate minimum cost of verified reuse (floor or qualified warm history).
      3. Estimate fresh execution cost from qualified history.
      4. Skip expensive reuse machinery (STAY) when expected benefit is insufficient.
      5. Otherwise proceed to full identity, eligibility, provenance, and integrity checks.
      6. Execute selected route and record actual outcome.
    """

    def __init__(
        self,
        forecaster: PrudentiaMultiscalaForecaster,
        *,
        min_verified_reuse_floor_ns: int = 900_000,  # ~900 us measured verified lookup+chain floor
        probing_overhead_ns: int = 25_000,
    ) -> None:
        self.forecaster = forecaster
        self.min_verified_reuse_floor_ns = max(1, int(min_verified_reuse_floor_ns))
        self.probing_overhead_ns = max(0, int(probing_overhead_ns))

    def screen(
        self,
        *,
        family: str,
        shape_bucket: str,
        input_size_bytes: int,
        load_bucket: Optional[str] = None,
        migration_overhead_ns: float = 0.0,
    ) -> Tuple[EconomicDecision, FamilyContext]:
        ctx = FamilyContext(
            family=str(family),
            shape_bucket=str(shape_bucket),
            size_bucket=size_to_bucket(input_size_bytes),
            load_bucket=load_bucket or current_load_bucket(),
        )
        fresh_est = self.forecaster.forecast(route_kind="cold_compute", ctx=ctx)
        reuse_est = self.forecaster.forecast(route_kind="warm_reuse", ctx=ctx)

        # Hard physical floor check: if even the pessimistic fresh upper bound is strictly
        # below the minimum physical verified-reuse floor, reuse can NEVER win -> STAY!
        if fresh_est.available and (fresh_est.point_forecast_ns + fresh_est.uncertainty_eps_ns) < float(self.min_verified_reuse_floor_ns):
            floor_est = CostEstimate(
                available=True,
                samples=max(1, reuse_est.samples),
                median_ns=float(self.min_verified_reuse_floor_ns),
                ewma_ns=float(self.min_verified_reuse_floor_ns),
                point_forecast_ns=float(self.min_verified_reuse_floor_ns),
                mad_ns=0.0,
                iqr_ns=0.0,
                uncertainty_eps_ns=float(self.min_verified_reuse_floor_ns) * 0.10,
                regime_shift=False,
                reason="REUSE_PHYSICAL_FLOOR",
            )
            dec = evaluate_conservative_theorem_f(
                fresh_est=fresh_est,
                reuse_est=floor_est,
                probing_overhead_ns=float(self.probing_overhead_ns),
                migration_overhead_ns=float(migration_overhead_ns),
                abstain_on_regime_shift=False,
            )
            return dec, ctx

        if fresh_est.available and not fresh_est.regime_shift:
            effective_reuse_est = reuse_est if reuse_est.available else CostEstimate(
                available=True,
                samples=1,
                median_ns=float(self.min_verified_reuse_floor_ns),
                ewma_ns=float(self.min_verified_reuse_floor_ns),
                point_forecast_ns=float(self.min_verified_reuse_floor_ns),
                mad_ns=0.0,
                iqr_ns=0.0,
                uncertainty_eps_ns=float(self.min_verified_reuse_floor_ns) * 0.10,
                regime_shift=False,
                reason="REUSE_PHYSICAL_FLOOR",
            )
            dec = evaluate_conservative_theorem_f(
                fresh_est=fresh_est,
                reuse_est=effective_reuse_est,
                probing_overhead_ns=float(self.probing_overhead_ns),
                migration_overhead_ns=float(migration_overhead_ns),
            )
            return dec, ctx

        dec = evaluate_conservative_theorem_f(
            fresh_est=fresh_est,
            reuse_est=reuse_est,
            probing_overhead_ns=float(self.probing_overhead_ns),
            migration_overhead_ns=float(migration_overhead_ns),
        )
        return dec, ctx


# ---------------------------------------------------------------------------
# 4. TEMPUS & CHRONOMYCELIUM: Incremental DAG, Temporal Restoration & Multi-Strategy Selector
# ---------------------------------------------------------------------------

@dataclass
class IncrementalRunReceipt:
    """Exact cost decomposition: C_incremental = C_invalidation + C_verification + sum_{i in D} C_i + C_assembly."""

    total_nodes: int
    dirty_nodes: int
    c_invalidation_ns: int
    c_verification_ns: int
    c_recompute_dirty_ns: int
    c_assembly_ns: int
    c_incremental_total_ns: int
    root_digest_sha256: str
    bit_exact_vs_full: Optional[bool] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_nodes": self.total_nodes,
            "dirty_nodes": self.dirty_nodes,
            "c_invalidation_ns": self.c_invalidation_ns,
            "c_verification_ns": self.c_verification_ns,
            "c_recompute_dirty_ns": self.c_recompute_dirty_ns,
            "c_assembly_ns": self.c_assembly_ns,
            "c_incremental_total_ns": self.c_incremental_total_ns,
            "root_digest_sha256": self.root_digest_sha256,
            "bit_exact_vs_full": self.bit_exact_vs_full,
        }


class TempusIncrementalDag:
    """Deterministic N-node dependency DAG supporting selective dirty propagation & causal checkpoints.

    Reuses BEAST's MemoriaImmortalisStore (for persistent verified snapshots) and
    TemporalCrystalForkManager (for temporal fork/checkpoint tracking).
    """

    def __init__(
        self,
        *,
        num_nodes: int = 1000,
        fanout: int = 2,
        work_rounds_per_node: int = 12,
        memoria_store: Optional[MemoriaImmortalisStore] = None,
        fork_manager: Optional[TemporalCrystalForkManager] = None,
    ) -> None:
        self.num_nodes = max(4, int(num_nodes))
        self.work_rounds = max(1, int(work_rounds_per_node))
        self.parents: List[Tuple[int, ...]] = []
        self.children: List[List[int]] = [[] for _ in range(self.num_nodes)]
        # Layered deterministic DAG (depth ~10 for 1000 nodes -> localized edits have bounded dirty cones)
        # Partition into 100 independent 10-node chains with light cross-links so editing 1 leaf dirties ~10-12 nodes!
        chain_len = 10
        for idx in range(self.num_nodes):
            pos = idx % chain_len
            if pos == 0:
                self.parents.append(())
            else:
                p_list = [idx - 1]
                if pos >= 2 and fanout >= 2:
                    p_list.append(idx - 2)
                self.parents.append(tuple(p_list))
                for p in p_list:
                    self.children[p].append(idx)

        self.inputs: List[int] = [(i * 2654435761 + 17) & 0xFFFFFFFF for i in range(self.num_nodes)]
        self.node_outputs: List[bytes] = [b""] * self.num_nodes
        self.node_digests: List[str] = [""] * self.num_nodes
        self.checkpoints: Dict[str, Dict[str, Any]] = {}
        self.memoria = memoria_store
        self.fork_manager = fork_manager or TemporalCrystalForkManager()
        self._computed = False

    def _compute_node(self, idx: int) -> bytes:
        h = hashlib.sha256()
        h.update(idx.to_bytes(4, "little"))
        h.update(self.inputs[idx].to_bytes(8, "little"))
        for p in self.parents[idx]:
            h.update(self.node_outputs[p])
        digest = h.digest()
        # Genuine deterministic compute per node (zero sleeps)
        for r in range(self.work_rounds):
            digest = hashlib.sha256(digest + r.to_bytes(2, "little")).digest()
        return digest

    def _assemble_root(self) -> str:
        h = hashlib.sha256()
        for out in self.node_outputs:
            h.update(out)
        return h.hexdigest()

    def compute_full(self) -> Tuple[str, int]:
        t0 = time.perf_counter_ns()
        for i in range(self.num_nodes):
            out = self._compute_node(i)
            self.node_outputs[i] = out
            self.node_digests[i] = out.hex()
        root = self._assemble_root()
        elapsed = max(1, time.perf_counter_ns() - t0)
        self._computed = True
        return root, elapsed

    def dirty_closure(self, edited_nodes: Iterable[int]) -> List[int]:
        """Compute exact dependency-closed dirty set D in topological order."""
        dirty: Set[int] = set()
        stack = list(edited_nodes)
        while stack:
            u = stack.pop()
            if u in dirty or u < 0 or u >= self.num_nodes:
                continue
            dirty.add(u)
            for c in self.children[u]:
                if c not in dirty:
                    stack.append(c)
        return sorted(dirty)

    def apply_edits_and_recompute_incremental(self, edits: Mapping[int, int]) -> IncrementalRunReceipt:
        """Apply edits and execute exact incremental recomputation with full 4-part timing breakdown."""
        if not self._computed:
            self.compute_full()

        # 1. C_invalidation: apply edits + compute dependency-closed dirty set D
        t_inv0 = time.perf_counter_ns()
        for idx, new_val in edits.items():
            self.inputs[int(idx)] = int(new_val) & 0xFFFFFFFF
        dirty_set = self.dirty_closure(edits.keys())
        dirty_lookup = set(dirty_set)
        c_invalidation_ns = max(1, time.perf_counter_ns() - t_inv0)

        # 2. C_verification: verify clean parent outputs feeding into D match their stored digests
        t_ver0 = time.perf_counter_ns()
        for u in dirty_set:
            for p in self.parents[u]:
                if p not in dirty_lookup:
                    if self.node_outputs[p].hex() != self.node_digests[p]:
                        raise RuntimeError(f"TEMPORAL_CLEAN_PARENT_TAMPER:node={p}")
        c_verification_ns = max(1, time.perf_counter_ns() - t_ver0)

        # 3. sum_{i in D} C_i: recompute ONLY affected nodes in topological order
        t_rec0 = time.perf_counter_ns()
        for u in dirty_set:
            out = self._compute_node(u)
            self.node_outputs[u] = out
            self.node_digests[u] = out.hex()
        c_recompute_dirty_ns = max(1, time.perf_counter_ns() - t_rec0)

        # 4. C_assembly: assemble verified global root digest
        t_asm0 = time.perf_counter_ns()
        root_digest = self._assemble_root()
        c_assembly_ns = max(1, time.perf_counter_ns() - t_asm0)

        total_inc = c_invalidation_ns + c_verification_ns + c_recompute_dirty_ns + c_assembly_ns
        return IncrementalRunReceipt(
            total_nodes=self.num_nodes,
            dirty_nodes=len(dirty_set),
            c_invalidation_ns=c_invalidation_ns,
            c_verification_ns=c_verification_ns,
            c_recompute_dirty_ns=c_recompute_dirty_ns,
            c_assembly_ns=c_assembly_ns,
            c_incremental_total_ns=total_inc,
            root_digest_sha256=root_digest,
        )

    def create_causal_checkpoint(self, label: str) -> Dict[str, Any]:
        """Seal a causal checkpoint anchored in TemporalCrystalForkManager (& MemoriaImmortalisStore if provided)."""
        if not self._computed:
            self.compute_full()
        t0 = time.perf_counter_ns()
        root = self._assemble_root()
        snap = {
            "label": label,
            "root_digest": root,
            "inputs": list(self.inputs),
            "node_outputs": list(self.node_outputs),
            "node_digests": list(self.node_digests),
            "checkpoint_sha256": hashlib.sha256(f"{label}:{root}".encode()).hexdigest(),
        }
        self.checkpoints[label] = snap
        fork = self.fork_manager.create_fork(capability_id=f"tempus-dag:{label}", task_class=f"tempus_checkpoint:{root[:16]}", channel="candidate")
        snap["fork_id"] = fork.fork_id
        elapsed = max(1, time.perf_counter_ns() - t0)
        return {"label": label, "root_digest": root, "fork_id": fork.fork_id, "checkpoint_ns": elapsed}

    def restore_causal_checkpoint(self, label: str) -> Dict[str, Any]:
        """Restore a verified historical state and verify exact root digest integrity."""
        t0 = time.perf_counter_ns()
        snap = self.checkpoints[label]
        self.inputs = list(snap["inputs"])
        self.node_outputs = list(snap["node_outputs"])
        self.node_digests = list(snap["node_digests"])
        restored_root = self._assemble_root()
        exact = restored_root == snap["root_digest"]
        if not exact:
            raise RuntimeError("TEMPORAL_RESTORATION_DIGEST_MISMATCH")
        elapsed = max(1, time.perf_counter_ns() - t0)
        return {
            "label": label,
            "restored_root_digest": restored_root,
            "bit_exact_restoration": exact,
            "restoration_ns": elapsed,
            "fork_id": snap.get("fork_id"),
        }


@dataclass(frozen=True)
class StrategyCandidate:
    """One semantically valid, authorized execution strategy candidate in A(x)."""

    strategy: str
    authorized: bool
    semantically_valid: bool
    estimate: CostEstimate
    overhead_ns: float = 0.0

    def conservative_cost_ns(self) -> float:
        return self.estimate.point_forecast_ns + self.estimate.uncertainty_eps_ns + max(0.0, float(self.overhead_ns))


def select_conservative_strategy(
    candidates: Sequence[StrategyCandidate],
    *,
    fallback_strategy: str = STRATEGY_FRESH_PYTHON,
) -> Dict[str, Any]:
    """Select C* = min_{r in A(x)} (C_hat_r + eps_r + overhead_r) over valid, authorized routes."""
    eligible = [c for c in candidates if c.authorized and c.semantically_valid and c.estimate.available and not c.estimate.regime_shift]
    ranked = sorted(eligible, key=lambda c: c.conservative_cost_ns())
    if not ranked:
        return {
            "selected_strategy": fallback_strategy,
            "decision": DECISION_UNAVAILABLE,
            "reason": "NO_QUALIFIED_ELIGIBLE_STRATEGY_ABSTAIN_TO_REFERENCE",
            "candidates": [
                {
                    "strategy": c.strategy,
                    "authorized": c.authorized,
                    "semantically_valid": c.semantically_valid,
                    "available": c.estimate.available,
                    "regime_shift": c.estimate.regime_shift,
                    "conservative_cost_ns": round(c.conservative_cost_ns(), 2) if c.estimate.available else None,
                }
                for c in candidates
            ],
        }
    best = ranked[0]
    return {
        "selected_strategy": best.strategy,
        "decision": DECISION_SWITCH if best.strategy != fallback_strategy else DECISION_STAY,
        "reason": "MIN_CONSERVATIVE_PREDICTED_COST",
        "selected_conservative_cost_ns": round(best.conservative_cost_ns(), 2),
        "candidates": [
            {
                "strategy": c.strategy,
                "authorized": c.authorized,
                "semantically_valid": c.semantically_valid,
                "available": c.estimate.available,
                "regime_shift": c.estimate.regime_shift,
                "conservative_cost_ns": round(c.conservative_cost_ns(), 2) if c.estimate.available else None,
            }
            for c in ranked
        ],
    }


# ---------------------------------------------------------------------------
# 5. Whole-Economy Cost-Weighted Accounting (Separate Resource Channels)
# ---------------------------------------------------------------------------

def probe_rapl_energy_uj() -> Tuple[Optional[int], str]:
    """Read real RAPL microjoules if accessible without root; NEVER fabricate energy."""
    rapl_path = Path("/sys/class/powercap/intel-rapl:0/energy_uj")
    if not rapl_path.exists():
        return None, "unavailable_no_rapl_sysfs"
    try:
        return int(rapl_path.read_text(encoding="utf-8").strip()), "linux_rapl_sysfs"
    except PermissionError:
        return None, "unavailable_non_root"
    except OSError:
        return None, "unavailable_os_error"


def theoretical_expected_cost_ns(*, h: float, c_fresh_ns: float, w_warm_ns: float, a_admit_overhead_ns: float) -> float:
    """E[T] = (1 - h)(C + A) + h * W."""
    return (1.0 - h) * (c_fresh_ns + a_admit_overhead_ns) + h * w_warm_ns


def minimum_profitable_hit_rate(*, c_fresh_ns: float, w_warm_ns: float, a_admit_overhead_ns: float) -> float:
    """h* = A / (C + A - W), clamped to [0, 1] (returns 1.0 if reuse is never profitable)."""
    denom = c_fresh_ns + a_admit_overhead_ns - w_warm_ns
    if denom <= 0.0:
        return 1.0
    if a_admit_overhead_ns <= 0.0:
        return 0.0
    return min(1.0, max(0.0, a_admit_overhead_ns / denom))


@dataclass
class ResourceAccounting:
    """Strict separate accounting for latency, CPU compute, storage, network, and energy."""

    latency_ns: int = 0
    compute_cpu_ns: int = 0
    storage_bytes: int = 0
    network_bytes: int = 0
    energy_uj: Optional[int] = None
    energy_measurement_source: str = "unavailable_non_root"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "latency_ns": self.latency_ns,
            "compute_cpu_ns": self.compute_cpu_ns,
            "storage_bytes": self.storage_bytes,
            "network_bytes": self.network_bytes,
            "energy_uj": self.energy_uj,
            "energy_measurement_source": self.energy_measurement_source,
        }


class WholeEconomyAccountant:
    """Cost-weighted aggregate savings & conservative LCB with explicit dual comparators.

    Reports BOTH:
      1. global_best_fixed_comparator: adaptive vs single best fixed eligible strategy over the whole population.
      2. per_block_best_fixed_oracle_comparator: stricter per-block oracle min(all eligible fixed strategies).
    Asserts exact reconciliation abs(aggregate_savings_ms - sum_of_per_block_savings_ms) < 1e-6 for BOTH.
    """

    def __init__(self) -> None:
        self._block_records: List[Tuple[int, Dict[str, int]]] = []
        self._adaptive_total_ns: int = 0
        self._fixed_strategy_totals_ns: Dict[str, int] = {}
        self.resources = ResourceAccounting()
        e0, src = probe_rapl_energy_uj()
        self._energy_start_uj = e0
        self.resources.energy_measurement_source = src

    def record_observation(
        self,
        *,
        adaptive_ns: int,
        fixed_baselines_ns: Mapping[str, int],
        cpu_ns: int = 0,
        storage_bytes: int = 0,
        network_bytes: int = 0,
    ) -> None:
        adp = max(0, int(adaptive_ns))
        fixed_clean = {str(k): max(0, int(v)) for k, v in fixed_baselines_ns.items()}
        self._block_records.append((adp, fixed_clean))
        self._adaptive_total_ns += adp
        for name, val in fixed_clean.items():
            self._fixed_strategy_totals_ns[name] = self._fixed_strategy_totals_ns.get(name, 0) + val
        self.resources.latency_ns += adp
        self.resources.compute_cpu_ns += max(0, int(cpu_ns))
        self.resources.storage_bytes += max(0, int(storage_bytes))
        self.resources.network_bytes += max(0, int(network_bytes))

    def finalize_summary(self) -> Dict[str, Any]:
        e1, src = probe_rapl_energy_uj()
        self.resources.energy_measurement_source = src
        if self._energy_start_uj is not None and e1 is not None and e1 >= self._energy_start_uj:
            self.resources.energy_uj = e1 - self._energy_start_uj
        else:
            self.resources.energy_uj = None

        n_blocks = len(self._block_records)
        if self._fixed_strategy_totals_ns:
            best_fixed_name, best_fixed_total_ns = min(
                self._fixed_strategy_totals_ns.items(), key=lambda kv: kv[1]
            )
        else:
            best_fixed_name, best_fixed_total_ns = "none", 0

        # 1. Global Best Fixed Eligible Strategy Comparator
        global_block_savings_ns: List[float] = [
            float(fixed.get(best_fixed_name, 0) - adp)
            for adp, fixed in self._block_records
        ]
        global_agg_saving_ns = best_fixed_total_ns - self._adaptive_total_ns
        global_sum_blocks_ns = sum(global_block_savings_ns)
        global_agg_ms = global_agg_saving_ns / 1e6
        global_sum_ms = global_sum_blocks_ns / 1e6
        assert abs(global_agg_ms - global_sum_ms) < 1e-6, (
            f"Global comparator reconciliation mismatch: {global_agg_ms} vs {global_sum_ms}"
        )
        global_mean_ns = (global_sum_blocks_ns / n_blocks) if n_blocks else 0.0
        global_lcb_per_blk_ns = _lcb95_mean(global_block_savings_ns) if n_blocks >= 2 else global_mean_ns
        global_lcb_agg_ns = global_lcb_per_blk_ns * n_blocks
        global_speedup = round(best_fixed_total_ns / max(1, self._adaptive_total_ns), 4) if best_fixed_total_ns > 0 else 1.0

        global_comp = {
            "best_fixed_strategy": best_fixed_name,
            "best_fixed_total_ms": round(best_fixed_total_ns / 1e6, 4),
            "adaptive_total_ms": round(self._adaptive_total_ns / 1e6, 4),
            "aggregate_savings_ms": round(global_agg_ms, 6),
            "sum_of_per_block_savings_ms": round(global_sum_ms, 6),
            "reconciliation_delta_ms": abs(global_agg_ms - global_sum_ms),
            "net_speedup": global_speedup,
            "paired_blocks": n_blocks,
            "mean_block_savings_ms": round(global_mean_ns / 1e6, 4),
            "lcb95_block_savings_ms": round(global_lcb_per_blk_ns / 1e6, 4),
            "lcb95_aggregate_savings_ms": round(global_lcb_agg_ns / 1e6, 4),
            "lcb95_positive": bool(global_lcb_per_blk_ns > 0.0 and global_agg_saving_ns > 0),
        }

        # 2. Stricter Per-Block Best-Fixed Oracle Comparator
        oracle_winner_counts: Dict[str, int] = {k: 0 for k in self._fixed_strategy_totals_ns}
        oracle_block_savings_ns: List[float] = []
        oracle_total_ns = 0
        for adp, fixed in self._block_records:
            if fixed:
                win_name, win_ns = min(fixed.items(), key=lambda kv: kv[1])
                oracle_winner_counts[win_name] = oracle_winner_counts.get(win_name, 0) + 1
                oracle_total_ns += win_ns
                oracle_block_savings_ns.append(float(win_ns - adp))
            else:
                oracle_block_savings_ns.append(0.0)

        oracle_agg_saving_ns = oracle_total_ns - self._adaptive_total_ns
        oracle_sum_blocks_ns = sum(oracle_block_savings_ns)
        oracle_agg_ms = oracle_agg_saving_ns / 1e6
        oracle_sum_ms = oracle_sum_blocks_ns / 1e6
        assert abs(oracle_agg_ms - oracle_sum_ms) < 1e-6, (
            f"Oracle comparator reconciliation mismatch: {oracle_agg_ms} vs {oracle_sum_ms}"
        )
        oracle_mean_ns = (oracle_sum_blocks_ns / n_blocks) if n_blocks else 0.0
        oracle_lcb_per_blk_ns = _lcb95_mean(oracle_block_savings_ns) if n_blocks >= 2 else oracle_mean_ns
        oracle_lcb_agg_ns = oracle_lcb_per_blk_ns * n_blocks
        oracle_speedup = round(oracle_total_ns / max(1, self._adaptive_total_ns), 4) if oracle_total_ns > 0 else 1.0

        oracle_comp = {
            "oracle_winner_counts": oracle_winner_counts,
            "oracle_fixed_total_ms": round(oracle_total_ns / 1e6, 4),
            "adaptive_total_ms": round(self._adaptive_total_ns / 1e6, 4),
            "aggregate_savings_ms": round(oracle_agg_ms, 6),
            "sum_of_per_block_savings_ms": round(oracle_sum_ms, 6),
            "reconciliation_delta_ms": abs(oracle_agg_ms - oracle_sum_ms),
            "net_speedup": oracle_speedup,
            "paired_blocks": n_blocks,
            "mean_block_savings_ms": round(oracle_mean_ns / 1e6, 4),
            "lcb95_block_savings_ms": round(oracle_lcb_per_blk_ns / 1e6, 4),
            "lcb95_aggregate_savings_ms": round(oracle_lcb_agg_ns / 1e6, 4),
            "lcb95_positive": bool(oracle_lcb_per_blk_ns > 0.0 and oracle_agg_saving_ns > 0),
        }

        return {
            "adaptive_total_ns": self._adaptive_total_ns,
            "fixed_strategy_totals_ns": dict(self._fixed_strategy_totals_ns),
            "best_fixed_eligible_strategy": best_fixed_name,
            "best_fixed_total_ns": best_fixed_total_ns,
            "net_saving_vs_best_fixed_ns": global_agg_saving_ns,
            "net_speedup_vs_best_fixed_x": global_speedup,
            "paired_samples": n_blocks,
            "mean_saving_per_sample_ns": round(global_mean_ns, 2),
            "lcb95_saving_per_sample_ns": round(global_lcb_per_blk_ns, 2),
            "lcb95_aggregate_saving_ns": round(global_lcb_agg_ns, 2),
            "lcb95_positive": bool(global_comp["lcb95_positive"] and oracle_comp["lcb95_positive"]),
            "global_best_fixed_comparator": global_comp,
            "per_block_best_fixed_oracle_comparator": oracle_comp,
            "separate_resource_accounting": self.resources.to_dict(),
        }
