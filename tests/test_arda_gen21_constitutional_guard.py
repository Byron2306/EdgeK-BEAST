"""Constitutional verification of BEAST x ARDA GEN21 integration (Requirements 3, 4, 5, 6).

Zero mocks: exercises the REAL ACTUS FINALIS protected publication path
(gen21_consumer_delegation, publication_boundary, incremental_root, delta,
FOEDUS R2 Ed25519 + ML-DSA-65 hybrid PQ quorum), REAL host GEN21 attestation
and signed deployment envelope, REAL UniversalCrystallisBridge admission gate,
and REAL least-privilege R24C native ABI Unix socket helper.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import sys
import time
import uuid

import pytest

from app.kernel.crystallis.arda_gen21_guard import (
    ArdaGen21StateGuard,
    EXPECTED_CONSUMER_ID,
    EXPECTED_RESOURCE_SCOPE,
)
from app.kernel.crystallis.r24c_helper import R24CHelperServer, query_r24c_helper
from app.kernel.crystallis.universal_bridge import UniversalCrystallisBridge

STAGED_GEN21_PARENT = pathlib.Path(
    "/data/byron/CONCORDIA-VIVENS-ACTUATIO-CONSTITUTIONALIS-20261229/staged-candidate/gen21_pkg"
)
LIVE_RING0 = pathlib.Path("/run/arda/ring0-restore.json")
LIVE_ATTEST = pathlib.Path("/var/lib/arda/attestation/latest/07_sovereign_attestation.json")
LIVE_DEPLOY = pathlib.Path("/var/lib/arda/gen21-qualificatio-staging/gen21-deployment.signed.json")
LIVE_R24C_DIR = pathlib.Path("/usr/local/libexec/arda/foedus/gen18/r24")


def _require_live_gen21():
    if not (LIVE_RING0.is_file() and LIVE_ATTEST.is_file() and LIVE_DEPLOY.is_file()):
        pytest.skip("Live ARDA GEN21 host state files not present on this machine")


def _require_staged_gen21():
    if not (STAGED_GEN21_PARENT / "gen21" / "delta.py").is_file():
        pytest.skip("Staged GEN21 ACTUS FINALIS candidate package not present")
    p_str = str(STAGED_GEN21_PARENT)
    if p_str not in sys.path:
        sys.path.insert(0, p_str)


def _clone_host_state(tmp_path: pathlib.Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    boot_id = pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    bp = tmp_path / "boot_id"
    bp.write_text(boot_id + "\n")
    r0 = tmp_path / "ring0-restore.json"
    shutil.copyfile(LIVE_RING0, r0)
    at = tmp_path / "07_sovereign_attestation.json"
    shutil.copyfile(LIVE_ATTEST, at)
    dp = tmp_path / "gen21-deployment.signed.json"
    shutil.copyfile(LIVE_DEPLOY, dp)
    return bp, r0, at, dp, boot_id


def test_live_arda_gen21_guard_admits_and_rejects_faults(tmp_path: pathlib.Path):
    _require_live_gen21()

    live_guard = ArdaGen21StateGuard()
    ok, reason, meta = live_guard.check_admission()
    assert ok is True, f"Expected live GEN21 pass, got {reason}: {meta}"
    assert meta["appraisal"]["generation"] == 21

    bridge = UniversalCrystallisBridge(db_path=tmp_path / "live.sqlite3", arda_guard=live_guard)
    out, rcpt = bridge.execute_with_reuse(
        plane="tensor", operation="gen21_live_ok",
        canonical_input_bytes=b"hello-gen21",
        compute_fn=lambda: b"ok-payload",
        idempotency_key="live-1",
    )
    assert out == b"ok-payload" and rcpt.admitted is True

    # Negative 1: Wrong boot_id fails closed
    bp, r0, at, dp, _ = _clone_host_state(tmp_path / "wrong_boot")
    bp.write_text("00000000-0000-0000-0000-00000000dead\n")
    g_boot = ArdaGen21StateGuard(boot_id_path=bp, ring0_restore_path=r0, attestation_path=at, deployment_signed_path=dp)
    b_boot = UniversalCrystallisBridge(db_path=tmp_path / "wb.sqlite3", arda_guard=g_boot)
    _, rcpt_wb = b_boot.execute_with_reuse(
        plane="tensor", operation="gen21_wb", canonical_input_bytes=b"x",
        compute_fn=lambda: b"y", idempotency_key="wb-1",
    )
    assert rcpt_wb.admitted is False and "BOOT_ID_MISMATCH" in rcpt_wb.reason

    # Negative 2: Wrong generation (20 instead of 21) fails closed
    bp2, r02, at2, dp2, _ = _clone_host_state(tmp_path / "wrong_gen")
    r0_data = json.loads(r02.read_text())
    r0_data["generation"] = 20
    r02.write_text(json.dumps(r0_data))
    g_gen = ArdaGen21StateGuard(boot_id_path=bp2, ring0_restore_path=r02, attestation_path=at2, deployment_signed_path=dp2)
    ok_g, reason_g, _ = g_gen.check_admission()
    assert ok_g is False and "GENERATION_MISMATCH" in reason_g

    # Negative 3: Stale attestation fails closed
    bp3, r03, at3, dp3, _ = _clone_host_state(tmp_path / "stale")
    g_stale = ArdaGen21StateGuard(
        boot_id_path=bp3, ring0_restore_path=r03, attestation_path=at3, deployment_signed_path=dp3,
        max_attestation_age_s=60.0,
    )
    ok_s, reason_s, _ = g_stale.check_admission(now_epoch_s=time.time() + 3600.0)
    assert ok_s is False and "STALE_OR_FUTURE_ATTESTATION" in reason_s

    # Negative 4: Missing signed deployment fails closed
    bp4, r04, at4, dp4, _ = _clone_host_state(tmp_path / "missing_dep")
    dp4.unlink()
    g_miss = ArdaGen21StateGuard(boot_id_path=bp4, ring0_restore_path=r04, attestation_path=at4, deployment_signed_path=dp4)
    ok_m, reason_m, _ = g_miss.check_admission()
    assert ok_m is False and "MISSING_SIGNED_DEPLOYMENT" in reason_m


def test_least_privilege_r24c_helper_unix_socket(tmp_path: pathlib.Path):
    if not (LIVE_R24C_DIR / "libarda_gen18_abi.so").is_file():
        pytest.skip("Host R24C native ABI not installed")
    _require_live_gen21()

    sock_path = tmp_path / "r24c.sock"
    srv = R24CHelperServer(sock_path, r24_dir=LIVE_R24C_DIR)
    srv.start_background()
    try:
        st = query_r24c_helper(sock_path, {"op": "status"})
        assert st["ok"] is True and st["available"] is True and st["native_ready"] is True
        assert st["least_privilege_helper"] is True
        assert "libarda_gen18_abi.so" in st["artifacts_sha256"]

        boot_id = pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        vr = query_r24c_helper(sock_path, {"op": "verify", "generation": 21, "boot_id": boot_id})
        assert vr["ok"] is True and vr["generation"] == 21

        bad = query_r24c_helper(sock_path, {"op": "exec_shell"})
        assert bad["ok"] is False and bad["reason"] == "OPERATION_NOT_ALLOWED"

        bad_g = query_r24c_helper(sock_path, {"op": "verify", "generation": 20, "boot_id": boot_id})
        assert bad_g["ok"] is False and bad_g["reason"] == "GENERATION_MISMATCH"

        guard = ArdaGen21StateGuard(r24c_socket_path=sock_path, require_r24c=True)
        ok, reason, meta = guard.check_admission()
        assert ok is True and meta["r24c"]["ok"] is True
    finally:
        srv.stop()


def test_protected_publication_custody_anchoring_and_adversarial_boundary(tmp_path: pathlib.Path):
    _require_live_gen21()
    _require_staged_gen21()

    import gen21.gen21_consumer_delegation as gcd  # type: ignore
    import gen21.incremental_root as gir  # type: ignore
    import gen21.publication_boundary as gpb  # type: ignore

    guard = ArdaGen21StateGuard(gen21_pkg_parent=STAGED_GEN21_PARENT)

    consumer_receipt = gcd.verify_gen21_consumer_admission(EXPECTED_CONSUMER_ID, generation=21)
    assert consumer_receipt["admitted"] is True
    assert consumer_receipt["resource_scope"] == EXPECTED_RESOURCE_SCOPE

    delegate = gcd.HybridPQQuorumDelegate(tmp_path / "nonces", key_epoch=1)
    try:
        store = gpb.PublicationHeadStore(tmp_path / "custody.sqlite3")
        branch = "beast-authoritative-material-head"
        auth_policy_digest = gcd.canonical_digest({"policy": "concordia-vivens-v1", "gen": 21})

        extents_0 = [hashlib.sha256(f"genesis-extent-{i}".encode()).hexdigest() for i in range(64)]
        tree = gir.IncrementalMaterialTree.from_extents(extents_0)
        genesis_root = tree.root

        store.initialize_genesis(
            branch=branch,
            head_revision="rev-0000",
            head_root=genesis_root,
            commons_pin="pin-0000",
            epoch=21,
            authority_policy_digest=auth_policy_digest,
            min_valid_key_epoch=1,
        )

        def _make_transition(seq: int, fence: int, rev_parent: str, rev_succ: str, extent_idx: int, val_tag: str, worker_id: str, *, ttl_s: int = 120):
            new_digest = hashlib.sha256(f"{val_tag}-{seq}".encode()).hexdigest()
            nonlocal tree
            upd = tree.apply_sparse_changes({extent_idx: new_digest}, binding=[rev_parent, rev_succ])
            now_s = int(time.time())
            pub_id = f"pub-{seq}-{uuid.uuid4().hex[:12]}"
            claim = gcd.build_transition_claim(
                predecessor_root=upd.predecessor_root,
                successor_root=upd.successor_root,
                changed_extents=upd.proof["changes"],
                parent_revision=rev_parent,
                successor_revision=rev_succ,
                branch=branch,
                epoch=21,
                sequence=seq,
                computational_frontier=f"frontier-{seq}",
                implementation_identity="edgek-beast-concordia-vivens",
                authority_policy_digest=auth_policy_digest,
                quorum_policy_digest=delegate.quorum_policy_digest,
                witness_key_epoch=1,
                fence_token=fence,
                one_use_publication_id=pub_id,
                not_before=now_s - 5,
                expires_at=now_s + ttl_s,
                consumer_receipt=consumer_receipt,
            )
            claim["worker_instance_id"] = worker_id
            ev = delegate.issue_quorum_evidence(claim, domains=("acer", "cloud"))
            return upd, claim, ev

        # === HAPPY PATH + LIVE CUSTODY ANCHORING (Reqs 3 & 5) ===
        upd1, claim1, ev1 = _make_transition(1, 1, "rev-0000", "rev-0001", 7, "material-v1", "worker-alpha")

        stg1 = store.stage(
            branch=branch,
            parent_revision="rev-0000",
            successor_revision="rev-0001",
            predecessor_root=upd1.predecessor_root,
            successor_root=upd1.successor_root,
            commons_staging_pin="pin-0001",
            delta_proof=upd1.proof,
        )
        assert stg1["state"] == "STAGED"

        qual1 = store.record_qualified(
            stage_id=stg1["stage_id"],
            branch=branch,
            fence_token=1,
            claim=claim1,
            qualification_bundle={"verified": True},
        )
        assert qual1["state"] == "QUALIFIED"

        p_ok, p_reason, _ = guard.verify_consumer_permit(
            delegate=delegate,
            consumer_receipt=consumer_receipt,
            claim=claim1,
            quorum_evidence=ev1,
            consume_nonce=False,
        )
        assert p_ok is True, f"Permit check failed: {p_reason}"

        commit1 = store.commit(
            branch=branch,
            claim=claim1,
            delta_proof=upd1.proof,
            commons_pin="pin-0001",
            consumer_receipt=consumer_receipt,
            quorum_evidence=ev1,
            verify_quorum_at_commit=lambda ev, cl: delegate.verify_quorum_evidence(ev, cl, consume_nonce=True),
            presenting_worker_id="worker-alpha",
        )
        assert commit1["head_revision"] == "rev-0001"
        assert store.get_head(branch)["fence_epoch"] == 2
        tree = upd1.next_tree

        derived = store.derive_head_from_custody(branch)
        assert derived["head_revision"] == "rev-0001"
        assert derived["head_root"] == upd1.successor_root
        assert derived["custody_digest"] == commit1["custody_digest"]
        hist = store.history(branch)
        assert len(hist) == 2 and hist[1]["prev_custody_digest"] == hist[0]["custody_digest"]

        # === ADVERSARIAL CASE 1: REPLAY ===
        with pytest.raises(gpb.PublicationRefusedError) as exc_replay:
            store.commit(
                branch=branch,
                claim=claim1,
                delta_proof=upd1.proof,
                commons_pin="pin-0001",
                consumer_receipt=consumer_receipt,
                quorum_evidence=ev1,
                verify_quorum_at_commit=lambda ev, cl: delegate.verify_quorum_evidence(ev, cl, consume_nonce=True),
                presenting_worker_id="worker-alpha",
            )
        assert "REPLAY" in exc_replay.value.reason_code or "PUB_ID" in exc_replay.value.reason_code or "ONE_USE" in exc_replay.value.reason_code

        # === ADVERSARIAL CASE 2: WORKER REPLACEMENT (H2) ===
        upd2, claim2, ev2 = _make_transition(2, 2, "rev-0001", "rev-0002", 8, "material-v2", "worker-alpha")
        with pytest.raises(gpb.PublicationRefusedError) as exc_worker:
            store.commit(
                branch=branch,
                claim=claim2,
                delta_proof=upd2.proof,
                commons_pin="pin-0002",
                consumer_receipt=consumer_receipt,
                quorum_evidence=ev2,
                verify_quorum_at_commit=lambda ev, cl: delegate.verify_quorum_evidence(ev, cl, consume_nonce=True),
                presenting_worker_id="worker-beta-replacement",
            )
        assert exc_worker.value.reason_code == "REFUSE_INHERITED_DEAD_WORKER_CAPABILITY"

        # === ADVERSARIAL CASE 3: EXPIRED QUORUM ===
        future_s = int(claim2["expires_at"]) + 300
        with pytest.raises(gpb.PublicationRefusedError) as exc_exp:
            store.commit(
                branch=branch,
                claim=claim2,
                delta_proof=upd2.proof,
                commons_pin="pin-0002",
                consumer_receipt=consumer_receipt,
                quorum_evidence=ev2,
                verify_quorum_at_commit=lambda ev, cl: delegate.verify_quorum_evidence(ev, cl, consume_nonce=False, now_epoch_s=future_s),
                presenting_worker_id="worker-alpha",
                now_epoch_s=future_s,
            )
        assert "EXPIR" in exc_exp.value.reason_code or "QUORUM" in exc_exp.value.reason_code

        # === ADVERSARIAL CASE 4: STALE / WRONG BOOT ID ===
        ev2_bad_boot = json.loads(json.dumps(ev2))
        ev2_bad_boot["context"]["boot_id"] = "00000000-0000-0000-0000-00000000bad0"
        ok_bb, reason_bb, _ = guard.verify_consumer_permit(
            delegate=delegate,
            consumer_receipt=consumer_receipt,
            claim=claim2,
            quorum_evidence=ev2_bad_boot,
            consume_nonce=False,
        )
        assert ok_bb is False and "BOOT_ID_MISMATCH" in reason_bb
        with pytest.raises(gpb.PublicationRefusedError) as exc_bb:
            store.commit(
                branch=branch,
                claim=claim2,
                delta_proof=upd2.proof,
                commons_pin="pin-0002",
                consumer_receipt=consumer_receipt,
                quorum_evidence=ev2_bad_boot,
                verify_quorum_at_commit=lambda ev, cl: delegate.verify_quorum_evidence(ev, cl, consume_nonce=False),
                presenting_worker_id="worker-alpha",
            )
        assert "QUORUM" in exc_bb.value.reason_code

        # === ADVERSARIAL CASE 5: WRONG GENERATION ===
        bad_gen_rcpt = gcd.verify_gen21_consumer_admission(EXPECTED_CONSUMER_ID, generation=17)
        assert bad_gen_rcpt["admitted"] is False and bad_gen_rcpt["reason"] == "UNSUPPORTED_GENERATION"
        gen20_rcpt = gcd.verify_gen21_consumer_admission(EXPECTED_CONSUMER_ID, generation=20)
        ok_g20, reason_g20, _ = guard.verify_consumer_permit(
            delegate=delegate,
            consumer_receipt=gen20_rcpt,
            claim=claim2,
            quorum_evidence=ev2,
            consume_nonce=False,
        )
        assert ok_g20 is False and "GENERATION_MISMATCH" in reason_g20
        with pytest.raises(gpb.PublicationRefusedError) as exc_gen:
            store.commit(
                branch=branch,
                claim=claim2,
                delta_proof=upd2.proof,
                commons_pin="pin-0002",
                consumer_receipt=bad_gen_rcpt,
                quorum_evidence=ev2,
                verify_quorum_at_commit=lambda ev, cl: delegate.verify_quorum_evidence(ev, cl, consume_nonce=False),
                presenting_worker_id="worker-alpha",
            )
        assert exc_gen.value.reason_code == "REFUSE_MISSING_GEN21_POLICY_PERMIT"

        # === ADVERSARIAL CASE 6: REVOCATION ===
        store.revoke_authority(branch, auth_policy_digest, reason="adversarial-revocation-test")
        with pytest.raises(gpb.PublicationRefusedError) as exc_rev:
            store.commit(
                branch=branch,
                claim=claim2,
                delta_proof=upd2.proof,
                commons_pin="pin-0002",
                consumer_receipt=consumer_receipt,
                quorum_evidence=ev2,
                verify_quorum_at_commit=lambda ev, cl: delegate.verify_quorum_evidence(ev, cl, consume_nonce=False),
                presenting_worker_id="worker-alpha",
            )
        assert "REVOK" in exc_rev.value.reason_code

        store.advance_min_key_epoch(branch, 2, reason="key-rotation-epoch-2")
        assert store.get_head(branch)["min_valid_key_epoch"] == 2
        assert len(store.refusals(branch)) >= 6
    finally:
        delegate.close()
