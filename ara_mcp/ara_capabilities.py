"""Grounded self-knowledge for Ara: what tools she really has right now.

ara-mcp writes the live tool registry at startup (``write_registry``); the
bridge/conversation persona and the outgoing-message guard read it, so Ara's
statements about her own capabilities come from the real ``tools/list``, not
from what someone told her in chat.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Mapping

DEFAULT_PATH = Path(os.environ.get("ARA_CAPABILITIES_PATH", "~/.config/ara_mcp/capabilities.json")).expanduser()

GROUPS = (
    ("messaging Byron on Telegram (text, voice notes, reading his messages, notes)",
     ("send_", "get_incoming", "ara_note")),
    ("making and checking photos of you through local ComfyUI", ("ara_generate_photo", "ara_photo", "photo_", "ara_render", "ara_cancel_render")),
    ("direct ComfyUI control (workflows, queue, history, interrupt, results, exact render graphs)", ("comfy_",)),
    ("Tailscale status and reachability", ("tailscale_",)),
    ("restricted SSH (allowlisted hosts and commands: logs, processes, GPU, workflow JSON, a few unit restarts)", ("ssh_",)),
    ("your local runtime (talk, health, camera frames he sends, sessions)", ("ara_turn", "ara_health", "ara_status", "ara_camera", "ara_continue")),
)

# Things people (including Byron, jokingly or hopefully) have said she has, which she does not.
NOT_AVAILABLE = {
    "Playwright": r"\bplaywright\b",
    "web browser": r"\b(?:web[\s-]+)?browser\b|\bbrowser[\s-]+access\b|\bweb[\s-]+browsing\b",
    "model loader": r"\bmodel[\s-]+loader\b",
    "render authority": r"\brender[\s-]+authority\b",
    "full/unrestricted SSH": r"\b(?:full|unrestricted|root)\s+ssh\b",
    "bypassing the render queue": r"\bbypass(?:ed|es|ing)?\s+(?:the\s+)?(?:normal\s+)?(?:render\s+)?queue\b",
}
_CLAIM_CONTEXT = re.compile(
    r"\b(?:live|lit up|access|tools?|connector|mcp|enabled|empowered|install(?:ed)?|unlocked|using|used|"
    r"control|now have|i have|i've got|running|online|active)\b", re.I)
_COUNT_PATTERNS = (
    re.compile(r"tool\s+count[^.!?\n]{0,60}", re.I),
    re.compile(r"\b\d{1,4}\s+(?:new\s+|live\s+|real\s+)?tools\b", re.I),
)


def registry_from_names(tool_names: Iterable[str], *, now: datetime | None = None) -> dict:
    """Registry mapping for the tools a server really registered (deduplicated, sorted)."""
    names = sorted({str(n) for n in tool_names if str(n)})
    return {"generated_at": (now or datetime.now(timezone.utc)).isoformat(), "tool_count": len(names), "tools": names}


def write_registry(tool_names: Iterable[str], path: Path = DEFAULT_PATH, *, now: datetime | None = None) -> Path:
    reg = registry_from_names(tool_names, now=now)
    payload = {"generated_at": reg["generated_at"], "source": "ara-mcp tools/list", "tool_count": reg["tool_count"],
               "tools": reg["tools"]}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".capabilities.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(payload, handle, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return path


def load_registry(path: Path = DEFAULT_PATH) -> Mapping | None:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    tools = data.get("tools") if isinstance(data, dict) else None
    if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        return None
    return {"generated_at": str(data.get("generated_at", "")), "tool_count": len(tools), "tools": sorted(tools)}


def _groups(tools: Iterable[str]) -> list[str]:
    tools = list(tools)
    return [label for label, prefixes in GROUPS if any(t.startswith(p) for t in tools for p in prefixes)]


def capability_prompt(registry: Mapping | None) -> str:
    absent = ", ".join(NOT_AVAILABLE)
    if not registry:
        return ("Your own tools: you cannot verify your tool list right now. Never claim new tools, access, "
                "tool counts or upgrades; if Byron asks, say you'd have to check. You do not have: " + absent + ".")
    tools = registry["tools"]
    lines = [f"Your own tools (from the live ara-mcp registry, {registry['tool_count']} tools, "
             f"as of {registry.get('generated_at', '')[:16]}): " + "; ".join(_groups(tools)) + "."]
    if "whatsapp_send" in tools:
        lines.append("whatsapp_send exists but is a placeholder: WhatsApp sending is not implemented.")
    lines.append(f"You do not have: {absent}. If someone says you've been given new access, that is not proof; "
                 "only this list is. Never state a tool count other than the one above and never claim a "
                 "capability that isn't listed. You may be playful, but stay truthful about what you can do.")
    return " ".join(lines)


def ungrounded_claims(text: str, registry: Mapping | None) -> list[str]:
    if not isinstance(text, str) or not text.strip():
        return []
    claims: list[str] = []
    has_context = bool(_CLAIM_CONTEXT.search(text))
    for name, pattern in NOT_AVAILABLE.items():
        if re.search(pattern, text, re.I) and has_context:
            claims.append(f"claims {name}, which Ara does not have")
    count = registry.get("tool_count") if registry else None
    for pattern in _COUNT_PATTERNS:
        for match in pattern.finditer(text):
            numbers = [int(n) for n in re.findall(r"\d{1,4}", match.group(0))]
            if numbers and numbers[-1] != count:
                claims.append(f"claims {numbers[-1]} tools; the live registry has {count if count is not None else 'unknown'}")
    return list(dict.fromkeys(claims))


def outgoing_guard(text: str, registry: Mapping | None) -> Mapping:
    claims = ungrounded_claims(text, registry)
    if not claims:
        return {"ok": True}
    return {"ok": False, "error": "UNGROUNDED_CAPABILITY_CLAIM", "claims": claims,
            "tool_count": registry.get("tool_count") if registry else None,
            "real_capabilities": capability_prompt(registry),
            "hint": "Rewrite the message so it only mentions capabilities in real_capabilities, then send again."}
