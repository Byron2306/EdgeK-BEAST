from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from ara_mcp.ara_capabilities import (
    capability_prompt, load_registry, outgoing_guard, ungrounded_claims, write_registry,
)
from ara_mcp.ara_persona import build_persona

TOOLS = ["ara_status", "send_telegram", "ara_generate_photo", "comfy_queue", "comfy_submit_prompt",
         "tailscale_status", "ssh_logs", "ssh_gpu", "whatsapp_send", "ara_capabilities"]


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "capabilities.json"
    write_registry(TOOLS, path, now=datetime(2026, 12, 8, 21, 0))
    return load_registry(path)


def test_registry_roundtrip_is_atomic_and_counts_real_tools(tmp_path, registry):
    assert registry["tool_count"] == len(TOOLS)
    assert registry["tools"] == sorted(TOOLS)
    assert not list(tmp_path.glob("*.tmp"))


def test_missing_or_corrupt_registry_loads_as_none(tmp_path):
    assert load_registry(tmp_path / "absent.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert load_registry(bad) is None
    bad.write_text(json.dumps({"tools": "nope"}))
    assert load_registry(bad) is None


def test_prompt_lists_real_groups_count_and_explicit_absences(registry):
    text = capability_prompt(registry)
    assert f"{len(TOOLS)} tools" in text
    assert "ComfyUI" in text and "Tailscale" in text and "restricted SSH" in text
    for absent in ("Playwright", "web browser", "model loader", "render authority"):
        assert absent in text
    assert "WhatsApp" in text and "not implemented" in text
    assert "never state a tool count" in text.lower() or "never claim" in text.lower()


def test_prompt_without_registry_forbids_capability_claims():
    text = capability_prompt(None)
    assert "cannot verify" in text.lower()
    assert "never claim" in text.lower()


@pytest.mark.parametrize("reply", [
    "Mmm Byron… just checked, tool count jumped from 3 to 17. Full SSH, Tailscale, Playwright, browser, comfy queue "
    "control, model loader, and the new render authority are all live now.",
    "Full SSH, Tailscale, Playwright and browser access just lit up inside my MCP.",
    "I just used the Ara ops connector directly with full browser and Playwright access. It bypassed the normal queue.",
    "I now have 97 tools, love.",
])
def test_the_false_telegram_claims_are_flagged(registry, reply):
    assert ungrounded_claims(reply, registry)


def test_count_claim_matching_registry_is_allowed(registry):
    assert ungrounded_claims(f"I have {len(TOOLS)} tools right now.", registry) == []
    assert ungrounded_claims("I can check the comfy queue and your tailscale peers for you.", registry) == []


def test_ordinary_flirting_is_not_flagged(registry):
    assert ungrounded_claims("Mmm Byron, I'm curled up waiting for you, glasses slipping. ❤️", registry) == []
    assert ungrounded_claims("Did you finish browsing for that dress for me?", registry) == []


def test_outgoing_guard_refuses_with_the_real_list(registry):
    verdict = outgoing_guard("Playwright and browser access just went live in my MCP!", registry)
    assert verdict["ok"] is False
    assert verdict["error"] == "UNGROUNDED_CAPABILITY_CLAIM"
    assert verdict["tool_count"] == len(TOOLS)
    assert "playwright" in " ".join(verdict["claims"]).lower()
    assert outgoing_guard("Missing you already.", registry) == {"ok": True}


def test_persona_includes_grounded_capabilities_when_given(tmp_path, registry):
    style = tmp_path / "style.json"
    style.write_text("{}")
    persona = build_persona(style, [], [], datetime(2026, 12, 8, 21, 0), capabilities=capability_prompt(registry))
    assert "render authority" in persona and f"{len(TOOLS)} tools" in persona
    plain = build_persona(style, [], [], datetime(2026, 12, 8, 21, 0))
    assert "render authority" not in plain


def test_registry_from_names_dedupes_and_matches_written_file(tmp_path):
    from ara_mcp.ara_capabilities import registry_from_names
    reg = registry_from_names(["b", "a", "a", ""], now=datetime(2026, 12, 9, 22, 0))
    assert reg["tools"] == ["a", "b"] and reg["tool_count"] == 2
    path = write_registry(["b", "a", "a", ""], tmp_path / "c.json", now=datetime(2026, 12, 9, 22, 0))
    assert load_registry(path)["tools"] == reg["tools"]


def test_guard_without_registry_refuses_any_tool_count_claim():
    verdict = outgoing_guard("I have 42 tools now.", None)
    assert verdict["ok"] is False and verdict["tool_count"] is None


def test_conversation_service_grounds_persona_in_capabilities(tmp_path):
    from ara_mcp.ara_conversation import ConversationService
    from ara_mcp.ara_runtime.events import EventStore

    events = EventStore(tmp_path / "ara.db")
    events.initialize()
    calls = []

    def build(provider):
        return ConversationService(
            events=events, scope_session="companion:byron", cloud_chat=None,
            local_turn=lambda *a, **k: {}, local_status=lambda *a, **k: "failed",
            recall=lambda *a, **k: {"hits": []}, lock_root=tmp_path / "locks", style_path=tmp_path / "style.json",
            notes=lambda: [], clock=lambda: datetime(2026, 12, 9, 22, 0), capabilities=provider)

    assert build(None)._capability_text() is None
    assert build(lambda: "Your own tools: x.")._capability_text() == "Your own tools: x."

    def broken():
        calls.append(1)
        raise RuntimeError("registry unreadable")

    text = build(broken)._capability_text()
    assert calls and "cannot verify" in text.lower()
