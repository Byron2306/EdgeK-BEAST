"""Explicit workstation NIM routes. Discovery never issues an inference request."""
from contextvars import ContextVar
import json
from pathlib import Path

LISTING = Path("/run/beast-nvidia-listing.json")
SOCKET = Path("/socket/nvidia-chat.sock")
TOKEN = Path("/run/beast-nim-relay-token")
BASE = "http://127.0.0.1:11435/v1"

# Text generation candidates supported by this editor. Intersect with the actual
# listing: embedding, moderation, speech and image APIs have different contracts.
CHAT_MODELS = frozenset("""
google/gemma-3-12b-it google/gemma-3-4b-it
nvidia/nemotron-3.5-lightning-30b-a3b nvidia/nemotron-3.5-super-vl-120b-a12b
nvidia/nemotron-3-ultra-550b-a55b nvidia/nemotron-3-nano-omni-30b-a3b-reasoning
nvidia/nemotron-3.5-bolt-e4b qwen/qwen4-35b-a3b
minimaxai/minimax-m3.1-flash moonshotai/kimi-k3.1-pro
stepfun-ai/step-5-preview z-ai/glm-5.3-flash
""".split())


def listed():
    try:
        listing = json.loads(LISTING.read_bytes())
        if listing["status"] == "listed":
            return sorted(CHAT_MODELS.intersection(listing["ids"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return []


def connected():
    return SOCKET.is_socket() and TOKEN.is_file()


def connection(model):
    if connected() and model in listed():
        return {"base_url": BASE, "api_key": TOKEN.read_text().strip()}
    return {}


# Set only by an explicitly pinned, governed IDE worker. Internal ASGI calls
# preserve this scope without sending a credential in HTTP metadata.
coding_request = ContextVar("workstation_nim_coding_request", default=None)


def coding_connection(provider, model):
    pin = coding_request.get()
    if pin is None:
        return {}
    if provider != "nvidia_nim" or model != pin[1]:
        raise PermissionError("Hosted editor request changed provider or model")
    bridge = connection(model)
    if not bridge:
        raise ConnectionError("Selected workstation NVIDIA transport is unavailable")
    return bridge
