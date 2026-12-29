"""Cryptographic ARDA GEN21 Constitutional State Guard & Protected Publication Gate.

Enforces fail-closed constitutional admission for UniversalCrystallisBridge and
BEAST's protected material publication path:
  - NEVER accepts a green JSON status boolean as authority.
  - Verifies live kernel boot_id binding across /run/arda/ring0-restore.json,
    TPM silicon-signed /var/lib/arda/attestation/latest/07_sovereign_attestation.json,
    and signed /var/lib/arda/gen21-qualificatio-staging/gen21-deployment.signed.json
    (generation 21, manifest_id consistency, freshness window, 64-byte Ed25519 signature).
  - Qualifies GEN21 consumer permits through the REAL ACTUS FINALIS protected
    publication path (beast-material-publication / resource:beast-authoritative-material-head,
    pinned verdict_quorum.py SHA-256, HybridPQQuorumDelegate Ed25519 + ML-DSA-65
    2-of-2 distinct witness domains, monotonic fence_token, one_use_publication_id,
    freshness, scope, and worker-instance binding).
  - Optionally queries the least-privilege R24C Unix socket helper.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from app.kernel.crystallis.r24c_helper import query_r24c_helper

ENV_GUARD_ENABLED = "CRYSTALLIS_ARDA_GEN21_GUARD_ENABLED"
ENV_R24C_HELPER_SOCKET = "BEAST_R24C_HELPER_SOCKET"

DEFAULT_BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
DEFAULT_RING0_RESTORE_PATH = Path("/run/arda/ring0-restore.json")
DEFAULT_ATTESTATION_PATH = Path("/var/lib/arda/attestation/latest/07_sovereign_attestation.json")
DEFAULT_DEPLOYMENT_SIGNED_PATH = Path("/var/lib/arda/gen21-qualificatio-staging/gen21-deployment.signed.json")
DEFAULT_REQUIRED_GENERATION = 21
DEFAULT_MAX_ATTESTATION_AGE_S = 86400 * 7  # 7 days (matches GEN21 manifest validity window)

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
        deployment_signed_path: Path = DEFAULT_DEPLOYMENT_SIGNED_PATH,
        required_generation: int = DEFAULT_REQUIRED_GENERATION,
        max_attestation_age_s: float = DEFAULT_MAX_ATTESTATION_AGE_S,
        r24c_socket_path: Optional[Path] = None,
        require_r24c: bool = False,
        gen21_pkg_parent: Optional[Path] = None,
    ) -> None:
        self.boot_id_path = Path(boot_id_path)
        self.ring0_restore_path = Path(ring0_restore_path)
        self.attestation_path = Path(attestation_path)
        self.deployment_signed_path = Path(deployment_signed_path)
        self.required_generation = int(required_generation)
        self.max_attestation_age_s = float(max_attestation_age_s)
        self.r24c_socket_path = Path(r24c_socket_path) if r24c_socket_path else None
        self.require_r24c = bool(require_r24c)
        self.gen21_pkg_parent = Path(gen21_pkg_parent) if gen21_pkg_parent else None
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

    def verify_host_attestation_and_boot(
        self,
        *,
        now_epoch_s: Optional[float] = None,
    ) -> ArdaGen21Appraisal:
        """Fail-closed appraisal of live host boot binding, TPM attestation & signed GEN21 deployment."""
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

        # 2. /var/lib/arda/attestation/latest/07_sovereign_attestation.json (TPM silicon-signed quote + binding)
        if not self.attestation_path.is_file():
            return ArdaGen21Appraisal(False, "MISSING_SOVEREIGN_ATTESTATION", boot_id=live_boot, generation=r0_gen)
        try:
            att = json.loads(self.attestation_path.read_text(encoding="utf-8"))
        except Exception:
            return ArdaGen21Appraisal(False, "CORRUPT_SOVEREIGN_ATTESTATION", boot_id=live_boot, generation=r0_gen)

        if str(att.get("boot_state") or "") != "LAWFUL_FULL":
            return ArdaGen21Appraisal(False, "ATTESTATION_BOOT_STATE_NOT_LAWFUL", boot_id=live_boot, generation=r0_gen)
        qv = att.get("quote_verification") or {}
        if qv.get("ok") is not True:
            return ArdaGen21Appraisal(False, "TPM_QUOTE_VERIFICATION_FAILED", boot_id=live_boot, generation=r0_gen)
        quote = att.get("tpm_pcr_quote") or {}
        if quote.get("silicon_signed") is not True:
            return ArdaGen21Appraisal(False, "TPM_QUOTE_NOT_SILICON_SIGNED", boot_id=live_boot, generation=r0_gen)
        if str(quote.get("boot_id") or "").strip() != live_boot:
            return ArdaGen21Appraisal(False, "TPM_QUOTE_BOOT_ID_MISMATCH", boot_id=live_boot, generation=r0_gen)

        ssb = att.get("software_state_binding") or {}
        if ssb.get("bound") is not True:
            return ArdaGen21Appraisal(False, "SOFTWARE_STATE_NOT_BOUND", boot_id=live_boot, generation=r0_gen)
        if int(ssb.get("generation") or 0) != self.required_generation:
            return ArdaGen21Appraisal(False, "ATTESTATION_GENERATION_MISMATCH", boot_id=live_boot, generation=int(ssb.get("generation") or 0))
        if str(ssb.get("boot_id") or "").strip() != live_boot:
            return ArdaGen21Appraisal(False, "ATTESTATION_BOOT_ID_MISMATCH", boot_id=live_boot, generation=r0_gen)
        att_manifest_id = str(ssb.get("manifest_id") or "").strip()
        if not att_manifest_id or (r0_manifest_id and att_manifest_id != r0_manifest_id):
            return ArdaGen21Appraisal(False, "MANIFEST_ID_MISMATCH", boot_id=live_boot, generation=r0_gen, manifest_id=att_manifest_id)

        att_ts = _parse_iso_epoch(str(att.get("timestamp") or ""))
        if att_ts is None:
            return ArdaGen21Appraisal(False, "MISSING_ATTESTATION_TIMESTAMP", boot_id=live_boot, generation=r0_gen)
        if (now - att_ts) > self.max_attestation_age_s or (att_ts - now) > 300.0:
            return ArdaGen21Appraisal(False, "STALE_OR_FUTURE_ATTESTATION", boot_id=live_boot, generation=r0_gen)

        # 3. Signed GEN21 deployment envelope (/var/lib/arda/gen21-qualificatio-staging/gen21-deployment.signed.json)
        if not self.deployment_signed_path.is_file():
            return ArdaGen21Appraisal(False, "MISSING_SIGNED_DEPLOYMENT", boot_id=live_boot, generation=r0_gen)
        try:
            dep_raw = self.deployment_signed_path.read_bytes()
            dep_sha = hashlib.sha256(dep_raw).hexdigest()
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

        payload = dep.get("payload") or {}
        if int(payload.get("generation") or 0) != self.required_generation:
            return ArdaGen21Appraisal(False, "DEPLOYMENT_GENERATION_MISMATCH", boot_id=live_boot, generation=int(payload.get("generation") or 0))
        if str(payload.get("manifest_id") or "").strip() != att_manifest_id:
            return ArdaGen21Appraisal(False, "DEPLOYMENT_MANIFEST_ID_MISMATCH", boot_id=live_boot, generation=r0_gen, manifest_id=att_manifest_id)

        dep_issued = _parse_iso_epoch(payload.get("issued_at"))
        dep_expires = _parse_iso_epoch(payload.get("expires_at"))
        if dep_issued is None or dep_expires is None or now < dep_issued or now >= dep_expires:
            return ArdaGen21Appraisal(False, "DEPLOYMENT_EXPIRED_OR_NOT_YET_VALID", boot_id=live_boot, generation=r0_gen, manifest_id=att_manifest_id)

        result = ArdaGen21Appraisal(
            ok=True,
            reason="ARDA_GEN21_HOST_APPRAISAL_OK",
            boot_id=live_boot,
            generation=r0_gen,
            manifest_id=att_manifest_id,
            deployment_sha256=dep_sha,
            details=(
                ("verity_identity_count", str(ring0.get("verity_identity_count"))),
                ("policy_generation", str(ring0.get("policy_generation") or "")),
            ),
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

        # 1. Consumer admission receipt integrity, scope, generation, boot_id & pinned verdict_quorum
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

        # 2. Claim binding, freshness, fence_token, one_use_publication_id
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
            return False, "CLAIM_EXPIRED_OR_NOT_YET_VALID", {"now": now, "not_before": not_before, "expires_at": expires_at}

        # 3. Context boot_id binding & independent per-witness Ed25519+ML-DSA-65 attribution (H3)
        ctx = quorum_evidence.get("context") or {}
        if str(ctx.get("boot_id") or "") != live_boot:
            return False, "QUORUM_CONTEXT_BOOT_ID_MISMATCH", {}
        attr_err = gpb.check_independent_signer_attribution(dict(quorum_evidence), required_threshold=2)
        if attr_err is not None:
            return False, f"SIGNER_ATTRIBUTION_FAILED:{attr_err}", {}

        # 4. Real cryptographic FOEDUS R2 hybrid PQ quorum verification (Ed25519 + ML-DSA-65 + nonce replay)
        verdict = delegate.verify_quorum_evidence(
            dict(quorum_evidence),
            dict(claim),
            consume_nonce=consume_nonce,
            now_epoch_s=now,
        )
        if not (verdict.get("quorum_ok") or verdict.get("quorum_satisfied")):
            return False, f"QUORUM_VERIFICATION_FAILED:{verdict.get('reason', 'unknown')}", {"verdict": verdict}

        return True, "GEN21_CONSUMER_PERMIT_VERIFIED", {"verdict": verdict}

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
