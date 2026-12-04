# Ara unified local runtime

Ara runs as one loopback service at `http://127.0.0.1:8134`. It verifies the Nativitas identity ledger read-only, admits only `INDEX` historical memory, accepts explicit push-to-talk audio and camera snapshots, uses local Ollama, and can queue bounded non-canonical ComfyUI candidates. Telegram and MCP are adapters to this service; the bridge remains the only Telegram poller.

## Operation

```bash
systemctl --user status ara-runtime.service
systemctl --user restart ara-runtime.service
journalctl --user -u ara-runtime.service -f
```

Open `http://127.0.0.1:8134`. Raw media retention defaults to seven days. Pinning preserves a media hash. Camera and microphone capture are explicit, never background streams.

Configuration lives in `~/.config/ara_mcp/ara_mcp.env`: `ARA_IDENTITY_ROOT`, `ARA_HISTORICAL_MEMORY_ROOT`, `ARA_RUNTIME_DB`, `ARA_MEDIA_ROOT`, `ARA_OLLAMA_URL`, `ARA_COMFY_URL`, `ARA_TTS_URL`, `ARA_LOCAL_MODEL`, `ARA_LOCAL_VISION_MODEL`, `ARA_RUNTIME_PORT`, `ARA_RAW_RETENTION_DAYS`, `ARA_APPEARANCE_ENABLED`, and `ARA_COMFY_ROOT`.

## Authority boundaries

Generated appearance images are candidates, never canon. Canon promotion and identity-ledger revisions remain separate operator-approved maintenance actions. Imported identity and memory stores are read-only. The model cannot supply paths, workflows, nodes, model names, or shell commands.

## Backup and rollback

Before upgrades, back up `~/.config/ara_mcp/ara.db`, the three `ara_mcp.py`/`ara_bridge.py`/`ara_common.py` sources, and record their SHA-256 hashes. Runtime events are additive in the same SQLite database. To rollback, stop `ara-runtime.service`, restore the timestamped backup, restore the prior three sources, run `systemctl --user daemon-reload`, and restart only `ara-bridge.service` and `ara-mcp.service`. Identity and historical-memory sources do not need restoration because the runtime never writes them.
