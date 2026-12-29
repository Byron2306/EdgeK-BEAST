"""Cryptographic ARDA GEN21 Constitutional State Guard & Protected Publication Gate.

Enforces fail-closed constitutional admission for UniversalCrystallisBridge and
BEAST's protected material publication path:
  - NEVER trusts JSON status booleans (quote_verification.ok, silicon_signed,
    chain_verified) or signature-length checks as constitutional authority.
  - Cryptographically verifies the live GEN21 signed deployment envelope
    (/var/lib/arda/gen21-qualificatio-staging/gen21-deployment.signed.json) with
    real Ed25519 over b"ARDA/BOOT-DEPLOYMENT/v1\\0" + canonical(payload) against
    the pinned GEN12/GEN21 release-authority public key (PEM SHA-256 49a41a66...),
    and confirms canonical payload SHA-256 matches ring0-restore.json (75a35547...).
  - Cryptographically re-verifies the TPM 2.0 PCR quote in
    07_sovereign_attestation.json: parses raw TPMS_ATTEST, TPM2B_PUBLIC, and
    TPMT_SIGNATURE, verifies RSA-2048 RSASSA-SHA256 signature over TPMS_ATTEST,
    confirms SHA-256(concat(quoted PCRs)) == pcrDigest, confirms PCR11 ==
    a3df65c9ed6543fda1cea437d1916010c9b231ccab37366b9b360f8749efe657, confirms
    extraData == nonce, checks timestamp freshness, and cryptographically verifies
    the 5-cert Microsoft Pluton EK X.509 chain to pinned Root CA 2021.
  - Supports offline cryptographic verification of ARDA's pinned persistent
    quorum AK (0x81010002, /etc/arda/quorum/quorum-ak.pub.pem) quote and real
    voter quorum certificates (policy arda-gen21-quorum-routine-epoch4-acer0502,
    SHA-256 524ee884...: Acer Ed25519 + HF Space SLH-DSA-SHA2-192s) via ARDA's
    own verdict_quorum.py + quorum_enforcement.py, plus Acer 8774 custody witness
    Ed25519 receipts (/etc/arda/gen20-f04/acer_witness_pubkey.pem).
  - Qualifies GEN21 consumer permits through the ACTUS FINALIS protected
    publication path (beast-material-publication /
    resource:beast-authoritative-material-head) and optionally queries the
    least-privilege R24C Unix socket helper.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.kernel.crystallis.r24c_helper import query_r24c_helper

ENV_GUARD_ENABLED = "CRYSTALLIS_ARDA_GEN21_GUARD_ENABLED"
ENV_R24C_HELPER_SOCKET = "BEAST_R24C_HELPER_SOCKET"
ENV_QUORUM_EVIDENCE_DIR = "BEAST_ARDA_QUORUM_EVIDENCE_DIR"

DEFAULT_BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
DEFAULT_RING0_RESTORE_PATH = Path("/run/arda/ring0-restore.json")
DEFAULT_ATTESTATION_PATH = Path("/var/lib/arda/attestation/latest/07_sovereign_attestation.json")
DEFAULT_ATTESTATION_DIR = Path("/var/lib/arda/attestation/latest")
DEFAULT_PLUTON_TRUST_DIR = Path("/etc/arda/trust/microsoft-pluton")
DEFAULT_DEPLOYMENT_SIGNED_PATH = Path("/var/lib/arda/gen21-qualificatio-staging/gen21-deployment.signed.json")
DEFAULT_RELEASE_PUBLIC_PEM_PATH = Path("/etc/arda/gen14-admission.bak-20261207T013525/release-public.pem")
DEFAULT_QUORUM_POLICY_DIR = Path("/etc/arda/quorum")
DEFAULT_QUORUM_AK_PEM_PATH = Path("/etc/arda/quorum/quorum-ak.pub.pem")
DEFAULT_ACER_CUSTODY_PUBKEY_PATH = Path("/etc/arda/gen20-f04/acer_witness_pubkey.pem")
DEFAULT_QUORUM_LIVE_DIR = Path("/usr/local/libexec/arda/quorum-live")

DEFAULT_REQUIRED_GENERATION = 21
DEFAULT_MAX_ATTESTATION_AGE_S = 86400 * 7  # 7 days (matches GEN21 manifest validity window)
DEFAULT_MAX_DEPLOYMENT_LIFETIME_S = 30 * 86400  # 30 days (matches ring-0 deployment_profile.py)
DEFAULT_MAX_QUORUM_VOTE_AGE_S = 600  # matches /etc/arda/quorum/enforcement.json

# Pinned GEN12/GEN21 release-authority Ed25519 public key (Byron2306/arda-pq-witnesses)
DEPLOYMENT_SIGNATURE_DOMAIN = b"ARDA/BOOT-DEPLOYMENT/v1\x00"
PINNED_RELEASE_AUTHORITY_PEM = (
    b"-----BEGIN PUBLIC KEY-----\n"
    b"MCowBQYDK2VwAyEA7uXn260GP/ujDkt5fIIIVoCFwykYYJ/BFPJFbZhgQ0w=\n"
    b"-----END PUBLIC KEY-----\n"
)
PINNED_RELEASE_AUTHORITY_PEM_SHA256 = "49a41a66b8c45e9d52fca4f65095a0fa7048ae3916c600cff65d6caaf68f60fb"
PINNED_RELEASE_AUTHORITY_SPKI_SHA256 = "cdc3d6004bf30cf2bc47d9a6bfea216a3b1757cff87d2441769c960f0f385d89"
LEGACY_RELEASE_PEM_SHA256 = "b8119d39f6d27567f641f5d9a603074a30f31e4e55c2e06af536b9febaf69253"

# Pinned live GEN21 hardware & policy anchors
PINNED_GEN21_PCR11 = "a3df65c9ed6543fda1cea437d1916010c9b231ccab37366b9b360f8749efe657"
PINNED_PLUTON_ROOT_DER_SHA256 = "32ab5fe7cb4396659fcb621ca14c6fb8fc2420f64050637d77e45a86c5d3916e"
PINNED_PLUTON_EK_SPKI_SHA256 = "ea32377295f9867a4562d9c3972fd260669e40f86c64c822aa18dbd28f5a593c"
PINNED_QUORUM_AK_PEM_SHA256 = "ad851dd777012ddc45aeaba546132bca2d17b68ddea80ab92090058e5bcb1aea"
PINNED_QUORUM_AK_SPKI_SHA256 = "d318b41f0b97f3a8e3ef4acb5b5d22c64f6dc9e994f970d6531fc61975a67ff9"
PINNED_QUORUM_POLICY_ID = "arda-gen21-quorum-routine-epoch4-acer0502"
PINNED_QUORUM_POLICY_SHA256 = "524ee884a59969c030a548edf84129eab2b14213ffb543fe747bc4c328b59662"
PINNED_ACER_CUSTODY_PUBKEY_SHA256 = "5ea75a6a9b3ce1115c359f0e8ff867f024fa39fcd660d97cd97a81f073dfdef4"

TPM_GENERATED_VALUE = 0xFF544347
TPM_ST_ATTEST_QUOTE = 0x8018
TPM_ALG_RSASSA = 0x0014
TPM_ALG_SHA256 = 0x000B

EXPECTED_CONSUMER_ID = "beast-material-publication"
EXPECTED_RESOURCE_SCOPE = "resource:beast-authoritative-material-head"


def is_arda_gen21_guard_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Default ON (fail-closed); disable only when explicitly set to 0/false/no/off."""
    e = os.environ if env is None else env
    raw = str(e.get(ENV_GUARD_ENABLED, "1")).strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _parse_iso_epoch(ts: Any) -> Optional[float]:
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return float(ts)
    if not ts or not isinstance(ts, str):
        return None
    try:
        cleaned = ts.replace("Z", "+00:00")
        return datetime.fromisoformat(cleaned).astimezone(timezone.utc).timestamp()
    except Exception:
        return None


def canonical_json_bytes(obj: Any) -> bytes:
    """Exact canonical JSON encoding used by ARDA ring-0 and release authority."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def parse_tpms_attest_quote(quote_bytes: bytes) -> Dict[str, Any]:
    """Parse raw binary TPMS_ATTEST (TPM 2.0 quote) without trusting any JSON summary."""
    if len(quote_bytes) < 40:
        raise ValueError("TPMS_ATTEST_TOO_SHORT")
    off = 0
    magic, attest_type = struct.unpack_from(">IH", quote_bytes, off)
    off += 6
    if magic != TPM_GENERATED_VALUE:
        raise ValueError(f"TPM_BAD_MAGIC:0x{magic:08x}")
    if attest_type != TPM_ST_ATTEST_QUOTE:
        raise ValueError(f"TPM_NOT_QUOTE_TYPE:0x{attest_type:04x}")

    qsigner_len = struct.unpack_from(">H", quote_bytes, off)[0]
    off += 2
    qsigner = quote_bytes[off : off + qsigner_len]
    off += qsigner_len

    extra_len = struct.unpack_from(">H", quote_bytes, off)[0]
    off += 2
    extra_data = quote_bytes[off : off + extra_len]
    off += extra_len

    # TPMS_CLOCK_INFO (17 bytes) + firmwareVersion (8 bytes)
    if off + 25 > len(quote_bytes):
        raise ValueError("TPMS_ATTEST_TRUNCATED_CLOCK")
    clock, reset_cnt, restart_cnt, safe = struct.unpack_from(">QIIB", quote_bytes, off)
    off += 17
    firmware_ver = struct.unpack_from(">Q", quote_bytes, off)[0]
    off += 8

    # TPMS_QUOTE_INFO: TPML_PCR_SELECTION + TPM2B_DIGEST pcrDigest
    sel_count = struct.unpack_from(">I", quote_bytes, off)[0]
    off += 4
    pcr_indices: List[int] = []
    for _ in range(sel_count):
        halg, sz = struct.unpack_from(">HB", quote_bytes, off)
        off += 3
        if halg != TPM_ALG_SHA256:
            raise ValueError(f"TPM_UNSUPPORTED_PCR_BANK:0x{halg:04x}")
        bitmap = quote_bytes[off : off + sz]
        off += sz
        for byte_i, b in enumerate(bitmap):
            for bit_i in range(8):
                if b & (1 << bit_i):
                    pcr_indices.append(byte_i * 8 + bit_i)

    pcr_digest_len = struct.unpack_from(">H", quote_bytes, off)[0]
    off += 2
    pcr_digest = quote_bytes[off : off + pcr_digest_len]
    off += pcr_digest_len
    if off != len(quote_bytes) or pcr_digest_len != 32:
        raise ValueError("TPMS_ATTEST_TRAILING_OR_BAD_DIGEST")

    return {
        "magic": magic,
        "type": attest_type,
        "qualified_signer_hex": qsigner.hex(),
        "extra_data": extra_data,
        "clock": clock,
        "reset_count": reset_cnt,
        "restart_count": restart_cnt,
        "safe": bool(safe),
        "firmware_version": firmware_ver,
        "pcr_indices": pcr_indices,
        "pcr_digest": pcr_digest,
    }


def extract_rsa2048_ak_from_tpm2b_public(ak_tpm2b: bytes) -> Tuple[rsa.RSAPublicKey, str, str]:
    """Parse TPM2B_PUBLIC (RSA-2048 RSASSA-SHA256) and return (pub_key, ak_name_hex, spki_sha256)."""
    if len(ak_tpm2b) < 260:
        raise ValueError("TPM2B_PUBLIC_TOO_SHORT")
    size = struct.unpack_from(">H", ak_tpm2b, 0)[0]
    tpmt_pub = ak_tpm2b[2 : 2 + size]
    if len(tpmt_pub) != size or size < 258:
        raise ValueError("TPM2B_PUBLIC_SIZE_MISMATCH")
    key_type, name_alg = struct.unpack_from(">HH", tpmt_pub, 0)
    if key_type != 0x0001 or name_alg != TPM_ALG_SHA256:
        raise ValueError(f"TPM2B_PUBLIC_UNSUPPORTED:type=0x{key_type:04x},alg=0x{name_alg:04x}")
    ak_name_hex = "000b" + hashlib.sha256(tpmt_pub).hexdigest()
    mod_len = struct.unpack_from(">H", tpmt_pub, len(tpmt_pub) - 258)[0]
    if mod_len != 256:
        raise ValueError(f"TPM2B_PUBLIC_UNEXPECTED_MOD_LEN:{mod_len}")
    mod_bytes = tpmt_pub[-256:]
    pub = rsa.RSAPublicNumbers(65537, int.from_bytes(mod_bytes, "big")).public_key()
    spki_sha = hashlib.sha256(
        pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()
    return pub, ak_name_hex, spki_sha


def verify_tpmt_rsassa_signature(ak_pub: rsa.RSAPublicKey, sig_blob: bytes, quote_bytes: bytes) -> None:
    """Verify raw TPMT_SIGNATURE (RSASSA-SHA256) over TPMS_ATTEST bytes."""
    if len(sig_blob) < 6:
        raise ValueError("TPMT_SIGNATURE_TOO_SHORT")
    sig_alg, hash_alg, sig_len = struct.unpack_from(">HHH", sig_blob, 0)
    if sig_alg != TPM_ALG_RSASSA or hash_alg != TPM_ALG_SHA256:
        raise ValueError(f"TPMT_SIGNATURE_UNSUPPORTED:alg=0x{sig_alg:04x},halg=0x{hash_alg:04x}")
    rsa_sig = sig_blob[6 : 6 + sig_len]
    if len(rsa_sig) != sig_len or sig_len != 256:
        raise ValueError("TPMT_SIGNATURE_LEN_MISMATCH")
    ak_pub.verify(rsa_sig, quote_bytes, padding.PKCS1v15(), hashes.SHA256())


def _load_x509_cert(path: Path) -> x509.Certificate:
    raw = path.read_bytes()
    if b"-----BEGIN CERTIFICATE-----" in raw:
        return x509.load_pem_x509_certificate(raw)
    return x509.load_der_x509_certificate(raw)


def _verify_x509_sig(cert: x509.Certificate, issuer_pub: Any) -> None:
    if isinstance(issuer_pub, rsa.RSAPublicKey):
        issuer_pub.verify(cert.signature, cert.tbs_certificate_bytes, padding.PKCS1v15(), cert.signature_hash_algorithm)
    elif isinstance(issuer_pub, ec.EllipticCurvePublicKey):
        issuer_pub.verify(cert.signature, cert.tbs_certificate_bytes, ec.ECDSA(cert.signature_hash_algorithm))
    else:
        raise ValueError(f"UNSUPPORTED_X509_ISSUER_KEY:{type(issuer_pub).__name__}")


def verify_pluton_ek_certificate_chain(
    *,
    attestation_dir: Path = DEFAULT_ATTESTATION_DIR,
    pluton_trust_dir: Path = DEFAULT_PLUTON_TRUST_DIR,
    expected_root_der_sha256: str = PINNED_PLUTON_ROOT_DER_SHA256,
    expected_ek_spki_sha256: str = PINNED_PLUTON_EK_SPKI_SHA256,
) -> Tuple[bool, str, Dict[str, str]]:
    """Cryptographically verify the 5-cert Microsoft Pluton EK X.509 chain."""
    chain_paths = [
        attestation_dir / "03_ek_cert_0x01c00002.bin",
        attestation_dir / "03_pluton_device_ekica.der",
        pluton_trust_dir / "pluton-factory-device.pem",
        pluton_trust_dir / "microsoft-pluton-policy-ca-a.pem",
        pluton_trust_dir / "microsoft-pluton-root-ca-2021.pem",
    ]
    for p in chain_paths:
        if not p.is_file():
            return False, f"MISSING_EK_CHAIN_FILE:{p.name}", {}
    try:
        certs = [_load_x509_cert(p) for p in chain_paths]
        for idx in range(len(certs) - 1):
            _verify_x509_sig(certs[idx], certs[idx + 1].public_key())
        _verify_x509_sig(certs[-1], certs[-1].public_key())

        root_der_sha = hashlib.sha256(certs[-1].public_bytes(serialization.Encoding.DER)).hexdigest()
        if expected_root_der_sha256 and root_der_sha != expected_root_der_sha256:
            return False, "PLUTON_ROOT_PIN_MISMATCH", {"root_der_sha256": root_der_sha}

        leaf_spki_sha = hashlib.sha256(
            certs[0].public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        ).hexdigest()
        if expected_ek_spki_sha256 and leaf_spki_sha != expected_ek_spki_sha256:
            return False, "PLUTON_EK_SPKI_PIN_MISMATCH", {"ek_spki_sha256": leaf_spki_sha}

        return True, "PLUTON_EK_CHAIN_VERIFIED", {
            "root_der_sha256": root_der_sha,
            "ek_spki_sha256": leaf_spki_sha,
            "chain_len": str(len(certs)),
        }
    except Exception as exc:
        return False, f"PLUTON_EK_CHAIN_CRYPTO_FAILED:{type(exc).__name__}", {}


def load_pinned_release_authority_key(
    pem_path: Optional[Path] = DEFAULT_RELEASE_PUBLIC_PEM_PATH,
    expected_pem_sha256: str = PINNED_RELEASE_AUTHORITY_PEM_SHA256,
) -> Tuple[Ed25519PublicKey, str, str]:
    """Load and pin-verify the GEN12/GEN21 release-authority Ed25519 public key."""
    if pem_path is not None and pem_path.is_file():
        pem_bytes = pem_path.read_bytes()
    else:
        pem_bytes = PINNED_RELEASE_AUTHORITY_PEM
    pem_sha = hashlib.sha256(pem_bytes).hexdigest()
    if pem_sha == LEGACY_RELEASE_PEM_SHA256 or pem_sha != expected_pem_sha256:
        raise ValueError(f"RELEASE_AUTHORITY_KEY_PIN_MISMATCH:{pem_sha}")
    pub = serialization.load_pem_public_key(pem_bytes)
    if not isinstance(pub, Ed25519PublicKey):
        raise ValueError("RELEASE_AUTHORITY_KEY_NOT_ED25519")
    spki_sha = hashlib.sha256(
        pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()
    return pub, pem_sha, spki_sha


@dataclass(frozen=True)
class ArdaGen21Appraisal:
    ok: bool
    reason: str
    boot_id: str = ""
    generation: int = 0
    manifest_id: str = ""
    deployment_sha256: str = ""
    details: Tuple[Tuple[str, str], ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "boot_id": self.boot_id,
            "generation": self.generation,
            "manifest_id": self.manifest_id,
            "deployment_sha256": self.deployment_sha256,
            "details": dict(self.details),
        }


class ArdaGen21StateGuard:
    """Read-only, fail-closed cryptographic GEN21 guard for BEAST admission & publication."""

    def __init__(
        self,
        *,
        boot_id_path: Path = DEFAULT_BOOT_ID_PATH,
        ring0_restore_path: Path = DEFAULT_RING0_RESTORE_PATH,
        attestation_path: Path = DEFAULT_ATTESTATION_PATH,
        attestation_dir: Optional[Path] = None,
        pluton_trust_dir: Path = DEFAULT_PLUTON_TRUST_DIR,
        deployment_signed_path: Path = DEFAULT_DEPLOYMENT_SIGNED_PATH,
        release_public_pem_path: Optional[Path] = DEFAULT_RELEASE_PUBLIC_PEM_PATH,
        expected_pcr11: str = PINNED_GEN21_PCR11,
        expected_deployment_fields_sha256: Optional[str] = None,
        required_generation: int = DEFAULT_REQUIRED_GENERATION,
        max_attestation_age_s: float = DEFAULT_MAX_ATTESTATION_AGE_S,
        verify_ek_chain: bool = True,
        r24c_socket_path: Optional[Path] = None,
        require_r24c: bool = False,
        gen21_pkg_parent: Optional[Path] = None,
        quorum_policy_dir: Path = DEFAULT_QUORUM_POLICY_DIR,
        quorum_ak_pem_path: Path = DEFAULT_QUORUM_AK_PEM_PATH,
        quorum_evidence_dir: Optional[Path] = None,
        require_real_quorum_evidence: bool = False,
        acer_custody_pubkey_path: Path = DEFAULT_ACER_CUSTODY_PUBKEY_PATH,
    ) -> None:
        self.boot_id_path = Path(boot_id_path)
        self.ring0_restore_path = Path(ring0_restore_path)
        self.attestation_path = Path(attestation_path)
        self.attestation_dir = Path(attestation_dir) if attestation_dir is not None else self.attestation_path.parent
        self.pluton_trust_dir = Path(pluton_trust_dir)
        self.deployment_signed_path = Path(deployment_signed_path)
        self.release_public_pem_path = Path(release_public_pem_path) if release_public_pem_path is not None else None
        self.expected_pcr11 = str(expected_pcr11).strip().lower()
        self.expected_deployment_fields_sha256 = (
            str(expected_deployment_fields_sha256).strip().lower() if expected_deployment_fields_sha256 else None
        )
        self.required_generation = int(required_generation)
        self.max_attestation_age_s = float(max_attestation_age_s)
        self.verify_ek_chain = bool(verify_ek_chain)
        self.r24c_socket_path = Path(r24c_socket_path) if r24c_socket_path else None
        self.require_r24c = bool(require_r24c)
        self.gen21_pkg_parent = Path(gen21_pkg_parent) if gen21_pkg_parent else None
        self.quorum_policy_dir = Path(quorum_policy_dir)
        self.quorum_ak_pem_path = Path(quorum_ak_pem_path)
        self.quorum_evidence_dir = Path(quorum_evidence_dir) if quorum_evidence_dir else None
        self.require_real_quorum_evidence = bool(require_real_quorum_evidence)
        self.acer_custody_pubkey_path = Path(acer_custody_pubkey_path)
        self._stat_cache: Optional[Tuple[Tuple[Tuple[int, int], ...], ArdaGen21Appraisal, float]] = None

    def _read_live_boot_id(self) -> Optional[str]:
        try:
            val = self.boot_id_path.read_text(encoding="utf-8").strip()
            return val or None
        except OSError:
            return None

    def _stat_fingerprint(self) -> Optional[Tuple[Tuple[int, int], ...]]:
        try:
            fps = []
            for fp in (self.boot_id_path, self.ring0_restore_path, self.attestation_path, self.deployment_signed_path):
                st = fp.stat()
                fps.append((st.st_mtime_ns, st.st_size))
            return tuple(fps)
        except OSError:
            return None

    def verify_pinned_quorum_ak_quote(
        self,
        request_doc: Mapping[str, Any],
        *,
        live_boot_id: Optional[str] = None,
        now_epoch_s: Optional[float] = None,
        max_age_s: float = DEFAULT_MAX_QUORUM_VOTE_AGE_S,
        expected_ak_pem_sha256: str = PINNED_QUORUM_AK_PEM_SHA256,
        expected_ak_spki_sha256: str = PINNED_QUORUM_AK_SPKI_SHA256,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Verify TPM 2.0 quote in arda.verdict_request.v21 against pinned persistent AK 0x81010002."""
        if not self.quorum_ak_pem_path.is_file():
            return False, "MISSING_PINNED_QUORUM_AK_PEM", {}
        try:
            ak_pem_bytes = self.quorum_ak_pem_path.read_bytes()
            pem_sha = hashlib.sha256(ak_pem_bytes).hexdigest()
            if expected_ak_pem_sha256 and pem_sha != expected_ak_pem_sha256:
                return False, "QUORUM_AK_PEM_PIN_MISMATCH", {"pem_sha256": pem_sha}
            ak_pub = serialization.load_pem_public_key(ak_pem_bytes)
            spki_sha = hashlib.sha256(
                ak_pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            ).hexdigest()
            if expected_ak_spki_sha256 and spki_sha != expected_ak_spki_sha256:
                return False, "QUORUM_AK_SPKI_PIN_MISMATCH", {"spki_sha256": spki_sha}
        except Exception as exc:
            return False, f"QUORUM_AK_LOAD_FAILED:{type(exc).__name__}", {}

        boot_expected = live_boot_id or self._read_live_boot_id()
        if not boot_expected:
            return False, "MISSING_LIVE_BOOT_ID", {}
        if str(request_doc.get("boot_id") or "").strip() != boot_expected:
            return False, "QUORUM_REQ_BOOT_ID_MISMATCH", {}
        if int(request_doc.get("generation") or 0) != self.required_generation:
            return False, "QUORUM_REQ_GENERATION_MISMATCH", {}

        now = time.time() if now_epoch_s is None else float(now_epoch_s)
        ts = _parse_iso_epoch(request_doc.get("attestation_timestamp"))
        if ts is None or (now - ts) > max_age_s or (ts - now) > 120.0:
            return False, "QUORUM_REQ_STALE_OR_FUTURE", {}

        q = request_doc.get("quote") or {}
        rnd = request_doc.get("round") or {}
        nonce = str(rnd.get("nonce") or "").strip()
        if not nonce:
            return False, "QUORUM_REQ_MISSING_NONCE", {}

        try:
            attest_bytes = base64.b64decode(str(q.get("attest_b64") or ""), validate=True)
            sig_bytes = base64.b64decode(str(q.get("signature_b64") or ""), validate=True)
            parsed = parse_tpms_attest_quote(attest_bytes)
        except Exception as exc:
            return False, f"QUORUM_QUOTE_PARSE_FAILED:{exc}", {}

        sig_alg = str(q.get("sig_alg") or "rsassa-sha256").lower()
        try:
            if sig_alg == "rsassa-sha256" and isinstance(ak_pub, rsa.RSAPublicKey):
                ak_pub.verify(sig_bytes, attest_bytes, padding.PKCS1v15(), hashes.SHA256())
            else:
                return False, f"QUORUM_QUOTE_UNSUPPORTED_ALG:{sig_alg}", {}
        except Exception:
            return False, "QUORUM_AK_QUOTE_SIGNATURE_INVALID", {}

        expected_qds = {
            hashlib.sha256(b"ARDA-GEN16-QUOTE\x00" + nonce.encode("utf-8")).digest(),
            hashlib.sha256(f"ARDA-GEN{self.required_generation}-QUOTE\x00".encode("ascii") + nonce.encode("utf-8")).digest(),
        }
        if parsed["extra_data"] not in expected_qds:
            if parsed["extra_data"].hex() != str(q.get("qualifying_data") or "").lower():
                return False, "QUORUM_QUOTE_QUALIFYING_DATA_MISMATCH", {}

        pcr_values = q.get("pcr_values") or q.get("pcrs") or ((request_doc.get("pcrs") or {}).get("values")) or {}
        try:
            concat = b"".join(bytes.fromhex(str(pcr_values[str(idx)])) for idx in parsed["pcr_indices"])
        except Exception:
            return False, "QUORUM_QUOTE_MISSING_PCR_VALUES", {}
        if hashlib.sha256(concat).digest() != parsed["pcr_digest"]:
            return False, "QUORUM_QUOTE_PCR_DIGEST_MISMATCH", {}
        if 11 not in parsed["pcr_indices"] or str(pcr_values.get("11", "")).lower() != self.expected_pcr11:
            return False, "QUORUM_QUOTE_PCR11_MISMATCH", {}

        return True, "PINNED_QUORUM_AK_QUOTE_VERIFIED", {
            "ak_spki_sha256": spki_sha,
            "pcr11": str(pcr_values["11"]).lower(),
            "qualifying_data": parsed["extra_data"].hex(),
            "boot_id": boot_expected,
        }

    def verify_real_quorum_certificate(
        self,
        *,
        request_doc: Mapping[str, Any],
        votes_doc: Mapping[str, Any],
        live_boot_id: Optional[str] = None,
        now_epoch_s: Optional[int] = None,
        max_vote_age_s: int = DEFAULT_MAX_QUORUM_VOTE_AGE_S,
        expected_policy_id: str = PINNED_QUORUM_POLICY_ID,
        expected_policy_sha256: str = PINNED_QUORUM_POLICY_SHA256,
        quorum_live_dir: Path = DEFAULT_QUORUM_LIVE_DIR,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Cryptographically verify real Acer (Ed25519) + HF Space (SLH-DSA-SHA2-192s) quorum votes."""
        pol_path = self.quorum_policy_dir / "policy-routine.json"
        if not pol_path.is_file():
            return False, "MISSING_QUORUM_POLICY", {}
        try:
            policy = json.loads(pol_path.read_text(encoding="utf-8"))
        except Exception:
            return False, "CORRUPT_QUORUM_POLICY", {}

        ql_str = str(quorum_live_dir)
        if ql_str not in sys.path:
            sys.path.insert(0, ql_str)
        import quorum_enforcement as qe  # type: ignore
        import verdict_quorum as vq  # type: ignore

        actual_pol_sha = vq.policy_sha256(policy)
        if policy.get("policy_id") != expected_policy_id or actual_pol_sha != expected_policy_sha256:
            return False, "QUORUM_POLICY_PIN_MISMATCH", {
                "actual_policy_id": policy.get("policy_id"),
                "actual_policy_sha256": actual_pol_sha,
            }

        req_gen = int(request_doc.get("generation") or 0)
        if req_gen != self.required_generation:
            return False, "QUORUM_GENERATION_MISMATCH", {"generation": req_gen, "required": self.required_generation}

        boot_expected = live_boot_id or self._read_live_boot_id()
        if not boot_expected:
            return False, "MISSING_LIVE_BOOT_ID", {}
        if str(request_doc.get("boot_id") or "") != boot_expected or str(votes_doc.get("boot_id") or "") != boot_expected:
            return False, "QUORUM_BOOT_ID_MISMATCH", {}

        computed_req_digest = vq.request_digest(dict(request_doc))
        declared_req_digest = str(votes_doc.get("request_digest") or "")
        if declared_req_digest and declared_req_digest != computed_req_digest:
            return False, "QUORUM_REQUEST_DIGEST_MISMATCH", {
                "computed": computed_req_digest,
                "declared": declared_req_digest,
            }

        votes = votes_doc.get("votes")
        if not isinstance(votes, list) or not votes:
            return False, "QUORUM_NO_VOTES", {}

        now = int(time.time()) if now_epoch_s is None else int(now_epoch_s)
        req_round = request_doc.get("round") or {}
        req_exp_str = str(req_round.get("expires_at") or "")
        req_exp_epoch = _parse_iso_epoch(req_exp_str)
        if req_exp_epoch is not None and now > req_exp_epoch:
            return False, "QUORUM_REQUEST_EXPIRED", {"now": now, "request_expires_at": req_exp_str}

        verifiers = qe.default_live_verifiers()
        cert = vq.grade_quorum(dict(request_doc), votes, policy, now=datetime.fromtimestamp(now, tz=timezone.utc), verifiers=verifiers)

        if cert.get("outcome") != "green":
            return False, f"QUORUM_CERT_NOT_APPROVED:{cert.get('outcome')}", {
                "reasons": cert.get("reasons"),
                "invalid": cert.get("invalid"),
            }
        approvals = list(cert.get("approvals") or [])
        distinct_domains = list(cert.get("distinct_domains") or [])
        if len(approvals) < 2 or len(distinct_domains) < 2:
            return False, "QUORUM_INSUFFICIENT_DOMAINS", {
                "approvals": approvals,
                "distinct_domains": distinct_domains,
            }

        earliest_vote_exp: Optional[int] = None
        earliest_vote_exp_str: str = ""
        for v in votes:
            if isinstance(v, dict) and v.get("witness_id") in approvals:
                issued = _parse_iso_epoch(v.get("issued_at"))
                if issued is None or (now - issued) > max_vote_age_s or (issued - now) > 120:
                    return False, "QUORUM_VOTE_STALE_OR_FUTURE", {"witness_id": v.get("witness_id")}
                v_exp_str = str(v.get("expires_at") or "")
                v_exp = _parse_iso_epoch(v_exp_str)
                if v_exp is None or now > v_exp:
                    return False, "QUORUM_VOTE_EXPIRED", {
                        "witness_id": v.get("witness_id"),
                        "now": now,
                        "expires_at": v_exp_str,
                    }
                if earliest_vote_exp is None or v_exp < earliest_vote_exp:
                    earliest_vote_exp = v_exp
                    earliest_vote_exp_str = v_exp_str

        core_payload = {k: cert[k] for k in cert if k not in ("graded_at", "certificate_digest")}
        core_digest = hashlib.sha256(canonical_json_bytes(core_payload)).hexdigest()
        manifest_obj = request_doc.get("manifest") or {}
        sw_obj = request_doc.get("software_binding") or {}

        return True, "REAL_QUORUM_CERTIFICATE_VERIFIED", {
            "policy_id": policy["policy_id"],
            "policy_sha256": actual_pol_sha,
            "certificate_digest": str(cert.get("certificate_digest") or ""),
            "certificate_core_digest": core_digest,
            "graded_at": str(cert.get("graded_at") or ""),
            "request_digest": computed_req_digest,
            "round_id": str(cert.get("round_id") or req_round.get("round_id") or ""),
            "nonce": str(cert.get("nonce") or req_round.get("nonce") or ""),
            "approvals": approvals,
            "distinct_domains": distinct_domains,
            "counted_votes": list(cert.get("counted_votes") or []),
            "boot_id": boot_expected,
            "generation": req_gen,
            "manifest_id": str(manifest_obj.get("manifest_id") or ""),
            "manifest_digest": str(manifest_obj.get("manifest_digest") or ""),
            "deployment_fields_sha256": str(sw_obj.get("boot_deployment_fields_sha256") or ""),
            "earliest_vote_expires_at": earliest_vote_exp_str,
            "earliest_vote_expires_epoch": earliest_vote_exp,
            "request_expires_at": req_exp_str,
        }

    def verify_acer_custody_witness_receipt(
        self,
        receipt: Mapping[str, Any],
        *,
        expected_pubkey_sha256: str = PINNED_ACER_CUSTODY_PUBKEY_SHA256,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Cryptographically verify an Acer 8774 custody head witness Ed25519 receipt."""
        if not self.acer_custody_pubkey_path.is_file():
            return False, "MISSING_PINNED_ACER_CUSTODY_PUBKEY", {}
        pinned_pem = self.acer_custody_pubkey_path.read_text(encoding="utf-8").strip()
        pinned_fp = hashlib.sha256(pinned_pem.encode("utf-8")).hexdigest()
        if expected_pubkey_sha256 and pinned_fp != expected_pubkey_sha256:
            return False, "ACER_CUSTODY_PUBKEY_PIN_MISMATCH", {"actual_sha256": pinned_fp}

        if not receipt.get("ok"):
            return False, "ACER_RECEIPT_NOT_OK", {}
        sig_b64 = str(receipt.get("witness_sig_b64") or "")
        if not sig_b64:
            return False, "ACER_RECEIPT_MISSING_SIGNATURE", {}
        resp_pem = str(receipt.get("witness_pubkey_pem") or "").strip()
        if resp_pem and hashlib.sha256(resp_pem.encode("utf-8")).hexdigest() != pinned_fp:
            return False, "ACER_RECEIPT_UNPINNED_PUBKEY", {}

        body_keys = (
            "schema", "witness_key_id", "stream", "epoch", "height", "boot_id",
            "prev_head", "new_head", "content_sha256", "consumer", "observed_at",
            "host_id", "received_at_utc",
        )
        body = {k: receipt.get(k) for k in body_keys}
        try:
            pub = serialization.load_pem_public_key(pinned_pem.encode("utf-8"))
            if not isinstance(pub, Ed25519PublicKey):
                return False, "ACER_CUSTODY_KEY_NOT_ED25519", {}
            pub.verify(base64.b64decode(sig_b64, validate=True), canonical_json_bytes(body))
            return True, "ACER_CUSTODY_WITNESS_RECEIPT_VERIFIED", {
                "witness_key_id": str(receipt.get("witness_key_id") or ""),
                "witness_pubkey_sha256": pinned_fp,
                "new_head": str(receipt.get("new_head") or ""),
            }
        except Exception as exc:
            return False, f"ACER_CUSTODY_SIG_INVALID:{type(exc).__name__}", {}

    def verify_host_attestation_and_boot(
        self,
        *,
        now_epoch_s: Optional[float] = None,
    ) -> ArdaGen21Appraisal:
        """Fail-closed cryptographic appraisal of live host boot binding, TPM quote, EK chain & signed GEN21 deployment."""
        now = time.time() if now_epoch_s is None else float(now_epoch_s)
        if now_epoch_s is None:
            fp_now = self._stat_fingerprint()
            cached = self._stat_cache
            if fp_now is not None and cached is not None and cached[0] == fp_now and (now - cached[2]) < 5.0:
                return cached[1]

        live_boot = self._read_live_boot_id()
        if not live_boot:
            return ArdaGen21Appraisal(False, "MISSING_LIVE_BOOT_ID")

        # 1. /run/arda/ring0-restore.json
        if not self.ring0_restore_path.is_file():
            return ArdaGen21Appraisal(False, "MISSING_RING0_RESTORE", boot_id=live_boot)
        try:
            ring0 = json.loads(self.ring0_restore_path.read_text(encoding="utf-8"))
        except Exception:
            return ArdaGen21Appraisal(False, "CORRUPT_RING0_RESTORE", boot_id=live_boot)

        if ring0.get("ok") is not True:
            return ArdaGen21Appraisal(False, "RING0_RESTORE_NOT_OK", boot_id=live_boot)
        r0_gen = int(ring0.get("generation") or 0)
        if r0_gen != self.required_generation:
            return ArdaGen21Appraisal(False, "RING0_GENERATION_MISMATCH", boot_id=live_boot, generation=r0_gen)
        if str(ring0.get("boot_id") or "").strip() != live_boot:
            return ArdaGen21Appraisal(False, "RING0_BOOT_ID_MISMATCH", boot_id=live_boot, generation=r0_gen)
        if int(ring0.get("verity_identity_count") or 0) < 1:
            return ArdaGen21Appraisal(False, "RING0_NO_VERITY_IDENTITIES", boot_id=live_boot, generation=r0_gen)
        r0_manifest_id = str(ring0.get("manifest_id") or "").strip()
        r0_deployment_sha = str(ring0.get("deployment_sha256") or "").strip().lower()

        # 2. /var/lib/arda/attestation/latest/07_sovereign_attestation.json — REAL TPM CRYPTOGRAPHIC VERIFICATION
        #    (NEVER trusts quote_verification.ok or tpm_pcr_quote.silicon_signed JSON booleans!)
        if not self.attestation_path.is_file():
            return ArdaGen21Appraisal(False, "MISSING_SOVEREIGN_ATTESTATION", boot_id=live_boot, generation=r0_gen)
        try:
            att = json.loads(self.attestation_path.read_text(encoding="utf-8"))
        except Exception:
            return ArdaGen21Appraisal(False, "CORRUPT_SOVEREIGN_ATTESTATION", boot_id=live_boot, generation=r0_gen)

        if str(att.get("boot_state") or "") != "LAWFUL_FULL":
            return ArdaGen21Appraisal(False, "ATTESTATION_BOOT_STATE_NOT_LAWFUL", boot_id=live_boot, generation=r0_gen)

        quote = att.get("tpm_pcr_quote") or {}
        if str(quote.get("boot_id") or "").strip() != live_boot:
            return ArdaGen21Appraisal(False, "TPM_QUOTE_BOOT_ID_MISMATCH", boot_id=live_boot, generation=r0_gen)

        try:
            quote_bytes = base64.b64decode(str(quote.get("quote_blob_b64") or ""), validate=True)
            sig_blob = base64.b64decode(str(quote.get("signature_blob_b64") or ""), validate=True)
            ak_tpm2b = base64.b64decode(str(quote.get("ak_public_b64") or ""), validate=True)
            parsed_quote = parse_tpms_attest_quote(quote_bytes)
            ak_pub, computed_ak_name, ak_spki_sha = extract_rsa2048_ak_from_tpm2b_public(ak_tpm2b)
        except Exception as exc:
            return ArdaGen21Appraisal(False, f"TPM_QUOTE_BLOB_INVALID:{exc}", boot_id=live_boot, generation=r0_gen)

        reported_ak_name = str(quote.get("ak_name") or "").strip().lower()
        if reported_ak_name and computed_ak_name != reported_ak_name:
            return ArdaGen21Appraisal(False, "TPM_AK_NAME_MISMATCH", boot_id=live_boot, generation=r0_gen)

        reported_ak_sha = str(((att.get("tpm_identity") or {}).get("attestation_key") or {}).get("public_sha256") or "").strip().lower()
        if reported_ak_sha and hashlib.sha256(ak_tpm2b).hexdigest() != reported_ak_sha:
            return ArdaGen21Appraisal(False, "TPM_AK_DIGEST_MISMATCH", boot_id=live_boot, generation=r0_gen)

        try:
            verify_tpmt_rsassa_signature(ak_pub, sig_blob, quote_bytes)
        except Exception:
            return ArdaGen21Appraisal(False, "TPM_QUOTE_SIGNATURE_INVALID", boot_id=live_boot, generation=r0_gen)

        nonce_hex = str(quote.get("nonce") or "").strip().lower()
        try:
            nonce_bytes = bytes.fromhex(nonce_hex)
        except Exception:
            return ArdaGen21Appraisal(False, "TPM_QUOTE_NONCE_INVALID", boot_id=live_boot, generation=r0_gen)
        if not nonce_bytes or parsed_quote["extra_data"] != nonce_bytes:
            return ArdaGen21Appraisal(False, "TPM_QUOTE_NONCE_MISMATCH", boot_id=live_boot, generation=r0_gen)

        pcr_values = quote.get("pcr_values") or {}
        try:
            pcr_concat = b"".join(bytes.fromhex(str(pcr_values[str(idx)])) for idx in parsed_quote["pcr_indices"])
        except Exception:
            return ArdaGen21Appraisal(False, "TPM_QUOTE_PCR_VALUES_INCOMPLETE", boot_id=live_boot, generation=r0_gen)
        if hashlib.sha256(pcr_concat).digest() != parsed_quote["pcr_digest"]:
            return ArdaGen21Appraisal(False, "TPM_PCR_DIGEST_MISMATCH", boot_id=live_boot, generation=r0_gen)

        if 11 not in parsed_quote["pcr_indices"]:
            return ArdaGen21Appraisal(False, "TPM_PCR11_NOT_QUOTED", boot_id=live_boot, generation=r0_gen)
        live_pcr11 = str(pcr_values.get("11") or "").strip().lower()
        if self.expected_pcr11 and live_pcr11 != self.expected_pcr11:
            return ArdaGen21Appraisal(False, "TPM_PCR11_PIN_MISMATCH", boot_id=live_boot, generation=r0_gen)

        ek_info: Dict[str, str] = {}
        if self.verify_ek_chain:
            ek_ok, ek_reason, ek_info = verify_pluton_ek_certificate_chain(
                attestation_dir=self.attestation_dir,
                pluton_trust_dir=self.pluton_trust_dir,
            )
            if not ek_ok:
                return ArdaGen21Appraisal(False, ek_reason, boot_id=live_boot, generation=r0_gen)

        ssb = att.get("software_state_binding") or {}
        if ssb.get("bound") is not True:
            return ArdaGen21Appraisal(False, "SOFTWARE_STATE_NOT_BOUND", boot_id=live_boot, generation=r0_gen)
        if int(ssb.get("generation") or 0) != self.required_generation:
            return ArdaGen21Appraisal(
                False, "ATTESTATION_GENERATION_MISMATCH", boot_id=live_boot, generation=int(ssb.get("generation") or 0)
            )
        if str(ssb.get("boot_id") or "").strip() != live_boot:
            return ArdaGen21Appraisal(False, "ATTESTATION_BOOT_ID_MISMATCH", boot_id=live_boot, generation=r0_gen)
        att_manifest_id = str(ssb.get("manifest_id") or "").strip()
        if not att_manifest_id or (r0_manifest_id and att_manifest_id != r0_manifest_id):
            return ArdaGen21Appraisal(
                False, "MANIFEST_ID_MISMATCH", boot_id=live_boot, generation=r0_gen, manifest_id=att_manifest_id
            )

        att_ts = _parse_iso_epoch(str(att.get("timestamp") or ""))
        if att_ts is None:
            return ArdaGen21Appraisal(False, "MISSING_ATTESTATION_TIMESTAMP", boot_id=live_boot, generation=r0_gen)
        if (now - att_ts) > self.max_attestation_age_s or (att_ts - now) > 300.0:
            return ArdaGen21Appraisal(False, "STALE_OR_FUTURE_ATTESTATION", boot_id=live_boot, generation=r0_gen)

        # 3. Signed GEN21 deployment envelope — REAL Ed25519 SIGNATURE VERIFICATION
        if not self.deployment_signed_path.is_file():
            return ArdaGen21Appraisal(False, "MISSING_SIGNED_DEPLOYMENT", boot_id=live_boot, generation=r0_gen)
        try:
            dep_raw = self.deployment_signed_path.read_bytes()
            dep = json.loads(dep_raw.decode("utf-8"))
        except Exception:
            return ArdaGen21Appraisal(False, "CORRUPT_SIGNED_DEPLOYMENT", boot_id=live_boot, generation=r0_gen)

        sig_b64 = str(dep.get("signature_b64") or "")
        try:
            sig_bytes = base64.b64decode(sig_b64, validate=True)
        except Exception:
            return ArdaGen21Appraisal(False, "INVALID_DEPLOYMENT_SIGNATURE_B64", boot_id=live_boot, generation=r0_gen)
        if len(sig_bytes) != 64:
            return ArdaGen21Appraisal(False, "INVALID_DEPLOYMENT_ED25519_SIG_LEN", boot_id=live_boot, generation=r0_gen)

        payload = dep.get("payload")
        if not isinstance(payload, dict):
            return ArdaGen21Appraisal(False, "CORRUPT_DEPLOYMENT_PAYLOAD", boot_id=live_boot, generation=r0_gen)

        try:
            canon_payload = canonical_json_bytes(payload)
            fields_sha256 = hashlib.sha256(canon_payload).hexdigest()
            rel_pub, rel_pem_sha, rel_spki_sha = load_pinned_release_authority_key(self.release_public_pem_path)
            rel_pub.verify(sig_bytes, DEPLOYMENT_SIGNATURE_DOMAIN + canon_payload)
        except ValueError as exc:
            return ArdaGen21Appraisal(False, f"DEPLOYMENT_KEY_PIN_ERROR:{exc}", boot_id=live_boot, generation=r0_gen)
        except Exception:
            return ArdaGen21Appraisal(False, "DEPLOYMENT_ED25519_SIGNATURE_INVALID", boot_id=live_boot, generation=r0_gen)

        if r0_deployment_sha and fields_sha256 != r0_deployment_sha:
            return ArdaGen21Appraisal(
                False, "DEPLOYMENT_FIELDS_SHA256_RING0_MISMATCH", boot_id=live_boot, generation=r0_gen
            )
        if self.expected_deployment_fields_sha256 and fields_sha256 != self.expected_deployment_fields_sha256:
            return ArdaGen21Appraisal(
                False, "DEPLOYMENT_FIELDS_SHA256_PIN_MISMATCH", boot_id=live_boot, generation=r0_gen
            )

        if int(payload.get("generation") or 0) != self.required_generation:
            return ArdaGen21Appraisal(
                False,
                "DEPLOYMENT_GENERATION_MISMATCH",
                boot_id=live_boot,
                generation=int(payload.get("generation") or 0),
            )
        if str(payload.get("manifest_id") or "").strip() != att_manifest_id:
            return ArdaGen21Appraisal(
                False, "DEPLOYMENT_MANIFEST_ID_MISMATCH", boot_id=live_boot, generation=r0_gen, manifest_id=att_manifest_id
            )

        dep_issued = _parse_iso_epoch(payload.get("issued_at"))
        dep_expires = _parse_iso_epoch(payload.get("expires_at"))
        if (
            dep_issued is None
            or dep_expires is None
            or (dep_expires - dep_issued) <= 0
            or (dep_expires - dep_issued) > DEFAULT_MAX_DEPLOYMENT_LIFETIME_S
            or now < dep_issued
            or now >= dep_expires
        ):
            return ArdaGen21Appraisal(
                False, "DEPLOYMENT_EXPIRED_OR_NOT_YET_VALID", boot_id=live_boot, generation=r0_gen, manifest_id=att_manifest_id
            )

        # 4. Optional offline verification of real voter quorum certificate & pinned quorum AK (0x81010002)
        q_dir = self.quorum_evidence_dir
        if q_dir is None:
            env_q = os.environ.get(ENV_QUORUM_EVIDENCE_DIR, "").strip()
            if env_q:
                q_dir = Path(env_q)

        ak_chain_mode = "transient_ak_rsassa_verified+pluton_ek_x509_verified"
        quorum_cert_digest = "PENDING_BYRON_ROOT_EVIDENCE_EXPORT"
        if q_dir is not None and (q_dir / "latest-request.json").is_file() and (q_dir / "latest-votes.json").is_file():
            try:
                q_req = json.loads((q_dir / "latest-request.json").read_text(encoding="utf-8"))
                q_votes = json.loads((q_dir / "latest-votes.json").read_text(encoding="utf-8"))
            except Exception:
                return ArdaGen21Appraisal(False, "CORRUPT_QUORUM_EVIDENCE_FILES", boot_id=live_boot, generation=r0_gen)
            qak_ok, qak_reason, _ = self.verify_pinned_quorum_ak_quote(
                q_req, live_boot_id=live_boot, now_epoch_s=now
            )
            if not qak_ok:
                return ArdaGen21Appraisal(False, qak_reason, boot_id=live_boot, generation=r0_gen)
            qcert_ok, qcert_reason, qcert_meta = self.verify_real_quorum_certificate(
                request_doc=q_req, votes_doc=q_votes, live_boot_id=live_boot, now_epoch_s=int(now)
            )
            if not qcert_ok:
                return ArdaGen21Appraisal(False, qcert_reason, boot_id=live_boot, generation=r0_gen)
            ak_chain_mode = "pinned_quorum_ak_0x81010002_verified+pluton_ek_x509_verified"
            quorum_cert_digest = str(qcert_meta.get("certificate_digest") or "")
        elif self.require_real_quorum_evidence:
            return ArdaGen21Appraisal(False, "REAL_QUORUM_EVIDENCE_REQUIRED_BUT_MISSING", boot_id=live_boot, generation=r0_gen)

        details: List[Tuple[str, str]] = [
            ("verity_identity_count", str(ring0.get("verity_identity_count"))),
            ("policy_generation", str(ring0.get("policy_generation") or "")),
            ("deployment_id", str(payload.get("deployment_id") or "")),
            ("deployment_fields_sha256", fields_sha256),
            ("release_authority_pem_sha256", rel_pem_sha),
            ("release_authority_spki_sha256", rel_spki_sha),
            ("tpm_quote_verified_crypto", "rsassa-sha256-over-tpms-attest"),
            ("tpm_ak_spki_sha256", ak_spki_sha),
            ("tpm_pcr11", live_pcr11),
            ("ak_chain_mode", ak_chain_mode),
            ("real_quorum_certificate_digest", quorum_cert_digest),
        ]
        if ek_info:
            details.append(("pluton_root_der_sha256", ek_info.get("root_der_sha256", "")))
            details.append(("pluton_ek_spki_sha256", ek_info.get("ek_spki_sha256", "")))

        result = ArdaGen21Appraisal(
            ok=True,
            reason="ARDA_GEN21_HOST_APPRAISAL_OK",
            boot_id=live_boot,
            generation=r0_gen,
            manifest_id=att_manifest_id,
            deployment_sha256=fields_sha256,
            details=tuple(details),
        )
        if now_epoch_s is None:
            fp_now = self._stat_fingerprint()
            if fp_now is not None:
                self._stat_cache = (fp_now, result, now)
        return result

    def _import_gen21_modules(self) -> Tuple[Any, Any]:
        if self.gen21_pkg_parent is not None:
            p_str = str(self.gen21_pkg_parent)
            if p_str not in sys.path:
                sys.path.insert(0, p_str)
        import gen21.gen21_consumer_delegation as gcd  # type: ignore
        import gen21.publication_boundary as gpb  # type: ignore
        return gcd, gpb

    def verify_consumer_permit(
        self,
        *,
        delegate: Any,
        consumer_receipt: Mapping[str, Any],
        claim: Mapping[str, Any],
        quorum_evidence: Mapping[str, Any],
        real_quorum_request: Optional[Mapping[str, Any]] = None,
        real_quorum_votes: Optional[Mapping[str, Any]] = None,
        expected_consumer_id: str = EXPECTED_CONSUMER_ID,
        expected_resource_scope: str = EXPECTED_RESOURCE_SCOPE,
        consume_nonce: bool = True,
        now_epoch_s: Optional[int] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Cryptographically verify a GEN21 consumer permit + hybrid PQ quorum at the commitment boundary."""
        gcd, gpb = self._import_gen21_modules()
        now = int(time.time()) if now_epoch_s is None else int(now_epoch_s)
        live_boot = self._read_live_boot_id()
        if not live_boot:
            return False, "MISSING_LIVE_BOOT_ID", {}

        real_cert_meta: Dict[str, Any] = {}
        if real_quorum_request is not None or real_quorum_votes is not None:
            if real_quorum_request is None or real_quorum_votes is None:
                return False, "INCOMPLETE_REAL_QUORUM_EVIDENCE", {}
            q_ok, q_reason, real_cert_meta = self.verify_real_quorum_certificate(
                request_doc=real_quorum_request,
                votes_doc=real_quorum_votes,
                live_boot_id=live_boot,
                now_epoch_s=now,
            )
            if not q_ok:
                return False, q_reason, real_cert_meta

        if consumer_receipt.get("admitted") is not True:
            return False, "CONSUMER_RECEIPT_NOT_ADMITTED", {}
        if str(consumer_receipt.get("consumer_id") or "") != expected_consumer_id:
            return False, "CONSUMER_ID_MISMATCH", {}
        if str(consumer_receipt.get("resource_scope") or "") != expected_resource_scope:
            return False, "RESOURCE_SCOPE_MISMATCH", {}
        if int(consumer_receipt.get("generation") or 0) != self.required_generation:
            return False, "CONSUMER_GENERATION_MISMATCH", {}
        if str(consumer_receipt.get("boot_id") or "") != live_boot:
            return False, "CONSUMER_BOOT_ID_MISMATCH", {}
        check_rcpt = {k: v for k, v in consumer_receipt.items() if k != "receipt_digest"}
        if gcd.canonical_digest(check_rcpt) != consumer_receipt.get("receipt_digest"):
            return False, "CONSUMER_RECEIPT_DIGEST_MISMATCH", {}

        if str(claim.get("consumer_id") or "") != expected_consumer_id:
            return False, "CLAIM_CONSUMER_ID_MISMATCH", {}
        if str(claim.get("consumer_receipt_digest") or "") != str(consumer_receipt.get("receipt_digest") or ""):
            return False, "CLAIM_RECEIPT_DIGEST_MISMATCH", {}
        if int(claim.get("fence_token") or 0) < 1:
            return False, "INVALID_FENCE_TOKEN", {}
        if not str(claim.get("one_use_publication_id") or "").strip():
            return False, "MISSING_ONE_USE_PUBLICATION_ID", {}
        not_before = int(claim.get("not_before") or 0)
        expires_at = int(claim.get("expires_at") or 0)
        if now < not_before or now > expires_at:
            return False, "CLAIM_EXPIRED_OR_NOT_YET_VALID", {
                "now": now,
                "not_before": not_before,
                "expires_at": expires_at,
            }

        ctx = quorum_evidence.get("context") or {}
        if str(ctx.get("boot_id") or "") != live_boot:
            return False, "QUORUM_CONTEXT_BOOT_ID_MISMATCH", {}
        attr_err = gpb.check_independent_signer_attribution(dict(quorum_evidence), required_threshold=2)
        if attr_err is not None:
            return False, f"SIGNER_ATTRIBUTION_FAILED:{attr_err}", {}

        verdict = delegate.verify_quorum_evidence(
            dict(quorum_evidence),
            dict(claim),
            consume_nonce=consume_nonce,
            now_epoch_s=now,
        )
        if not (verdict.get("quorum_ok") or verdict.get("quorum_satisfied")):
            return False, f"QUORUM_VERIFICATION_FAILED:{verdict.get('reason', 'unknown')}", {"verdict": verdict}

        return True, "GEN21_CONSUMER_PERMIT_VERIFIED", {"verdict": verdict, "real_quorum_cert": real_cert_meta}

    def bind_claim_to_real_quorum(
        self,
        *,
        claim: Mapping[str, Any],
        consumer_receipt: Mapping[str, Any],
        real_quorum_request: Mapping[str, Any],
        real_quorum_votes: Mapping[str, Any],
        live_boot_id: Optional[str] = None,
        now_epoch_s: Optional[int] = None,
        expected_consumer_id: str = EXPECTED_CONSUMER_ID,
        expected_resource_scope: str = EXPECTED_RESOURCE_SCOPE,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Bind a BEAST GEN21 publication claim to a cryptographically verified REAL voter quorum certificate.

        The host-attestation authority chain comes from the REAL voters (Acer Ed25519 +
        HF Space SLH-DSA-SHA2-192s under pinned policy 524ee884...) plus the pinned quorum AK
        (0x81010002) quote. Per-claim transition signatures remain explicitly labeled as local
        HybridPQQuorumDelegate because Acer 8766 and HF Space /v1/quorum-vote accept only
        arda.verdict_request.v16/v21 host-attestation rounds and expose no BEAST claim endpoint.
        """
        boot_expected = live_boot_id or self._read_live_boot_id()
        if not boot_expected:
            raise ValueError("MISSING_LIVE_BOOT_ID")
        now = int(time.time()) if now_epoch_s is None else int(now_epoch_s)

        ak_ok, ak_reason, ak_meta = self.verify_pinned_quorum_ak_quote(
            request_doc=real_quorum_request, live_boot_id=boot_expected, now_epoch_s=now
        )
        if not ak_ok:
            raise ValueError(f"PINNED_QUORUM_AK_QUOTE_FAILED:{ak_reason}")

        q_ok, q_reason, q_meta = self.verify_real_quorum_certificate(
            request_doc=real_quorum_request,
            votes_doc=real_quorum_votes,
            live_boot_id=boot_expected,
            now_epoch_s=now,
        )
        if not q_ok:
            raise ValueError(f"REAL_QUORUM_CERTIFICATE_FAILED:{q_reason}")

        if consumer_receipt.get("admitted") is not True:
            raise ValueError("CONSUMER_RECEIPT_NOT_ADMITTED")
        if str(consumer_receipt.get("consumer_id") or "") != expected_consumer_id:
            raise ValueError("CONSUMER_ID_MISMATCH")
        if str(consumer_receipt.get("resource_scope") or "") != expected_resource_scope:
            raise ValueError("RESOURCE_SCOPE_MISMATCH")
        if int(consumer_receipt.get("generation") or 0) != self.required_generation:
            raise ValueError("CONSUMER_GENERATION_MISMATCH")
        if str(consumer_receipt.get("boot_id") or "") != boot_expected:
            raise ValueError("CONSUMER_BOOT_ID_MISMATCH")

        binding = {
            "schema": "beast.gen21.real_voter_quorum_binding.v1",
            "authority_source": "real_arda_gen21_voters",
            "per_claim_signature_provenance": "local_HybridPQQuorumDelegate_not_real_voters",
            "per_claim_local_reason": (
                "Acer 100.100.171.61:8766/v1/quorum-vote and HF Space /v1/quorum-vote "
                "accept only arda.verdict_request.v16/v21 host-attestation rounds and "
                "expose no BEAST publication-claim voting endpoint"
            ),
            "real_quorum_certificate_digest": q_meta["certificate_digest"],
            "real_quorum_core_digest": q_meta["certificate_core_digest"],
            "real_quorum_graded_at": q_meta["graded_at"],
            "real_quorum_graded_epoch_s": now,
            "real_quorum_request_digest": q_meta["request_digest"],
            "real_quorum_round_id": q_meta["round_id"],
            "real_quorum_nonce": q_meta["nonce"],
            "real_quorum_policy_id": q_meta["policy_id"],
            "real_quorum_policy_sha256": q_meta["policy_sha256"],
            "real_voter_approvals": list(q_meta["approvals"]),
            "real_voter_distinct_domains": list(q_meta["distinct_domains"]),
            "real_counted_votes": list(q_meta["counted_votes"]),
            "pinned_quorum_ak_spki_sha256": ak_meta["ak_spki_sha256"],
            "boot_id": q_meta["boot_id"],
            "generation": q_meta["generation"],
            "manifest_id": q_meta["manifest_id"],
            "deployment_fields_sha256": q_meta["deployment_fields_sha256"],
            "earliest_vote_expires_at": q_meta["earliest_vote_expires_at"],
            "request_expires_at": q_meta["request_expires_at"],
        }
        bound_claim = json.loads(json.dumps(dict(claim)))
        bound_claim["real_quorum_binding"] = binding
        return bound_claim, {"ak": ak_meta, "quorum": q_meta, "binding": binding}

    def make_real_voter_commit_verifier(
        self,
        *,
        delegate: Any,
        consumer_receipt: Mapping[str, Any],
        real_quorum_request: Mapping[str, Any],
        real_quorum_votes: Mapping[str, Any],
        live_boot_id: Optional[str] = None,
        now_epoch_s: Optional[int] = None,
        expected_consumer_id: str = EXPECTED_CONSUMER_ID,
        expected_resource_scope: str = EXPECTED_RESOURCE_SCOPE,
        consume_nonce: bool = True,
        spent_real_vote_nonces: Optional[set] = None,
        enforce_one_use_real_nonce: bool = True,
        require_pinned_ak_quote: bool = True,
    ):
        """Return a PublicationHeadStore.commit verify_quorum_at_commit callback backed by REAL voter crypto."""
        gcd, gpb = self._import_gen21_modules()

        def _verify(quorum_evidence: Dict[str, Any], claim: Dict[str, Any]) -> Dict[str, Any]:
            now = int(time.time()) if now_epoch_s is None else int(now_epoch_s)
            boot_expected = live_boot_id or self._read_live_boot_id()
            if not boot_expected:
                return {"quorum_ok": False, "errors": ["MISSING_LIVE_BOOT_ID"]}

            binding = claim.get("real_quorum_binding")
            if not isinstance(binding, Mapping):
                return {"quorum_ok": False, "errors": ["MISSING_REAL_QUORUM_BINDING"]}

            # Scope & consumer receipt binding checks
            if consumer_receipt.get("admitted") is not True:
                return {"quorum_ok": False, "errors": ["CONSUMER_RECEIPT_NOT_ADMITTED"]}
            if str(consumer_receipt.get("consumer_id") or "") != expected_consumer_id:
                return {"quorum_ok": False, "errors": ["CONSUMER_ID_MISMATCH"]}
            if str(consumer_receipt.get("resource_scope") or "") != expected_resource_scope:
                return {"quorum_ok": False, "errors": ["RESOURCE_SCOPE_MISMATCH"]}
            if int(consumer_receipt.get("generation") or 0) != self.required_generation:
                return {"quorum_ok": False, "errors": ["CONSUMER_GENERATION_MISMATCH"]}
            if str(consumer_receipt.get("boot_id") or "") != boot_expected:
                return {"quorum_ok": False, "errors": ["CONSUMER_BOOT_ID_MISMATCH"]}
            check_rcpt = {k: v for k, v in consumer_receipt.items() if k != "receipt_digest"}
            if gcd.canonical_digest(check_rcpt) != consumer_receipt.get("receipt_digest"):
                return {"quorum_ok": False, "errors": ["CONSUMER_RECEIPT_DIGEST_MISMATCH"]}

            if str(claim.get("consumer_id") or "") != expected_consumer_id:
                return {"quorum_ok": False, "errors": ["CLAIM_CONSUMER_ID_MISMATCH"]}
            if str(claim.get("consumer_receipt_digest") or "") != str(consumer_receipt.get("receipt_digest") or ""):
                return {"quorum_ok": False, "errors": ["CLAIM_RECEIPT_DIGEST_MISMATCH"]}
            if int(claim.get("fence_token") or 0) < 1:
                return {"quorum_ok": False, "errors": ["INVALID_FENCE_TOKEN"]}
            if not str(claim.get("one_use_publication_id") or "").strip():
                return {"quorum_ok": False, "errors": ["MISSING_ONE_USE_PUBLICATION_ID"]}

            # 1. Cryptographically verify pinned persistent quorum AK (0x81010002) quote
            if require_pinned_ak_quote:
                ak_ok, ak_reason, ak_meta = self.verify_pinned_quorum_ak_quote(
                    request_doc=real_quorum_request, live_boot_id=boot_expected, now_epoch_s=now
                )
                if not ak_ok:
                    return {"quorum_ok": False, "errors": [f"PINNED_AK_QUOTE_FAILED:{ak_reason}"]}
                if str(binding.get("pinned_quorum_ak_spki_sha256") or "") != ak_meta["ak_spki_sha256"]:
                    return {"quorum_ok": False, "errors": ["BINDING_AK_SPKI_MISMATCH"]}

            # 2. Cryptographically verify REAL Acer Ed25519 + HF SLH-DSA-SHA2-192s votes at commit time
            q_ok, q_reason, q_meta = self.verify_real_quorum_certificate(
                request_doc=real_quorum_request,
                votes_doc=real_quorum_votes,
                live_boot_id=boot_expected,
                now_epoch_s=now,
            )
            if not q_ok:
                return {"quorum_ok": False, "errors": [f"REAL_QUORUM_FAILED:{q_reason}"], "detail": q_meta}

            # 3. Verify claim's real_quorum_binding matches the verified real certificate & request
            if str(binding.get("real_quorum_core_digest") or "") != q_meta["certificate_core_digest"]:
                return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_CORE_DIGEST_MISMATCH"]}
            cert_hex = str(binding.get("real_quorum_certificate_digest") or "")
            if len(cert_hex) != 64:
                return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_CERT_DIGEST_INVALID"]}
            if str(binding.get("real_quorum_graded_at") or "") == q_meta["graded_at"]:
                if cert_hex != q_meta["certificate_digest"]:
                    return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_CERT_DIGEST_MISMATCH"]}
            if str(binding.get("real_quorum_request_digest") or "") != q_meta["request_digest"]:
                return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_REQUEST_DIGEST_MISMATCH"]}
            if str(binding.get("real_quorum_round_id") or "") != q_meta["round_id"]:
                return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_ROUND_ID_MISMATCH"]}
            if str(binding.get("real_quorum_nonce") or "") != q_meta["nonce"]:
                return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_NONCE_MISMATCH"]}
            if str(binding.get("real_quorum_policy_sha256") or "") != q_meta["policy_sha256"]:
                return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_POLICY_MISMATCH"]}
            if str(binding.get("boot_id") or "") != boot_expected:
                return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_BOOT_ID_MISMATCH"]}
            if int(binding.get("generation") or 0) != self.required_generation:
                return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_GENERATION_MISMATCH"]}
            if str(binding.get("manifest_id") or "") != q_meta["manifest_id"]:
                return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_MANIFEST_MISMATCH"]}
            if str(binding.get("deployment_fields_sha256") or "") != q_meta["deployment_fields_sha256"]:
                return {"quorum_ok": False, "errors": ["CLAIM_REAL_QUORUM_DEPLOYMENT_MISMATCH"]}

            # 4. Real vote nonce one-use enforcement
            real_nonce = q_meta["nonce"]
            if enforce_one_use_real_nonce and spent_real_vote_nonces is not None:
                if real_nonce in spent_real_vote_nonces:
                    return {"quorum_ok": False, "errors": ["REAL_VOTE_NONCE_REPLAY"]}

            # 5. Verify local per-claim HybridPQQuorumDelegate transition witness signatures
            ctx = quorum_evidence.get("context") or {}
            if str(ctx.get("boot_id") or "") != boot_expected:
                return {"quorum_ok": False, "errors": ["LOCAL_DELEGATE_BOOT_ID_MISMATCH"]}
            attr_err = gpb.check_independent_signer_attribution(dict(quorum_evidence), required_threshold=2)
            if attr_err is not None:
                return {"quorum_ok": False, "errors": [f"SIGNER_ATTRIBUTION_FAILED:{attr_err}"]}
            local_now = max(now, int(time.time()))
            local_verdict = delegate.verify_quorum_evidence(
                dict(quorum_evidence), dict(claim), consume_nonce=consume_nonce, now_epoch_s=local_now
            )
            if not (local_verdict.get("quorum_ok") or local_verdict.get("quorum_satisfied")):
                return {
                    "quorum_ok": False,
                    "errors": [f"LOCAL_DELEGATE_FAILED:{local_verdict.get('reason', 'unknown')}"],
                    "local_verdict": local_verdict,
                }

            if enforce_one_use_real_nonce and spent_real_vote_nonces is not None:
                spent_real_vote_nonces.add(real_nonce)

            return {
                "quorum_ok": True,
                "real_voter_quorum_verified": True,
                "real_quorum_certificate_digest": q_meta["certificate_digest"],
                "real_quorum_core_digest": q_meta["certificate_core_digest"],
                "real_quorum_request_digest": q_meta["request_digest"],
                "real_voter_approvals": q_meta["approvals"],
                "per_claim_delegate_local_keys": True,
                "local_verdict": local_verdict,
            }

        return _verify

    def verify_real_voter_bound_publication_receipt(
        self,
        receipt: Mapping[str, Any],
        *,
        real_quorum_request: Mapping[str, Any],
        real_quorum_votes: Mapping[str, Any],
        live_boot_id: Optional[str] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Offline cryptographic pre-flight verification of a real-voter-bound BEAST publication receipt."""
        if receipt.get("schema") != "beast.gen21.real_voter_bound_publication_receipt.v1":
            return False, "UNSUPPORTED_RECEIPT_SCHEMA", {}
        claim = receipt.get("claim")
        if not isinstance(claim, Mapping):
            return False, "RECEIPT_MISSING_CLAIM", {}
        binding = claim.get("real_quorum_binding")
        if not isinstance(binding, Mapping):
            return False, "RECEIPT_MISSING_REAL_QUORUM_BINDING", {}

        boot_expected = live_boot_id or self._read_live_boot_id()
        if not boot_expected:
            return False, "MISSING_LIVE_BOOT_ID", {}

        eval_epoch = int(binding.get("real_quorum_graded_epoch_s") or 0)
        if eval_epoch <= 0:
            return False, "RECEIPT_MISSING_GRADED_EPOCH", {}

        ak_ok, ak_reason, ak_meta = self.verify_pinned_quorum_ak_quote(
            request_doc=real_quorum_request, live_boot_id=boot_expected, now_epoch_s=eval_epoch
        )
        if not ak_ok:
            return False, f"PINNED_AK_QUOTE_FAILED:{ak_reason}", {}

        q_ok, q_reason, q_meta = self.verify_real_quorum_certificate(
            request_doc=real_quorum_request,
            votes_doc=real_quorum_votes,
            live_boot_id=boot_expected,
            now_epoch_s=eval_epoch,
        )
        if not q_ok:
            return False, f"REAL_QUORUM_FAILED:{q_reason}", q_meta

        checks = [
            ("real_quorum_certificate_digest", q_meta["certificate_digest"]),
            ("real_quorum_core_digest", q_meta["certificate_core_digest"]),
            ("real_quorum_request_digest", q_meta["request_digest"]),
            ("real_quorum_round_id", q_meta["round_id"]),
            ("real_quorum_nonce", q_meta["nonce"]),
            ("real_quorum_policy_sha256", q_meta["policy_sha256"]),
            ("boot_id", boot_expected),
            ("manifest_id", q_meta["manifest_id"]),
            ("deployment_fields_sha256", q_meta["deployment_fields_sha256"]),
            ("pinned_quorum_ak_spki_sha256", ak_meta["ak_spki_sha256"]),
        ]
        for field, expected_val in checks:
            if str(binding.get(field) or "") != str(expected_val):
                return False, f"RECEIPT_BINDING_MISMATCH:{field}", {
                    "field": field,
                    "actual": binding.get(field),
                    "expected": expected_val,
                }
        if int(binding.get("generation") or 0) != self.required_generation:
            return False, "RECEIPT_GENERATION_MISMATCH", {}
        if str(claim.get("consumer_id") or "") != EXPECTED_CONSUMER_ID:
            return False, "RECEIPT_CONSUMER_ID_MISMATCH", {}
        if str(claim.get("branch") or "") != "beast-authoritative-material-head":
            return False, "RECEIPT_BRANCH_MISMATCH", {}

        commit_obj = receipt.get("commit") or {}
        if commit_obj.get("state") != "COMMITTED" or not commit_obj.get("custody_digest"):
            return False, "RECEIPT_NOT_COMMITTED", {}

        return True, "REAL_VOTER_BOUND_PUBLICATION_RECEIPT_VERIFIED", {
            "certificate_digest": q_meta["certificate_digest"],
            "certificate_core_digest": q_meta["certificate_core_digest"],
            "request_digest": q_meta["request_digest"],
            "approvals": q_meta["approvals"],
            "boot_id": boot_expected,
            "custody_digest": commit_obj["custody_digest"],
        }

    def check_admission(
        self,
        *,
        env: Optional[Mapping[str, str]] = None,
        now_epoch_s: Optional[float] = None,
        require_r24c: Optional[bool] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Fail-closed admission check called by UniversalCrystallisBridge."""
        if not is_arda_gen21_guard_enabled(env=env):
            return True, "ARDA_GEN21_GUARD_DISABLED_BY_ENV", {}

        appraisal = self.verify_host_attestation_and_boot(now_epoch_s=now_epoch_s)
        if not appraisal.ok:
            return False, f"ARDA_GEN21_DENIED:{appraisal.reason}", appraisal.to_dict()

        e = os.environ if env is None else env
        sock_env = str(e.get(ENV_R24C_HELPER_SOCKET, "")).strip()
        sock_path = Path(sock_env) if sock_env else self.r24c_socket_path
        need_r24c = self.require_r24c if require_r24c is None else bool(require_r24c)

        r24c_info: Dict[str, Any] = {}
        if sock_path is not None:
            r24c_info = query_r24c_helper(
                sock_path,
                {"op": "verify", "generation": self.required_generation, "boot_id": appraisal.boot_id},
            )
            if not r24c_info.get("ok"):
                return False, f"ARDA_R24C_HELPER_DENIED:{r24c_info.get('reason', 'unknown')}", {
                    "appraisal": appraisal.to_dict(),
                    "r24c": r24c_info,
                }
        elif need_r24c:
            return False, "ARDA_R24C_HELPER_REQUIRED_BUT_UNCONFIGURED", {"appraisal": appraisal.to_dict()}

        return True, appraisal.reason, {"appraisal": appraisal.to_dict(), "r24c": r24c_info}
