import hashlib
from pathlib import Path

import pytest

from ara_mcp.ara_runtime.appearance import (
    DEFAULT_REFERENCE,
    DEFAULT_REFERENCE_SHA256,
    AppearanceRequest,
    AppearanceService,
)


CLASSES = {"VAELoader", "UNETLoader", "CLIPLoader", "EmptyLatentImage", "CLIPTextEncode", "KSampler", "VAEDecode", "SaveImage", "LoadImage", "IPAdapterUnifiedLoader", "IPAdapter"}
REF_BYTES = b"verified ara reference"


def test_default_reference_is_verified_portrait_cream():
    assert DEFAULT_REFERENCE == "ara_portrait_cream_1a1dc19541176c48.webp"
    assert DEFAULT_REFERENCE_SHA256 == "1a1dc19541176c8dc8caf8d8750e6eb420cc1bea91a3a65e093fdccc967686a1"


class Response:
    def __init__(self, payload=None, content=b""): self.payload, self.content = payload or {}, content
    def raise_for_status(self): pass
    def json(self): return self.payload


class HTTP:
    def __init__(self): self.prompts = []; self.history = {}; self.interrupted = 0
    def get(self, url, timeout, params=None):
        if url.endswith("/object_info"): return Response({name: {} for name in CLASSES})
        if "/history/" in url: return Response(self.history.get(url.rsplit("/", 1)[-1], {}))
        if url.endswith("/view"): return Response(content=b"rendered image")
        raise AssertionError(url)
    def post(self, url, json=None, timeout=None):
        if url.endswith("/prompt"):
            self.prompts.append(json); return Response({"prompt_id": f"p{len(self.prompts)}"})
        if url.endswith("/interrupt"):
            self.interrupt_payload = json
            self.interrupted += 1; return Response({})
        raise AssertionError(url)


def service(tmp_path, *, enabled=True, http=None):
    input_root = tmp_path / "input"; output_root = tmp_path / "output"
    input_root.mkdir(parents=True); output_root.mkdir()
    ref = input_root / "ara_reference_test.jpeg"; ref.write_bytes(REF_BYTES)
    return AppearanceService("http://127.0.0.1:8188", input_root, output_root, {"hair": "dark auburn", "eyes": "green", "signature": "black-rimmed glasses"}, enabled=enabled, http=http or HTTP(), reference_filename=ref.name, reference_sha256=hashlib.sha256(REF_BYTES).hexdigest())


def request(**overrides):
    values = dict(clothing="cream dress", pose="standing", expression="calm smile", setting="quiet studio", framing="three-quarter portrait", lighting="soft window light", style="photorealistic")
    values.update(overrides); return AppearanceRequest(**values)


def test_proposal_has_exact_allowlisted_graph_and_pins_assets(tmp_path):
    proposal = service(tmp_path).propose(request(seed=42))
    graph = proposal.prompt
    assert {node["class_type"] for node in graph.values()} == CLASSES
    assert len(graph) == 12
    assert graph["1"]["inputs"]["vae_name"] == "qwen_image_vae.safetensors"
    assert graph["2"]["inputs"]["unet_name"] == "nudeFashionV1Krea2_v10_full_bf16.safetensors"
    assert graph["3"]["inputs"]["clip_name"] == "qwen3vl_4b_fp8_scaled.safetensors"
    assert graph["10"]["inputs"]["image"] == "ara_reference_test.jpeg"
    assert graph["11"]["inputs"]["preset"] == "PLUS (high strength)"
    assert graph["9"]["inputs"]["filename_prefix"] == "ARA_RUNTIME"
    assert "dark auburn" in graph["5"]["inputs"]["text"] and "cream dress" in graph["5"]["inputs"]["text"]
    assert proposal.reference_sha256 == hashlib.sha256(REF_BYTES).hexdigest()
    assert all(len(value) == 64 for value in (proposal.template_sha256, proposal.prompt_sha256, proposal.request_sha256))


def test_bounds_prompt_limits_and_unique_seeds(tmp_path):
    svc = service(tmp_path)
    first = svc.propose(request()); second = svc.propose(request())
    assert first.seed != second.seed
    for field, value in [("width", 511), ("height", 1217), ("steps", 21), ("cfg", 2.1), ("denoise", .59), ("identity_weight", .86)]:
        with pytest.raises(ValueError, match="APPEARANCE_BOUNDS"):
            svc.propose(request(**{field: value}))
    with pytest.raises(ValueError, match="APPEARANCE_TEXT"):
        svc.propose(request(setting="x" * 501))


def test_disabled_and_one_inflight_job(tmp_path):
    with pytest.raises(RuntimeError, match="APPEARANCE_DISABLED"):
        service(tmp_path, enabled=False).propose(request())
    http = HTTP(); svc = service(tmp_path / "active", http=http)
    first = svc.submit(svc.propose(request(seed=1)))
    assert first.state == "pending" and first.canonical is False
    with pytest.raises(RuntimeError, match="GPU_JOB_IN_FLIGHT"):
        svc.submit(svc.propose(request(seed=2)))


def test_status_validates_output_node_prefix_and_root(tmp_path):
    http = HTTP(); svc = service(tmp_path, http=http)
    pending = svc.submit(svc.propose(request(seed=1)))
    http.history[pending.prompt_id] = {pending.prompt_id: {"status": {"completed": True}, "outputs": {"9": {"images": [{"filename": "ARA_RUNTIME_00001_.png", "subfolder": "", "type": "output"}]}}}}
    receipt = svc.status(pending.job_id)
    assert receipt.state == "completed" and receipt.image_sha256 == hashlib.sha256(b"rendered image").hexdigest()
    http2 = HTTP(); svc2 = service(tmp_path / "bad", http=http2); job = svc2.submit(svc2.propose(request(seed=2)))
    http2.history[job.prompt_id] = {job.prompt_id: {"status": {"completed": True}, "outputs": {"99": {"images": [{"filename": "evil.png", "subfolder": "../../", "type": "output"}]}}}}
    with pytest.raises(ValueError, match="COMFY_OUTPUT_REJECTED"):
        svc2.status(job.job_id)


def test_oom_is_retryable_and_cancel_interrupts_only_active_job(tmp_path):
    http = HTTP(); svc = service(tmp_path, http=http); job = svc.submit(svc.propose(request(seed=1)))
    http.history[job.prompt_id] = {job.prompt_id: {"status": {"completed": False, "status_str": "error", "messages": [["execution_error", {"exception_message": "CUDA out of memory"}]]}, "outputs": {}}}
    assert svc.status(job.job_id).state == "retryable"
    next_job = svc.submit(svc.propose(request(seed=2)))
    assert svc.cancel(next_job.job_id) is True and http.interrupted == 1
    assert http.interrupt_payload == {"prompt_id": next_job.prompt_id}
    assert svc.cancel("unknown") is False


def test_live_preflight_requires_every_node_and_verified_reference(tmp_path):
    svc = service(tmp_path)
    report = svc.preflight()
    assert report["ok"] and set(report["classes"]) == CLASSES
    (tmp_path / "input" / "ara_reference_test.jpeg").write_bytes(b"changed")
    with pytest.raises(ValueError, match="REFERENCE_HASH_MISMATCH"):
        svc.preflight()
