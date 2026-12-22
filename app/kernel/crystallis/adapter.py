"""Fail-closed ctypes adapter for libcrystallis.so (Stage R21)."""

from __future__ import annotations

import ctypes as c
import subprocess
from pathlib import Path
from typing import Dict, Optional, Sequence

from app.kernel.crystallis import reference as ref

CRYSTALLIS_ABI_VERSION = ref.ABI_VERSION
PRODUCTION_AUTHORITY = "NONE"

_NATIVE_DIR = Path(__file__).resolve().parent / "native"
_DEFAULT_SO = _NATIVE_DIR / "libcrystallis.so"
_DEFAULT_SRC = _NATIVE_DIR / "libcrystallis.c"


class _SnapshotStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("op_id", c.c_uint32),
        ("flags", c.c_uint32),
        ("namespace_hash", c.c_uint64),
        ("generation", c.c_uint64),
        ("current_generation", c.c_uint64),
        ("epoch", c.c_uint64),
        ("current_epoch", c.c_uint64),
        ("rows", c.c_uint64),
        ("cols", c.c_uint64),
        ("byte_len", c.c_uint64),
        ("max_byte_len", c.c_uint64),
        ("lane", c.c_uint8),
        ("revoked", c.c_uint8),
        ("reserved", c.c_uint8 * 6),
    ]


class _ScreenInStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("candidate_count", c.c_uint32),
        ("word_count", c.c_uint32),
        ("generation", c.c_uint64),
        ("current_generation", c.c_uint64),
        ("global_revoked", c.c_uint8),
        ("reserved", c.c_uint8 * 7),
        ("required", c.POINTER(c.c_uint64)),
        ("resident", c.POINTER(c.c_uint64)),
        ("verified", c.POINTER(c.c_uint64)),
        ("compatible", c.POINTER(c.c_uint64)),
        ("authorized", c.POINTER(c.c_uint64)),
        ("revoked", c.POINTER(c.c_uint64)),
    ]


class _ScreenOutStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("eligible_count", c.c_uint32),
        ("reason_mask", c.c_uint32),
        ("generation_read", c.c_uint64),
        ("out_mask", c.POINTER(c.c_uint64)),
        ("out_mask_words", c.c_uint32),
        ("reserved", c.c_uint32),
    ]


class _EvalInStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("op_id", c.c_uint32),
        ("sub_op", c.c_uint32),
        ("rows", c.c_uint64),
        ("cols", c.c_uint64),
        ("lane", c.c_uint8),
        ("reserved", c.c_uint8 * 7),
        ("in_a", c.POINTER(c.c_uint8)),
        ("in_b", c.POINTER(c.c_uint8)),
        ("present_a", c.POINTER(c.c_uint8)),
        ("present_b", c.POINTER(c.c_uint8)),
        ("in_a_bytes", c.c_uint64),
        ("in_b_bytes", c.c_uint64),
    ]


class _EvalOutStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("out_bytes_written", c.c_uint64),
        ("missing_count", c.c_uint64),
        ("out_buf", c.POINTER(c.c_uint8)),
        ("out_buf_cap", c.c_uint64),
    ]


class _QuoteInStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("tariff_version", c.c_uint32),
        ("veto_active", c.c_uint32),
        ("repetitions", c.c_uint64),
        ("saved_checks", c.c_uint64),
        ("setup_ns", c.c_int64),
        ("extra_ns", c.c_int64),
        ("hit_cost_ns", c.c_int64),
        ("check_cost_ns", c.c_int64),
        ("paired_d1_ns", c.c_int64),
        ("paired_d2_ns", c.c_int64),
        ("probe_cost_ns", c.c_int64),
        ("migration_cost_ns", c.c_int64),
        ("margin_ns", c.c_int64),
        ("uncertainty_ns", c.c_int64),
        ("tokens_avoided", c.c_int64),
        ("storage_bytes_delta", c.c_int64),
        ("money_microusd", c.c_int64),
        ("money_observed", c.c_uint8),
        ("has_committed_history", c.c_uint8),
        ("reserved", c.c_uint8 * 6),
    ]


class _QuoteOutStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("advice", c.c_uint32),
        ("tariff_version_used", c.c_uint32),
        ("theorem_e_strict_win", c.c_uint8),
        ("r13_paired_pass", c.c_uint8),
        ("reserved", c.c_uint8 * 6),
        ("paired_floor_ns", c.c_int64),
        ("overhead_total_ns", c.c_int64),
        ("net_advantage_ns", c.c_int64),
        ("max_extra_setup_ns", c.c_int64),
        ("ledger_time_ns", c.c_int64),
        ("ledger_tokens", c.c_int64),
        ("ledger_storage_bytes", c.c_int64),
        ("ledger_money_microusd", c.c_int64),
        ("ledger_money_observed", c.c_uint8),
        ("reserved2", c.c_uint8 * 7),
    ]


class _ResilienceInStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("active_count", c.c_uint32),
        ("reserved", c.c_uint32),
        ("net_ns", c.c_int64),
        ("probe_cost_ns", c.c_int64),
        ("migration_cost_ns", c.c_int64),
        ("max_active_gross_ns", c.c_int64),
    ]


class _ResilienceOutStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("resilient", c.c_uint8),
        ("reserved", c.c_uint8 * 7),
        ("worst_single_deletion_ns", c.c_int64),
    ]


class _WithdrawalInStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("count", c.c_uint32),
        ("k", c.c_uint32),
        ("pct", c.c_uint32),
        ("reserved", c.c_uint32),
        ("contributions_ns", c.POINTER(c.c_int64)),
    ]


class _WithdrawalOutStruct(c.Structure):
    _fields_ = [
        ("abi_version", c.c_uint32),
        ("struct_size", c.c_uint32),
        ("qualified", c.c_uint8),
        ("available", c.c_uint8),
        ("reserved", c.c_uint8 * 6),
        ("net_ns", c.c_int64),
        ("worst_removable_ns", c.c_int64),
        ("worst_remaining_ns", c.c_int64),
        ("max_safe_k", c.c_int32),
        ("reserved2", c.c_int32),
    ]


def build_native_library(output_path: Optional[Path] = None) -> Path:
    """Compile libcrystallis.c -> libcrystallis.so with strict C11 flags."""
    target = Path(output_path) if output_path else _DEFAULT_SO
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "gcc",
            "-O2",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fPIC",
            "-shared",
            str(_DEFAULT_SRC),
            "-o",
            str(target),
        ],
        check=True,
    )
    return target


class CrystallisNativeAdapter:
    """Fail-closed ctypes adapter around libcrystallis.so.

    If the shared library is missing, fails to load, or has an unexpected ABI
    version, available is False and every method returns a fail-closed error
    status (never permission).
    """

    def __init__(self, library_path: Optional[Path] = None) -> None:
        self.library_path = Path(library_path) if library_path else _DEFAULT_SO
        self.available: bool = False
        self.load_error: Optional[str] = None
        self._lib: Optional[c.CDLL] = None

        try:
            if not self.library_path.is_file():
                self.load_error = f"native library not found: {self.library_path}"
                return
            lib = c.CDLL(str(self.library_path))
            lib.crystallis_abi_version.argtypes = []
            lib.crystallis_abi_version.restype = c.c_uint32
            ver = int(lib.crystallis_abi_version())
            if ver != CRYSTALLIS_ABI_VERSION:
                self.load_error = f"abi version mismatch: got {ver}, expected {CRYSTALLIS_ABI_VERSION}"
                return

            lib.crystallis_validate_snapshot.argtypes = [c.POINTER(_SnapshotStruct)]
            lib.crystallis_validate_snapshot.restype = c.c_int32

            lib.crystallis_screen.argtypes = [c.POINTER(_ScreenInStruct), c.POINTER(_ScreenOutStruct)]
            lib.crystallis_screen.restype = c.c_int32

            lib.crystallis_evaluate.argtypes = [c.POINTER(_EvalInStruct), c.POINTER(_EvalOutStruct)]
            lib.crystallis_evaluate.restype = c.c_int32

            lib.crystallis_quote.argtypes = [c.POINTER(_QuoteInStruct), c.POINTER(_QuoteOutStruct)]
            lib.crystallis_quote.restype = c.c_int32

            lib.crystallis_resilience_gate.argtypes = [
                c.POINTER(_ResilienceInStruct),
                c.POINTER(_ResilienceOutStruct),
            ]
            lib.crystallis_resilience_gate.restype = c.c_int32

            lib.crystallis_withdrawal_retention.argtypes = [
                c.POINTER(_WithdrawalInStruct),
                c.POINTER(_WithdrawalOutStruct),
            ]
            lib.crystallis_withdrawal_retention.restype = c.c_int32

            lib.crystallis_retention_lookup.argtypes = [c.c_void_p] + [c.c_uint64] * 7
            lib.crystallis_retention_lookup.restype = c.c_int32

            self._lib = lib
            self.available = True
        except Exception as exc:
            self.load_error = f"native load error: {exc}"
            self.available = False
            self._lib = None

    def validate_snapshot(self, snap: ref.SnapshotInput) -> Dict[str, object]:
        if not self.available or self._lib is None:
            return {
                "status": ref.CRYSTALLIS_ERR_UNAVAILABLE,
                "error": self.load_error,
                "advisory_only": True,
                "production_authority": PRODUCTION_AUTHORITY,
            }
        try:
            s = _SnapshotStruct(
                abi_version=snap.abi_version,
                struct_size=c.sizeof(_SnapshotStruct),
                op_id=snap.op_id,
                flags=1 if snap.record_complete else 0,
                namespace_hash=snap.namespace_hash,
                generation=snap.generation,
                current_generation=snap.current_generation,
                epoch=snap.epoch,
                current_epoch=snap.current_epoch,
                rows=snap.rows,
                cols=snap.cols,
                byte_len=snap.byte_len,
                max_byte_len=snap.max_byte_len,
                lane=snap.lane,
                revoked=1 if snap.revoked else 0,
            )
            rc = int(self._lib.crystallis_validate_snapshot(c.byref(s)))
            return {
                "status": rc,
                "advisory_only": True,
                "production_authority": PRODUCTION_AUTHORITY,
            }
        except Exception as exc:
            return {
                "status": ref.CRYSTALLIS_ERR_INVALID_ARG,
                "error": str(exc),
                "advisory_only": True,
                "production_authority": PRODUCTION_AUTHORITY,
            }

    def screen(
        self,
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
        if not self.available or self._lib is None:
            return {
                "status": ref.CRYSTALLIS_ERR_UNAVAILABLE,
                "error": self.load_error,
                "advisory_only": True,
                "production_authority": PRODUCTION_AUTHORITY,
            }
        word_count = len(required)
        arr_t = c.c_uint64 * max(word_count, 1)
        out_arr = arr_t()
        req_a = arr_t(*required) if word_count else None
        res_a = arr_t(*resident) if len(resident) == word_count and word_count else None
        ver_a = arr_t(*verified) if len(verified) == word_count and word_count else None
        cmp_a = arr_t(*compatible) if len(compatible) == word_count and word_count else None
        aut_a = arr_t(*authorized) if len(authorized) == word_count and word_count else None
        rev_a = arr_t(*revoked) if len(revoked) == word_count and word_count else None

        in_s = _ScreenInStruct(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=c.sizeof(_ScreenInStruct),
            candidate_count=candidate_count,
            word_count=word_count,
            generation=generation,
            current_generation=current_generation,
            global_revoked=1 if global_revoked else 0,
            required=req_a,
            resident=res_a,
            verified=ver_a,
            compatible=cmp_a,
            authorized=aut_a,
            revoked=rev_a,
        )
        out_s = _ScreenOutStruct(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=c.sizeof(_ScreenOutStruct),
            out_mask=out_arr,
            out_mask_words=word_count,
        )
        rc = int(self._lib.crystallis_screen(c.byref(in_s), c.byref(out_s)))
        return {
            "status": rc,
            "eligible_count": int(out_s.eligible_count),
            "reason_mask": int(out_s.reason_mask),
            "generation_read": int(out_s.generation_read),
            "out_mask": [int(out_arr[i]) for i in range(word_count)] if rc == ref.CRYSTALLIS_OK else [],
            "advisory_only": True,
            "production_authority": PRODUCTION_AUTHORITY,
        }

    def evaluate(
        self,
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
        if not self.available or self._lib is None:
            return {
                "status": ref.CRYSTALLIS_ERR_UNAVAILABLE,
                "out_bytes": b"",
                "missing_count": 0,
                "advisory_only": True,
                "production_authority": PRODUCTION_AUTHORITY,
            }
        out_cap = (rows * 8) if op_id == ref.OP_INT64_DOT_BLOCK else max(rows, 1)
        out_buf = (c.c_uint8 * max(out_cap, 1))()
        a_buf = (c.c_uint8 * len(in_a)).from_buffer_copy(in_a) if in_a else None
        b_buf = (c.c_uint8 * len(in_b)).from_buffer_copy(in_b) if in_b is not None else None
        pa_buf = (c.c_uint8 * len(present_a)).from_buffer_copy(present_a) if present_a is not None else None
        pb_buf = (c.c_uint8 * len(present_b)).from_buffer_copy(present_b) if present_b is not None else None

        in_s = _EvalInStruct(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=c.sizeof(_EvalInStruct),
            op_id=op_id,
            sub_op=sub_op,
            rows=rows,
            cols=cols,
            lane=lane,
            in_a=a_buf,
            in_b=b_buf,
            present_a=pa_buf,
            present_b=pb_buf,
            in_a_bytes=len(in_a),
            in_b_bytes=len(in_b) if in_b is not None else 0,
        )
        out_s = _EvalOutStruct(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=c.sizeof(_EvalOutStruct),
            out_buf=out_buf,
            out_buf_cap=out_cap,
        )
        rc = int(self._lib.crystallis_evaluate(c.byref(in_s), c.byref(out_s)))
        written = int(out_s.out_bytes_written) if rc == ref.CRYSTALLIS_OK else 0
        return {
            "status": rc,
            "out_bytes": bytes(out_buf[:written]),
            "missing_count": int(out_s.missing_count),
            "advisory_only": True,
            "production_authority": PRODUCTION_AUTHORITY,
        }

    def quote(
        self,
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
        if not self.available or self._lib is None:
            return {
                "status": ref.CRYSTALLIS_ERR_UNAVAILABLE,
                "advice": ref.ADVICE_UNAVAILABLE,
                "advisory_only": True,
                "production_authority": PRODUCTION_AUTHORITY,
            }
        in_s = _QuoteInStruct(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=c.sizeof(_QuoteInStruct),
            tariff_version=tariff_version,
            veto_active=1 if veto_active else 0,
            repetitions=repetitions,
            saved_checks=saved_checks,
            setup_ns=setup_ns,
            extra_ns=extra_ns,
            hit_cost_ns=hit_cost_ns,
            check_cost_ns=check_cost_ns,
            paired_d1_ns=paired_d1_ns,
            paired_d2_ns=paired_d2_ns,
            probe_cost_ns=probe_cost_ns,
            migration_cost_ns=migration_cost_ns,
            margin_ns=margin_ns,
            uncertainty_ns=uncertainty_ns,
            tokens_avoided=tokens_avoided,
            storage_bytes_delta=storage_bytes_delta,
            money_microusd=money_microusd,
            money_observed=1 if money_observed else 0,
            has_committed_history=1 if has_committed_history else 0,
        )
        out_s = _QuoteOutStruct(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=c.sizeof(_QuoteOutStruct),
        )
        rc = int(self._lib.crystallis_quote(c.byref(in_s), c.byref(out_s)))
        if rc != ref.CRYSTALLIS_OK:
            return {
                "status": rc,
                "advisory_only": True,
                "production_authority": PRODUCTION_AUTHORITY,
            }
        return {
            "status": rc,
            "advice": int(out_s.advice),
            "tariff_version_used": int(out_s.tariff_version_used),
            "theorem_e_strict_win": bool(out_s.theorem_e_strict_win),
            "r13_paired_pass": bool(out_s.r13_paired_pass),
            "paired_floor_ns": int(out_s.paired_floor_ns),
            "overhead_total_ns": int(out_s.overhead_total_ns),
            "net_advantage_ns": int(out_s.net_advantage_ns),
            "max_extra_setup_ns": int(out_s.max_extra_setup_ns),
            "ledgers": {
                "time_ns": int(out_s.ledger_time_ns),
                "tokens": int(out_s.ledger_tokens),
                "storage_bytes": int(out_s.ledger_storage_bytes),
                "money_microusd": int(out_s.ledger_money_microusd) if out_s.ledger_money_observed else None,
            },
            "advisory_only": True,
            "production_authority": PRODUCTION_AUTHORITY,
        }

    def resilience_gate(
        self,
        *,
        active_count: int,
        net_ns: int,
        probe_cost_ns: int,
        migration_cost_ns: int,
        max_active_gross_ns: int,
    ) -> Dict[str, object]:
        if not self.available or self._lib is None:
            return {
                "status": ref.CRYSTALLIS_ERR_UNAVAILABLE,
                "resilient": False,
                "advisory_only": True,
                "production_authority": PRODUCTION_AUTHORITY,
            }
        in_s = _ResilienceInStruct(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=c.sizeof(_ResilienceInStruct),
            active_count=active_count,
            net_ns=net_ns,
            probe_cost_ns=probe_cost_ns,
            migration_cost_ns=migration_cost_ns,
            max_active_gross_ns=max_active_gross_ns,
        )
        out_s = _ResilienceOutStruct(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=c.sizeof(_ResilienceOutStruct),
        )
        rc = int(self._lib.crystallis_resilience_gate(c.byref(in_s), c.byref(out_s)))
        if rc != ref.CRYSTALLIS_OK:
            return {"status": rc, "advisory_only": True, "production_authority": PRODUCTION_AUTHORITY}
        return {
            "status": rc,
            "resilient": bool(out_s.resilient),
            "worst_single_deletion_ns": int(out_s.worst_single_deletion_ns),
            "advisory_only": True,
            "production_authority": PRODUCTION_AUTHORITY,
        }

    def withdrawal_retention(
        self,
        *,
        contributions_ns: Sequence[int],
        k: int,
        pct: int,
    ) -> Dict[str, object]:
        if not self.available or self._lib is None:
            return {
                "status": ref.CRYSTALLIS_ERR_UNAVAILABLE,
                "available": False,
                "qualified": False,
                "advisory_only": True,
                "production_authority": PRODUCTION_AUTHORITY,
            }
        n = len(contributions_ns)
        arr = (c.c_int64 * n)(*contributions_ns) if n else None
        in_s = _WithdrawalInStruct(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=c.sizeof(_WithdrawalInStruct),
            count=n,
            k=k,
            pct=pct,
            contributions_ns=arr,
        )
        out_s = _WithdrawalOutStruct(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=c.sizeof(_WithdrawalOutStruct),
        )
        rc = int(self._lib.crystallis_withdrawal_retention(c.byref(in_s), c.byref(out_s)))
        if rc != ref.CRYSTALLIS_OK:
            return {"status": rc, "advisory_only": True, "production_authority": PRODUCTION_AUTHORITY}
        return {
            "status": rc,
            "available": bool(out_s.available),
            "qualified": bool(out_s.qualified),
            "net_ns": int(out_s.net_ns),
            "worst_removable_ns": int(out_s.worst_removable_ns),
            "worst_remaining_ns": int(out_s.worst_remaining_ns),
            "max_safe_k": int(out_s.max_safe_k),
            "advisory_only": True,
            "production_authority": PRODUCTION_AUTHORITY,
        }

    def retention_lookup(
        self,
        *,
        data: Optional[bytes],
        row: int,
        pct: int,
        k: int,
        epoch: int,
        current: int,
        revoked: int,
    ) -> int:
        """Exact R20 4,200-byte lookup. Fails closed with R20_INVALID if unavailable."""
        if not self.available or self._lib is None:
            return ref.R20_INVALID
        if data is None:
            return int(self._lib.crystallis_retention_lookup(None, 0, row, pct, k, epoch, current, revoked))
        buf = c.create_string_buffer(data, len(data))
        return int(
            self._lib.crystallis_retention_lookup(
                buf, len(data), row, pct, k, epoch, current, revoked
            )
        )
