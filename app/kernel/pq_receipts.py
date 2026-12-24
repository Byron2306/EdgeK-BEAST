"""Hybrid post-quantum receipt signing for BEAST R24C / crystal-compute evidence.

Every receipt is signed twice over the same domain-separated canonical bytes:
once with classical Ed25519 and once with ML-DSA-65 (FIPS 204). Verification is
strict-hybrid: BOTH signatures must be present and valid under the verifier's
trusted public keys, otherwise the receipt is rejected. There is no
single-algorithm fallback and no simulated PQ path.

ML-DSA-65 backends (auto-detected, never faked):
  * openssl  - OpenSSL >= 3.5 CLI (openssl genpkey -algorithm ML-DSA-65,
               openssl pkeyutl -sign/-verify -rawin)
  * liboqs   - liboqs-python (oqs.Signature("ML-DSA-65"))
If neither backend is available, signing raises PQBackendUnavailable and
verification fails closed.

Envelope schema (beast.hybrid_pq.envelope.v1)::

    {
      "schema": "beast.hybrid_pq.envelope.v1",
      "domain": "beast.r24c.receipt.v1",
      "payload": {...},
      "payload_sha256": "<hex>",
      "hybrid_policy": "require_both",
      "signatures": {
        "ed25519":   {"alg": "Ed25519",   "key_id": "...", "public_key": "<b64>", "signature": "<b64>"},
        "ml_dsa_65": {"alg": "ML-DSA-65", "key_id": "...", "public_key": "<b64>", "signature": "<b64>", "backend": "openssl"}
      }
    }

Signed bytes = b"beast.hybrid_pq.v1\x00" || u16be(len(domain)) || domain || canonical_json(payload).
Private keys are never embedded in envelopes.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Tuple

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

ENVELOPE_SCHEMA = "beast.hybrid_pq.envelope.v1"
HYBRID_POLICY = "require_both"
SIGNED_PREFIX = b"beast.hybrid_pq.v1\x00"

R24C_RECEIPT_DOMAIN = "beast.r24c.receipt.v1"
R24C_STATUS_DOMAIN = "beast.r24c.status.v1"
CRYSTAL_COMPUTE_PROOF_DOMAIN = "beast.crystal_compute.proof_envelope.v1"

ED25519_ALG = "Ed25519"
MLDSA_ALG = "ML-DSA-65"
ED25519_PUB_LEN = 32
ED25519_SIG_LEN = 64
MLDSA65_PUB_LEN = 1952
MLDSA65_SIG_LEN = 3309

# SubjectPublicKeyInfo prefix for id-ml-dsa-65 (RFC 9881): SEQ { SEQ { OID }, BIT STRING }
_MLDSA65_SPKI_PREFIX = bytes.fromhex("308207b2300b0609608648016503040312038207a100")

_OPENSSL_TIMEOUT_S = 30


class PQBackendUnavailable(RuntimeError):
    """Raised when no real ML-DSA-65 implementation is available."""


class HybridSigningError(RuntimeError):
    """Raised when a hybrid signature cannot be produced."""


# --------------------------------------------------------------------------- canonical JSON

def canonical_json(obj: Any) -> bytes:
    """Deterministic UTF-8 JSON: sorted keys, no insignificant whitespace, no NaN/Inf."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _check_domain(domain: str) -> bytes:
    if not isinstance(domain, str) or not domain:
        raise ValueError("domain must be a non-empty string")
    raw = domain.encode("utf-8")
    if len(raw) > 0xFFFF:
        raise ValueError("domain too long")
    return raw


def signing_bytes(domain: str, payload: Any) -> bytes:
    """Domain-separated message that both algorithms sign."""
    raw = _check_domain(domain)
    return SIGNED_PREFIX + len(raw).to_bytes(2, "big") + raw + canonical_json(payload)


def _b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64d(text: Any) -> Optional[bytes]:
    if not isinstance(text, str):
        return None
    try:
        return base64.b64decode(text.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        return None


def _key_id(alg: str, public_key: bytes) -> str:
    return hashlib.sha256(alg.encode("ascii") + b"\x00" + public_key).hexdigest()[:16]


# --------------------------------------------------------------------------- ML-DSA-65 backends

def _openssl_bin() -> Optional[str]:
    override = os.environ.get("BEAST_PQ_OPENSSL", "").strip()
    return override or shutil.which("openssl")


def openssl_supports_mldsa65() -> bool:
    exe = _openssl_bin()
    if not exe:
        return False
    try:
        out = subprocess.run(
            [exe, "list", "-signature-algorithms"], capture_output=True, timeout=_OPENSSL_TIMEOUT_S
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and b"ML-DSA-65" in out.stdout


def liboqs_supports_mldsa65() -> bool:
    try:
        import oqs  # type: ignore
    except Exception:
        return False
    try:
        with oqs.Signature(MLDSA_ALG):
            return True
    except Exception:
        return False


def available_mldsa_backends() -> Tuple[str, ...]:
    found = []
    if openssl_supports_mldsa65():
        found.append("openssl")
    if liboqs_supports_mldsa65():
        found.append("liboqs")
    return tuple(found)


def select_mldsa_backend(preferred: Optional[str] = None) -> str:
    """Pick a real ML-DSA-65 backend. Order: explicit > BEAST_PQ_MLDSA_BACKEND > openssl > liboqs."""
    want = (preferred or os.environ.get("BEAST_PQ_MLDSA_BACKEND", "") or "auto").strip().lower()
    avail = available_mldsa_backends()
    if want in ("", "auto"):
        if avail:
            return avail[0]
    elif want in avail:
        return want
    raise PQBackendUnavailable(
        "no usable ML-DSA-65 backend (requested=%r, available=%r); refusing to fake PQ" % (want, list(avail))
    )


def _run_openssl(args, workdir: str) -> subprocess.CompletedProcess:
    exe = _openssl_bin()
    if not exe:
        raise PQBackendUnavailable("openssl binary not found")
    return subprocess.run([exe, *args], cwd=workdir, capture_output=True, timeout=_OPENSSL_TIMEOUT_S)


def _spki_to_raw_mldsa65(spki: bytes) -> bytes:
    if not spki.startswith(_MLDSA65_SPKI_PREFIX) or len(spki) != len(_MLDSA65_SPKI_PREFIX) + MLDSA65_PUB_LEN:
        raise HybridSigningError("unexpected ML-DSA-65 SubjectPublicKeyInfo encoding")
    return spki[len(_MLDSA65_SPKI_PREFIX):]


def _openssl_pub_from_pem(private_pem: bytes) -> bytes:
    with tempfile.TemporaryDirectory(prefix="beast-pq-") as d:
        os.chmod(d, 0o700)
        path = os.path.join(d, "k.pem")
        with open(path, "wb") as fh:
            fh.write(private_pem)
        os.chmod(path, 0o600)
        r = _run_openssl(["pkey", "-in", "k.pem", "-pubout", "-outform", "DER", "-out", "p.der"], d)
        if r.returncode != 0:
            raise HybridSigningError("openssl ML-DSA-65 public key export failed")
        with open(os.path.join(d, "p.der"), "rb") as fh:
            return _spki_to_raw_mldsa65(fh.read())


def _openssl_mldsa_keygen() -> Tuple[bytes, bytes]:
    with tempfile.TemporaryDirectory(prefix="beast-pq-") as d:
        os.chmod(d, 0o700)
        r = _run_openssl(["genpkey", "-algorithm", MLDSA_ALG, "-out", "k.pem"], d)
        if r.returncode != 0:
            raise HybridSigningError("openssl ML-DSA-65 keygen failed")
        path = os.path.join(d, "k.pem")
        os.chmod(path, 0o600)
        with open(path, "rb") as fh:
            pem = fh.read()
    return pem, _openssl_pub_from_pem(pem)


def _openssl_mldsa_sign(private_pem: bytes, message: bytes) -> bytes:
    with tempfile.TemporaryDirectory(prefix="beast-pq-") as d:
        os.chmod(d, 0o700)
        path = os.path.join(d, "k.pem")
        with open(path, "wb") as fh:
            fh.write(private_pem)
        os.chmod(path, 0o600)
        with open(os.path.join(d, "m.bin"), "wb") as fh:
            fh.write(message)
        r = _run_openssl(["pkeyutl", "-sign", "-inkey", "k.pem", "-rawin", "-in", "m.bin", "-out", "s.bin"], d)
        if r.returncode != 0:
            raise HybridSigningError("openssl ML-DSA-65 signing failed")
        with open(os.path.join(d, "s.bin"), "rb") as fh:
            return fh.read()


def _openssl_mldsa_verify(public_raw: bytes, message: bytes, signature: bytes) -> bool:
    with tempfile.TemporaryDirectory(prefix="beast-pq-") as d:
        with open(os.path.join(d, "p.der"), "wb") as fh:
            fh.write(_MLDSA65_SPKI_PREFIX + public_raw)
        with open(os.path.join(d, "m.bin"), "wb") as fh:
            fh.write(message)
        with open(os.path.join(d, "s.bin"), "wb") as fh:
            fh.write(signature)
        r = _run_openssl(
            ["pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey", "p.der",
             "-rawin", "-in", "m.bin", "-sigfile", "s.bin"],
            d,
        )
        return r.returncode == 0 and b"Signature Verified Successfully" in r.stdout


def _liboqs_mldsa_keygen() -> Tuple[bytes, bytes]:
    import oqs  # type: ignore

    signer = oqs.Signature(MLDSA_ALG)
    try:
        public = signer.generate_keypair()
        secret = signer.export_secret_key()
    finally:
        signer.free()
    return secret, public


def _liboqs_mldsa_sign(secret: bytes, message: bytes) -> bytes:
    import oqs  # type: ignore

    signer = oqs.Signature(MLDSA_ALG, secret)
    try:
        return signer.sign(message)
    finally:
        signer.free()


def _liboqs_mldsa_verify(public_raw: bytes, message: bytes, signature: bytes) -> bool:
    import oqs  # type: ignore

    verifier = oqs.Signature(MLDSA_ALG)
    try:
        return bool(verifier.verify(message, signature, public_raw))
    except Exception:
        return False
    finally:
        verifier.free()


def mldsa65_verify(public_raw: bytes, message: bytes, signature: bytes, backend: Optional[str] = None) -> bool:
    chosen = select_mldsa_backend(backend)
    if len(public_raw) != MLDSA65_PUB_LEN or len(signature) != MLDSA65_SIG_LEN:
        return False
    if chosen == "openssl":
        return _openssl_mldsa_verify(public_raw, message, signature)
    return _liboqs_mldsa_verify(public_raw, message, signature)


# --------------------------------------------------------------------------- keys

@dataclass
class HybridKeyPair:
    """Ed25519 + ML-DSA-65 key pair held in memory (never serialized into envelopes)."""

    ed25519_private: Ed25519PrivateKey
    mldsa_private: bytes  # openssl: PKCS#8 PEM; liboqs: raw secret key
    mldsa_backend: str
    _mldsa_public: bytes = field(repr=False, default=b"")

    @property
    def ed25519_public(self) -> bytes:
        return self.ed25519_private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    @property
    def mldsa_public(self) -> bytes:
        return self._mldsa_public

    def public_keys(self) -> "HybridPublicKeys":
        return HybridPublicKeys(ed25519=self.ed25519_public, ml_dsa_65=self.mldsa_public)


@dataclass(frozen=True)
class HybridPublicKeys:
    ed25519: bytes
    ml_dsa_65: bytes


def generate_hybrid_keypair(backend: Optional[str] = None) -> HybridKeyPair:
    chosen = select_mldsa_backend(backend)
    ed = Ed25519PrivateKey.generate()
    if chosen == "openssl":
        pem, pub = _openssl_mldsa_keygen()
        return HybridKeyPair(ed25519_private=ed, mldsa_private=pem, mldsa_backend="openssl", _mldsa_public=pub)
    secret, pub = _liboqs_mldsa_keygen()
    return HybridKeyPair(ed25519_private=ed, mldsa_private=secret, mldsa_backend="liboqs", _mldsa_public=pub)


# --------------------------------------------------------------------------- sign / verify

def sign_hybrid(payload: Any, keys: HybridKeyPair, *, domain: str) -> Dict[str, Any]:
    """Produce a strict-hybrid envelope over payload bound to domain."""
    canon = canonical_json(payload)
    message = signing_bytes(domain, payload)
    ed_sig = keys.ed25519_private.sign(message)
    if keys.mldsa_backend == "openssl":
        pq_sig = _openssl_mldsa_sign(keys.mldsa_private, message)
    elif keys.mldsa_backend == "liboqs":
        pq_sig = _liboqs_mldsa_sign(keys.mldsa_private, message)
    else:
        raise PQBackendUnavailable("unknown ML-DSA backend %r" % (keys.mldsa_backend,))
    if len(pq_sig) != MLDSA65_SIG_LEN:
        raise HybridSigningError("unexpected ML-DSA-65 signature length")
    ed_pub = keys.ed25519_public
    pq_pub = keys.mldsa_public
    return {
        "schema": ENVELOPE_SCHEMA,
        "domain": domain,
        "payload": json.loads(canon.decode("utf-8")),
        "payload_sha256": hashlib.sha256(canon).hexdigest(),
        "hybrid_policy": HYBRID_POLICY,
        "signatures": {
            "ed25519": {
                "alg": ED25519_ALG,
                "key_id": _key_id(ED25519_ALG, ed_pub),
                "public_key": _b64e(ed_pub),
                "signature": _b64e(ed_sig),
            },
            "ml_dsa_65": {
                "alg": MLDSA_ALG,
                "key_id": _key_id(MLDSA_ALG, pq_pub),
                "public_key": _b64e(pq_pub),
                "signature": _b64e(pq_sig),
                "backend": keys.mldsa_backend,
            },
        },
    }


def verify_hybrid(
    envelope: Any,
    trusted: HybridPublicKeys,
    *,
    expected_domain: str,
    backend: Optional[str] = None,
) -> Dict[str, Any]:
    """Strict-hybrid verification. Never raises on malformed input; returns a verdict dict.

    ok is True only if the envelope is well-formed, its domain equals expected_domain,
    the payload digest matches, both embedded public keys equal the trusted keys,
    and BOTH signatures verify.
    """
    checks: Dict[str, bool] = {}
    reasons = []

    def verdict(ok: bool) -> Dict[str, Any]:
        return {
            "ok": ok,
            "policy": HYBRID_POLICY,
            "expected_domain": expected_domain,
            "checks": checks,
            "reasons": reasons,
        }

    def fail(reason: str) -> Dict[str, Any]:
        reasons.append(reason)
        return verdict(False)

    if not isinstance(envelope, Mapping):
        return fail("envelope_not_object")
    if envelope.get("schema") != ENVELOPE_SCHEMA:
        return fail("schema_mismatch")
    if envelope.get("hybrid_policy") != HYBRID_POLICY:
        return fail("hybrid_policy_mismatch")
    domain = envelope.get("domain")
    checks["domain_matches"] = domain == expected_domain
    if not checks["domain_matches"]:
        return fail("domain_mismatch")
    if "payload" not in envelope:
        return fail("payload_missing")
    payload = envelope["payload"]
    try:
        canon = canonical_json(payload)
        message = signing_bytes(expected_domain, payload)
    except (TypeError, ValueError):
        return fail("payload_not_canonicalizable")
    checks["payload_sha256_matches"] = envelope.get("payload_sha256") == hashlib.sha256(canon).hexdigest()
    if not checks["payload_sha256_matches"]:
        return fail("payload_digest_mismatch")

    sigs = envelope.get("signatures")
    if not isinstance(sigs, Mapping):
        return fail("signatures_missing")

    results: Dict[str, bool] = {}
    for slot, alg, pub_len, sig_len, trusted_pub in (
        ("ed25519", ED25519_ALG, ED25519_PUB_LEN, ED25519_SIG_LEN, trusted.ed25519),
        ("ml_dsa_65", MLDSA_ALG, MLDSA65_PUB_LEN, MLDSA65_SIG_LEN, trusted.ml_dsa_65),
    ):
        entry = sigs.get(slot)
        if not isinstance(entry, Mapping):
            checks[slot + "_present"] = False
            reasons.append(slot + "_signature_missing")
            results[slot] = False
            continue
        checks[slot + "_present"] = True
        if entry.get("alg") != alg:
            reasons.append(slot + "_alg_mismatch")
            results[slot] = False
            continue
        pub = _b64d(entry.get("public_key"))
        sig = _b64d(entry.get("signature"))
        if pub is None or len(pub) != pub_len:
            reasons.append(slot + "_public_key_malformed")
            results[slot] = False
            continue
        checks[slot + "_public_key_trusted"] = pub == trusted_pub
        if not checks[slot + "_public_key_trusted"]:
            reasons.append(slot + "_public_key_untrusted")
            results[slot] = False
            continue
        if sig is None or len(sig) != sig_len:
            reasons.append(slot + "_signature_malformed")
            results[slot] = False
            continue
        if slot == "ed25519":
            try:
                Ed25519PublicKey.from_public_bytes(trusted_pub).verify(sig, message)
                ok = True
            except (InvalidSignature, ValueError):
                ok = False
        else:
            try:
                ok = mldsa65_verify(trusted_pub, message, sig, backend)
            except PQBackendUnavailable:
                reasons.append("ml_dsa_65_backend_unavailable")
                ok = False
        checks[slot + "_signature_valid"] = ok
        if not ok:
            reasons.append(slot + "_signature_invalid")
        results[slot] = ok

    return verdict(bool(results.get("ed25519")) and bool(results.get("ml_dsa_65")))


# --------------------------------------------------------------------------- R24C / crystal-compute helpers

def sign_r24c_receipt(receipt: Mapping[str, Any], keys: HybridKeyPair) -> Dict[str, Any]:
    """Hybrid-sign an R24C verification receipt (e.g. the r24c/verify response payload)."""
    return sign_hybrid(dict(receipt), keys, domain=R24C_RECEIPT_DOMAIN)


def verify_r24c_receipt(envelope: Any, trusted: HybridPublicKeys, *, backend: Optional[str] = None) -> Dict[str, Any]:
    return verify_hybrid(envelope, trusted, expected_domain=R24C_RECEIPT_DOMAIN, backend=backend)


def sign_r24c_status(status: Mapping[str, Any], keys: HybridKeyPair) -> Dict[str, Any]:
    """Hybrid-sign an R24C status payload (r24c/status response) under its own domain."""
    return sign_hybrid(dict(status), keys, domain=R24C_STATUS_DOMAIN)


def verify_r24c_status(envelope: Any, trusted: HybridPublicKeys, *, backend: Optional[str] = None) -> Dict[str, Any]:
    return verify_hybrid(envelope, trusted, expected_domain=R24C_STATUS_DOMAIN, backend=backend)


def sign_crystal_compute_proof_envelope(proof: Mapping[str, Any], keys: HybridKeyPair) -> Dict[str, Any]:
    """Hybrid-sign a crystal-compute proof envelope under its own domain."""
    return sign_hybrid(dict(proof), keys, domain=CRYSTAL_COMPUTE_PROOF_DOMAIN)


def verify_crystal_compute_proof_envelope(
    envelope: Any, trusted: HybridPublicKeys, *, backend: Optional[str] = None
) -> Dict[str, Any]:
    return verify_hybrid(envelope, trusted, expected_domain=CRYSTAL_COMPUTE_PROOF_DOMAIN, backend=backend)
