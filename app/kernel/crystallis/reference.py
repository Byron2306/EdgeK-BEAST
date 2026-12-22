"""Pure-Python exact reference oracle for Crystallis R20-R22 (Corpus Mathematicum)."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

ABI_VERSION = 1
PRODUCTION_AUTHORITY = "NONE"

INT64_MIN = -(1 << 63)
INT64_MAX = (1 << 63) - 1
UINT64_MAX = (1 << 64) - 1

CRYSTALLIS_OK = 0
CRYSTALLIS_ERR_NULL = -1
CRYSTALLIS_ERR_VERSION = -2
CRYSTALLIS_ERR_SIZE = -3
CRYSTALLIS_ERR_OVERFLOW = -4
CRYSTALLIS_ERR_INVALID_ARG = -5
CRYSTALLIS_ERR_PARTIAL_RECORD = -6
CRYSTALLIS_ERR_STALE_GENERATION = -7
CRYSTALLIS_ERR_REVOKED = -8
CRYSTALLIS_ERR_UNAVAILABLE = -9
CRYSTALLIS_ERR_OP_NOT_ALLOWLISTED = -10
CRYSTALLIS_ERR_BUFFER_TOO_SMALL = -11

OP_BYTE_LANE_PROJECT = 1
OP_BYTE_GRAPH_OP = 2
OP_INT64_DOT_BLOCK = 3
ALLOWLISTED_OPS = frozenset({OP_BYTE_LANE_PROJECT, OP_BYTE_GRAPH_OP, OP_INT64_DOT_BLOCK})

GRAPH_AND = 1
GRAPH_OR = 2
GRAPH_XOR = 3

BYTE_MISSING = 0xFF

ADVICE_STAY = 0
ADVICE_SWITCH = 1
ADVICE_UNAVAILABLE = 2

REASON_OK = 0
REASON_NOT_REQUIRED = 1 << 0
REASON_NOT_RESIDENT = 1 << 1
REASON_NOT_VERIFIED = 1 << 2
REASON_NOT_COMPATIBLE = 1 << 3
REASON_NOT_AUTHORIZED = 1 << 4
REASON_REVOKED = 1 << 5

R20_QUALIFIED = 1
R20_INSUFFICIENT = 0
R20_INVALID = -1
R20_UNAVAILABLE = -2
R20_TABLE_BYTES = 4200
R20_ROWS = 42


def _fits_i64(v: int) -> bool:
    return INT64_MIN <= v <= INT64_MAX


def _fits_u64(v: int) -> bool:
    return 0 <= v <= UINT64_MAX


@dataclass(frozen=True)
class SnapshotInput:
    op_id: int
    record_complete: bool
    namespace_hash: int
    generation: int
    current_generation: int
    epoch: int
    current_epoch: int
    rows: int
    cols: int
    byte_len: int
    max_byte_len: int
    lane: int = 0
    revoked: bool = False
    abi_version: int = ABI_VERSION


def validate_snapshot(snap: SnapshotInput) -> int:
    if snap.abi_version != ABI_VERSION:
        return CRYSTALLIS_ERR_VERSION
    if not snap.record_complete:
        return CRYSTALLIS_ERR_PARTIAL_RECORD
    if snap.op_id not in ALLOWLISTED_OPS:
        return CRYSTALLIS_ERR_OP_NOT_ALLOWLISTED
    if snap.namespace_hash <= 0 or not _fits_u64(snap.namespace_hash):
        return CRYSTALLIS_ERR_PARTIAL_RECORD
    if snap.generation <= 0 or snap.current_generation <= 0:
        return CRYSTALLIS_ERR_INVALID_ARG
    if snap.generation != snap.current_generation:
        return CRYSTALLIS_ERR_STALE_GENERATION
    if snap.epoch <= 0 or snap.current_epoch <= 0:
        return CRYSTALLIS_ERR_INVALID_ARG
    if snap.epoch != snap.current_epoch:
        return CRYSTALLIS_ERR_STALE_GENERATION
    if snap.revoked:
        return CRYSTALLIS_ERR_REVOKED
    if snap.rows <= 0 or snap.cols <= 0:
        return CRYSTALLIS_ERR_INVALID_ARG
    elems = snap.rows * snap.cols
    if not _fits_u64(elems):
        return CRYSTALLIS_ERR_OVERFLOW
    if snap.max_byte_len <= 0 or snap.byte_len <= 0 or snap.byte_len > snap.max_byte_len:
        return CRYSTALLIS_ERR_INVALID_ARG
    if snap.op_id in (OP_BYTE_LANE_PROJECT, OP_BYTE_GRAPH_OP):
        if snap.lane < 0 or snap.lane >= 8:
            return CRYSTALLIS_ERR_INVALID_ARG
        if snap.byte_len != elems:
            return CRYSTALLIS_ERR_INVALID_ARG
    elif snap.op_id == OP_INT64_DOT_BLOCK:
        expected = elems * 8
        if not _fits_u64(expected):
            return CRYSTALLIS_ERR_OVERFLOW
        if snap.byte_len != expected:
            return CRYSTALLIS_ERR_INVALID_ARG
    return CRYSTALLIS_OK


def screen(
    *,
    candidate_count: int,
    generation: int,
    current_generation: int,
    global_revoked: bool,
    required: Sequence[int],
    resident: Sequence[int],
    verified: Sequence[int],
    compatible: Sequence[int],
    authorized: Sequence[int],
    revoked: Sequence[int],
) -> Dict[str, object]:
    """Theorem G (Bitmap Absolutum): 6-plane eligibility intersection."""
    if generation <= 0 or current_generation <= 0:
        return {"status": CRYSTALLIS_ERR_INVALID_ARG, "production_authority": PRODUCTION_AUTHORITY}
    if generation != current_generation:
        return {"status": CRYSTALLIS_ERR_STALE_GENERATION, "production_authority": PRODUCTION_AUTHORITY}
    if global_revoked:
        return {
            "status": CRYSTALLIS_ERR_REVOKED,
            "eligible_count": 0,
            "reason_mask": REASON_REVOKED,
            "generation_read": generation,
            "out_mask": [],
            "production_authority": PRODUCTION_AUTHORITY,
        }
    if candidate_count == 0:
        return {
            "status": CRYSTALLIS_OK,
            "eligible_count": 0,
            "reason_mask": REASON_OK,
            "generation_read": generation,
            "out_mask": [],
            "production_authority": PRODUCTION_AUTHORITY,
        }
    expected_words = (candidate_count + 63) // 64
    planes = (required, resident, verified, compatible, authorized, revoked)
    if any(len(p) != expected_words for p in planes):
        return {"status": CRYSTALLIS_ERR_INVALID_ARG, "production_authority": PRODUCTION_AUTHORITY}

    out_mask: List[int] = []
    total = 0
    reasons = 0
    for w in range(expected_words):
        valid_bits = UINT64_MAX
        if w == expected_words - 1:
            rem = candidate_count % 64
            if rem != 0:
                valid_bits = (1 << rem) - 1
        req = required[w] & valid_bits
        res = resident[w] & valid_bits
        ver = verified[w] & valid_bits
        cmp_ = compatible[w] & valid_bits
        aut = authorized[w] & valid_bits
        rev = revoked[w] & valid_bits

        if (~req & valid_bits) != 0:
            reasons |= REASON_NOT_REQUIRED
        if (req & ~res) != 0:
            reasons |= REASON_NOT_RESIDENT
        if (req & ~ver) != 0:
            reasons |= REASON_NOT_VERIFIED
        if (req & ~cmp_) != 0:
            reasons |= REASON_NOT_COMPATIBLE
        if (req & ~aut) != 0:
            reasons |= REASON_NOT_AUTHORIZED
        if (req & rev) != 0:
            reasons |= REASON_REVOKED

        elig = req & res & ver & cmp_ & aut & (~rev & valid_bits)
        out_mask.append(elig)
        total += elig.bit_count()

    return {
        "status": CRYSTALLIS_OK,
        "eligible_count": total,
        "reason_mask": reasons,
        "generation_read": generation,
        "out_mask": out_mask,
        "production_authority": PRODUCTION_AUTHORITY,
    }


def evaluate(
    *,
    op_id: int,
    rows: int,
    cols: int = 1,
    lane: int = 0,
    sub_op: int = 0,
    in_a: bytes,
    in_b: Optional[bytes] = None,
    present_a: Optional[bytes] = None,
    present_b: Optional[bytes] = None,
) -> Dict[str, object]:
    """Pure deterministic reference evaluator for Theorems D and J."""
    if op_id == OP_BYTE_LANE_PROJECT:
        if lane < 0 or lane >= 8 or rows <= 0 or len(in_a) != rows:
            return {"status": CRYSTALLIS_ERR_INVALID_ARG, "out_bytes": b"", "missing_count": 0}
        if present_a is not None and len(present_a) != rows:
            return {"status": CRYSTALLIS_ERR_INVALID_ARG, "out_bytes": b"", "missing_count": 0}
        out = bytearray(rows)
        missing = 0
        for i in range(rows):
            if present_a is not None and present_a[i] == 0:
                out[i] = BYTE_MISSING
                missing += 1
            else:
                out[i] = (in_a[i] >> lane) & 1
        return {"status": CRYSTALLIS_OK, "out_bytes": bytes(out), "missing_count": missing}

    if op_id == OP_BYTE_GRAPH_OP:
        if in_b is None or lane < 0 or lane >= 8 or rows <= 0 or len(in_a) != rows or len(in_b) != rows:
            return {"status": CRYSTALLIS_ERR_INVALID_ARG, "out_bytes": b"", "missing_count": 0}
        if sub_op not in (GRAPH_AND, GRAPH_OR, GRAPH_XOR):
            return {"status": CRYSTALLIS_ERR_INVALID_ARG, "out_bytes": b"", "missing_count": 0}
        out = bytearray(rows)
        missing = 0
        for i in range(rows):
            pa = present_a[i] if present_a is not None else 1
            pb = present_b[i] if present_b is not None else 1
            if pa == 0 or pb == 0:
                out[i] = BYTE_MISSING
                missing += 1
            else:
                if sub_op == GRAPH_AND:
                    v = in_a[i] & in_b[i]
                elif sub_op == GRAPH_OR:
                    v = in_a[i] | in_b[i]
                else:
                    v = in_a[i] ^ in_b[i]
                out[i] = (v >> lane) & 1
        return {"status": CRYSTALLIS_OK, "out_bytes": bytes(out), "missing_count": missing}

    if op_id == OP_INT64_DOT_BLOCK:
        if in_b is None or rows <= 0 or cols <= 0:
            return {"status": CRYSTALLIS_ERR_INVALID_ARG, "out_bytes": b"", "missing_count": 0}
        a_bytes = rows * cols * 8
        b_bytes = cols * 8
        if len(in_a) != a_bytes or len(in_b) != b_bytes:
            return {"status": CRYSTALLIS_ERR_INVALID_ARG, "out_bytes": b"", "missing_count": 0}
        a_vals = struct.unpack(f"<{rows * cols}q", in_a)
        b_vals = struct.unpack(f"<{cols}q", in_b)
        out_vals: List[int] = []
        for r in range(rows):
            acc = 0
            base = r * cols
            for c_idx in range(cols):
                acc += a_vals[base + c_idx] * b_vals[c_idx]
            if not _fits_i64(acc):
                return {"status": CRYSTALLIS_ERR_OVERFLOW, "out_bytes": b"", "missing_count": 0}
            out_vals.append(acc)
        return {
            "status": CRYSTALLIS_OK,
            "out_bytes": struct.pack(f"<{rows}q", *out_vals),
            "missing_count": 0,
        }

    return {"status": CRYSTALLIS_ERR_OP_NOT_ALLOWLISTED, "out_bytes": b"", "missing_count": 0}


def quote(
    *,
    tariff_version: int,
    has_committed_history: bool,
    veto_active: bool = False,
    repetitions: int = 1,
    saved_checks: int = 0,
    setup_ns: int = 0,
    extra_ns: int = 0,
    hit_cost_ns: int = 0,
    check_cost_ns: int = 0,
    paired_d1_ns: int = 0,
    paired_d2_ns: int = 0,
    probe_cost_ns: int = 0,
    migration_cost_ns: int = 0,
    margin_ns: int = 0,
    uncertainty_ns: int = 0,
    tokens_avoided: int = 0,
    storage_bytes_delta: int = 0,
    money_microusd: int = 0,
    money_observed: bool = False,
) -> Dict[str, object]:
    """Theorem E + Theorem F + R13 paired differential floor (advisory-only)."""
    if tariff_version <= 0:
        return {"status": CRYSTALLIS_ERR_INVALID_ARG, "production_authority": PRODUCTION_AUTHORITY}
    if any(
        v < 0
        for v in (
            probe_cost_ns,
            migration_cost_ns,
            margin_ns,
            uncertainty_ns,
            setup_ns,
            extra_ns,
            hit_cost_ns,
            check_cost_ns,
        )
    ):
        return {"status": CRYSTALLIS_ERR_INVALID_ARG, "production_authority": PRODUCTION_AUTHORITY}

    if not has_committed_history:
        return {
            "status": CRYSTALLIS_OK,
            "advice": ADVICE_UNAVAILABLE,
            "tariff_version_used": tariff_version,
            "theorem_e_strict_win": False,
            "r13_paired_pass": False,
            "paired_floor_ns": 0,
            "overhead_total_ns": 0,
            "net_advantage_ns": 0,
            "max_extra_setup_ns": 0,
            "ledgers": {
                "time_ns": 0,
                "tokens": 0,
                "storage_bytes": 0,
                "money_microusd": None,
            },
            "production_authority": PRODUCTION_AUTHORITY,
        }

    lhs = setup_ns + repetitions * (extra_ns + saved_checks * hit_cost_ns)
    rhs = repetitions * saved_checks * check_cost_ns
    net = rhs - lhs
    if not _fits_i64(net):
        return {"status": CRYSTALLIS_ERR_OVERFLOW, "production_authority": PRODUCTION_AUTHORITY}

    paired_floor = min(paired_d1_ns, paired_d2_ns)
    overhead = probe_cost_ns + migration_cost_ns + margin_ns + uncertainty_ns
    if not _fits_i64(overhead):
        return {"status": CRYSTALLIS_ERR_OVERFLOW, "production_authority": PRODUCTION_AUTHORITY}

    e_win = lhs < rhs
    r13_ok = (not veto_active) and (paired_floor > overhead)
    advice = ADVICE_SWITCH if (e_win and r13_ok) else ADVICE_STAY

    return {
        "status": CRYSTALLIS_OK,
        "advice": advice,
        "tariff_version_used": tariff_version,
        "theorem_e_strict_win": e_win,
        "r13_paired_pass": r13_ok,
        "paired_floor_ns": paired_floor,
        "overhead_total_ns": overhead,
        "net_advantage_ns": net,
        "max_extra_setup_ns": (net - 1) if net > 0 else 0,
        "ledgers": {
            "time_ns": net,
            "tokens": tokens_avoided,
            "storage_bytes": storage_bytes_delta,
            "money_microusd": money_microusd if money_observed else None,
        },
        "production_authority": PRODUCTION_AUTHORITY,
    }


def resilience_gate(
    *,
    active_count: int,
    net_ns: int,
    probe_cost_ns: int,
    migration_cost_ns: int,
    max_active_gross_ns: int,
) -> Dict[str, object]:
    """R16/R17 Resilience.v: active_count >= 2 && N > 0 && N + P + M - W > 0."""
    if probe_cost_ns < 0 or migration_cost_ns < 0 or active_count < 0:
        return {"status": CRYSTALLIS_ERR_INVALID_ARG, "production_authority": PRODUCTION_AUTHORITY}
    rem = net_ns + probe_cost_ns + migration_cost_ns - max_active_gross_ns
    if not _fits_i64(rem):
        return {"status": CRYSTALLIS_ERR_OVERFLOW, "production_authority": PRODUCTION_AUTHORITY}
    resilient = (active_count >= 2) and (net_ns > 0) and (rem > 0)
    return {
        "status": CRYSTALLIS_OK,
        "resilient": resilient,
        "worst_single_deletion_ns": rem,
        "production_authority": PRODUCTION_AUTHORITY,
    }


def withdrawal_retention(
    *,
    contributions_ns: Sequence[int],
    k: int,
    pct: int,
) -> Dict[str, object]:
    """R18/R19 Withdrawal.v + Retention.v exact DP recurrence."""
    n = len(contributions_ns)
    if pct <= 0 or pct > 100 or k < 0 or k > n:
        return {"status": CRYSTALLIS_ERR_INVALID_ARG, "production_authority": PRODUCTION_AUTHORITY}

    net = sum(contributions_ns)
    if not _fits_i64(net):
        return {"status": CRYSTALLIS_ERR_OVERFLOW, "production_authority": PRODUCTION_AUTHORITY}

    dp = [0] * (n + 1)
    for i, x in enumerate(contributions_ns):
        if x <= 0:
            continue
        for j in range(i + 1, 0, -1):
            take = dp[j - 1] + x
            if take > dp[j]:
                dp[j] = take

    worst_k = dp[k]
    rem_k = net - worst_k
    if not _fits_i64(worst_k) or not _fits_i64(rem_k):
        return {"status": CRYSTALLIS_ERR_OVERFLOW, "production_authority": PRODUCTION_AUTHORITY}

    if net <= 0:
        return {
            "status": CRYSTALLIS_OK,
            "available": False,
            "qualified": False,
            "net_ns": net,
            "worst_removable_ns": worst_k,
            "worst_remaining_ns": rem_k,
            "max_safe_k": -1,
            "production_authority": PRODUCTION_AUTHORITY,
        }

    lhs = pct * net
    qualified = lhs <= 100 * rem_k
    max_k = -1
    for j in range(n + 1):
        if lhs <= 100 * (net - dp[j]):
            max_k = j
        else:
            break

    return {
        "status": CRYSTALLIS_OK,
        "available": True,
        "qualified": qualified,
        "net_ns": net,
        "worst_removable_ns": worst_k,
        "worst_remaining_ns": rem_k,
        "max_safe_k": max_k,
        "production_authority": PRODUCTION_AUTHORITY,
    }


def retention_lookup(
    *,
    data: Optional[bytes],
    row: int,
    pct: int,
    k: int,
    epoch: int,
    current: int,
    revoked: int,
) -> int:
    """Exact R20 4,200-byte retention lookup oracle (Machina-R20 parity)."""
    if (
        data is None
        or len(data) != R20_TABLE_BYTES
        or row < 0
        or row >= R20_ROWS
        or pct <= 0
        or pct > 100
        or epoch <= 0
        or epoch != current
        or revoked != 0
    ):
        return R20_INVALID
    n = 180 if row < 21 else 128
    if k < 0 or k > n:
        return R20_INVALID
    code = data[100 * row + pct - 1]
    if code > n:
        return R20_INVALID
    if code == 0:
        return R20_UNAVAILABLE
    return R20_QUALIFIED if k < code else R20_INSUFFICIENT
