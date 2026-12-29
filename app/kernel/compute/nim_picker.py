"""Explicit, content-free-from-the-workspace verification for the hosted picker."""

from app.kernel.compute import governed_egress as _egress  # closure-2026-11-16: governed egress shim
import httpx
import re
from app.kernel.compute import workstation_nim

HOSTED_NEMOTRON_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
HOSTED_NEMOTRON_BASE_URL = "https://integrate.api.nvidia.com/v1"

_HOSTED_MODEL_LABELS = {
    "nemotron 3.5 super vl 120b a12b": "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "nemotron 3.5 lightning 30b a3b": "nvidia/nemotron-3.5-lightning-30b-a3b",
}


def canonical_nim_model(model: str) -> str:
    """Map known UI display names without altering explicit or custom model IDs."""
    value = str(model or "").strip()
    return _HOSTED_MODEL_LABELS.get(" ".join(value.casefold().split()), value)


async def verify_hosted_nemotron(client: httpx.AsyncClient, api_key: str, model: str = HOSTED_NEMOTRON_MODEL) -> dict:
    def receipt(status: str) -> dict:
        return {
            "ok": status == "verified",
            "provider": "nvidia_nim",
            "model": model,
            "status": status,
        }

    if not isinstance(model, str):
        return receipt("model_unavailable")
    bridge = workstation_nim.connection(model)
    if model != HOSTED_NEMOTRON_MODEL and not bridge:
        return receipt("model_unavailable")
    if not bridge and workstation_nim.LISTING.is_file() and not api_key:
        return receipt("hosted_requests_disabled" if not workstation_nim.connected() else "model_unavailable")
    api_key = bridge.get("api_key", api_key)
    base = bridge.get("base_url", HOSTED_NEMOTRON_BASE_URL)
    if not api_key:
        return receipt("missing_credential")

    try:
        response = await _egress.apost(client, "nim_picker", 
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": "Return only BEAST_NIM_PICKER_OK."}],
                **({"chat_template_kwargs": {"enable_thinking": False}} if model.startswith("nvidia/nemotron-3.5-") else {}),
                "temperature": 0,
                "max_tokens": 64,
                "stream": False,
            },
            follow_redirects=False,
        )
    except httpx.TimeoutException:
        return receipt("upstream_timeout")
    except httpx.HTTPError:
        return receipt("upstream_unreachable")

    status = response.status_code
    if status != 200:
        return receipt({
            401: "authentication_failed",
            403: "access_denied",
            404: "model_or_endpoint_not_found",
            429: "rate_limited",
        }.get(status, f"upstream_http_{status}"))

    try:
        result = response.json()
        if not isinstance(result, dict):
            return receipt("invalid_response")
        if result.get("model") != model:
            returned = result.get("model")
            visible = returned if isinstance(returned, str) and re.fullmatch(r"[a-zA-Z0-9._:/-]{1,220}", returned) else None
            return {**receipt("model_mismatch"), "reported_model": visible}
        content = result["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            return receipt("empty_completion")
    except (ValueError, KeyError, IndexError, TypeError):
        return receipt("invalid_response")
    return receipt("verified")
