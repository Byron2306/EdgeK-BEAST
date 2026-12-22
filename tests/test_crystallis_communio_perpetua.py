"""Tests for Stage COMMUNIO PERPETUA (persistent transport, TemporalIdentity, MemoriaImmortalis, economics)."""

from __future__ import annotations

import base64
import hashlib
import struct
from pathlib import Path

import pytest

from app.kernel.crystallis import (
    CRYSTALLIS_ABI_VERSION,
    DEFAULT_PERPETUA_FLAG,
    PERPETUA_PRODUCTION_AUTHORITY,
    CommunioLocalSubprocessTransport,
    CommunioPersistentLocalSession,
    CrystallisNativeAdapter,
    MemoriaImmortalisStore,
    TemporalIdentityKey,
    build_native_library,
    file_sha256,
    generate_communio_perpetua_dossier,
    is_perpetua_enabled,
    prove_cross_process_survival,
    reference as ref,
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


def test_perpetua_default_flag_off_and_authority() -> None:
    assert DEFAULT_PERPETUA_FLAG == "OFF"
    assert PERPETUA_PRODUCTION_AUTHORITY == "NONE_UNTIL_EXPLICIT_OWNER_RELEASE"
    assert is_perpetua_enabled({}) is False
    assert is_perpetua_enabled({"CRYSTALLIS_COMMUNIO_PERPETUA_ENABLED": "0"}) is False
    assert is_perpetua_enabled({"CRYSTALLIS_COMMUNIO_PERPETUA_ENABLED": "1"}) is True


def test_persistent_session_identitas_and_crash_handling(native_lib_path: Path) -> None:
    lib_sha = file_sha256(native_lib_path)
    a, b = _make_matrix(64, 16, seed=5)
    expected = bytes(ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=64, cols=16, in_a=a, in_b=b)["out_bytes"])
    tkey = TemporalIdentityKey.from_inputs(
        op_id=ref.OP_INT64_DOT_BLOCK,
        abi_version=CRYSTALLIS_ABI_VERSION,
        lib_sha256=lib_sha,
        rows=64,
        cols=16,
        in_a=a,
        in_b=b,
        policy_epoch=10,
        generation=2,
    ).digest()

    with CommunioPersistentLocalSession(lib_path=native_lib_path) as sess:
        assert sess.abi_version == CRYSTALLIS_ABI_VERSION
        assert sess.native_lib_sha256 == lib_sha
        assert sess.handshake_ns > 0

        # Miss before admission
        miss = sess.identitas_check(temporal_key=tkey)
        assert miss["ok"] is True and miss["resident"] is False

        # Eval + cache on persistent worker
        ev = sess.eval_block(
            op_id=ref.OP_INT64_DOT_BLOCK, rows=64, cols=16, lane=0, in_a=a, in_b=b, temporal_key=tkey
        )
        assert ev["ok"] is True and ev["resident_cached"] is True
        assert base64.b64decode(ev["out_b64"].encode("ascii")) == expected

        # Zero-retransmit resident hit saves >95% of sent bytes
        hit = sess.identitas_check(temporal_key=tkey, include_output=True)
        assert hit["ok"] is True and hit["resident"] is True
        assert base64.b64decode(hit["out_b64"].encode("ascii")) == expected
        assert hit["bytes_sent"] < ev["bytes_sent"] // 10

        # Evict and confirm miss
        sess.evict_resident(tkey)
        after_evict = sess.identitas_check(temporal_key=tkey)
        assert after_evict["resident"] is False

    # Crash detection (SIGKILL inside persistent session raises EOFError cleanly)
    with CommunioPersistentLocalSession(lib_path=native_lib_path) as crash_sess:
        with pytest.raises(EOFError):
            crash_sess.eval_block(
                op_id=ref.OP_INT64_DOT_BLOCK,
                rows=64,
                cols=16,
                lane=0,
                in_a=a,
                in_b=b,
                fault_mode="FAULT_CRASH_SIGKILL",
            )


def test_memoria_immortalis_cross_process_survival_and_invalidation(
    native_lib_path: Path, tmp_path: Path
) -> None:
    lib_sha = file_sha256(native_lib_path)
    a, b = _make_matrix(32, 8, seed=9)
    payload = bytes(ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=32, cols=8, in_a=a, in_b=b)["out_bytes"])
    key = TemporalIdentityKey.from_inputs(
        op_id=ref.OP_INT64_DOT_BLOCK,
        abi_version=CRYSTALLIS_ABI_VERSION,
        lib_sha256=lib_sha,
        rows=32,
        cols=8,
        in_a=a,
        in_b=b,
        policy_epoch=100,
        generation=10,
    )
    db_path = tmp_path / "memoria.sqlite3"
    repo_root = Path(__file__).resolve().parents[1]

    res = prove_cross_process_survival(
        db_path=db_path,
        key=key,
        task_id="test-cross-proc",
        sender_machine_id="acer",
        payload_bytes=payload,
        repo_root=repo_root,
    )
    assert res["distinct_processes"] is True
    assert res["cross_restart_hit"] is True
    assert res["sha_exact_match"] is True
    assert res["epoch_invalidation_passed"] is True
    assert res["generation_invalidation_passed"] is True
    assert res["lib_sha_invalidation_passed"] is True

    # Default-OFF flag refusal & revocation check
    store = MemoriaImmortalisStore(db_path)
    off_lk = store.lookup_verified(
        key=key,
        current_policy_epoch=100,
        current_generation=10,
        current_abi_version=CRYSTALLIS_ABI_VERSION,
        current_lib_sha256=lib_sha,
        env={"CRYSTALLIS_COMMUNIO_PERPETUA_ENABLED": "0"},
    )
    assert not off_lk.hit and off_lk.reason == "PERPETUA_FLAG_OFF"

    store.revoke_key(key.digest())
    rev_lk = store.lookup_verified(
        key=key,
        current_policy_epoch=100,
        current_generation=10,
        current_abi_version=CRYSTALLIS_ABI_VERSION,
        current_lib_sha256=lib_sha,
        env={"CRYSTALLIS_COMMUNIO_PERPETUA_ENABLED": "1"},
    )
    assert not rev_lk.hit and rev_lk.reason == "CRYSTAL_REVOKED"


def test_communio_perpetua_end_to_end_dossier(
    native_lib_path: Path, native_adapter: CrystallisNativeAdapter, tmp_path: Path
) -> None:
    oneshot = CommunioLocalSubprocessTransport(lib_path=native_lib_path, peer_machine_id="local-peer")
    with CommunioPersistentLocalSession(lib_path=native_lib_path, peer_machine_id="local-peer") as sess:
        dossier = generate_communio_perpetua_dossier(
            output_dir=tmp_path / "perpetua_probatio",
            git_commit="test-perpetua-sha",
            session=sess,
            oneshot_transport=oneshot,
            local_adapter=native_adapter,
            peer_info={"peer_machine_id": "local-peer"},
            peer_mode="local_persistent_sandbox",
            trials=4,
            total_rows=512,
            cols=16,
            heavy_cols=32,
            heavy_passes=8,
        )

    assert dossier["overall_status"] == "COMMUNIO_PERPETUA_QUALIFIED_AWAITING_EXPLICIT_RELEASE"
    assert dossier["default_perpetua_flag"] == "OFF"
    assert dossier["production_authority"] == "NONE_UNTIL_EXPLICIT_OWNER_RELEASE"
    assert dossier["faculty_1_mercurius_hermes_transport"]["transport_speedup_vs_oneshot"] > 1.0
    assert dossier["faculty_2_identitas_temporalis"]["bytes_saved_pct"] > 95.0
    assert dossier["faculty_3_memoria_immortalis"]["cross_process_survival"]["cross_restart_hit"] is True
    assert dossier["faculty_4_partitio_computationis"]["heavy_parallel_benchmark"]["exact_matches"] == 5
    econ = dossier["faculty_5_communio_crystallis_economics"]
    assert econ["money_microusd"] is None
    assert econ["withdrawal_retention_outcome"] == "QUALIFIED"
    assert econ["empirical_n_min_95lcb_vs_python_ref_baseline"] is not None
    assert econ["empirical_n_min_95lcb_vs_python_ref_baseline"] < 28

    dossier_file = tmp_path / "perpetua_probatio" / "COMMUNIO_PERPETUA_DOSSIER.json"
    sums_line = (tmp_path / "perpetua_probatio" / "SHA256SUMS").read_text(encoding="utf-8").strip()
    assert sums_line == f"{hashlib.sha256(dossier_file.read_bytes()).hexdigest()}  COMMUNIO_PERPETUA_DOSSIER.json"
