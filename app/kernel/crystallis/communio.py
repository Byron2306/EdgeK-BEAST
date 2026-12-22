"""Stage COMMUNIO: Cross-machine receiver isolation & exact integer blocks.

Implements the Corpus Mathematicum Crystallis COMMUNIO specification across
participating Commons-federated machines (Valinor/Lenovo and Acer):
- Theorem J (Partitio): normalized, complete, gapless, non-overlapping row cover
  concatenating exact integer blocks into the dense integer product.
- Theorem K (Fides): strict receiver verification of task, epoch, expiry,
  authentication, authorization, dependencies, revocation, row bounds, token
  freshness, and exact content equality (rejecting even authenticated wrong answers).
- Theorem Omega (Communio): receiver sovereignty over policy, replay ledger
  (seen), retired tokens (banned, non-resurrection), and memoized verified result,
  with three routes (Checked, Cached, Fallback).
- Withdrawal / Retention / Resilience: independent measurement of transfer,
  verification, replacement work, and withdrawal, classifying retention outcomes
  (QUALIFIED, INSUFFICIENT, UNAVAILABLE, INVALID) via the R20/R21 native primitives.

Defaults remain fail-closed / OFF:
- CRYSTALLIS_COMMUNIO_ENABLED=0
- production_authority="NONE_UNTIL_EXPLICIT_OWNER_RELEASE"
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import shlex
import socket
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from app.kernel.crystallis import reference as ref
from app.kernel.crystallis.adapter import (
    CRYSTALLIS_ABI_VERSION,
    CrystallisNativeAdapter,
    build_native_library,
)
from app.kernel.crystallis.release_gate import file_sha256

DEFAULT_COMMUNIO_FLAG = "OFF"
COMMUNIO_PRODUCTION_AUTHORITY = "NONE_UNTIL_EXPLICIT_OWNER_RELEASE"
COMMUNIO_PROTOCOL_VERSION = 1
COMMUNIO_WIRE_MAGIC = b"CRCM"
COMMUNIO_ALLOWLIST: FrozenSet[int] = frozenset(
    {ref.OP_BYTE_LANE_PROJECT, ref.OP_INT64_DOT_BLOCK}
)

ROUTE_CHECKED = "Checked"
ROUTE_CACHED = "Cached"
ROUTE_FALLBACK = "Fallback"

R20_STATUS_NAMES: Dict[int, str] = {
    ref.R20_QUALIFIED: "QUALIFIED",
    ref.R20_INSUFFICIENT: "INSUFFICIENT",
    ref.R20_INVALID: "INVALID",
    ref.R20_UNAVAILABLE: "UNAVAILABLE",
}


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_communio_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Default-OFF gate for COMMUNIO cross-machine execution."""
    src = os.environ if env is None else env
    raw = str(src.get("CRYSTALLIS_COMMUNIO_ENABLED", "0")).strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _pack_str(s: str) -> bytes:
    raw = s.encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


def _unpack_str(buf: bytes, offset: int) -> Tuple[str, int]:
    if offset + 4 > len(buf):
        raise ValueError("truncated string length in ExactIntBlock wire frame")
    (length,) = struct.unpack_from("<I", buf, offset)
    offset += 4
    if offset + length > len(buf):
        raise ValueError("truncated string payload in ExactIntBlock wire frame")
    val = buf[offset : offset + length].decode("utf-8")
    return val, offset + length


@dataclass(frozen=True)
class PartitionBlockSpec:
    """Theorem J (Partitio) row partition block specification."""

    lo: int
    span: int
    cols: int
    op_id: int
    machine_id: str
    lane: int = 0

    @property
    def hi(self) -> int:
        return self.lo + self.span


def verify_partition_cover(
    specs: Sequence[PartitionBlockSpec],
    *,
    total_rows: int,
    cols: int,
    op_id: int,
) -> Tuple[bool, str]:
    """Verify normalized, complete, gapless, non-overlapping row cover (Theorem J)."""
    if total_rows <= 0 or cols <= 0:
        return False, "INVALID_DIMENSIONS"
    if not specs:
        return False, "EMPTY_PARTITION"
    cursor = 0
    for idx, spec in enumerate(specs):
        if spec.op_id != op_id:
            return False, f"OP_MISMATCH_AT_{idx}"
        if spec.cols != cols:
            return False, f"COLS_MISMATCH_AT_{idx}"
        if spec.span <= 0:
            return False, f"NON_POSITIVE_SPAN_AT_{idx}"
        if spec.lo != cursor:
            return False, f"GAP_OR_OVERLAP_AT_{idx}:expected_{cursor}_got_{spec.lo}"
        cursor += spec.span
    if cursor != total_rows:
        return False, f"INCOMPLETE_COVER:expected_{total_rows}_got_{cursor}"
    return True, "OK"


@dataclass(frozen=True)
class ExactIntBlock:
    """Canonical fixed-width exact integer block frame (zero floating-point drift)."""

    protocol_version: int
    abi_version: int
    op_id: int
    task_id: str
    namespace_hash: int
    generation: int
    epoch: int
    expires_at_epoch: int
    lo: int
    span: int
    cols: int
    lane: int
    idempotency_key: str
    sender_machine_id: str
    receiver_machine_id: str
    payload_bytes: bytes
    payload_sha256: str = ""
    native_lib_sha256: str = ""

    def canonical_header_bytes(self) -> bytes:
        fixed = struct.pack(
            "<4sIIIQQQQQQQB",
            COMMUNIO_WIRE_MAGIC,
            self.protocol_version,
            self.abi_version,
            self.op_id,
            self.namespace_hash,
            self.generation,
            self.epoch,
            self.expires_at_epoch,
            self.lo,
            self.span,
            self.cols,
            self.lane,
        )
        return (
            fixed
            + _pack_str(self.task_id)
            + _pack_str(self.idempotency_key)
            + _pack_str(self.sender_machine_id)
            + _pack_str(self.receiver_machine_id)
            + _pack_str(self.native_lib_sha256)
            + struct.pack("<Q", len(self.payload_bytes))
        )

    def compute_digest(self) -> str:
        h = hashlib.sha256()
        h.update(self.canonical_header_bytes())
        h.update(self.payload_bytes)
        return h.hexdigest()

    def with_computed_digest(self) -> "ExactIntBlock":
        return ExactIntBlock(
            protocol_version=self.protocol_version,
            abi_version=self.abi_version,
            op_id=self.op_id,
            task_id=self.task_id,
            namespace_hash=self.namespace_hash,
            generation=self.generation,
            epoch=self.epoch,
            expires_at_epoch=self.expires_at_epoch,
            lo=self.lo,
            span=self.span,
            cols=self.cols,
            lane=self.lane,
            idempotency_key=self.idempotency_key,
            sender_machine_id=self.sender_machine_id,
            receiver_machine_id=self.receiver_machine_id,
            payload_bytes=self.payload_bytes,
            payload_sha256=self.compute_digest(),
            native_lib_sha256=self.native_lib_sha256,
        )

    def to_wire_bytes(self) -> bytes:
        digest = self.payload_sha256 or self.compute_digest()
        header = self.canonical_header_bytes()
        return header + _pack_str(digest) + self.payload_bytes

    @classmethod
    def from_wire_bytes(
        cls,
        raw: bytes,
        *,
        max_payload_bytes: int = 16 * 1024 * 1024,
    ) -> "ExactIntBlock":
        fixed_fmt = "<4sIIIQQQQQQQB"
        fixed_size = struct.calcsize(fixed_fmt)
        if len(raw) < fixed_size:
            raise ValueError("truncated ExactIntBlock fixed header")
        (
            magic,
            protocol_version,
            abi_version,
            op_id,
            namespace_hash,
            generation,
            epoch,
            expires_at_epoch,
            lo,
            span,
            cols,
            lane,
        ) = struct.unpack_from(fixed_fmt, raw, 0)
        if magic != COMMUNIO_WIRE_MAGIC:
            raise ValueError("invalid ExactIntBlock wire magic")
        offset = fixed_size
        task_id, offset = _unpack_str(raw, offset)
        idempotency_key, offset = _unpack_str(raw, offset)
        sender_machine_id, offset = _unpack_str(raw, offset)
        receiver_machine_id, offset = _unpack_str(raw, offset)
        native_lib_sha256, offset = _unpack_str(raw, offset)
        if offset + 8 > len(raw):
            raise ValueError("truncated payload length in ExactIntBlock")
        (payload_len,) = struct.unpack_from("<Q", raw, offset)
        offset += 8
        if payload_len > max_payload_bytes:
            raise ValueError(f"payload_len {payload_len} exceeds max_payload_bytes {max_payload_bytes}")
        digest, offset = _unpack_str(raw, offset)
        if offset + payload_len != len(raw):
            raise ValueError("ExactIntBlock payload length mismatch or trailing garbage")
        payload_bytes = raw[offset : offset + payload_len]
        return cls(
            protocol_version=protocol_version,
            abi_version=abi_version,
            op_id=op_id,
            task_id=task_id,
            namespace_hash=namespace_hash,
            generation=generation,
            epoch=epoch,
            expires_at_epoch=expires_at_epoch,
            lo=lo,
            span=span,
            cols=cols,
            lane=lane,
            idempotency_key=idempotency_key,
            sender_machine_id=sender_machine_id,
            receiver_machine_id=receiver_machine_id,
            payload_bytes=payload_bytes,
            payload_sha256=digest,
            native_lib_sha256=native_lib_sha256,
        )

    def as_int64_tuple(self) -> Tuple[int, ...]:
        if len(self.payload_bytes) != self.span * 8:
            raise ValueError(
                f"int64 payload size mismatch: expected {self.span * 8}, got {len(self.payload_bytes)}"
            )
        return struct.unpack(f"<{self.span}q", self.payload_bytes)


@dataclass
class CommunioMeasurement:
    """Strictly separated 4-phase measurement (never conflating time/bytes/money)."""

    transfer_ns: int = 0
    bytes_sent: int = 0
    bytes_received: int = 0
    verification_ns: int = 0
    replacement_work_ns: int = 0
    withdrawal_ns: int = 0
    withdrawal_retention_outcome: Optional[str] = None
    withdrawal_retention_details: Optional[Dict[str, Any]] = None
    money_microusd: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "transfer_ns": self.transfer_ns,
            "bytes_sent": self.bytes_sent,
            "bytes_received": self.bytes_received,
            "verification_ns": self.verification_ns,
            "replacement_work_ns": self.replacement_work_ns,
            "withdrawal_ns": self.withdrawal_ns,
            "withdrawal_retention_outcome": self.withdrawal_retention_outcome,
            "withdrawal_retention_details": self.withdrawal_retention_details,
            "money_microusd": self.money_microusd,
        }


@dataclass(frozen=True)
class ReceiverIsolationPolicy:
    """Receiver-owned policy (Theorem K ContextK + sandbox bounds)."""

    machine_id: str
    task_id: str
    namespace_hash: int
    current_generation: int
    current_epoch: int
    authenticated_senders: FrozenSet[str]
    authorized_senders: FrozenSet[str]
    allowlisted_ops: FrozenSet[int] = COMMUNIO_ALLOWLIST
    max_payload_bytes: int = 16 * 1024 * 1024
    wall_timeout_s: float = 15.0
    memory_limit_bytes: int = 512 * 1024 * 1024
    cpu_limit_s: int = 10
    deps_valid: bool = True
    revoked: bool = False
    require_flag_enabled: bool = True


@dataclass
class CommunioReceiverState:
    """Receiver-owned durable logical state (Theorem Omega State)."""

    namespace_key: Tuple[str, int]
    seen_tokens: Set[str] = field(default_factory=set)
    banned_tokens: Set[str] = field(default_factory=set)
    memo: Optional[Tuple[Tuple[ExactIntBlock, ...], bytes]] = None


@dataclass(frozen=True)
class CommunioServeOutcome:
    """Result of one Theorem Omega serve step (Checked / Cached / Fallback)."""

    route: str
    answer_bytes: bytes
    answer_sha256: str
    reason: str
    sources: Tuple[ExactIntBlock, ...]
    measurement: CommunioMeasurement
    production_authority: str = COMMUNIO_PRODUCTION_AUTHORITY


class CommunioReceiver:
    """Theorem K + Theorem Omega fail-closed sovereign receiver."""

    def __init__(
        self,
        policy: ReceiverIsolationPolicy,
        *,
        adapter: Optional[CrystallisNativeAdapter] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.policy = policy
        self.adapter = adapter
        self._env = env
        self.state = CommunioReceiverState(
            namespace_key=(policy.task_id, policy.namespace_hash)
        )

    def _compute_local_block(
        self,
        *,
        spec: PartitionBlockSpec,
        in_a_block: bytes,
        in_b: Optional[bytes],
    ) -> bytes:
        res = ref.evaluate(
            op_id=spec.op_id,
            rows=spec.span,
            cols=spec.cols,
            lane=spec.lane,
            in_a=in_a_block,
            in_b=in_b,
        )
        if res["status"] != ref.CRYSTALLIS_OK:
            raise RuntimeError(f"reference evaluate failed with status={res['status']}")
        return bytes(res["out_bytes"])

    def _compute_local_dense(
        self,
        *,
        specs: Sequence[PartitionBlockSpec],
        in_a_blocks: Sequence[bytes],
        in_b: Optional[bytes],
    ) -> bytes:
        parts = [
            self._compute_local_block(spec=spec, in_a_block=block_a, in_b=in_b)
            for spec, block_a in zip(specs, in_a_blocks)
        ]
        return b"".join(parts)

    def _check_usable(
        self,
        block: ExactIntBlock,
        *,
        dead_tokens: Set[str],
    ) -> Tuple[bool, str]:
        p = self.policy
        if p.require_flag_enabled and not is_communio_enabled(self._env):
            return False, "COMMUNIO_FLAG_OFF"
        if block.protocol_version != COMMUNIO_PROTOCOL_VERSION:
            return False, "PROTOCOL_VERSION_MISMATCH"
        if block.abi_version != CRYSTALLIS_ABI_VERSION:
            return False, "ABI_VERSION_MISMATCH"
        if block.op_id not in p.allowlisted_ops:
            return False, "OP_NOT_ALLOWLISTED"
        if len(block.payload_bytes) > p.max_payload_bytes:
            return False, "PAYLOAD_EXCEEDS_MAX_BYTES"
        if block.payload_sha256 != block.compute_digest():
            return False, "DIGEST_MISMATCH"
        if block.sender_machine_id not in p.authenticated_senders:
            return False, "SENDER_NOT_AUTHENTICATED"
        if block.sender_machine_id not in p.authorized_senders:
            return False, "SENDER_NOT_AUTHORIZED"
        if not p.deps_valid:
            return False, "DEPS_INVALID"
        if p.revoked:
            return False, "POLICY_REVOKED"
        if block.task_id != p.task_id:
            return False, "TASK_ID_MISMATCH"
        if block.namespace_hash != p.namespace_hash:
            return False, "NAMESPACE_MISMATCH"
        if block.generation != p.current_generation:
            return False, "STALE_GENERATION"
        if block.epoch != p.current_epoch:
            return False, "EPOCH_MISMATCH"
        if p.current_epoch >= block.expires_at_epoch:
            return False, "OFFER_EXPIRED"
        if block.idempotency_key in dead_tokens:
            return False, "TOKEN_RETIRED"
        return True, "OK"

    def verify_offer(
        self,
        block: ExactIntBlock,
        *,
        expected_spec: PartitionBlockSpec,
        expected_local_payload: bytes,
        extra_retired: Sequence[str] = (),
        check_replay: bool = True,
    ) -> Tuple[bool, str]:
        """Theorem K Fides.accept check (including exact content equality)."""
        dead = self.state.banned_tokens | set(extra_retired)
        ok, reason = self._check_usable(block, dead_tokens=dead)
        if not ok:
            return False, reason
        if (
            block.lo != expected_spec.lo
            or block.span != expected_spec.span
            or block.cols != expected_spec.cols
            or block.op_id != expected_spec.op_id
        ):
            return False, "BOUND_K_MISMATCH"
        if check_replay and block.idempotency_key in self.state.seen_tokens:
            return False, "TOKEN_REPLAYED"
        if block.payload_bytes != expected_local_payload:
            return False, "AUTHENTIC_WRONG_PAYLOAD"
        return True, "OK"

    def classify_withdrawal_retention(
        self,
        *,
        contributions_ns: Sequence[int],
        k: int,
        pct: int,
        r20_table_bytes: Optional[bytes] = None,
        r20_row: int = 0,
        r20_epoch: Optional[int] = None,
        r20_current: Optional[int] = None,
        r20_revoked: int = 0,
    ) -> Tuple[str, Dict[str, Any], int]:
        """Evaluate R20/R21 withdrawal retention independently and return outcome + ns."""
        t0 = time.perf_counter_ns()
        if self.adapter is not None:
            wr = self.adapter.withdrawal_retention(
                contributions_ns=list(contributions_ns),
                k=k,
                pct=pct,
            )
        else:
            wr = ref.withdrawal_retention(
                contributions_ns=list(contributions_ns),
                k=k,
                pct=pct,
            )

        r20_outcome: Optional[str] = None
        r20_code: Optional[int] = None
        if r20_table_bytes is not None:
            ep = self.policy.current_epoch if r20_epoch is None else r20_epoch
            cur = self.policy.current_epoch if r20_current is None else r20_current
            if self.adapter is not None:
                r20_code = self.adapter.retention_lookup(
                    data=r20_table_bytes,
                    row=r20_row,
                    pct=pct,
                    k=k,
                    epoch=ep,
                    current=cur,
                    revoked=r20_revoked,
                )
            else:
                r20_code = ref.retention_lookup(
                    data=r20_table_bytes,
                    row=r20_row,
                    pct=pct,
                    k=k,
                    epoch=ep,
                    current=cur,
                    revoked=r20_revoked,
                )
            r20_outcome = R20_STATUS_NAMES.get(r20_code, "INVALID")

        elapsed_ns = time.perf_counter_ns() - t0

        if wr["status"] != ref.CRYSTALLIS_OK:
            outcome = "INVALID"
        elif not wr["available"]:
            outcome = "UNAVAILABLE"
        elif wr["qualified"]:
            outcome = "QUALIFIED"
        else:
            outcome = "INSUFFICIENT"

        if r20_outcome is not None:
            outcome = r20_outcome

        details = {
            "withdrawal_retention_status": int(wr["status"]),
            "available": bool(wr.get("available", False)),
            "qualified": bool(wr.get("qualified", False)),
            "net_ns": int(wr.get("net_ns", 0)),
            "worst_removable_ns": int(wr.get("worst_removable_ns", 0)),
            "worst_remaining_ns": int(wr.get("worst_remaining_ns", 0)),
            "max_safe_k": int(wr.get("max_safe_k", -1)),
            "r20_table_code": r20_code,
            "r20_table_outcome": r20_outcome,
        }
        return outcome, details, elapsed_ns

    def _fallback(
        self,
        *,
        specs: Sequence[PartitionBlockSpec],
        in_a_blocks: Sequence[bytes],
        in_b: Optional[bytes],
        reason: str,
        retire_tokens: Sequence[str] = (),
        transfer_ns: int = 0,
        bytes_sent: int = 0,
        bytes_received: int = 0,
        verification_ns: int = 0,
        withdrawal_ns: int = 0,
        withdrawal_retention_outcome: Optional[str] = None,
        withdrawal_retention_details: Optional[Dict[str, Any]] = None,
    ) -> CommunioServeOutcome:
        """Theorem Omega Fallback: local compute, clear memo, preserve seen & banned."""
        self.state.banned_tokens.update(retire_tokens)
        self.state.memo = None
        t0 = time.perf_counter_ns()
        dense = self._compute_local_dense(specs=specs, in_a_blocks=in_a_blocks, in_b=in_b)
        replacement_ns = time.perf_counter_ns() - t0
        meas = CommunioMeasurement(
            transfer_ns=transfer_ns,
            bytes_sent=bytes_sent,
            bytes_received=bytes_received,
            verification_ns=verification_ns,
            replacement_work_ns=replacement_ns,
            withdrawal_ns=withdrawal_ns,
            withdrawal_retention_outcome=withdrawal_retention_outcome,
            withdrawal_retention_details=withdrawal_retention_details,
            money_microusd=None,
        )
        return CommunioServeOutcome(
            route=ROUTE_FALLBACK,
            answer_bytes=dense,
            answer_sha256=_sha256_hex(dense),
            reason=reason,
            sources=(),
            measurement=meas,
        )

    def serve_submit(
        self,
        *,
        specs: Sequence[PartitionBlockSpec],
        offers: Sequence[ExactIntBlock],
        in_a_blocks: Sequence[bytes],
        in_b: Optional[bytes],
        total_rows: int,
        cols: int,
        op_id: int,
        retire_tokens: Sequence[str] = (),
        transfer_ns: int = 0,
        bytes_sent: int = 0,
        bytes_received: int = 0,
    ) -> CommunioServeOutcome:
        """Theorem Omega Submit: verify partition + all offers through Fides."""
        self.state.banned_tokens.update(retire_tokens)

        t_ver0 = time.perf_counter_ns()
        cover_ok, cover_reason = verify_partition_cover(
            specs, total_rows=total_rows, cols=cols, op_id=op_id
        )
        if not cover_ok or len(offers) != len(specs) or len(in_a_blocks) != len(specs):
            ver_ns = time.perf_counter_ns() - t_ver0
            return self._fallback(
                specs=specs,
                in_a_blocks=in_a_blocks,
                in_b=in_b,
                reason=cover_reason if not cover_ok else "OFFER_COUNT_MISMATCH",
                transfer_ns=transfer_ns,
                bytes_sent=bytes_sent,
                bytes_received=bytes_received,
                verification_ns=ver_ns,
            )

        batch_tokens: Set[str] = set()
        assembled: List[bytes] = []
        for spec, offer, block_a in zip(specs, offers, in_a_blocks):
            if offer.idempotency_key in batch_tokens:
                ver_ns = time.perf_counter_ns() - t_ver0
                return self._fallback(
                    specs=specs,
                    in_a_blocks=in_a_blocks,
                    in_b=in_b,
                    reason="DUPLICATE_TOKEN_IN_BATCH",
                    transfer_ns=transfer_ns,
                    bytes_sent=bytes_sent,
                    bytes_received=bytes_received,
                    verification_ns=ver_ns,
                )
            expected_local = self._compute_local_block(
                spec=spec, in_a_block=block_a, in_b=in_b
            )
            ok, reason = self.verify_offer(
                offer,
                expected_spec=spec,
                expected_local_payload=expected_local,
                check_replay=True,
            )
            if not ok:
                ver_ns = time.perf_counter_ns() - t_ver0
                return self._fallback(
                    specs=specs,
                    in_a_blocks=in_a_blocks,
                    in_b=in_b,
                    reason=reason,
                    transfer_ns=transfer_ns,
                    bytes_sent=bytes_sent,
                    bytes_received=bytes_received,
                    verification_ns=ver_ns,
                )
            batch_tokens.add(offer.idempotency_key)
            assembled.append(offer.payload_bytes)

        dense = b"".join(assembled)
        ver_ns = time.perf_counter_ns() - t_ver0

        self.state.seen_tokens.update(batch_tokens)
        self.state.memo = (tuple(offers), dense)

        meas = CommunioMeasurement(
            transfer_ns=transfer_ns,
            bytes_sent=bytes_sent,
            bytes_received=bytes_received,
            verification_ns=ver_ns,
            replacement_work_ns=0,
            withdrawal_ns=0,
            withdrawal_retention_outcome=None,
            money_microusd=None,
        )
        return CommunioServeOutcome(
            route=ROUTE_CHECKED,
            answer_bytes=dense,
            answer_sha256=_sha256_hex(dense),
            reason="CHECKED_OK",
            sources=tuple(offers),
            measurement=meas,
        )

    def serve_warm(
        self,
        *,
        specs: Sequence[PartitionBlockSpec],
        in_a_blocks: Sequence[bytes],
        in_b: Optional[bytes],
        retire_tokens: Sequence[str] = (),
    ) -> CommunioServeOutcome:
        """Theorem Omega Warm: recheck supporting offers under current policy, no second admission."""
        self.state.banned_tokens.update(retire_tokens)
        t_ver0 = time.perf_counter_ns()
        if self.state.memo is None:
            ver_ns = time.perf_counter_ns() - t_ver0
            return self._fallback(
                specs=specs,
                in_a_blocks=in_a_blocks,
                in_b=in_b,
                reason="WARM_MEMO_EMPTY",
                verification_ns=ver_ns,
            )

        cached_offers, cached_dense = self.state.memo
        dead = set(self.state.banned_tokens)
        for offer in cached_offers:
            ok, reason = self._check_usable(offer, dead_tokens=dead)
            if not ok:
                ver_ns = time.perf_counter_ns() - t_ver0
                return self._fallback(
                    specs=specs,
                    in_a_blocks=in_a_blocks,
                    in_b=in_b,
                    reason=f"WARM_RECHECK_FAILED:{reason}",
                    verification_ns=ver_ns,
                )
        ver_ns = time.perf_counter_ns() - t_ver0
        meas = CommunioMeasurement(
            transfer_ns=0,
            bytes_sent=0,
            bytes_received=0,
            verification_ns=ver_ns,
            replacement_work_ns=0,
            withdrawal_ns=0,
            withdrawal_retention_outcome=None,
            money_microusd=None,
        )
        return CommunioServeOutcome(
            route=ROUTE_CACHED,
            answer_bytes=cached_dense,
            answer_sha256=_sha256_hex(cached_dense),
            reason="CACHED_OK",
            sources=cached_offers,
            measurement=meas,
        )

    def serve_withdrawal(
        self,
        *,
        specs: Sequence[PartitionBlockSpec],
        in_a_blocks: Sequence[bytes],
        in_b: Optional[bytes],
        contributions_ns: Sequence[int],
        k: int,
        pct: int,
        reason: str = "PEER_WITHDRAWN_MIDFLIGHT",
        retire_tokens: Sequence[str] = (),
        transfer_ns: int = 0,
        bytes_sent: int = 0,
        bytes_received: int = 0,
        r20_table_bytes: Optional[bytes] = None,
        r20_row: int = 0,
        r20_epoch: Optional[int] = None,
        r20_current: Optional[int] = None,
        r20_revoked: int = 0,
    ) -> CommunioServeOutcome:
        """Handle mid-flight peer withdrawal with independent withdrawal + replacement timing."""
        outcome, details, wd_ns = self.classify_withdrawal_retention(
            contributions_ns=contributions_ns,
            k=k,
            pct=pct,
            r20_table_bytes=r20_table_bytes,
            r20_row=r20_row,
            r20_epoch=r20_epoch,
            r20_current=r20_current,
            r20_revoked=r20_revoked,
        )
        return self._fallback(
            specs=specs,
            in_a_blocks=in_a_blocks,
            in_b=in_b,
            reason=reason,
            retire_tokens=retire_tokens,
            transfer_ns=transfer_ns,
            bytes_sent=bytes_sent,
            bytes_received=bytes_received,
            withdrawal_ns=wd_ns,
            withdrawal_retention_outcome=outcome,
            withdrawal_retention_details=details,
        )


@dataclass(frozen=True)
class PeerBlockResponse:
    """Raw transport response from a participating machine's isolated worker."""

    ok: bool
    withdrawn: bool
    error: str
    block: Optional[ExactIntBlock]
    transfer_ns: int
    bytes_sent: int
    bytes_received: int
    worker_hostname: str = ""
    native_lib_sha256: str = ""
    worker_exec_ns: int = 0


def _encode_worker_request(payload: Dict[str, Any]) -> bytes:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


def _decode_worker_response(raw: bytes) -> Dict[str, Any]:
    if len(raw) < 4:
        raise ValueError("truncated worker response header")
    (frame_len,) = struct.unpack_from("<I", raw, 0)
    if len(raw) < 4 + frame_len:
        raise ValueError("truncated worker response body")
    return json.loads(raw[4 : 4 + frame_len].decode("utf-8"))


class CommunioPeerTransport:
    """Abstract transport to an isolated receiver worker (local sandbox or SSH peer)."""

    peer_machine_id: str = "peer"

    def execute_block(
        self,
        *,
        spec: PartitionBlockSpec,
        task_id: str,
        namespace_hash: int,
        generation: int,
        epoch: int,
        expires_at_epoch: int,
        idempotency_key: str,
        receiver_machine_id: str,
        in_a: bytes,
        in_b: Optional[bytes],
        policy: ReceiverIsolationPolicy,
        fault_mode: str = "FAULT_NONE",
        fault_sleep_s: float = 0.0,
    ) -> PeerBlockResponse:
        raise NotImplementedError


class CommunioLocalSubprocessTransport(CommunioPeerTransport):
    """Runs communio_worker.py in a disposable local sandbox with stripped env & RLIMITs."""

    def __init__(
        self,
        *,
        lib_path: Path,
        peer_machine_id: str = "local-sandbox-peer",
        python_executable: Optional[str] = None,
    ) -> None:
        self.lib_path = Path(lib_path).resolve()
        self.peer_machine_id = peer_machine_id
        self.python_executable = python_executable or sys.executable
        self.worker_path = Path(__file__).resolve().parent / "communio_worker.py"

    def execute_block(
        self,
        *,
        spec: PartitionBlockSpec,
        task_id: str,
        namespace_hash: int,
        generation: int,
        epoch: int,
        expires_at_epoch: int,
        idempotency_key: str,
        receiver_machine_id: str,
        in_a: bytes,
        in_b: Optional[bytes],
        policy: ReceiverIsolationPolicy,
        fault_mode: str = "FAULT_NONE",
        fault_sleep_s: float = 0.0,
    ) -> PeerBlockResponse:
        req = {
            "lib_path": str(self.lib_path),
            "op_id": spec.op_id,
            "rows": spec.span,
            "cols": spec.cols,
            "lane": spec.lane,
            "in_a_b64": base64.b64encode(in_a).decode("ascii"),
            "in_b_b64": base64.b64encode(in_b).decode("ascii") if in_b else "",
            "memory_limit_bytes": policy.memory_limit_bytes,
            "cpu_limit_s": policy.cpu_limit_s,
            "max_payload_bytes": policy.max_payload_bytes,
            "fault_mode": fault_mode,
            "fault_sleep_s": fault_sleep_s,
        }
        wire_in = _encode_worker_request(req)
        clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}

        t0 = time.perf_counter_ns()
        try:
            with tempfile.TemporaryDirectory(prefix="crystallis_peer_cwd_") as tmpdir:
                proc = subprocess.run(
                    [self.python_executable, str(self.worker_path)],
                    input=wire_in,
                    capture_output=True,
                    timeout=policy.wall_timeout_s,
                    cwd=tmpdir,
                    env=clean_env,
                    check=False,
                )
        except subprocess.TimeoutExpired:
            elapsed = time.perf_counter_ns() - t0
            return PeerBlockResponse(
                ok=False,
                withdrawn=True,
                error="PEER_TIMEOUT",
                block=None,
                transfer_ns=elapsed,
                bytes_sent=len(wire_in),
                bytes_received=0,
            )
        elapsed = time.perf_counter_ns() - t0

        if proc.returncode != 0 or not proc.stdout:
            return PeerBlockResponse(
                ok=False,
                withdrawn=True,
                error=f"PEER_PROCESS_FAILED:rc={proc.returncode}",
                block=None,
                transfer_ns=elapsed,
                bytes_sent=len(wire_in),
                bytes_received=len(proc.stdout),
            )

        try:
            resp = _decode_worker_response(proc.stdout)
        except Exception as exc:
            return PeerBlockResponse(
                ok=False,
                withdrawn=False,
                error=f"PEER_MALFORMED_RESPONSE:{exc}",
                block=None,
                transfer_ns=elapsed,
                bytes_sent=len(wire_in),
                bytes_received=len(proc.stdout),
            )

        if not resp.get("ok"):
            return PeerBlockResponse(
                ok=False,
                withdrawn=bool(resp.get("withdrawn", False)),
                error=str(resp.get("error", "PEER_ERROR")),
                block=None,
                transfer_ns=elapsed,
                bytes_sent=len(wire_in),
                bytes_received=len(proc.stdout),
                worker_hostname=str(resp.get("worker_hostname", "")),
                native_lib_sha256=str(resp.get("native_lib_sha256", "")),
            )

        out_bytes = base64.b64decode(resp["out_b64"].encode("ascii"))
        block = ExactIntBlock(
            protocol_version=COMMUNIO_PROTOCOL_VERSION,
            abi_version=int(resp.get("abi_version", CRYSTALLIS_ABI_VERSION)),
            op_id=spec.op_id,
            task_id=task_id,
            namespace_hash=namespace_hash,
            generation=generation,
            epoch=epoch,
            expires_at_epoch=expires_at_epoch,
            lo=spec.lo,
            span=spec.span,
            cols=spec.cols,
            lane=spec.lane,
            idempotency_key=idempotency_key,
            sender_machine_id=self.peer_machine_id,
            receiver_machine_id=receiver_machine_id,
            payload_bytes=out_bytes,
            native_lib_sha256=str(resp.get("native_lib_sha256", "")),
        ).with_computed_digest()

        return PeerBlockResponse(
            ok=True,
            withdrawn=False,
            error="",
            block=block,
            transfer_ns=elapsed,
            bytes_sent=len(wire_in),
            bytes_received=len(proc.stdout),
            worker_hostname=str(resp.get("worker_hostname", "")),
            native_lib_sha256=str(resp.get("native_lib_sha256", "")),
            worker_exec_ns=int(resp.get("worker_exec_ns", 0)),
        )


class CommunioSshPeerTransport(CommunioPeerTransport):
    """Live cross-machine SSH stdio transport (Valinor/Lenovo <-> Acer over Tailscale)."""

    def __init__(
        self,
        *,
        ssh_target: str = "byron@100.100.171.61",
        peer_machine_id: str = "acer",
        remote_dir: str = "~/crystallis-communio-acer",
        connect_timeout_s: int = 15,
    ) -> None:
        self.ssh_target = ssh_target
        self.peer_machine_id = peer_machine_id
        self.remote_dir = remote_dir
        self.connect_timeout_s = connect_timeout_s
        self._native_dir = Path(__file__).resolve().parent / "native"
        self._worker_path = Path(__file__).resolve().parent / "communio_worker.py"

    def _ssh_base_cmd(self) -> List[str]:
        return [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={self.connect_timeout_s}",
            "-o",
            "ServerAliveInterval=15",
            self.ssh_target,
        ]

    def preflight(self) -> Dict[str, Any]:
        """Check SSH reachability and detect Tailscale SSH check prompts cleanly."""
        proc = subprocess.run(
            self._ssh_base_cmd() + ["hostname && uname -m && gcc --version | head -n1 && python3 --version"],
            capture_output=True,
            text=True,
            timeout=self.connect_timeout_s + 10,
            check=False,
        )
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if "Tailscale SSH requires an additional check" in combined:
            url = ""
            for token in combined.split():
                if token.startswith("https://login.tailscale.com/"):
                    url = token.strip()
                    break
            return {
                "status": "PEER_AUTH_REQUIRED",
                "ssh_target": self.ssh_target,
                "auth_url": url,
                "returncode": proc.returncode,
            }
        if proc.returncode != 0:
            return {
                "status": "PEER_UNREACHABLE",
                "ssh_target": self.ssh_target,
                "returncode": proc.returncode,
                "stderr": (proc.stderr or "").strip()[:400],
            }
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        return {
            "status": "PEER_READY",
            "ssh_target": self.ssh_target,
            "hostname": lines[0] if len(lines) > 0 else "",
            "arch": lines[1] if len(lines) > 1 else "",
            "gcc": lines[2] if len(lines) > 2 else "",
            "python": lines[3] if len(lines) > 3 else "",
        }

    def deploy_and_build_native(self) -> Dict[str, Any]:
        """Sync C11 native sources + worker to remote_dir and compile natively with gcc -Werror."""
        abi_h = (self._native_dir / "crystallis_abi.h").read_bytes()
        lib_c = (self._native_dir / "libcrystallis.c").read_bytes()
        worker_py = self._worker_path.read_bytes()

        payload = json.dumps(
            {
                "crystallis_abi.h": base64.b64encode(abi_h).decode("ascii"),
                "libcrystallis.c": base64.b64encode(lib_c).decode("ascii"),
                "communio_worker.py": base64.b64encode(worker_py).decode("ascii"),
            }
        ).encode("utf-8")

        bootstrap_py = (
            "import base64,ctypes,hashlib,json,os,platform,socket,subprocess,sys;"
            "from pathlib import Path;"
            "rdir=Path(sys.argv[1]).expanduser();rdir.mkdir(parents=True,exist_ok=True);"
            "data=json.loads(sys.stdin.read());"
            "[ (rdir/k).write_bytes(base64.b64decode(v.encode('ascii'))) for k,v in data.items() ];"
            "subprocess.check_call(['nice','-n19','ionice','-c3','gcc','-O2','-std=c11','-Wall','-Wextra','-Werror','-fPIC','-shared',str(rdir/'libcrystallis.c'),'-o',str(rdir/'libcrystallis.so')]);"
            "lib=ctypes.CDLL(str(rdir/'libcrystallis.so'));lib.crystallis_abi_version.restype=ctypes.c_uint32;"
            "sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest();"
            "gcc_v=subprocess.check_output(['gcc','--version'],text=True).splitlines()[0];"
            "cpu=next((l.split(':',1)[1].strip() for l in Path('/proc/cpuinfo').read_text().splitlines() if l.startswith('model name')),'');"
            "commons_roots=[str(p) for p in [Path('~/borg-commons').expanduser(),Path('~/beast-commons-node').expanduser()] if p.exists()];"
            "print(json.dumps({'hostname':socket.gethostname(),'platform':platform.platform(),'machine':platform.machine(),'cpu_model':cpu,'cpu_count':os.cpu_count(),'gcc_version':gcc_v,'python_version':platform.python_version(),'remote_dir':str(rdir),'abi_version':int(lib.crystallis_abi_version()),'crystallis_abi_h_sha256':sha(rdir/'crystallis_abi.h'),'libcrystallis_c_sha256':sha(rdir/'libcrystallis.c'),'libcrystallis_so_sha256':sha(rdir/'libcrystallis.so'),'communio_worker_sha256':sha(rdir/'communio_worker.py'),'existing_commons_roots':commons_roots}))"
        )
        proc = subprocess.run(
            self._ssh_base_cmd() + [f"python3 -c {shlex.quote(bootstrap_py)} {shlex.quote(self.remote_dir)}"],
            input=payload,
            capture_output=True,
            timeout=90,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Acer deploy_and_build_native failed (rc={proc.returncode}): {proc.stderr.decode('utf-8', 'replace')}"
            )
        return json.loads(proc.stdout.decode("utf-8").strip())

    def execute_block(
        self,
        *,
        spec: PartitionBlockSpec,
        task_id: str,
        namespace_hash: int,
        generation: int,
        epoch: int,
        expires_at_epoch: int,
        idempotency_key: str,
        receiver_machine_id: str,
        in_a: bytes,
        in_b: Optional[bytes],
        policy: ReceiverIsolationPolicy,
        fault_mode: str = "FAULT_NONE",
        fault_sleep_s: float = 0.0,
    ) -> PeerBlockResponse:
        req = {
            "lib_path": "libcrystallis.so",
            "op_id": spec.op_id,
            "rows": spec.span,
            "cols": spec.cols,
            "lane": spec.lane,
            "in_a_b64": base64.b64encode(in_a).decode("ascii"),
            "in_b_b64": base64.b64encode(in_b).decode("ascii") if in_b else "",
            "memory_limit_bytes": policy.memory_limit_bytes,
            "cpu_limit_s": policy.cpu_limit_s,
            "max_payload_bytes": policy.max_payload_bytes,
            "fault_mode": fault_mode,
            "fault_sleep_s": fault_sleep_s,
        }
        wire_in = _encode_worker_request(req)

        remote_cmd = (
            f"cd {self.remote_dir} && "
            f"nice -n19 ionice -c3 python3 communio_worker.py"
        )
        t0 = time.perf_counter_ns()
        try:
            proc = subprocess.run(
                self._ssh_base_cmd() + [remote_cmd],
                input=wire_in,
                capture_output=True,
                timeout=policy.wall_timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            elapsed = time.perf_counter_ns() - t0
            return PeerBlockResponse(
                ok=False,
                withdrawn=True,
                error="PEER_TIMEOUT",
                block=None,
                transfer_ns=elapsed,
                bytes_sent=len(wire_in),
                bytes_received=0,
            )
        elapsed = time.perf_counter_ns() - t0

        if proc.returncode != 0 or not proc.stdout:
            return PeerBlockResponse(
                ok=False,
                withdrawn=True,
                error=f"PEER_SSH_PROCESS_FAILED:rc={proc.returncode}",
                block=None,
                transfer_ns=elapsed,
                bytes_sent=len(wire_in),
                bytes_received=len(proc.stdout),
            )

        try:
            resp = _decode_worker_response(proc.stdout)
        except Exception as exc:
            return PeerBlockResponse(
                ok=False,
                withdrawn=False,
                error=f"PEER_MALFORMED_RESPONSE:{exc}",
                block=None,
                transfer_ns=elapsed,
                bytes_sent=len(wire_in),
                bytes_received=len(proc.stdout),
            )

        if not resp.get("ok"):
            return PeerBlockResponse(
                ok=False,
                withdrawn=bool(resp.get("withdrawn", False)),
                error=str(resp.get("error", "PEER_ERROR")),
                block=None,
                transfer_ns=elapsed,
                bytes_sent=len(wire_in),
                bytes_received=len(proc.stdout),
                worker_hostname=str(resp.get("worker_hostname", "")),
                native_lib_sha256=str(resp.get("native_lib_sha256", "")),
            )

        out_bytes = base64.b64decode(resp["out_b64"].encode("ascii"))
        block = ExactIntBlock(
            protocol_version=COMMUNIO_PROTOCOL_VERSION,
            abi_version=int(resp.get("abi_version", CRYSTALLIS_ABI_VERSION)),
            op_id=spec.op_id,
            task_id=task_id,
            namespace_hash=namespace_hash,
            generation=generation,
            epoch=epoch,
            expires_at_epoch=expires_at_epoch,
            lo=spec.lo,
            span=spec.span,
            cols=spec.cols,
            lane=spec.lane,
            idempotency_key=idempotency_key,
            sender_machine_id=self.peer_machine_id,
            receiver_machine_id=receiver_machine_id,
            payload_bytes=out_bytes,
            native_lib_sha256=str(resp.get("native_lib_sha256", "")),
        ).with_computed_digest()

        return PeerBlockResponse(
            ok=True,
            withdrawn=False,
            error="",
            block=block,
            transfer_ns=elapsed,
            bytes_sent=len(wire_in),
            bytes_received=len(proc.stdout),
            worker_hostname=str(resp.get("worker_hostname", "")),
            native_lib_sha256=str(resp.get("native_lib_sha256", "")),
            worker_exec_ns=int(resp.get("worker_exec_ns", 0)),
        )


def _deterministic_int64_matrix(rows: int, cols: int, seed: int) -> Tuple[bytes, bytes]:
    """Generate deterministic int64 matrix A (rows x cols) and vector B (cols)."""
    a_vals = [((r * 131 + c * 17 + seed * 31) % 2001) - 1000 for r in range(rows) for c in range(cols)]
    b_vals = [((c * 29 + seed * 13) % 101) - 50 for c in range(cols)]
    return struct.pack(f"<{rows * cols}q", *a_vals), struct.pack(f"<{cols}q", *b_vals)


def _build_r20_synthetic_table() -> bytes:
    """Build a valid 4,200-byte R20 retention table with distinct outcomes for verification."""
    table = bytearray(ref.R20_TABLE_BYTES)
    table[0 * 100 + 49] = 4  # pct=50 -> max_safe_k=3 (encoded as 4)
    table[0 * 100 + 89] = 0  # pct=90 -> UNAVAILABLE
    return bytes(table)


def _detect_local_commons_roots() -> List[str]:
    candidates = [Path("~/borg-commons").expanduser(), Path("~/beast-commons-node").expanduser()]
    return [str(p) for p in candidates if p.exists()]


def run_communio_qualification(
    *,
    peer_transport: CommunioPeerTransport,
    local_adapter: CrystallisNativeAdapter,
    peer_info: Dict[str, Any],
    peer_mode: str,
    trials: int = 8,
    total_rows: int = 2048,
    cols: int = 32,
) -> Dict[str, Any]:
    """Run full COMMUNIO qualification: exact integer blocks, isolation, withdrawal, 4-phase timing."""
    local_hostname = socket.gethostname()
    local_lib_sha = file_sha256(local_adapter.library_path)
    peer_id = peer_transport.peer_machine_id
    enabled_env = {"CRYSTALLIS_COMMUNIO_ENABLED": "1"}
    disabled_env = {"CRYSTALLIS_COMMUNIO_ENABLED": "0"}

    # Engineering Review 2,048-row partition: [0,768) Valinor/Lenovo, [768,1280) Acer, [1280,2048) Valinor/Lenovo
    r1 = min(768, total_rows // 3)
    r2 = min(512, total_rows // 4)
    r3 = total_rows - r1 - r2
    specs = [
        PartitionBlockSpec(lo=0, span=r1, cols=cols, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="lenovo"),
        PartitionBlockSpec(lo=r1, span=r2, cols=cols, op_id=ref.OP_INT64_DOT_BLOCK, machine_id=peer_id),
        PartitionBlockSpec(lo=r1 + r2, span=r3, cols=cols, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="lenovo"),
    ]
    cover_ok, cover_reason = verify_partition_cover(
        specs, total_rows=total_rows, cols=cols, op_id=ref.OP_INT64_DOT_BLOCK
    )
    assert cover_ok, f"invalid partition cover: {cover_reason}"

    policy = ReceiverIsolationPolicy(
        machine_id="lenovo",
        task_id="communio-int64-dense-2048",
        namespace_hash=0xC0A11E01,
        current_generation=10,
        current_epoch=100,
        authenticated_senders=frozenset({"lenovo", peer_id}),
        authorized_senders=frozenset({"lenovo", peer_id}),
        wall_timeout_s=20.0,
    )
    receiver = CommunioReceiver(policy, adapter=local_adapter, env=enabled_env)

    # 1. Paired exact-integer block trials across Valinor (Lenovo) <-> Peer (Acer)
    paired_trials: List[Dict[str, Any]] = []
    exact_matches = 0
    for trial_idx in range(trials):
        a_full, b_vec = _deterministic_int64_matrix(total_rows, cols, seed=trial_idx + 1)
        row_stride = cols * 8
        a_blocks = [a_full[s.lo * row_stride : s.hi * row_stride] for s in specs]

        local_block_0 = local_adapter.evaluate(
            op_id=ref.OP_INT64_DOT_BLOCK,
            rows=specs[0].span,
            cols=cols,
            in_a=a_blocks[0],
            in_b=b_vec,
        )
        local_block_2 = local_adapter.evaluate(
            op_id=ref.OP_INT64_DOT_BLOCK,
            rows=specs[2].span,
            cols=cols,
            in_a=a_blocks[2],
            in_b=b_vec,
        )
        peer_resp = peer_transport.execute_block(
            spec=specs[1],
            task_id=policy.task_id,
            namespace_hash=policy.namespace_hash,
            generation=policy.current_generation,
            epoch=policy.current_epoch,
            expires_at_epoch=policy.current_epoch + 50,
            idempotency_key=f"tok-t{trial_idx}-b1",
            receiver_machine_id="lenovo",
            in_a=a_blocks[1],
            in_b=b_vec,
            policy=policy,
        )
        assert peer_resp.ok and peer_resp.block is not None, f"peer trial {trial_idx} failed: {peer_resp.error}"

        wire_bytes = peer_resp.block.to_wire_bytes()
        decoded_peer_block = ExactIntBlock.from_wire_bytes(wire_bytes, max_payload_bytes=policy.max_payload_bytes)

        offer_0 = ExactIntBlock(
            protocol_version=COMMUNIO_PROTOCOL_VERSION,
            abi_version=CRYSTALLIS_ABI_VERSION,
            op_id=ref.OP_INT64_DOT_BLOCK,
            task_id=policy.task_id,
            namespace_hash=policy.namespace_hash,
            generation=policy.current_generation,
            epoch=policy.current_epoch,
            expires_at_epoch=policy.current_epoch + 50,
            lo=specs[0].lo,
            span=specs[0].span,
            cols=cols,
            lane=0,
            idempotency_key=f"tok-t{trial_idx}-b0",
            sender_machine_id="lenovo",
            receiver_machine_id="lenovo",
            payload_bytes=bytes(local_block_0["out_bytes"]),
            native_lib_sha256=local_lib_sha,
        ).with_computed_digest()

        offer_2 = ExactIntBlock(
            protocol_version=COMMUNIO_PROTOCOL_VERSION,
            abi_version=CRYSTALLIS_ABI_VERSION,
            op_id=ref.OP_INT64_DOT_BLOCK,
            task_id=policy.task_id,
            namespace_hash=policy.namespace_hash,
            generation=policy.current_generation,
            epoch=policy.current_epoch,
            expires_at_epoch=policy.current_epoch + 50,
            lo=specs[2].lo,
            span=specs[2].span,
            cols=cols,
            lane=0,
            idempotency_key=f"tok-t{trial_idx}-b2",
            sender_machine_id="lenovo",
            receiver_machine_id="lenovo",
            payload_bytes=bytes(local_block_2["out_bytes"]),
            native_lib_sha256=local_lib_sha,
        ).with_computed_digest()

        submit_res = receiver.serve_submit(
            specs=specs,
            offers=[offer_0, decoded_peer_block, offer_2],
            in_a_blocks=a_blocks,
            in_b=b_vec,
            total_rows=total_rows,
            cols=cols,
            op_id=ref.OP_INT64_DOT_BLOCK,
            transfer_ns=peer_resp.transfer_ns,
            bytes_sent=peer_resp.bytes_sent,
            bytes_received=peer_resp.bytes_received,
        )
        ref_full = ref.evaluate(
            op_id=ref.OP_INT64_DOT_BLOCK,
            rows=total_rows,
            cols=cols,
            in_a=a_full,
            in_b=b_vec,
        )
        bit_exact = (submit_res.route == ROUTE_CHECKED) and (submit_res.answer_bytes == bytes(ref_full["out_bytes"]))
        if bit_exact:
            exact_matches += 1

        seen_before_warm = len(receiver.state.seen_tokens)
        warm_res = receiver.serve_warm(specs=specs, in_a_blocks=a_blocks, in_b=b_vec)
        warm_ok = (
            warm_res.route == ROUTE_CACHED
            and warm_res.answer_bytes == submit_res.answer_bytes
            and len(receiver.state.seen_tokens) == seen_before_warm
        )
        assert warm_ok, f"warm read failed on trial {trial_idx}: {warm_res.reason}"

        paired_trials.append(
            {
                "trial": trial_idx,
                "route": submit_res.route,
                "warm_route": warm_res.route,
                "bit_exact_match": bit_exact,
                "peer_worker_hostname": peer_resp.worker_hostname,
                "peer_native_lib_sha256": peer_resp.native_lib_sha256,
                "peer_worker_exec_ns": peer_resp.worker_exec_ns,
                "measurement": submit_res.measurement.to_dict(),
                "warm_verification_ns": warm_res.measurement.verification_ns,
            }
        )

    # 2. Byte-lane projection cross-machine parity check
    bl_rows = 4096
    bl_in_a = bytes([(i * 37 + 11) & 0xFF for i in range(bl_rows)])
    bl_spec = PartitionBlockSpec(
        lo=0, span=bl_rows, cols=1, op_id=ref.OP_BYTE_LANE_PROJECT, machine_id=peer_id, lane=3
    )
    bl_peer = peer_transport.execute_block(
        spec=bl_spec,
        task_id="communio-byte-lane-4096",
        namespace_hash=0xC0A11E02,
        generation=10,
        epoch=100,
        expires_at_epoch=150,
        idempotency_key="tok-bl-0",
        receiver_machine_id="lenovo",
        in_a=bl_in_a,
        in_b=None,
        policy=policy,
    )
    bl_ref = ref.evaluate(op_id=ref.OP_BYTE_LANE_PROJECT, rows=bl_rows, lane=3, in_a=bl_in_a)
    bl_match = bool(bl_peer.ok and bl_peer.block and bl_peer.block.payload_bytes == bytes(bl_ref["out_bytes"]))

    # 3. Receiver isolation negative controls
    a_neg, b_neg = _deterministic_int64_matrix(total_rows, cols, seed=999)
    row_stride = cols * 8
    a_neg_blocks = [a_neg[s.lo * row_stride : s.hi * row_stride] for s in specs]
    ref_neg_full = bytes(
        ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=total_rows, cols=cols, in_a=a_neg, in_b=b_neg)["out_bytes"]
    )
    neg_controls: Dict[str, Any] = {}

    off_receiver = CommunioReceiver(policy, adapter=local_adapter, env=disabled_env)
    off_out = off_receiver.serve_submit(
        specs=specs,
        offers=[
            ExactIntBlock(
                protocol_version=COMMUNIO_PROTOCOL_VERSION,
                abi_version=CRYSTALLIS_ABI_VERSION,
                op_id=ref.OP_INT64_DOT_BLOCK,
                task_id=policy.task_id,
                namespace_hash=policy.namespace_hash,
                generation=policy.current_generation,
                epoch=policy.current_epoch,
                expires_at_epoch=policy.current_epoch + 50,
                lo=s.lo,
                span=s.span,
                cols=cols,
                lane=0,
                idempotency_key=f"tok-off-{i}",
                sender_machine_id="lenovo",
                receiver_machine_id="lenovo",
                payload_bytes=bytes(
                    ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=s.span, cols=cols, in_a=ab, in_b=b_neg)["out_bytes"]
                ),
            ).with_computed_digest()
            for i, (s, ab) in enumerate(zip(specs, a_neg_blocks))
        ],
        in_a_blocks=a_neg_blocks,
        in_b=b_neg,
        total_rows=total_rows,
        cols=cols,
        op_id=ref.OP_INT64_DOT_BLOCK,
    )
    neg_controls["default_flag_off"] = {
        "passed": off_out.route == ROUTE_FALLBACK and off_out.reason == "COMMUNIO_FLAG_OFF" and off_out.answer_bytes == ref_neg_full,
        "route": off_out.route,
        "reason": off_out.reason,
        "replacement_work_ns": off_out.measurement.replacement_work_ns,
    }

    tamper_resp = peer_transport.execute_block(
        spec=specs[1],
        task_id=policy.task_id,
        namespace_hash=policy.namespace_hash,
        generation=policy.current_generation,
        epoch=policy.current_epoch,
        expires_at_epoch=policy.current_epoch + 50,
        idempotency_key="tok-neg-tamper",
        receiver_machine_id="lenovo",
        in_a=a_neg_blocks[1],
        in_b=b_neg,
        policy=policy,
        fault_mode="FAULT_TAMPER_PAYLOAD",
    )
    assert tamper_resp.ok and tamper_resp.block is not None
    expected_b1 = bytes(
        ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=specs[1].span, cols=cols, in_a=a_neg_blocks[1], in_b=b_neg)["out_bytes"]
    )
    tamper_ok, tamper_reason = receiver.verify_offer(
        tamper_resp.block, expected_spec=specs[1], expected_local_payload=expected_b1
    )
    neg_controls["authentic_wrong_payload"] = {
        "passed": (not tamper_ok) and tamper_reason == "AUTHENTIC_WRONG_PAYLOAD",
        "reason": tamper_reason,
    }

    bad_abi_resp = peer_transport.execute_block(
        spec=specs[1],
        task_id=policy.task_id,
        namespace_hash=policy.namespace_hash,
        generation=policy.current_generation,
        epoch=policy.current_epoch,
        expires_at_epoch=policy.current_epoch + 50,
        idempotency_key="tok-neg-abi",
        receiver_machine_id="lenovo",
        in_a=a_neg_blocks[1],
        in_b=b_neg,
        policy=policy,
        fault_mode="FAULT_BAD_ABI",
    )
    assert bad_abi_resp.ok and bad_abi_resp.block is not None
    abi_ok, abi_reason = receiver.verify_offer(
        bad_abi_resp.block, expected_spec=specs[1], expected_local_payload=expected_b1
    )
    neg_controls["bad_abi_version"] = {
        "passed": (not abi_ok) and abi_reason == "ABI_VERSION_MISMATCH",
        "reason": abi_reason,
    }

    disallowed_resp = peer_transport.execute_block(
        spec=specs[1],
        task_id=policy.task_id,
        namespace_hash=policy.namespace_hash,
        generation=policy.current_generation,
        epoch=policy.current_epoch,
        expires_at_epoch=policy.current_epoch + 50,
        idempotency_key="tok-neg-disallowed",
        receiver_machine_id="lenovo",
        in_a=a_neg_blocks[1],
        in_b=b_neg,
        policy=policy,
        fault_mode="FAULT_DISALLOWED_OP",
    )
    neg_controls["disallowed_kernel"] = {
        "passed": (not disallowed_resp.ok) and disallowed_resp.error == "OP_NOT_ALLOWLISTED",
        "error": disallowed_resp.error,
    }

    seen_before_crash = set(receiver.state.seen_tokens)
    crash_resp = peer_transport.execute_block(
        spec=specs[1],
        task_id=policy.task_id,
        namespace_hash=policy.namespace_hash,
        generation=policy.current_generation,
        epoch=policy.current_epoch,
        expires_at_epoch=policy.current_epoch + 50,
        idempotency_key="tok-neg-crash",
        receiver_machine_id="lenovo",
        in_a=a_neg_blocks[1],
        in_b=b_neg,
        policy=policy,
        fault_mode="FAULT_CRASH_SIGKILL",
    )
    crash_fb = receiver.serve_withdrawal(
        specs=specs,
        in_a_blocks=a_neg_blocks,
        in_b=b_neg,
        contributions_ns=[500_000, 400_000, 350_000],
        k=1,
        pct=50,
        reason=crash_resp.error,
        transfer_ns=crash_resp.transfer_ns,
        bytes_sent=crash_resp.bytes_sent,
        bytes_received=crash_resp.bytes_received,
    )
    neg_controls["peer_crash_sigkill_fallback"] = {
        "passed": (
            (not crash_resp.ok)
            and crash_fb.route == ROUTE_FALLBACK
            and crash_fb.answer_bytes == ref_neg_full
            and receiver.state.seen_tokens == seen_before_crash
            and receiver.state.memo is None
        ),
        "peer_error": crash_resp.error,
        "route": crash_fb.route,
        "replacement_work_ns": crash_fb.measurement.replacement_work_ns,
    }

    short_policy = ReceiverIsolationPolicy(
        machine_id=policy.machine_id,
        task_id=policy.task_id,
        namespace_hash=policy.namespace_hash,
        current_generation=policy.current_generation,
        current_epoch=policy.current_epoch,
        authenticated_senders=policy.authenticated_senders,
        authorized_senders=policy.authorized_senders,
        wall_timeout_s=1.0,
    )
    timeout_resp = peer_transport.execute_block(
        spec=specs[1],
        task_id=policy.task_id,
        namespace_hash=policy.namespace_hash,
        generation=policy.current_generation,
        epoch=policy.current_epoch,
        expires_at_epoch=policy.current_epoch + 50,
        idempotency_key="tok-neg-timeout",
        receiver_machine_id="lenovo",
        in_a=a_neg_blocks[1],
        in_b=b_neg,
        policy=short_policy,
        fault_mode="FAULT_TIMEOUT_SLEEP",
        fault_sleep_s=3.0,
    )
    neg_controls["peer_timeout_fallback"] = {
        "passed": (not timeout_resp.ok) and timeout_resp.error == "PEER_TIMEOUT" and timeout_resp.withdrawn,
        "error": timeout_resp.error,
        "transfer_ns": timeout_resp.transfer_ns,
    }

    # 4. Mid-flight peer withdrawal + independent 4-phase measurement + R20 retention outcomes
    wd_resp = peer_transport.execute_block(
        spec=specs[1],
        task_id=policy.task_id,
        namespace_hash=policy.namespace_hash,
        generation=policy.current_generation,
        epoch=policy.current_epoch,
        expires_at_epoch=policy.current_epoch + 50,
        idempotency_key="tok-wd-live",
        receiver_machine_id="lenovo",
        in_a=a_neg_blocks[1],
        in_b=b_neg,
        policy=policy,
        fault_mode="FAULT_WITHDRAW_MIDFLIGHT",
    )
    r20_table = _build_r20_synthetic_table()
    wd_qualified = receiver.serve_withdrawal(
        specs=specs,
        in_a_blocks=a_neg_blocks,
        in_b=b_neg,
        contributions_ns=[600_000, 500_000, 400_000],
        k=1,
        pct=50,
        reason=wd_resp.error,
        retire_tokens=["tok-t0-b1"],
        transfer_ns=wd_resp.transfer_ns,
        bytes_sent=wd_resp.bytes_sent,
        bytes_received=wd_resp.bytes_received,
        r20_table_bytes=r20_table,
        r20_row=0,
    )
    wd_insufficient = receiver.serve_withdrawal(
        specs=specs,
        in_a_blocks=a_neg_blocks,
        in_b=b_neg,
        contributions_ns=[600_000, 500_000, 400_000],
        k=5,
        pct=50,
        reason="WITHDRAWAL_BUDGET_EXCEEDED",
        r20_table_bytes=r20_table,
        r20_row=0,
    )
    wd_unavailable = receiver.serve_withdrawal(
        specs=specs,
        in_a_blocks=a_neg_blocks,
        in_b=b_neg,
        contributions_ns=[-100_000, -50_000],
        k=1,
        pct=90,
        reason="WITHDRAWAL_NO_POSITIVE_ADVANTAGE",
        r20_table_bytes=r20_table,
        r20_row=0,
    )
    wd_invalid = receiver.serve_withdrawal(
        specs=specs,
        in_a_blocks=a_neg_blocks,
        in_b=b_neg,
        contributions_ns=[600_000, 500_000],
        k=1,
        pct=50,
        reason="WITHDRAWAL_REVOKED_TABLE",
        r20_table_bytes=r20_table,
        r20_row=0,
        r20_revoked=1,
    )

    withdrawal_summary = {
        "midflight_peer_withdrawn": wd_resp.withdrawn and wd_resp.error == "PEER_WITHDRAWN_MIDFLIGHT",
        "qualified": {
            "outcome": wd_qualified.measurement.withdrawal_retention_outcome,
            "route": wd_qualified.route,
            "answer_exact": wd_qualified.answer_bytes == ref_neg_full,
            "measurement": wd_qualified.measurement.to_dict(),
        },
        "insufficient": {
            "outcome": wd_insufficient.measurement.withdrawal_retention_outcome,
            "measurement": wd_insufficient.measurement.to_dict(),
        },
        "unavailable": {
            "outcome": wd_unavailable.measurement.withdrawal_retention_outcome,
            "measurement": wd_unavailable.measurement.to_dict(),
        },
        "invalid": {
            "outcome": wd_invalid.measurement.withdrawal_retention_outcome,
            "measurement": wd_invalid.measurement.to_dict(),
        },
    }

    transfer_ns_list = [t["measurement"]["transfer_ns"] for t in paired_trials]
    verify_ns_list = [t["measurement"]["verification_ns"] for t in paired_trials]
    replacement_ns_list = [
        neg_controls["default_flag_off"]["replacement_work_ns"],
        neg_controls["peer_crash_sigkill_fallback"]["replacement_work_ns"],
        wd_qualified.measurement.replacement_work_ns,
    ]
    withdrawal_ns_list = [
        wd_qualified.measurement.withdrawal_ns,
        wd_insufficient.measurement.withdrawal_ns,
        wd_unavailable.measurement.withdrawal_ns,
        wd_invalid.measurement.withdrawal_ns,
    ]

    all_neg_passed = all(v["passed"] for v in neg_controls.values())
    all_wd_passed = (
        withdrawal_summary["midflight_peer_withdrawn"]
        and withdrawal_summary["qualified"]["outcome"] == "QUALIFIED"
        and withdrawal_summary["qualified"]["answer_exact"]
        and withdrawal_summary["insufficient"]["outcome"] == "INSUFFICIENT"
        and withdrawal_summary["unavailable"]["outcome"] == "UNAVAILABLE"
        and withdrawal_summary["invalid"]["outcome"] == "INVALID"
    )
    overall_pass = (
        exact_matches == trials
        and bl_match
        and all_neg_passed
        and all_wd_passed
    )

    local_commons = _detect_local_commons_roots()
    peer_commons = list(peer_info.get("existing_commons_roots", []))

    return {
        "schema_version": "crystallis_communio_dossier_v1",
        "generated_at_utc": _utcnow_iso(),
        "default_communio_flag": DEFAULT_COMMUNIO_FLAG,
        "production_authority": COMMUNIO_PRODUCTION_AUTHORITY,
        "peer_mode": peer_mode,
        "overall_status": (
            "COMMUNIO_QUALIFIED_AWAITING_EXPLICIT_RELEASE"
            if overall_pass
            else "COMMUNIO_FAILED"
        ),
        "commons_federation_context": {
            "valinor_acer_federated_in_commons": bool(local_commons and peer_commons) or peer_mode == "live_acer_ssh",
            "local_commons_roots_observed_readonly": local_commons,
            "peer_commons_roots_observed_readonly": peer_commons,
            "live_commons_state_modified": False,
        },
        "local_machine": {
            "role": "receiver_and_coordinator",
            "hostname": local_hostname,
            "platform": platform.platform(),
            "machine": platform.machine(),
            "abi_version": CRYSTALLIS_ABI_VERSION,
            "libcrystallis_so_sha256": local_lib_sha,
        },
        "peer_machine": peer_info,
        "partition_spec": {
            "total_rows": total_rows,
            "cols": cols,
            "blocks": [
                {"lo": s.lo, "span": s.span, "machine_id": s.machine_id, "op_id": s.op_id}
                for s in specs
            ],
        },
        "exact_integer_block_parity": {
            "trials": trials,
            "exact_matches": exact_matches,
            "mismatches": trials - exact_matches,
            "byte_lane_4096_match": bl_match,
        },
        "independent_measurements_summary": {
            "transfer_ns_median": sorted(transfer_ns_list)[len(transfer_ns_list) // 2],
            "transfer_ns_min": min(transfer_ns_list),
            "transfer_ns_max": max(transfer_ns_list),
            "verification_ns_median": sorted(verify_ns_list)[len(verify_ns_list) // 2],
            "verification_ns_min": min(verify_ns_list),
            "verification_ns_max": max(verify_ns_list),
            "replacement_work_ns_median": sorted(replacement_ns_list)[len(replacement_ns_list) // 2],
            "withdrawal_ns_median": sorted(withdrawal_ns_list)[len(withdrawal_ns_list) // 2],
            "bytes_sent_per_trial": paired_trials[0]["measurement"]["bytes_sent"],
            "bytes_received_per_trial": paired_trials[0]["measurement"]["bytes_received"],
            "money_microusd": None,
        },
        "receiver_isolation_negative_controls": neg_controls,
        "withdrawal_and_retention": withdrawal_summary,
        "paired_trials": paired_trials,
    }


def generate_communio_dossier(
    *,
    output_dir: Path,
    git_commit: str,
    peer_transport: CommunioPeerTransport,
    local_adapter: Optional[CrystallisNativeAdapter] = None,
    peer_info: Optional[Dict[str, Any]] = None,
    peer_mode: str = "live_acer_ssh",
    trials: int = 8,
    total_rows: int = 2048,
    cols: int = 32,
) -> Dict[str, Any]:
    """Run COMMUNIO qualification and seal COMMUNIO_ACER_DOSSIER.json + SHA256SUMS."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    adapter = local_adapter or CrystallisNativeAdapter(build_native_library())

    dossier = run_communio_qualification(
        peer_transport=peer_transport,
        local_adapter=adapter,
        peer_info=peer_info or {"peer_machine_id": peer_transport.peer_machine_id},
        peer_mode=peer_mode,
        trials=trials,
        total_rows=total_rows,
        cols=cols,
    )
    dossier["git_commit"] = git_commit

    dossier_path = output_dir / "COMMUNIO_ACER_DOSSIER.json"
    dossier_bytes = (json.dumps(dossier, indent=2, sort_keys=True) + "\n").encode("utf-8")
    dossier_path.write_bytes(dossier_bytes)

    sums_path = output_dir / "SHA256SUMS"
    sums_path.write_text(f"{_sha256_hex(dossier_bytes)}  COMMUNIO_ACER_DOSSIER.json\n", encoding="utf-8")
    return dossier
