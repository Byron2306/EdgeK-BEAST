"""Comprehensive tests for Stage COMMUNIO (receiver isolation, exact integer blocks, withdrawal)."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import pytest

from app.kernel.crystallis import (
    COMMUNIO_ALLOWLIST,
    COMMUNIO_PRODUCTION_AUTHORITY,
    COMMUNIO_PROTOCOL_VERSION,
    CRYSTALLIS_ABI_VERSION,
    DEFAULT_COMMUNIO_FLAG,
    ROUTE_CACHED,
    ROUTE_CHECKED,
    ROUTE_FALLBACK,
    CommunioLocalSubprocessTransport,
    CommunioReceiver,
    CrystallisNativeAdapter,
    ExactIntBlock,
    PartitionBlockSpec,
    ReceiverIsolationPolicy,
    build_native_library,
    generate_communio_dossier,
    is_communio_enabled,
    reference as ref,
    run_communio_qualification,
    verify_partition_cover,
)


@pytest.fixture(scope="module")
def native_lib_path() -> Path:
    return build_native_library()


@pytest.fixture(scope="module")
def native_adapter(native_lib_path: Path) -> CrystallisNativeAdapter:
    return CrystallisNativeAdapter(native_lib_path)


def _make_matrix(rows: int, cols: int, seed: int = 1) -> tuple[bytes, bytes]:
    a_vals = [((r * 73 + c * 19 + seed * 11) % 501) - 250 for r in range(rows) for c in range(cols)]
    b_vals = [((c * 23 + seed * 7) % 41) - 20 for c in range(cols)]
    return struct.pack(f"<{rows * cols}q", *a_vals), struct.pack(f"<{cols}q", *b_vals)


def _default_policy(
    *,
    deps_valid: bool = True,
    revoked: bool = False,
    wall_timeout_s: float = 10.0,
    max_payload_bytes: int = 16 * 1024 * 1024,
) -> ReceiverIsolationPolicy:
    return ReceiverIsolationPolicy(
        machine_id="lenovo",
        task_id="task-communio-test",
        namespace_hash=0x12345678,
        current_generation=5,
        current_epoch=50,
        authenticated_senders=frozenset({"lenovo", "acer"}),
        authorized_senders=frozenset({"lenovo", "acer"}),
        deps_valid=deps_valid,
        revoked=revoked,
        wall_timeout_s=wall_timeout_s,
        max_payload_bytes=max_payload_bytes,
    )


def test_default_flag_off_and_authority() -> None:
    assert DEFAULT_COMMUNIO_FLAG == "OFF"
    assert COMMUNIO_PRODUCTION_AUTHORITY == "NONE_UNTIL_EXPLICIT_OWNER_RELEASE"
    assert is_communio_enabled({}) is False
    assert is_communio_enabled({"CRYSTALLIS_COMMUNIO_ENABLED": "0"}) is False
    assert is_communio_enabled({"CRYSTALLIS_COMMUNIO_ENABLED": "1"}) is True
    assert COMMUNIO_ALLOWLIST == frozenset({ref.OP_BYTE_LANE_PROJECT, ref.OP_INT64_DOT_BLOCK})


def test_partition_cover_theorem_j() -> None:
    good = [
        PartitionBlockSpec(lo=0, span=768, cols=16, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="lenovo"),
        PartitionBlockSpec(lo=768, span=512, cols=16, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="acer"),
        PartitionBlockSpec(lo=1280, span=768, cols=16, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="lenovo"),
    ]
    assert verify_partition_cover(good, total_rows=2048, cols=16, op_id=ref.OP_INT64_DOT_BLOCK) == (True, "OK")

    # Gap
    gap = [good[0], good[2]]
    ok, reason = verify_partition_cover(gap, total_rows=2048, cols=16, op_id=ref.OP_INT64_DOT_BLOCK)
    assert not ok and "GAP_OR_OVERLAP" in reason

    # Overlap
    overlap = [
        PartitionBlockSpec(lo=0, span=800, cols=16, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="lenovo"),
        PartitionBlockSpec(lo=768, span=1280, cols=16, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="acer"),
    ]
    ok, reason = verify_partition_cover(overlap, total_rows=2048, cols=16, op_id=ref.OP_INT64_DOT_BLOCK)
    assert not ok and "GAP_OR_OVERLAP" in reason

    # Incomplete
    ok, reason = verify_partition_cover(good[:2], total_rows=2048, cols=16, op_id=ref.OP_INT64_DOT_BLOCK)
    assert not ok and "INCOMPLETE_COVER" in reason


def test_exact_int_block_wire_roundtrip_and_malformed_rejection() -> None:
    payload = struct.pack("<4q", -9223372036854775800, 0, 42, 9223372036854775800)
    block = ExactIntBlock(
        protocol_version=COMMUNIO_PROTOCOL_VERSION,
        abi_version=CRYSTALLIS_ABI_VERSION,
        op_id=ref.OP_INT64_DOT_BLOCK,
        task_id="task-wire",
        namespace_hash=0xABCDEF01,
        generation=3,
        epoch=12,
        expires_at_epoch=20,
        lo=0,
        span=4,
        cols=8,
        lane=0,
        idempotency_key="tok-wire-1",
        sender_machine_id="acer",
        receiver_machine_id="lenovo",
        payload_bytes=payload,
    ).with_computed_digest()

    raw = block.to_wire_bytes()
    decoded = ExactIntBlock.from_wire_bytes(raw)
    assert decoded == block
    assert decoded.as_int64_tuple() == (-9223372036854775800, 0, 42, 9223372036854775800)
    assert decoded.compute_digest() == decoded.payload_sha256

    # Reject bad magic, truncated frame, trailing garbage, oversized payload
    with pytest.raises(ValueError, match="magic"):
        ExactIntBlock.from_wire_bytes(b"BAD!" + raw[4:])
    with pytest.raises(ValueError):
        ExactIntBlock.from_wire_bytes(raw[:-3])
    with pytest.raises(ValueError, match="trailing"):
        ExactIntBlock.from_wire_bytes(raw + b"\x00")
    with pytest.raises(ValueError, match="exceeds"):
        ExactIntBlock.from_wire_bytes(raw, max_payload_bytes=8)


def test_theorem_k_fides_rejections_and_authentic_wrong() -> None:
    policy = _default_policy()
    receiver = CommunioReceiver(policy, env={"CRYSTALLIS_COMMUNIO_ENABLED": "1"})
    a, b = _make_matrix(8, 4, seed=2)
    spec = PartitionBlockSpec(lo=0, span=8, cols=4, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="acer")
    expected = bytes(ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=8, cols=4, in_a=a, in_b=b)["out_bytes"])

    def make_block(**overrides):
        base = dict(
            protocol_version=COMMUNIO_PROTOCOL_VERSION,
            abi_version=CRYSTALLIS_ABI_VERSION,
            op_id=ref.OP_INT64_DOT_BLOCK,
            task_id=policy.task_id,
            namespace_hash=policy.namespace_hash,
            generation=policy.current_generation,
            epoch=policy.current_epoch,
            expires_at_epoch=policy.current_epoch + 10,
            lo=0,
            span=8,
            cols=4,
            lane=0,
            idempotency_key="tok-1",
            sender_machine_id="acer",
            receiver_machine_id="lenovo",
            payload_bytes=expected,
        )
        base.update(overrides)
        blk = ExactIntBlock(**base).with_computed_digest()
        return blk

    # Valid offer passes
    assert receiver.verify_offer(make_block(), expected_spec=spec, expected_local_payload=expected) == (True, "OK")

    # Authenticated wrong answer (valid digest, authenticated sender, wrong content!) -> Theorem K authentic_wrong
    wrong_bytes = bytearray(expected)
    wrong_bytes[0] ^= 0xFF
    ok, reason = receiver.verify_offer(
        make_block(payload_bytes=bytes(wrong_bytes)), expected_spec=spec, expected_local_payload=expected
    )
    assert (ok, reason) == (False, "AUTHENTIC_WRONG_PAYLOAD")

    # Tampered digest
    good = make_block()
    bad_digest = ExactIntBlock(**{**good.__dict__, "payload_sha256": "0" * 64})
    assert receiver.verify_offer(bad_digest, expected_spec=spec, expected_local_payload=expected) == (
        False,
        "DIGEST_MISMATCH",
    )

    # Wrong ABI, stale generation, expired epoch, wrong sender, wrong bounds
    assert receiver.verify_offer(make_block(abi_version=99), expected_spec=spec, expected_local_payload=expected) == (
        False,
        "ABI_VERSION_MISMATCH",
    )
    assert receiver.verify_offer(make_block(generation=4), expected_spec=spec, expected_local_payload=expected) == (
        False,
        "STALE_GENERATION",
    )
    assert receiver.verify_offer(
        make_block(expires_at_epoch=policy.current_epoch), expected_spec=spec, expected_local_payload=expected
    ) == (False, "OFFER_EXPIRED")
    assert receiver.verify_offer(
        make_block(sender_machine_id="rogue"), expected_spec=spec, expected_local_payload=expected
    ) == (False, "SENDER_NOT_AUTHENTICATED")
    assert receiver.verify_offer(make_block(lo=1), expected_spec=spec, expected_local_payload=expected) == (
        False,
        "BOUND_K_MISMATCH",
    )


def test_theorem_omega_routes_replay_and_non_resurrection() -> None:
    policy = _default_policy()
    receiver = CommunioReceiver(policy, env={"CRYSTALLIS_COMMUNIO_ENABLED": "1"})
    a, b = _make_matrix(16, 4, seed=3)
    specs = [
        PartitionBlockSpec(lo=0, span=8, cols=4, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="lenovo"),
        PartitionBlockSpec(lo=8, span=8, cols=4, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="acer"),
    ]
    stride = 4 * 8
    blocks_a = [a[0 : 8 * stride], a[8 * stride : 16 * stride]]
    expected_full = bytes(ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=16, cols=4, in_a=a, in_b=b)["out_bytes"])

    offers = [
        ExactIntBlock(
            protocol_version=COMMUNIO_PROTOCOL_VERSION,
            abi_version=CRYSTALLIS_ABI_VERSION,
            op_id=ref.OP_INT64_DOT_BLOCK,
            task_id=policy.task_id,
            namespace_hash=policy.namespace_hash,
            generation=policy.current_generation,
            epoch=policy.current_epoch,
            expires_at_epoch=policy.current_epoch + 10,
            lo=s.lo,
            span=s.span,
            cols=4,
            lane=0,
            idempotency_key=f"tok-omega-{i}",
            sender_machine_id=s.machine_id,
            receiver_machine_id="lenovo",
            payload_bytes=bytes(
                ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=s.span, cols=4, in_a=ab, in_b=b)["out_bytes"]
            ),
        ).with_computed_digest()
        for i, (s, ab) in enumerate(zip(specs, blocks_a))
    ]

    # 1. Checked route
    r1 = receiver.serve_submit(
        specs=specs, offers=offers, in_a_blocks=blocks_a, in_b=b, total_rows=16, cols=4, op_id=ref.OP_INT64_DOT_BLOCK
    )
    assert r1.route == ROUTE_CHECKED
    assert r1.answer_bytes == expected_full
    assert r1.measurement.verification_ns > 0
    assert r1.measurement.replacement_work_ns == 0
    assert r1.measurement.money_microusd is None
    assert receiver.state.seen_tokens == {"tok-omega-0", "tok-omega-1"}

    # 2. Cached warm route (no second admission!)
    r2 = receiver.serve_warm(specs=specs, in_a_blocks=blocks_a, in_b=b)
    assert r2.route == ROUTE_CACHED
    assert r2.answer_bytes == expected_full
    assert receiver.state.seen_tokens == {"tok-omega-0", "tok-omega-1"}

    # 3. Replay of same tokens rejected -> Fallback, preserves seen_tokens, clears memo
    r3 = receiver.serve_submit(
        specs=specs, offers=offers, in_a_blocks=blocks_a, in_b=b, total_rows=16, cols=4, op_id=ref.OP_INT64_DOT_BLOCK
    )
    assert r3.route == ROUTE_FALLBACK
    assert r3.reason == "TOKEN_REPLAYED"
    assert r3.answer_bytes == expected_full
    assert r3.measurement.replacement_work_ns > 0
    assert receiver.state.memo is None
    assert receiver.state.seen_tokens == {"tok-omega-0", "tok-omega-1"}

    # 4. Retired token non-resurrection
    r4 = receiver.serve_warm(specs=specs, in_a_blocks=blocks_a, in_b=b, retire_tokens=["tok-omega-1"])
    assert r4.route == ROUTE_FALLBACK
    assert "tok-omega-1" in receiver.state.banned_tokens


def test_local_subprocess_isolation_and_qualification_dossier(
    native_lib_path: Path, native_adapter: CrystallisNativeAdapter, tmp_path: Path
) -> None:
    transport = CommunioLocalSubprocessTransport(lib_path=native_lib_path, peer_machine_id="acer-sandbox")
    dossier = generate_communio_dossier(
        output_dir=tmp_path / "probatio",
        git_commit="test-commit",
        peer_transport=transport,
        local_adapter=native_adapter,
        peer_info={"peer_machine_id": "acer-sandbox", "mode": "local_subprocess_sandbox"},
        peer_mode="local_subprocess_sandbox",
        trials=4,
        total_rows=512,
        cols=16,
    )
    assert dossier["overall_status"] == "COMMUNIO_QUALIFIED_AWAITING_EXPLICIT_RELEASE"
    assert dossier["default_communio_flag"] == "OFF"
    assert dossier["production_authority"] == "NONE_UNTIL_EXPLICIT_OWNER_RELEASE"
    assert dossier["exact_integer_block_parity"]["exact_matches"] == 4
    assert dossier["exact_integer_block_parity"]["mismatches"] == 0
    assert dossier["exact_integer_block_parity"]["byte_lane_4096_match"] is True
    assert dossier["independent_measurements_summary"]["money_microusd"] is None
    assert all(v["passed"] for v in dossier["receiver_isolation_negative_controls"].values())
    assert dossier["withdrawal_and_retention"]["qualified"]["outcome"] == "QUALIFIED"
    assert dossier["withdrawal_and_retention"]["insufficient"]["outcome"] == "INSUFFICIENT"
    assert dossier["withdrawal_and_retention"]["unavailable"]["outcome"] == "UNAVAILABLE"
    assert dossier["withdrawal_and_retention"]["invalid"]["outcome"] == "INVALID"

    # Verify SHA256SUMS file matches COMMUNIO_ACER_DOSSIER.json
    dossier_file = tmp_path / "probatio" / "COMMUNIO_ACER_DOSSIER.json"
    sums_line = (tmp_path / "probatio" / "SHA256SUMS").read_text(encoding="utf-8").strip()
    expected_sha = hashlib.sha256(dossier_file.read_bytes()).hexdigest()
    assert sums_line == f"{expected_sha}  COMMUNIO_ACER_DOSSIER.json"
