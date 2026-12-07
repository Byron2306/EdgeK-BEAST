"""Bounded compilation and submission of non-canonical Ara self-images."""

from __future__ import annotations

import copy
import hashlib
import json
import secrets
import threading
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping


ALLOWED_CLASSES = frozenset({
    "VAELoader", "UNETLoader", "CLIPLoader", "EmptyLatentImage", "CLIPTextEncode",
    "KSampler", "VAEDecode", "SaveImage", "LoadImage", "IPAdapterUnifiedLoader", "IPAdapter",
})
MODEL_FILES = {
    "vae/qwen_image_vae.safetensors": "a70580f0213e67967ee9c95f05bb400e8fb08307e017a924bf3441223e023d1f",
    "checkpoints/nudeFashionV1Krea2_v10_full_bf16.safetensors": "a9e2a105cd4e4db58cf7d913c68e34d148cf08562242ce19a93ab8c3d085fc6e",
    "text_encoders/qwen3vl_4b_fp8_scaled.safetensors": "54bd5144df0bbc25dd6ccadfcb826b521445a1b06ae5a42570bdd2974ca87094",
}
DEFAULT_REFERENCE = "ara_portrait_cream_1a1dc19541176c48.webp"
DEFAULT_REFERENCE_SHA256 = "1a1dc19541176c8dc8caf8d8750e6eb420cc1bea91a3a65e093fdccc967686a1"


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class AppearanceRequest:
    clothing: str
    pose: str
    expression: str
    setting: str
    framing: str
    lighting: str
    style: str
    seed: int | None = None
    width: int = 832
    height: int = 1216
    steps: int = 10
    cfg: float = 1.0
    denoise: float = 1.0
    identity_weight: float = 0.45


@dataclass(frozen=True)
class RenderProposal:
    job_id: str
    prompt: dict[str, object]
    seed: int
    template_sha256: str
    prompt_sha256: str
    reference_sha256: str
    request_sha256: str
    canonical: bool = False


@dataclass(frozen=True)
class RenderReceipt:
    job_id: str
    prompt_id: str | None
    state: str
    canonical: bool = False
    image_sha256: str | None = None
    output_name: str | None = None
    retryable: bool = False
    error: str | None = None


class AppearanceService:
    def __init__(
        self,
        comfy_url: str,
        input_root: Path | str,
        output_root: Path | str,
        identity_forma: Mapping[str, object],
        *,
        enabled: bool = True,
        http=None,
        template_path: Path | str | None = None,
        reference_filename: str = DEFAULT_REFERENCE,
        reference_sha256: str = DEFAULT_REFERENCE_SHA256,
        model_root: Path | str | None = None,
    ):
        if http is None:
            import requests
            http = requests
        self.comfy_url = comfy_url.rstrip("/")
        self.input_root = Path(input_root).expanduser().resolve()
        self.output_root = Path(output_root).expanduser().resolve()
        self.identity_forma = dict(identity_forma)
        self.enabled = enabled
        self.http = http
        self.template_path = Path(template_path) if template_path else Path(__file__).with_name("workflows") / "ara_krea2_ipadapter.json"
        self.reference_filename = reference_filename
        self.reference_sha256 = reference_sha256
        self.model_root = None if model_root is None else Path(model_root).expanduser().resolve()
        self._guard = threading.Lock()
        self._jobs: dict[str, tuple[RenderProposal, RenderReceipt]] = {}
        self._active: str | None = None

    def _template(self) -> tuple[dict[str, object], str]:
        raw = self.template_path.read_bytes()
        template = json.loads(raw)
        if set(template) != {str(index) for index in range(1, 13)}:
            raise ValueError("WORKFLOW_NODE_SET_INVALID")
        classes = {node.get("class_type") for node in template.values()}
        if classes != ALLOWED_CLASSES:
            raise ValueError("WORKFLOW_CLASS_SET_INVALID")
        return template, _sha_bytes(raw)

    @staticmethod
    def _validate(request: AppearanceRequest) -> None:
        if (
            not 512 <= request.width <= 1216
            or not 512 <= request.height <= 1216
            or request.width % 32
            or request.height % 32
            or not 6 <= request.steps <= 20
            or not 0.5 <= request.cfg <= 2.0
            or not 0.6 <= request.denoise <= 1.0
            or not 0.35 <= request.identity_weight <= 0.85
            or request.seed is not None and (not isinstance(request.seed, int) or isinstance(request.seed, bool) or not 0 <= request.seed < 2**63)
        ):
            raise ValueError("APPEARANCE_BOUNDS")
        fields = (request.clothing, request.pose, request.expression, request.setting, request.framing, request.lighting, request.style)
        if any(not isinstance(value, str) or not value.strip() or len(value) > 500 or any(ord(char) < 32 for char in value) for value in fields) or sum(map(len, fields)) > 1800:
            raise ValueError("APPEARANCE_TEXT")

    def propose(self, request: AppearanceRequest) -> RenderProposal:
        if not self.enabled:
            raise RuntimeError("APPEARANCE_DISABLED")
        self._validate(request)
        template, template_hash = self._template()
        prompt = copy.deepcopy(template)
        seed = secrets.randbits(63) if request.seed is None else request.seed
        identity = ", ".join(f"{key}: {value}" for key, value in sorted(self.identity_forma.items()) if isinstance(value, (str, int, float, bool)))
        positive = (
            f"Ara, verified appearance traits: {identity}. Clothing: {request.clothing}. Pose: {request.pose}. "
            f"Expression: {request.expression}. Setting: {request.setting}. Framing: {request.framing}. "
            f"Lighting: {request.lighting}. Style: {request.style}. One adult person, coherent identity, non-canonical candidate image."
        )
        prompt["4"]["inputs"].update(width=request.width, height=request.height)
        prompt["5"]["inputs"]["text"] = positive
        prompt["7"]["inputs"].update(seed=seed, steps=request.steps, cfg=request.cfg, denoise=request.denoise)
        prompt["9"]["inputs"]["filename_prefix"] = "ARA_RUNTIME"
        prompt["10"]["inputs"]["image"] = self.reference_filename
        prompt["12"]["inputs"]["weight"] = request.identity_weight
        request_json = _canonical(asdict(request))
        prompt_json = _canonical(prompt)
        return RenderProposal(
            job_id=uuid.uuid4().hex,
            prompt=prompt,
            seed=seed,
            template_sha256=template_hash,
            prompt_sha256=_sha_bytes(prompt_json.encode()),
            reference_sha256=self.reference_sha256,
            request_sha256=_sha_bytes(request_json.encode()),
        )

    def preflight(self) -> dict[str, object]:
        if not self.enabled:
            raise RuntimeError("APPEARANCE_DISABLED")
        template, template_hash = self._template()
        reference = self.input_root / self.reference_filename
        if reference.is_symlink() or not reference.is_file() or _sha_bytes(reference.read_bytes()) != self.reference_sha256:
            raise ValueError("REFERENCE_HASH_MISMATCH")
        response = self.http.get(f"{self.comfy_url}/object_info", timeout=30)
        response.raise_for_status()
        inventory = response.json()
        missing = sorted(ALLOWED_CLASSES - set(inventory))
        if missing:
            raise RuntimeError(f"COMFY_NODES_UNAVAILABLE: {','.join(missing)}")
        if self.model_root is not None:
            for relative, expected in MODEL_FILES.items():
                path = self.model_root / relative
                if path.is_symlink() or not path.is_file() or _sha_bytes(path.read_bytes()) != expected:
                    raise ValueError(f"MODEL_HASH_MISMATCH: {relative}")
        return {"ok": True, "classes": sorted(ALLOWED_CLASSES), "template_sha256": template_hash, "nodes": len(template)}

    def submit(self, proposal: RenderProposal) -> RenderReceipt:
        if not self.enabled:
            raise RuntimeError("APPEARANCE_DISABLED")
        if _sha_bytes(_canonical(proposal.prompt).encode()) != proposal.prompt_sha256:
            raise ValueError("COMPILED_PROMPT_HASH_MISMATCH")
        self.preflight()
        with self._guard:
            if self._active is not None:
                raise RuntimeError("GPU_JOB_IN_FLIGHT")
            response = self.http.post(f"{self.comfy_url}/prompt", json={"prompt": proposal.prompt, "client_id": "ara-runtime"}, timeout=30)
            response.raise_for_status()
            prompt_id = response.json().get("prompt_id")
            if not isinstance(prompt_id, str) or not prompt_id:
                raise ValueError("COMFY_PROMPT_ID_INVALID")
            receipt = RenderReceipt(proposal.job_id, prompt_id, "pending")
            self._jobs[proposal.job_id] = (proposal, receipt)
            self._active = proposal.job_id
            return receipt

    def status(self, job_id: str) -> RenderReceipt:
        with self._guard:
            pair = self._jobs.get(job_id)
        if pair is None:
            raise KeyError("UNKNOWN_RENDER_JOB")
        proposal, receipt = pair
        if receipt.state != "pending" or receipt.prompt_id is None:
            return receipt
        response = self.http.get(f"{self.comfy_url}/history/{receipt.prompt_id}", timeout=30)
        response.raise_for_status()
        entry = response.json().get(receipt.prompt_id)
        if not entry:
            return receipt
        status = entry.get("status", {})
        if status.get("completed") is True:
            outputs = entry.get("outputs")
            if not isinstance(outputs, dict) or set(outputs) != {"9"}:
                raise ValueError("COMFY_OUTPUT_REJECTED")
            images = outputs["9"].get("images")
            if not isinstance(images, list) or len(images) != 1:
                raise ValueError("COMFY_OUTPUT_REJECTED")
            image = images[0]
            filename, subfolder = image.get("filename"), image.get("subfolder", "")
            if not isinstance(filename, str) or not filename.startswith("ARA_RUNTIME") or Path(filename).name != filename or image.get("type") != "output" or not isinstance(subfolder, str):
                raise ValueError("COMFY_OUTPUT_REJECTED")
            target = (self.output_root / subfolder / filename).resolve()
            try:
                target.relative_to(self.output_root)
            except ValueError as exc:
                raise ValueError("COMFY_OUTPUT_REJECTED") from exc
            rendered = self.http.get(f"{self.comfy_url}/view", timeout=30, params={"filename": filename, "subfolder": subfolder, "type": "output"})
            rendered.raise_for_status()
            updated = RenderReceipt(job_id, receipt.prompt_id, "completed", image_sha256=_sha_bytes(rendered.content), output_name=str(target.relative_to(self.output_root)))
        elif status.get("status_str") == "error":
            error = _canonical(status.get("messages", []))[:1000]
            retryable = "out of memory" in error.lower() or "cuda" in error.lower() or "unavailable" in error.lower()
            updated = RenderReceipt(job_id, receipt.prompt_id, "retryable" if retryable else "failed", retryable=retryable, error=error)
        else:
            return receipt
        with self._guard:
            self._jobs[job_id] = (proposal, updated)
            if self._active == job_id:
                self._active = None
        return updated

    def cancel(self, job_id: str) -> bool:
        with self._guard:
            pair = self._jobs.get(job_id)
            if pair is None or self._active != job_id or pair[1].state != "pending":
                return False
            response = self.http.post(
                f"{self.comfy_url}/interrupt",
                json={"prompt_id": pair[1].prompt_id},
                timeout=10,
            )
            response.raise_for_status()
            updated = RenderReceipt(job_id, pair[1].prompt_id, "cancelled")
            self._jobs[job_id] = (pair[0], updated)
            self._active = None
            return True

    def enqueue(self, proposal: object) -> RenderReceipt:
        values = {name: getattr(proposal, name) for name in ("clothing", "pose", "expression", "setting", "framing", "lighting", "style")}
        seed = getattr(proposal, "seed", None)
        return self.submit(self.propose(AppearanceRequest(**values, seed=seed)))
