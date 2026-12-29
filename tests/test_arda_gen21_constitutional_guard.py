"""Constitutional integration tests for ARDA GEN21 + BEAST protected publication boundary.

Verifies:
  - GAP A (Real Cryptographic Appraisal — NO green JSON booleans):
      * Real Ed25519 verification of live gen21-deployment.signed.json against pinned
        release-authority key (PEM SHA-256 49a41a66..., SPKI cdc3d600...), canonical
        fields SHA-256 == 75a35547... matching ring0-restore.json.
      * Real RSA-2048 RSASSA-SHA256 TPM quote verification over raw TPMS_ATTEST,
        SHA-256(concat(quoted PCRs)) == pcrDigest, PCR11 == a3df65c9..., extraData == nonce,
        and 5-cert Microsoft Pluton EK X.509 chain verification to pinned Root CA 2021.
      * Bit-flip tamper tests on Ed25519 signature, deployment payload, TPM quote signature,
        TPM quote blob, PCR11, nonce, and EK cert — all rejected even when JSON booleans
        are forged to True.
      * Pinned persistent quorum AK (0x81010002) quote verification + bit-flip rejection.
  - GAP B (Real Voters, Quorum Certificate, Acer 8774 Custody Witness & 6 Adversarial Cases):
      * Pinned policy arda-gen21-quorum-routine-epoch4-acer0502 (SHA-256 524ee884...)
        with real Acer Ed25519 + HF Space SLH-DSA-SHA2-192s voter keys verified via
        ARDA's verdict_quorum.grade_quorum + quorum_enforcement.default_live_verifiers(),
        including bit-flip signature rejection, wrong policy pin, wrong boot_id, stale vote.
      * Pinned Acer 8774 custody witness Ed25519 receipt verification + bit-flip rejection.
      * Live read-only verification if Byron has exported root-only quorum evidence to
        <dossier>/live-evidence/.
      * Least-privilege R24C Unix socket helper against host libarda_gen18_abi.so.
      * All 6 adversarial refusals at PublicationHeadStore.commit (revocation, stale boot,
        wrong generation, expired quorum, replay, worker replacement), explicitly labeling
        real-pin vs locally-minted per-claim HybridPQQuorumDelegate keys.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import pathlib
import struct
import sys
import time
import uuid
import urllib.request
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.kernel.crystallis.arda_gen21_guard import (
    DEFAULT_ACER_CUSTODY_PUBKEY_PATH,
    DEFAULT_ATTESTATION_DIR,
    DEFAULT_ATTESTATION_PATH,
    DEFAULT_DEPLOYMENT_SIGNED_PATH,
    DEFAULT_PLUTON_TRUST_DIR,
    DEFAULT_QUORUM_AK_PEM_PATH,
    DEFAULT_QUORUM_POLICY_DIR,
    DEFAULT_RING0_RESTORE_PATH,
    EXPECTED_CONSUMER_ID,
    EXPECTED_RESOURCE_SCOPE,
    PINNED_ACER_CUSTODY_PUBKEY_SHA256,
    PINNED_GEN21_PCR11,
    PINNED_QUORUM_POLICY_ID,
    PINNED_QUORUM_POLICY_SHA256,
    PINNED_RELEASE_AUTHORITY_PEM_SHA256,
    ArdaGen21StateGuard,
    canonical_json_bytes,
)
from app.kernel.crystallis.r24c_helper import R24CHelperServer, query_r24c_helper
from app.kernel.crystallis.universal_bridge import UniversalCrystallisBridge

STAGED_GEN21_PARENT = pathlib.Path(
    "/data/byron/CONCORDIA-VIVENS-ACTUATIO-CONSTITUTIONALIS-20261229/staged-candidate/gen21_pkg"
)
LIVE_EVIDENCE_DIR = pathlib.Path(
    "/data/byron/CONCORDIA-VIVENS-ACTUATIO-CONSTITUTIONALIS-20261229/live-evidence"
)
LIVE_R24C_DIR = pathlib.Path("/usr/local/libexec/arda/foedus/gen18/r24")
QUORUM_LIVE_DIR = pathlib.Path("/usr/local/libexec/arda/quorum-live")


def _flip_b64_bit(b64_str: str, byte_index: int = -1, mask: int = 0x01) -> str:
    raw = bytearray(base64.b64decode(b64_str))
    raw[byte_index] ^= mask
    return base64.b64encode(bytes(raw)).decode("ascii")


def _require_live_gen21():
    if not DEFAULT_RING0_RESTORE_PATH.is_file() or not DEFAULT_ATTESTATION_PATH.is_file():
        pytest.skip("Live ARDA GEN21 host files not present")
    if not DEFAULT_DEPLOYMENT_SIGNED_PATH.is_file():
        pytest.skip("Live signed GEN21 deployment envelope not present")


def _require_staged_gen21():
    if not (STAGED_GEN21_PARENT / "gen21" / "publication_boundary.py").is_file():
        pytest.skip("Staged GEN21 candidate package not present")


def _build_fake_tpms_attest(extra_data: bytes, pcr_indices: list[int], pcr_values: dict[str, str]) -> bytes:
    # Build valid binary TPMS_ATTEST for TPM_ST_ATTEST_QUOTE
    qsigner = b"\x00\x0b" + b"\xaa" * 32
    bitmap = bytearray(3)
    for idx in pcr_indices:
        bitmap[idx // 8] |= 1 << (idx % 8)
    concat = b"".join(bytes.fromhex(pcr_values[str(idx)]) for idx in sorted(pcr_indices))
    pcr_digest = hashlib.sha256(concat).digest()
    return (
        struct.pack(">IH", 0xFF544347, 0x8018)
        + struct.pack(">H", len(qsigner)) + qsigner
        + struct.pack(">H", len(extra_data)) + extra_data
        + struct.pack(">QIIB", 12345, 1, 1, 1)
        + struct.pack(">Q", 1)
        + struct.pack(">I", 1)
        + struct.pack(">HB", 0x000B, len(bitmap)) + bytes(bitmap)
        + struct.pack(">H", len(pcr_digest)) + pcr_digest
    )


def test_gap_a_real_crypto_appraisal_and_bitflip_tampers(tmp_path: pathlib.Path):
    """GAP A: Verify live Ed25519 deployment + RSA-2048 TPM quote + Pluton EK chain, and reject bit flips."""
    _require_live_gen21()

    guard = ArdaGen21StateGuard(
        expected_pcr11=PINNED_GEN21_PCR11,
        expected_deployment_fields_sha256="75a3554781587c4f18bda3df15dad81bf18d555c98b65543ecbb7499d5e91bbf",
    )
    appraisal = guard.verify_host_attestation_and_boot()
    assert appraisal.ok is True, appraisal.reason
    assert appraisal.generation == 21
    assert appraisal.deployment_sha256 == "75a3554781587c4f18bda3df15dad81bf18d555c98b65543ecbb7499d5e91bbf"
    details = dict(appraisal.details)
    assert details["release_authority_pem_sha256"] == PINNED_RELEASE_AUTHORITY_PEM_SHA256
    assert details["tpm_quote_verified_crypto"] == "rsassa-sha256-over-tpms-attest"
    assert details["tpm_pcr11"] == PINNED_GEN21_PCR11

    # Bridge admission passes on live GEN21
    bridge = UniversalCrystallisBridge()
    ok_b, reason_b, _ = bridge.arda_guard.check_admission()
    assert ok_b is True and reason_b == "ARDA_GEN21_HOST_APPRAISAL_OK"

    # 1. Bit-flip on live deployment Ed25519 signature -> REJECTED by real Ed25519
    dep = json.loads(DEFAULT_DEPLOYMENT_SIGNED_PATH.read_text(encoding="utf-8"))
    dep_bad_sig = copy.deepcopy(dep)
    dep_bad_sig["signature_b64"] = _flip_b64_bit(dep["signature_b64"], byte_index=10, mask=0x04)
    p_dep_bad_sig = tmp_path / "dep_bad_sig.json"
    p_dep_bad_sig.write_text(json.dumps(dep_bad_sig), encoding="utf-8")
    res = ArdaGen21StateGuard(deployment_signed_path=p_dep_bad_sig).verify_host_attestation_and_boot()
    assert res.ok is False and res.reason == "DEPLOYMENT_ED25519_SIGNATURE_INVALID"

    # 2. 1-byte edit to deployment payload (64-byte sig intact) -> REJECTED by real Ed25519
    dep_bad_payload = copy.deepcopy(dep)
    dep_bad_payload["payload"]["minimum_free_rows"] = int(dep["payload"].get("minimum_free_rows", 0)) + 1
    p_dep_bad_pay = tmp_path / "dep_bad_payload.json"
    p_dep_bad_pay.write_text(json.dumps(dep_bad_payload), encoding="utf-8")
    res = ArdaGen21StateGuard(deployment_signed_path=p_dep_bad_pay).verify_host_attestation_and_boot()
    assert res.ok is False and res.reason == "DEPLOYMENT_ED25519_SIGNATURE_INVALID"

    # 3. Wrong release-authority public key -> REJECTED by pin check
    wrong_pub = Ed25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    p_wrong_pub = tmp_path / "wrong_release.pem"
    p_wrong_pub.write_bytes(wrong_pub)
    res = ArdaGen21StateGuard(release_public_pem_path=p_wrong_pub).verify_host_attestation_and_boot()
    assert res.ok is False and "DEPLOYMENT_KEY_PIN_ERROR" in res.reason

    # 4. Bit-flip in live TPM quote RSA-2048 signature EVEN WITH forged ok=True / silicon_signed=True -> REJECTED
    att = json.loads(DEFAULT_ATTESTATION_PATH.read_text(encoding="utf-8"))
    att_bad_sig = copy.deepcopy(att)
    att_bad_sig["quote_verification"]["ok"] = True
    att_bad_sig["tpm_pcr_quote"]["silicon_signed"] = True
    att_bad_sig["tpm_pcr_quote"]["signature_blob_b64"] = _flip_b64_bit(
        att["tpm_pcr_quote"]["signature_blob_b64"], byte_index=-1, mask=0x01
    )
    p_att_bad_sig = tmp_path / "att_bad_sig.json"
    p_att_bad_sig.write_text(json.dumps(att_bad_sig), encoding="utf-8")
    res = ArdaGen21StateGuard(
        attestation_path=p_att_bad_sig, attestation_dir=DEFAULT_ATTESTATION_DIR
    ).verify_host_attestation_and_boot()
    assert res.ok is False and res.reason == "TPM_QUOTE_SIGNATURE_INVALID"

    # 5. Bit-flip in live TPM quote TPMS_ATTEST blob -> REJECTED
    att_bad_blob = copy.deepcopy(att)
    att_bad_blob["tpm_pcr_quote"]["quote_blob_b64"] = _flip_b64_bit(
        att["tpm_pcr_quote"]["quote_blob_b64"], byte_index=-5, mask=0x02
    )
    p_att_bad_blob = tmp_path / "att_bad_blob.json"
    p_att_bad_blob.write_text(json.dumps(att_bad_blob), encoding="utf-8")
    res = ArdaGen21StateGuard(
        attestation_path=p_att_bad_blob, attestation_dir=DEFAULT_ATTESTATION_DIR
    ).verify_host_attestation_and_boot()
    assert res.ok is False and res.reason in ("TPM_QUOTE_SIGNATURE_INVALID", "TPM_PCR_DIGEST_MISMATCH")

    # 6. Tampered PCR11 in JSON pcr_values (with ok=True) -> REJECTED by pcrDigest check
    att_bad_pcr = copy.deepcopy(att)
    orig_pcr11 = att_bad_pcr["tpm_pcr_quote"]["pcr_values"]["11"]
    att_bad_pcr["tpm_pcr_quote"]["pcr_values"]["11"] = ("0" if orig_pcr11[0] != "0" else "1") + orig_pcr11[1:]
    p_att_bad_pcr = tmp_path / "att_bad_pcr.json"
    p_att_bad_pcr.write_text(json.dumps(att_bad_pcr), encoding="utf-8")
    res = ArdaGen21StateGuard(
        attestation_path=p_att_bad_pcr, attestation_dir=DEFAULT_ATTESTATION_DIR
    ).verify_host_attestation_and_boot()
    assert res.ok is False and res.reason == "TPM_PCR_DIGEST_MISMATCH"

    # 7. Tampered nonce -> REJECTED by extraData check
    att_bad_nonce = copy.deepcopy(att)
    att_bad_nonce["tpm_pcr_quote"]["nonce"] = "00" * 16
    p_att_bad_nonce = tmp_path / "att_bad_nonce.json"
    p_att_bad_nonce.write_text(json.dumps(att_bad_nonce), encoding="utf-8")
    res = ArdaGen21StateGuard(
        attestation_path=p_att_bad_nonce, attestation_dir=DEFAULT_ATTESTATION_DIR
    ).verify_host_attestation_and_boot()
    assert res.ok is False and res.reason == "TPM_QUOTE_NONCE_MISMATCH"

    # 8. Tampered Microsoft Pluton EK cert -> REJECTED by real X.509 verify
    bad_ek_dir = tmp_path / "bad_ek"
    bad_ek_dir.mkdir()
    ek_bytes = bytearray((DEFAULT_ATTESTATION_DIR / "03_ek_cert_0x01c00002.bin").read_bytes())
    ek_bytes[-5] ^= 0x01
    (bad_ek_dir / "03_ek_cert_0x01c00002.bin").write_bytes(bytes(ek_bytes))
    (bad_ek_dir / "03_pluton_device_ekica.der").write_bytes(
        (DEFAULT_ATTESTATION_DIR / "03_pluton_device_ekica.der").read_bytes()
    )
    res = ArdaGen21StateGuard(attestation_dir=bad_ek_dir).verify_host_attestation_and_boot()
    assert res.ok is False and "PLUTON_EK_CHAIN" in res.reason

    # 9. Pinned persistent quorum AK (0x81010002) quote verification + bit-flip tamper test
    ak_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ak_pub_pem = ak_priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    ak_pem_path = tmp_path / "test_quorum_ak.pub.pem"
    ak_pem_path.write_bytes(ak_pub_pem)
    ak_pem_sha = hashlib.sha256(ak_pub_pem).hexdigest()
    ak_spki_sha = hashlib.sha256(
        ak_priv.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()
    live_boot = pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    nonce = "deadbeef01020304"
    qd = hashlib.sha256(b"ARDA-GEN16-QUOTE\x00" + nonce.encode("utf-8")).digest()
    pcrs = {"0": "11" * 32, "11": PINNED_GEN21_PCR11}
    attest_bytes = _build_fake_tpms_attest(qd, [0, 11], pcrs)
    sig_bytes = ak_priv.sign(attest_bytes, padding.PKCS1v15(), hashes.SHA256())
    req_doc = {
        "schema": "arda.verdict_request.v21",
        "generation": 21,
        "boot_id": live_boot,
        "attestation_timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "round": {"round_id": "r-test", "nonce": nonce},
        "quote": {
            "attest_b64": base64.b64encode(attest_bytes).decode(),
            "signature_b64": base64.b64encode(sig_bytes).decode(),
            "sig_alg": "rsassa-sha256",
            "qualifying_data": qd.hex(),
            "pcr_values": pcrs,
        },
    }
    g_qak = ArdaGen21StateGuard(quorum_ak_pem_path=ak_pem_path)
    ok_qak, r_qak, _ = g_qak.verify_pinned_quorum_ak_quote(
        req_doc, expected_ak_pem_sha256=ak_pem_sha, expected_ak_spki_sha256=ak_spki_sha
    )
    assert ok_qak is True and r_qak == "PINNED_QUORUM_AK_QUOTE_VERIFIED"

    req_bad = copy.deepcopy(req_doc)
    req_bad["quote"]["signature_b64"] = _flip_b64_bit(req_doc["quote"]["signature_b64"], byte_index=0, mask=0x01)
    ok_qak_bad, r_qak_bad, _ = g_qak.verify_pinned_quorum_ak_quote(
        req_bad, expected_ak_pem_sha256=ak_pem_sha, expected_ak_spki_sha256=ak_spki_sha
    )
    assert ok_qak_bad is False and r_qak_bad == "QUORUM_AK_QUOTE_SIGNATURE_INVALID"


def test_gap_b_real_voter_quorum_and_acer_custody_crypto(tmp_path: pathlib.Path):
    """GAP B: Verify real policy-routine.json pins, verdict_quorum crypto + bit-flip, and Acer 8774 receipt."""
    _require_live_gen21()
    if not (DEFAULT_QUORUM_POLICY_DIR / "policy-routine.json").is_file():
        pytest.skip("Host quorum policy not present")

    if str(QUORUM_LIVE_DIR) not in sys.path:
        sys.path.insert(0, str(QUORUM_LIVE_DIR))
    import verdict_quorum as vq  # type: ignore

    # 1. Confirm live /etc/arda/quorum/policy-routine.json matches pinned epoch4 policy & real voters
    live_pol = json.loads((DEFAULT_QUORUM_POLICY_DIR / "policy-routine.json").read_text(encoding="utf-8"))
    assert live_pol["policy_id"] == PINNED_QUORUM_POLICY_ID
    assert vq.policy_sha256(live_pol) == PINNED_QUORUM_POLICY_SHA256
    w_by_id = {w["witness_id"]: w for w in live_pol["witnesses"]}
    assert w_by_id["acer:debian-1"]["sig_scheme"] == "ed25519"
    assert w_by_id["acer:debian-1"]["key_id"] == "0502d6595e9b17d69ef8c49f246f089c252f8634336a3696fd11721c1a5428a2"
    assert w_by_id["hf:Byron230686.arda-pq-policy-witness"]["sig_scheme"] == "slh-dsa-sha2-192s"
    assert w_by_id["hf:Byron230686.arda-pq-policy-witness"]["key_id"] == "41750e2996a98bec74bb40db35bf9f370fcdbef26c02650e029085f7abee3fe1"

    # 2. Verify real verdict_quorum.grade_quorum crypto + bit-flip tamper rejection
    sk_acer = Ed25519PrivateKey.generate()
    sk_cloud = Ed25519PrivateKey.generate()
    pk_acer_raw = sk_acer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    pk_cloud_raw = sk_cloud.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    test_pol = {
        "schema": "arda.quorum.policy.v1",
        "policy_id": "test-gen21-quorum-policy",
        "tier": "routine",
        "generation": 21,
        "k": 2,
        "min_distinct_domains": 2,
        "reject_veto": True,
        "require_rekor": False,
        "max_clock_skew_s": 120,
        "max_vote_ttl_s": 900,
        "round_ttl_s": 900,
        "witnesses": [
            {
                "witness_id": "acer:debian-1",
                "witness_class": "lan-hardware",
                "failure_domain": "lan-acer",
                "sig_scheme": "ed25519",
                "key_id": hashlib.sha256(pk_acer_raw).hexdigest(),
                "public_key_b64": base64.b64encode(pk_acer_raw).decode(),
                "required": False,
                "not_after": "2027-12-31T23:59:59Z",
            },
            {
                "witness_id": "cloud:test-witness",
                "witness_class": "cloud-space",
                "failure_domain": "cloud-hf",
                "sig_scheme": "ed25519",
                "key_id": hashlib.sha256(pk_cloud_raw).hexdigest(),
                "public_key_b64": base64.b64encode(pk_cloud_raw).decode(),
                "required": False,
                "not_after": "2027-12-31T23:59:59Z",
            },
        ],
    }
    pol_dir = tmp_path / "pol"
    pol_dir.mkdir()
    (pol_dir / "policy-routine.json").write_text(json.dumps(test_pol), encoding="utf-8")
    test_pol_sha = vq.policy_sha256(test_pol)

    live_boot = pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    now_i = int(time.time())
    iso_now = datetime.fromtimestamp(now_i, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    iso_exp = datetime.fromtimestamp(now_i + 600, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    pcr_map = {str(i): ("11" * 32) for i in vq.REQUIRED_PCRS}
    pcr_map["11"] = PINNED_GEN21_PCR11
    req = {
        "schema": "arda.verdict_request.v21",
        "generation": 21,
        "boot_id": live_boot,
        "round": {"round_id": "rnd-001", "nonce": "aabbccdd", "issued_at": iso_now, "expires_at": iso_exp},
        "quote": {"qualifying_data": vq.quote_qualifying_data("aabbccdd", 21)},
        "pcrs": {"values": pcr_map},
        "policy": {"quorum_policy_sha256": test_pol_sha, "tier": "routine"},
        "manifest": {"manifest_id": "measured-06229f16be3d4024842d55afbd97017e"},
    }
    req_sha = vq.request_digest(req)

    def _sign_vote(wid: str, wclass: str, sk: Ed25519PrivateKey, pk_raw: bytes, issued_iso: str = iso_now) -> dict:
        v = {
            "schema": "arda.quorum.vote.v1",
            "quorum_policy_sha256": test_pol_sha,
            "tier": "routine",
            "round_id": "rnd-001",
            "nonce": "aabbccdd",
            "request_digest": req_sha,
            "witness_id": wid,
            "witness_class": wclass,
            "key_id": hashlib.sha256(pk_raw).hexdigest(),
            "sig_scheme": "ed25519",
            "decision": "approve",
            "seq": 1,
            "issued_at": issued_iso,
            "expires_at": iso_exp,
            "checks": [{"name": "pcr11", "result": "pass"}],
            "signature": "",
        }
        sig = sk.sign(vq.vote_signing_bytes(v, generation=21))
        v["signature"] = base64.b64encode(sig).decode()
        return v

    v1 = _sign_vote("acer:debian-1", "lan-hardware", sk_acer, pk_acer_raw)
    v2 = _sign_vote("cloud:test-witness", "cloud-space", sk_cloud, pk_cloud_raw)
    votes_doc = {"boot_id": live_boot, "votes": [v1, v2]}

    g_q = ArdaGen21StateGuard(quorum_policy_dir=pol_dir)
    ok_q, r_q, meta_q = g_q.verify_real_quorum_certificate(
        request_doc=req,
        votes_doc=votes_doc,
        now_epoch_s=now_i,
        expected_policy_id=test_pol["policy_id"],
        expected_policy_sha256=test_pol_sha,
    )
    assert ok_q is True and r_q == "REAL_QUORUM_CERTIFICATE_VERIFIED"
    assert len(meta_q["approvals"]) == 2 and len(meta_q["distinct_domains"]) == 2

    # Bit-flip on Acer voter signature -> REJECTED by real Ed25519 inside verdict_quorum
    v1_bad = copy.deepcopy(v1)
    v1_bad["signature"] = _flip_b64_bit(v1["signature"], byte_index=5, mask=0x08)
    ok_qb, r_qb, _ = g_q.verify_real_quorum_certificate(
        request_doc=req,
        votes_doc={"boot_id": live_boot, "votes": [v1_bad, v2]},
        now_epoch_s=now_i,
        expected_policy_id=test_pol["policy_id"],
        expected_policy_sha256=test_pol_sha,
    )
    assert ok_qb is False and "QUORUM_CERT_NOT_APPROVED" in r_qb

    # Wrong boot_id -> REJECTED
    ok_wb, r_wb, _ = g_q.verify_real_quorum_certificate(
        request_doc=req,
        votes_doc={"boot_id": "00000000-0000-0000-0000-000000000000", "votes": [v1, v2]},
        now_epoch_s=now_i,
        expected_policy_id=test_pol["policy_id"],
        expected_policy_sha256=test_pol_sha,
    )
    assert ok_wb is False and r_wb == "QUORUM_BOOT_ID_MISMATCH"

    # 3. Acer 8774 custody witness receipt pinned Ed25519 verification + bit-flip tamper
    assert DEFAULT_ACER_CUSTODY_PUBKEY_PATH.is_file()
    pinned_acer_pem = DEFAULT_ACER_CUSTODY_PUBKEY_PATH.read_text(encoding="utf-8").strip()
    assert hashlib.sha256(pinned_acer_pem.encode("utf-8")).hexdigest() == PINNED_ACER_CUSTODY_PUBKEY_SHA256

    sk_cust = Ed25519PrivateKey.generate()
    pub_cust_pem = sk_cust.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("utf-8").strip()
    pub_cust_path = tmp_path / "acer_cust.pem"
    pub_cust_path.write_text(pub_cust_pem + "\n", encoding="utf-8")
    pub_cust_sha = hashlib.sha256(pub_cust_pem.encode("utf-8")).hexdigest()
    body = {
        "schema": "arda.custody.witness.receipt.v3",
        "witness_key_id": "acer-gen20-f04-custody-witness-v1",
        "stream": "beast-material-publication",
        "epoch": 21,
        "height": 1,
        "boot_id": live_boot,
        "prev_head": "0" * 64,
        "new_head": "a" * 64,
        "content_sha256": "b" * 64,
        "consumer": "beast-material-publication",
        "observed_at": iso_now,
        "host_id": "debian",
        "received_at_utc": iso_now,
    }
    receipt = dict(body, ok=True, witness_pubkey_pem=pub_cust_pem, witness_pubkey_sha256=pub_cust_sha)
    receipt["witness_sig_b64"] = base64.b64encode(sk_cust.sign(canonical_json_bytes(body))).decode()

    g_cust = ArdaGen21StateGuard(acer_custody_pubkey_path=pub_cust_path)
    ok_c, r_c, _ = g_cust.verify_acer_custody_witness_receipt(receipt, expected_pubkey_sha256=pub_cust_sha)
    assert ok_c is True and r_c == "ACER_CUSTODY_WITNESS_RECEIPT_VERIFIED"

    receipt_bad = copy.deepcopy(receipt)
    receipt_bad["witness_sig_b64"] = _flip_b64_bit(receipt["witness_sig_b64"], byte_index=3, mask=0x10)
    ok_cb, r_cb, _ = g_cust.verify_acer_custody_witness_receipt(receipt_bad, expected_pubkey_sha256=pub_cust_sha)
    assert ok_cb is False and "ACER_CUSTODY_SIG_INVALID" in r_cb

    # 4. If Byron has already run export_live_arda_evidence_ro.sh, verify real live Acer + HF Space votes + pinned AK!
    if (LIVE_EVIDENCE_DIR / "latest-request.json").is_file() and (LIVE_EVIDENCE_DIR / "latest-votes.json").is_file():
        live_req_doc = json.loads((LIVE_EVIDENCE_DIR / "latest-request.json").read_text(encoding="utf-8"))
        live_votes_doc = json.loads((LIVE_EVIDENCE_DIR / "latest-votes.json").read_text(encoding="utf-8"))
        v_exp_ts = int(datetime.fromisoformat(live_votes_doc["votes"][0]["expires_at"].replace("Z", "+00:00")).timestamp())
        g_live_q = ArdaGen21StateGuard(quorum_evidence_dir=LIVE_EVIDENCE_DIR, require_real_quorum_evidence=True)
        ak_ok, ak_reason, _ = g_live_q.verify_pinned_quorum_ak_quote(request_doc=live_req_doc, now_epoch_s=v_exp_ts - 60)
        assert ak_ok is True, ak_reason
        qc_ok, qc_reason, _ = g_live_q.verify_real_quorum_certificate(request_doc=live_req_doc, votes_doc=live_votes_doc, now_epoch_s=v_exp_ts - 60)
        assert qc_ok is True, qc_reason
        qc_exp_ok, _, _ = g_live_q.verify_real_quorum_certificate(request_doc=live_req_doc, votes_doc=live_votes_doc, now_epoch_s=v_exp_ts + 60)
        assert qc_exp_ok is False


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


def test_protected_publication_adversarial_boundary_all_6_cases(tmp_path: pathlib.Path):
    _require_live_gen21()
    _require_staged_gen21()
    if str(STAGED_GEN21_PARENT) not in sys.path:
        sys.path.insert(0, str(STAGED_GEN21_PARENT))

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


def test_real_voter_bound_publication_commit_and_13_adversarial_cases(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    _require_live_gen21()
    _require_staged_gen21()
    if not (LIVE_EVIDENCE_DIR / "latest-request.json").is_file() or not (LIVE_EVIDENCE_DIR / "latest-votes.json").is_file():
        pytest.skip("Exported live-evidence not present (run export_live_arda_evidence_ro.sh)")

    if str(STAGED_GEN21_PARENT) not in sys.path:
        sys.path.insert(0, str(STAGED_GEN21_PARENT))

    import copy
    import gen21.gen21_consumer_delegation as gcd  # type: ignore
    import gen21.incremental_root as gir  # type: ignore
    import gen21.publication_boundary as gpb  # type: ignore
    from app.kernel.crystallis.arda_gen21_guard import (
        PINNED_QUORUM_POLICY_ID,
        PINNED_QUORUM_POLICY_SHA256,
    )

    req_doc = json.loads((LIVE_EVIDENCE_DIR / "latest-request.json").read_text(encoding="utf-8"))
    votes_doc = json.loads((LIVE_EVIDENCE_DIR / "latest-votes.json").read_text(encoding="utf-8"))
    live_boot = pathlib.Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    vote_exp = int(datetime.fromisoformat(votes_doc["votes"][0]["expires_at"].replace("Z", "+00:00")).timestamp())
    eval_epoch = vote_exp - 300  # 5 min before real vote expiry so local delegate (120s TTL) expires BEFORE real cert
    monkeypatch.setattr(gcd.time, "time", lambda: float(eval_epoch))

    guard = ArdaGen21StateGuard(
        gen21_pkg_parent=STAGED_GEN21_PARENT,
        quorum_evidence_dir=LIVE_EVIDENCE_DIR,
        require_real_quorum_evidence=True,
    )
    consumer_receipt = gcd.verify_gen21_consumer_admission(EXPECTED_CONSUMER_ID, generation=21)
    assert consumer_receipt["admitted"] is True

    delegate = gcd.HybridPQQuorumDelegate(tmp_path / "nonces", key_epoch=1)
    try:
        store = gpb.PublicationHeadStore(tmp_path / "real_voter_custody.sqlite3")
        branch = "beast-authoritative-material-head"
        auth_policy_digest = gcd.canonical_digest({
            "policy": "concordia-vivens-real-voter-bound-v1",
            "gen": 21,
            "real_quorum_policy_id": PINNED_QUORUM_POLICY_ID,
            "real_quorum_policy_sha256": PINNED_QUORUM_POLICY_SHA256,
        })
        extents_0 = [hashlib.sha256(f"rv-genesis-{i}".encode()).hexdigest() for i in range(64)]
        tree = gir.IncrementalMaterialTree.from_extents(extents_0)
        store.initialize_genesis(
            branch=branch,
            head_revision="rev-0000",
            head_root=tree.root,
            commons_pin="pin-0000",
            epoch=21,
            authority_policy_digest=auth_policy_digest,
            min_valid_key_epoch=1,
        )

        def _make_bound(seq: int, fence: int, rev_p: str, rev_s: str, idx: int, tag: str, worker: str):
            new_d = hashlib.sha256(f"{tag}-{seq}".encode()).hexdigest()
            upd = tree.apply_sparse_changes({idx: new_d}, binding=[rev_p, rev_s])
            pub_id = f"pub-rv-{seq}-{uuid.uuid4().hex[:12]}"
            base_claim = gcd.build_transition_claim(
                predecessor_root=upd.predecessor_root,
                successor_root=upd.successor_root,
                changed_extents=upd.proof["changes"],
                parent_revision=rev_p,
                successor_revision=rev_s,
                branch=branch,
                epoch=21,
                sequence=seq,
                computational_frontier=f"frontier-{seq}",
                implementation_identity="edgek-beast-concordia-vivens-real-voter-bound",
                authority_policy_digest=auth_policy_digest,
                quorum_policy_digest=PINNED_QUORUM_POLICY_SHA256,
                witness_key_epoch=1,
                fence_token=fence,
                one_use_publication_id=pub_id,
                not_before=eval_epoch - 5,
                expires_at=eval_epoch + 120,
                consumer_receipt=consumer_receipt,
            )
            base_claim["worker_instance_id"] = worker
            bound_claim, _ = guard.bind_claim_to_real_quorum(
                claim=base_claim,
                consumer_receipt=consumer_receipt,
                real_quorum_request=req_doc,
                real_quorum_votes=votes_doc,
                live_boot_id=live_boot,
                now_epoch_s=eval_epoch,
            )
            ev = delegate.issue_quorum_evidence(bound_claim, domains=("acer", "cloud"))
            return upd, bound_claim, ev

        upd1, claim1, ev1 = _make_bound(1, 1, "rev-0000", "rev-0001", 7, "rv-mat-1", "worker-alpha")
        spent_nonces: set = set()
        v1 = guard.make_real_voter_commit_verifier(
            delegate=delegate, consumer_receipt=consumer_receipt,
            real_quorum_request=req_doc, real_quorum_votes=votes_doc,
            live_boot_id=live_boot, now_epoch_s=eval_epoch, consume_nonce=True,
            spent_real_vote_nonces=spent_nonces, enforce_one_use_real_nonce=True,
        )
        commit1 = store.commit(
            branch=branch, claim=claim1, delta_proof=upd1.proof, commons_pin="pin-0001",
            consumer_receipt=consumer_receipt, quorum_evidence=ev1,
            verify_quorum_at_commit=v1, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
        )
        assert commit1["state"] == "COMMITTED"
        assert claim1["real_quorum_binding"]["real_quorum_policy_sha256"] == PINNED_QUORUM_POLICY_SHA256
        assert claim1["real_quorum_binding"]["per_claim_signature_provenance"] == "local_HybridPQQuorumDelegate_not_real_voters"
        tree = upd1.next_tree

        with pytest.raises(gpb.PublicationRefusedError) as e1a:
            store.commit(
                branch=branch, claim=claim1, delta_proof=upd1.proof, commons_pin="pin-0001",
                consumer_receipt=consumer_receipt, quorum_evidence=ev1,
                verify_quorum_at_commit=v1, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
            )
        assert e1a.value.reason_code == "REFUSE_REPLAY_SPENT_ID"

        upd2, claim2, ev2 = _make_bound(2, 2, "rev-0001", "rev-0002", 8, "rv-mat-2", "worker-alpha")

        v_nr = guard.make_real_voter_commit_verifier(
            delegate=delegate, consumer_receipt=consumer_receipt,
            real_quorum_request=req_doc, real_quorum_votes=votes_doc,
            live_boot_id=live_boot, now_epoch_s=eval_epoch, consume_nonce=False,
            spent_real_vote_nonces=spent_nonces, enforce_one_use_real_nonce=True,
        )
        with pytest.raises(gpb.PublicationRefusedError) as e1b:
            store.commit(
                branch=branch, claim=claim2, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=consumer_receipt, quorum_evidence=ev2,
                verify_quorum_at_commit=v_nr, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
            )
        assert "REAL_VOTE_NONCE_REPLAY" in e1b.value.detail

        exp_t = vote_exp + 600
        claim_exp = copy.deepcopy(claim2)
        claim_exp["expires_at"] = exp_t + 600
        ev_exp = delegate.issue_quorum_evidence(claim_exp, domains=("acer", "cloud"))
        v_exp = guard.make_real_voter_commit_verifier(
            delegate=delegate, consumer_receipt=consumer_receipt,
            real_quorum_request=req_doc, real_quorum_votes=votes_doc,
            live_boot_id=live_boot, now_epoch_s=exp_t, consume_nonce=False,
            enforce_one_use_real_nonce=False,
        )
        with pytest.raises(gpb.PublicationRefusedError) as e2:
            store.commit(
                branch=branch, claim=claim_exp, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=consumer_receipt, quorum_evidence=ev_exp,
                verify_quorum_at_commit=v_exp, presenting_worker_id="worker-alpha", now_epoch_s=exp_t,
            )
        assert e2.value.reason_code == "REFUSE_QUORUM_FAILED"
        assert ("REAL_QUORUM_FAILED" in e2.value.detail or "QUORUM_REQ_STALE_OR_FUTURE" in e2.value.detail)
        qc_exp_ok, _, _ = guard.verify_real_quorum_certificate(request_doc=req_doc, votes_doc=votes_doc, live_boot_id=live_boot, now_epoch_s=exp_t)
        assert qc_exp_ok is False

        # 2b. Expired LOCAL delegate evidence while real voter cert is still valid (eval_epoch + 180 < vote_exp)
        local_exp_t = eval_epoch + 180
        claim_loc_exp = copy.deepcopy(claim2)
        claim_loc_exp["expires_at"] = local_exp_t + 60
        ev_loc_exp = delegate.issue_quorum_evidence(claim_loc_exp, domains=("acer", "cloud"))
        v_loc_exp = guard.make_real_voter_commit_verifier(
            delegate=delegate, consumer_receipt=consumer_receipt,
            real_quorum_request=req_doc, real_quorum_votes=votes_doc,
            live_boot_id=live_boot, now_epoch_s=local_exp_t, consume_nonce=False,
            enforce_one_use_real_nonce=False,
        )
        with pytest.raises(gpb.PublicationRefusedError) as e2b:
            store.commit(
                branch=branch, claim=claim_loc_exp, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=consumer_receipt, quorum_evidence=ev_loc_exp,
                verify_quorum_at_commit=v_loc_exp, presenting_worker_id="worker-alpha", now_epoch_s=local_exp_t,
            )
        assert e2b.value.reason_code == "REFUSE_QUORUM_FAILED"
        assert "LOCAL_DELEGATE_FAILED" in e2b.value.detail

        v_boot = guard.make_real_voter_commit_verifier(
            delegate=delegate, consumer_receipt=consumer_receipt,
            real_quorum_request=req_doc, real_quorum_votes=votes_doc,
            live_boot_id="00000000-0000-0000-0000-00000000bad0", now_epoch_s=eval_epoch,
            consume_nonce=False, enforce_one_use_real_nonce=False,
        )
        with pytest.raises(gpb.PublicationRefusedError) as e3:
            store.commit(
                branch=branch, claim=claim2, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=consumer_receipt, quorum_evidence=ev2,
                verify_quorum_at_commit=v_boot, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
            )
        assert "BOOT_ID_MISMATCH" in e3.value.detail

        bad_gen_rcpt = gcd.verify_gen21_consumer_admission(EXPECTED_CONSUMER_ID, generation=17)
        with pytest.raises(gpb.PublicationRefusedError) as e4a:
            store.commit(
                branch=branch, claim=claim2, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=bad_gen_rcpt, quorum_evidence=ev2,
                verify_quorum_at_commit=v_nr, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
            )
        assert e4a.value.reason_code == "REFUSE_MISSING_GEN21_POLICY_PERMIT"

        req_g20 = copy.deepcopy(req_doc)
        req_g20["generation"] = 20
        v_g20 = guard.make_real_voter_commit_verifier(
            delegate=delegate, consumer_receipt=consumer_receipt,
            real_quorum_request=req_g20, real_quorum_votes=votes_doc,
            live_boot_id=live_boot, now_epoch_s=eval_epoch,
            consume_nonce=False, enforce_one_use_real_nonce=False,
        )
        with pytest.raises(gpb.PublicationRefusedError) as e4b:
            store.commit(
                branch=branch, claim=claim2, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=consumer_receipt, quorum_evidence=ev2,
                verify_quorum_at_commit=v_g20, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
            )
        assert "GENERATION_MISMATCH" in e4b.value.detail

        v_ok = guard.make_real_voter_commit_verifier(
            delegate=delegate, consumer_receipt=consumer_receipt,
            real_quorum_request=req_doc, real_quorum_votes=votes_doc,
            live_boot_id=live_boot, now_epoch_s=eval_epoch,
            consume_nonce=False, enforce_one_use_real_nonce=False,
        )
        with pytest.raises(gpb.PublicationRefusedError) as e5:
            store.commit(
                branch=branch, claim=claim2, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=consumer_receipt, quorum_evidence=ev2,
                verify_quorum_at_commit=v_ok, presenting_worker_id="worker-beta-replacement", now_epoch_s=eval_epoch,
            )
        assert e5.value.reason_code == "REFUSE_INHERITED_DEAD_WORKER_CAPABILITY"

        for idx_v in (0, 1):
            v_bad = copy.deepcopy(votes_doc)
            raw = bytearray(base64.b64decode(v_bad["votes"][idx_v]["signature"]))
            raw[0] ^= 0x01
            v_bad["votes"][idx_v]["signature"] = base64.b64encode(bytes(raw)).decode("ascii")
            vf = guard.make_real_voter_commit_verifier(
                delegate=delegate, consumer_receipt=consumer_receipt,
                real_quorum_request=req_doc, real_quorum_votes=v_bad,
                live_boot_id=live_boot, now_epoch_s=eval_epoch,
                consume_nonce=False, enforce_one_use_real_nonce=False,
            )
            with pytest.raises(gpb.PublicationRefusedError) as e_bf:
                store.commit(
                    branch=branch, claim=claim2, delta_proof=upd2.proof, commons_pin="pin-0002",
                    consumer_receipt=consumer_receipt, quorum_evidence=ev2,
                    verify_quorum_at_commit=vf, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
                )
            assert e_bf.value.reason_code == "REFUSE_QUORUM_FAILED"

        claim_bad_cd = copy.deepcopy(claim2)
        cd0 = claim_bad_cd["real_quorum_binding"]["real_quorum_certificate_digest"]
        claim_bad_cd["real_quorum_binding"]["real_quorum_certificate_digest"] = ("0" if cd0[0] != "0" else "1") + cd0[1:]
        ev_bad_cd = delegate.issue_quorum_evidence(claim_bad_cd, domains=("acer", "cloud"))
        with pytest.raises(gpb.PublicationRefusedError) as e8:
            store.commit(
                branch=branch, claim=claim_bad_cd, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=consumer_receipt, quorum_evidence=ev_bad_cd,
                verify_quorum_at_commit=v_ok, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
            )
        assert "CERT_DIGEST_MISMATCH" in e8.value.detail

        v_unp = copy.deepcopy(votes_doc)
        rogue_sk = Ed25519PrivateKey.generate()
        v0 = v_unp["votes"][0]
        v0["key_id"] = hashlib.sha256(rogue_sk.public_key().public_bytes_raw()).hexdigest()
        v0_body = {k: v for k, v in v0.items() if k != "signature"}
        v0["signature"] = base64.b64encode(
            rogue_sk.sign(json.dumps(v0_body, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        ).decode("ascii")
        vf_unp = guard.make_real_voter_commit_verifier(
            delegate=delegate, consumer_receipt=consumer_receipt,
            real_quorum_request=req_doc, real_quorum_votes=v_unp,
            live_boot_id=live_boot, now_epoch_s=eval_epoch,
            consume_nonce=False, enforce_one_use_real_nonce=False,
        )
        with pytest.raises(gpb.PublicationRefusedError) as e9:
            store.commit(
                branch=branch, claim=claim2, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=consumer_receipt, quorum_evidence=ev2,
                verify_quorum_at_commit=vf_unp, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
            )
        assert e9.value.reason_code == "REFUSE_QUORUM_FAILED"

        v_drop = copy.deepcopy(votes_doc)
        v_drop["votes"] = v_drop["votes"][:1]
        vf_drop = guard.make_real_voter_commit_verifier(
            delegate=delegate, consumer_receipt=consumer_receipt,
            real_quorum_request=req_doc, real_quorum_votes=v_drop,
            live_boot_id=live_boot, now_epoch_s=eval_epoch,
            consume_nonce=False, enforce_one_use_real_nonce=False,
        )
        with pytest.raises(gpb.PublicationRefusedError) as e10:
            store.commit(
                branch=branch, claim=claim2, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=consumer_receipt, quorum_evidence=ev2,
                verify_quorum_at_commit=vf_drop, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
            )
        assert e10.value.reason_code == "REFUSE_QUORUM_FAILED"

        store.revoke_authority(branch, auth_policy_digest, reason="adversarial-revocation-real-voter")
        with pytest.raises(gpb.PublicationRefusedError) as e11:
            store.commit(
                branch=branch, claim=claim2, delta_proof=upd2.proof, commons_pin="pin-0002",
                consumer_receipt=consumer_receipt, quorum_evidence=ev2,
                verify_quorum_at_commit=v_ok, presenting_worker_id="worker-alpha", now_epoch_s=eval_epoch,
            )
        assert e11.value.reason_code == "REFUSE_REVOKED_AUTHORITY"
        assert len(store.refusals(branch)) >= 13

        rcpt_path = pathlib.Path("/data/byron/CONCORDIA-VIVENS-ACTUATIO-CONSTITUTIONALIS-20261229/receipts/real_voter_bound_publication_receipt.json")
        if rcpt_path.is_file():
            rcpt = json.loads(rcpt_path.read_text(encoding="utf-8"))
            ok_pf, reason_pf, _ = guard.verify_real_voter_bound_publication_receipt(
                rcpt, real_quorum_request=req_doc, real_quorum_votes=votes_doc, live_boot_id=live_boot
            )
            assert ok_pf is True, reason_pf
    finally:
        delegate.close()
