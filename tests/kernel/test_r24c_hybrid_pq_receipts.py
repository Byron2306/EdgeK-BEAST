"""Unit tests for hybrid (Ed25519 + ML-DSA-65) R24C / crystal-compute receipt signing."""

from __future__ import annotations

import base64
import copy
import json

import pytest

pq = pytest.importorskip("app.kernel.pq_receipts")

BACKENDS = pq.available_mldsa_backends()
pytestmark = pytest.mark.skipif(not BACKENDS, reason="no real ML-DSA-65 backend (OpenSSL >= 3.5 or liboqs)")

VERIFY_RECEIPT = {
    "schema": "beast.crystal_r24c.verify.v1",
    "beast_object_type": "crystal_r24c_verify",
    "ok": True,
    "outcome": "pass",
    "native_elapsed_ms": 4.25,
    "receipt": {"ok": True, "sweeps": 64, "quorum_abi_bytes": 56, "envelope": {"bound": True, "verified": True}},
    "status": {"schema": "beast.crystal_r24c.status.v1", "available": True, "native_ready": True},
}
STATUS = {"schema": "beast.crystal_r24c.status.v1", "beast_object_type": "crystal_r24c_status",
          "available": True, "native_ready": True, "bridge_api": ["self_test", "verify_r24c_envelope"]}
PROOF = {"beast_object_type": "crystal_compute_proof_envelope", "proof_id": "crystal_proof_demo",
         "manifest_digest": "ab" * 32, "lanes": ["native", "python"], "verdict": "pass"}


@pytest.fixture(scope="module", params=BACKENDS or ["none"])
def backend(request):
    return request.param


@pytest.fixture(scope="module")
def keys(backend):
    return pq.generate_hybrid_keypair(backend)


@pytest.fixture(scope="module")
def other_keys(backend):
    return pq.generate_hybrid_keypair(backend)


def _flip_b64(text: str, index: int = 10) -> str:
    raw = bytearray(base64.b64decode(text))
    raw[index] ^= 0x01
    return base64.b64encode(bytes(raw)).decode("ascii")


def test_backend_is_real(backend):
    assert backend in ("openssl", "liboqs")
    assert pq.select_mldsa_backend(backend) == backend


def test_keygen_sizes(keys):
    pub = keys.public_keys()
    assert len(pub.ed25519) == 32
    assert len(pub.ml_dsa_65) == 1952


def test_roundtrip_r24c_verify_receipt(keys, backend):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    assert env["domain"] == "beast.r24c.receipt.v1"
    assert env["hybrid_policy"] == "require_both"
    assert set(env["signatures"]) == {"ed25519", "ml_dsa_65"}
    assert len(base64.b64decode(env["signatures"]["ed25519"]["signature"])) == 64
    assert len(base64.b64decode(env["signatures"]["ml_dsa_65"]["signature"])) == 3309
    v = pq.verify_r24c_receipt(json.loads(json.dumps(env)), keys.public_keys())
    assert v["ok"], v
    assert v["checks"]["ed25519_signature_valid"] and v["checks"]["ml_dsa_65_signature_valid"]


def test_roundtrip_status_and_proof_envelope(keys):
    s = pq.sign_r24c_status(STATUS, keys)
    assert s["domain"] == "beast.r24c.status.v1"
    assert pq.verify_r24c_status(s, keys.public_keys())["ok"]
    p = pq.sign_crystal_compute_proof_envelope(PROOF, keys)
    assert p["domain"] == "beast.crystal_compute.proof_envelope.v1"
    assert pq.verify_crystal_compute_proof_envelope(p, keys.public_keys())["ok"]


def test_cross_backend_interop(keys):
    if len(BACKENDS) < 2:
        pytest.skip("only one ML-DSA-65 backend available")
    other = [b for b in BACKENDS if b != keys.mldsa_backend][0]
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    assert pq.verify_r24c_receipt(env, keys.public_keys(), backend=other)["ok"]
    kp2 = pq.generate_hybrid_keypair(other)
    env2 = pq.sign_r24c_receipt(VERIFY_RECEIPT, kp2)
    assert pq.verify_r24c_receipt(env2, kp2.public_keys(), backend=keys.mldsa_backend)["ok"]


def test_canonical_json_key_order_independent(keys):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    env["payload"] = dict(reversed(list(env["payload"].items())))
    assert pq.verify_r24c_receipt(env, keys.public_keys())["ok"]
    assert pq.canonical_json({"b": 1, "a": [1, 2]}) == b'{"a":[1,2],"b":1}'


def test_tampered_payload_fails(keys):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    bad = copy.deepcopy(env)
    bad["payload"]["ok"] = False
    assert not pq.verify_r24c_receipt(bad, keys.public_keys())["ok"]
    # attacker also recomputes the digest: signatures must still reject
    import hashlib
    bad["payload_sha256"] = hashlib.sha256(pq.canonical_json(bad["payload"])).hexdigest()
    v = pq.verify_r24c_receipt(bad, keys.public_keys())
    assert not v["ok"]
    assert "ed25519_signature_invalid" in v["reasons"]
    assert "ml_dsa_65_signature_invalid" in v["reasons"]


@pytest.mark.parametrize("slot", ["ed25519", "ml_dsa_65"])
def test_missing_signature_fails(keys, slot):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    bad = copy.deepcopy(env)
    del bad["signatures"][slot]
    v = pq.verify_r24c_receipt(bad, keys.public_keys())
    assert not v["ok"]
    assert slot + "_signature_missing" in v["reasons"]
    bad2 = copy.deepcopy(env)
    bad2["signatures"][slot]["signature"] = ""
    assert not pq.verify_r24c_receipt(bad2, keys.public_keys())["ok"]


@pytest.mark.parametrize("slot", ["ed25519", "ml_dsa_65"])
def test_corrupted_signature_fails(keys, slot):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    bad = copy.deepcopy(env)
    bad["signatures"][slot]["signature"] = _flip_b64(bad["signatures"][slot]["signature"])
    v = pq.verify_r24c_receipt(bad, keys.public_keys())
    assert not v["ok"]
    assert slot + "_signature_invalid" in v["reasons"]
    bad["signatures"][slot]["signature"] = "!!not-base64!!"
    assert not pq.verify_r24c_receipt(bad, keys.public_keys())["ok"]


def test_swapped_signatures_between_algorithms_fail(keys):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    bad = copy.deepcopy(env)
    bad["signatures"]["ml_dsa_65"]["alg"] = "Ed25519"
    assert not pq.verify_r24c_receipt(bad, keys.public_keys())["ok"]


@pytest.mark.parametrize("which", ["ed25519", "ml_dsa_65", "both"])
def test_wrong_public_key_fails(keys, other_keys, which):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    good, bad = keys.public_keys(), other_keys.public_keys()
    trusted = pq.HybridPublicKeys(
        ed25519=bad.ed25519 if which in ("ed25519", "both") else good.ed25519,
        ml_dsa_65=bad.ml_dsa_65 if which in ("ml_dsa_65", "both") else good.ml_dsa_65,
    )
    assert not pq.verify_r24c_receipt(env, trusted)["ok"]


def test_envelope_signed_by_other_keys_fails(keys, other_keys):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, other_keys)
    assert not pq.verify_r24c_receipt(env, keys.public_keys())["ok"]


def test_substituted_embedded_public_key_fails(keys, other_keys):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    bad = copy.deepcopy(env)
    bad["signatures"]["ml_dsa_65"]["public_key"] = base64.b64encode(other_keys.public_keys().ml_dsa_65).decode()
    v = pq.verify_r24c_receipt(bad, keys.public_keys())
    assert not v["ok"]
    assert "ml_dsa_65_public_key_untrusted" in v["reasons"]


def test_domain_mismatch_fails(keys):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    assert not pq.verify_r24c_status(env, keys.public_keys())["ok"]
    assert not pq.verify_crystal_compute_proof_envelope(env, keys.public_keys())["ok"]
    # relabel the envelope domain to another known domain: signature no longer matches
    relabel = copy.deepcopy(env)
    relabel["domain"] = "beast.r24c.status.v1"
    v = pq.verify_r24c_status(relabel, keys.public_keys())
    assert not v["ok"]
    assert "ed25519_signature_invalid" in v["reasons"] and "ml_dsa_65_signature_invalid" in v["reasons"]
    # status signed, verified as receipt
    s = pq.sign_r24c_status(STATUS, keys)
    assert not pq.verify_r24c_receipt(s, keys.public_keys())["ok"]


def test_policy_downgrade_fails(keys):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    bad = copy.deepcopy(env)
    bad["hybrid_policy"] = "ed25519_only"
    assert not pq.verify_r24c_receipt(bad, keys.public_keys())["ok"]


def test_malformed_inputs_never_raise(keys):
    for junk in (None, [], "x", 3, {}, {"schema": pq.ENVELOPE_SCHEMA}):
        assert not pq.verify_r24c_receipt(junk, keys.public_keys())["ok"]


def test_no_backend_never_fakes_pq(monkeypatch):
    monkeypatch.setattr(pq, "openssl_supports_mldsa65", lambda: False)
    monkeypatch.setattr(pq, "liboqs_supports_mldsa65", lambda: False)
    with pytest.raises(pq.PQBackendUnavailable):
        pq.select_mldsa_backend()
    with pytest.raises(pq.PQBackendUnavailable):
        pq.generate_hybrid_keypair()


def test_no_backend_verification_fails_closed(keys, monkeypatch):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    monkeypatch.setattr(pq, "openssl_supports_mldsa65", lambda: False)
    monkeypatch.setattr(pq, "liboqs_supports_mldsa65", lambda: False)
    v = pq.verify_r24c_receipt(env, keys.public_keys())
    assert not v["ok"]
    assert "ml_dsa_65_backend_unavailable" in v["reasons"]


def test_private_keys_not_in_envelope(keys):
    env = pq.sign_r24c_receipt(VERIFY_RECEIPT, keys)
    blob = json.dumps(env)
    assert "PRIVATE KEY" not in blob
