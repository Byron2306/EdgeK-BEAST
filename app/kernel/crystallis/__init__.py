"""BEAST Crystallis R20-R22 native boundary, reference oracle, and BEAST state binder.

Production execution authority is ALWAYS 'NONE' (advisory-only). The reference
executor remains in control; any native error, stale generation, revocation, or
missing predicate fails closed and disables optimization.
"""

from app.kernel.crystallis.adapter import (
    CRYSTALLIS_ABI_VERSION,
    PRODUCTION_AUTHORITY,
    CrystallisNativeAdapter,
    build_native_library,
)
from app.kernel.crystallis.beast_binding import (
    PREDICATE_PRODUCER_MAP,
    CrystallisEvidenceStore,
    CrystallisRequestSnapshot,
    CrystallisSliceOutcome,
    CrystallisVerticalSlice,
)
from app.kernel.crystallis import reference
from app.kernel.crystallis.isolated_selector import (
    EXECUTION_MODE_ISOLATED,
    ISOLATED_ALLOWLIST,
    IsolatedExecutionResult,
    IsolatedNativeSelector,
    PairedBenchmarkSummary,
    PairedCostBenchmark,
    R24QualificationReport,
    is_isolated_native_enabled,
)
from app.kernel.crystallis.release_gate import (
    DEFAULT_RELEASE_FLAG,
    RELEASE_PRODUCTION_AUTHORITY,
    CircuitBreakerState,
    CrystallisReleaseGate,
    ReleaseAuthorizationRecord,
    ReleaseExecutionResult,
    create_release_authorization,
    file_sha256,
    generate_r25_release_dossier,
    is_release_flag_enabled,
    run_rollback_drill,
)
from app.kernel.crystallis.shadow_runner import (
    CrystallisShadowObserver,
    CrystallisShadowReplayHarness,
    ShadowComparisonRecord,
    ShadowReplayReport,
    is_shadow_enabled,
)

__all__ = [
    "CRYSTALLIS_ABI_VERSION",
    "PRODUCTION_AUTHORITY",
    "PREDICATE_PRODUCER_MAP",
    "CrystallisNativeAdapter",
    "CrystallisEvidenceStore",
    "CrystallisRequestSnapshot",
    "CrystallisSliceOutcome",
    "CrystallisVerticalSlice",
    "build_native_library",
    "CrystallisShadowObserver",
    "CrystallisShadowReplayHarness",
    "ShadowComparisonRecord",
    "ShadowReplayReport",
    "is_shadow_enabled",
    "EXECUTION_MODE_ISOLATED",
    "ISOLATED_ALLOWLIST",
    "IsolatedExecutionResult",
    "IsolatedNativeSelector",
    "PairedBenchmarkSummary",
    "PairedCostBenchmark",
    "R24QualificationReport",
    "is_isolated_native_enabled",
    "DEFAULT_RELEASE_FLAG",
    "RELEASE_PRODUCTION_AUTHORITY",
    "CircuitBreakerState",
    "CrystallisReleaseGate",
    "ReleaseAuthorizationRecord",
    "ReleaseExecutionResult",
    "create_release_authorization",
    "file_sha256",
    "generate_r25_release_dossier",
    "is_release_flag_enabled",
    "run_rollback_drill",
    "reference",
]
