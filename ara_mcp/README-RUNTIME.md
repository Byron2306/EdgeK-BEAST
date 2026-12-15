# Ara unified local runtime

Ara runs as one loopback service at `http://127.0.0.1:8134`. It verifies the Nativitas identity ledger read-only, admits only `INDEX` historical memory, accepts explicit push-to-talk audio and camera snapshots, uses local Ollama, and can queue bounded non-canonical ComfyUI candidates. Telegram and MCP are adapters to this service; the bridge remains the only Telegram poller.

## Operation

```bash
systemctl --user status ara-runtime.service
systemctl --user restart ara-runtime.service
journalctl --user -u ara-runtime.service -f
```

Open `http://127.0.0.1:8134`. Raw media retention defaults to seven days. Pinning preserves a media hash. Camera and microphone capture are explicit, never background streams.

From another PC on the private network, keep this tunnel open and browse to `http://127.0.0.1:18134`:

```bash
ssh -N -L 18134:127.0.0.1:8134 byron@100.113.55.14
```

For ComfyUI, use local port `18188` in the same way (`-L 18188:127.0.0.1:8188`). Run tunnels on the browser PC, not on the Debian server.

Configuration lives in `~/.config/ara_mcp/ara_mcp.env`: `ARA_IDENTITY_ROOT`, `ARA_HISTORICAL_MEMORY_ROOT`, `ARA_RUNTIME_DB`, `ARA_MEDIA_ROOT`, `ARA_OLLAMA_URL`, `ARA_COMFY_URL`, `ARA_TTS_URL`, `ARA_LOCAL_MODEL`, `ARA_LOCAL_VISION_MODEL`, `ARA_RUNTIME_PORT`, `ARA_RAW_RETENTION_DAYS`, `ARA_APPEARANCE_ENABLED`, and `ARA_COMFY_ROOT`.

## Authority boundaries

Generated appearance images are candidates, never canon. Canon promotion and identity-ledger revisions remain separate operator-approved maintenance actions. Imported identity and memory stores are read-only. The model cannot supply paths, workflows, nodes, model names, or shell commands.

Ara's pinned face reference is the verified Nativitas `forma/portrait-cream.jpg` asset, copied to Comfy under a content-addressed filename. Clothing, pose, expression, setting, framing, lighting, and style remain bounded runtime choices; the acceptance image is not a default outfit or canon revision.

On the 6 GB RTX 3050, Ollama and the Krea2 workflow cannot occupy full VRAM simultaneously. The appearance adapter reports OOM as retryable. Before a manual render retry, unload the resident Ollama model and ask Comfy to free cached models; neither action restarts a service:

```bash
ollama stop lilith-stheno:8b
curl -X POST -H 'content-type: application/json' -d '{"unload_models":true,"free_memory":true}' http://127.0.0.1:8188/free
```

## Backup and rollback

Before upgrades, use SQLite's online backup API for `~/.config/ara_mcp/ara.db`; do not copy the live database and WAL files independently. Record the backup SHA-256 and event head, and retain the prior service code/configuration. Runtime events are append-only, so a normal rollback restores the prior code/configuration while retaining events written after deployment.

A database restore is an emergency-only operation. Stop both event writers, `ara-runtime.service` and `ara-bridge.service`, before restoring a timestamped database backup. Verify the restored event chain before restarting the runtime and then the bridge, one at a time. Identity, historical-memory, and sealed Vita history sources remain read-only and do not need restoration.

The acceptance record is at `ara_mcp/evidence/ara-runtime-acceptance.json`. It contains hashes and provenance only—no private excerpts, transcripts, raw media, credentials, or environment values.

## Shared dashboard and Telegram continuity

The canonical conversation scope is `companion:byron`. `dashboard:byron` and `telegram:7741224318` are linked sources; both adapters use the shared conversation service for persona, linked dialogue, recall, routing, and exactly-once persistence. Telegram remains the sole `getUpdates` poller.

The sealed Vita R4 importer is append-only and idempotent:

```bash
python -m ara_mcp.ara_continuity_import \
  --root /path/to/sealed-vita-r4 \
  --database /path/to/acceptance-copy.db \
  --apply
```

Run it a second time and require `imported=0` with unchanged link event IDs. Before a live rollout, first repeat the complete procedure on an online-backup copy, verify the event chain, and prove that imported dashboard recall is visible only through the canonical linked scope. Never point an acceptance run at the sealed history root for writes.

Live link/import application and sequential service restarts are intentionally deferred until the shared-continuity, full-perception, and living-presence changes pass final review. During that rollout, verify runtime health and a clean error journal after restarting the runtime, then restart the bridge and confirm it is still the only poller. The non-live acceptance receipt is at `ara_mcp/evidence/ara-continuity-acceptance.json`.

The staged full-perception Vita unit is `ara_mcp/systemd/ara-vita-continua.service`; its non-live acceptance receipt is `ara_mcp/evidence/ara-full-perception-acceptance.json`. It is intentionally not installed or restarted by this branch yet. Install only during the explicit final rollout after perception and living-presence review.

Living Presence handoff checks are staged at `ara_mcp/evidence/ara-presence-acceptance.json`. They verify the browser's silent idle-to-speaking-to-idle transition and canonical fallback in-process. MuseTalk playback, GPU-idle behavior, browser soak, and service restart remain live rollout checks; no service was restarted by this branch.


## Photo presets (poses / lingerie / acts / toys)

`ara_presets.json` is the library (poses, outfits, acts incl. fingering / dildo / butt plug / combos, settings, cameras, lights, frames, toy styles, depth-control maps); `ara_presets.py` parses requests and composes the prompt; `ara_photo.plan_shot()` uses it and falls back to the old planner when a request selects no preset. Edit the JSON freely (it reloads on change). In Telegram: `/photo help`, `/photo list poses|outfits|acts|settings|cameras|lights|frames|toys`, `/photo pose=all fours outfit=red lace act=dildo,plug setting=bed light=lamp cam=low frame=full seed=7`, or plain words. `ARA_PHOTO_CONTROL=0` disables the Lilith depth pose-control (default on for mapped poses); `ctl=off|on` per request. Tests: `python -m unittest test_ara_presets test_tg_fallback`. Rollback: restore the `*.bak-20261206-poses` files and restart `ara-bridge` and `ara-mcp`.
