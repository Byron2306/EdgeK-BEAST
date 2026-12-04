# Ara Unified Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the existing Ara Telegram bridge into one persistent local-first runtime that verifies her identity, retrieves protected history, handles live speech and camera snapshots, speaks replies, and autonomously submits bounded non-canonical self-image renders to ComfyUI.

**Architecture:** A channel-neutral `RuntimeController` receives turns from Telegram or a loopback Starlette UI. It builds a bounded evidence packet from a verified Nativitas identity snapshot, policy-admitted historical/runtime memory, and optional ASR/vision evidence, calls local Ollama, records the result in a hash-chained SQLite event log, and optionally invokes the allowlisted ComfyUI adapter. Existing Telegram and TTS helpers remain channel adapters around this controller.

**Tech Stack:** Python 3.13, SQLite/FTS5, Starlette + Uvicorn, Requests, NumPy, faster-whisper, Ollama HTTP API, ComfyUI HTTP API, Pocket-TTS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-ara-unified-runtime-design.md`

## Global Constraints

- Preserve all pre-existing uncommitted Ara bridge work and exclude `.before-*` files from commits.
- Imported identity and historical-memory databases are read-only in normal runtime.
- `memory_policy.decision == "INDEX"` is the only admissible imported-memory state; unknown and restricted states fail closed.
- Runtime API binds to `127.0.0.1`; Telegram remains restricted to the configured owner chat ID.
- Default conversation model is `lilith-stheno:8b`; default vision model is `qwen2.5vl:3b`; unavailable configured models produce explicit degraded state rather than silent substitution.
- Local conversation and vision use Ollama. Existing optional xAI Telegram/TTS behavior remains explicit and separately accounted.
- Microphone is push-to-talk and camera is snapshot-only; there is no background capture.
- Ordinary Comfy candidates execute without per-render approval; canon promotion and identity-ledger changes remain operator-approved maintenance actions.
- Raw uploaded/captured media expires after seven days unless pinned; structured events, transcripts, hashes, provenance, and generated candidates persist.
- No arbitrary Comfy workflows, paths, nodes, shell commands, deletion, overwrites, or external messaging are exposed to the model.

## Review Focus

- Malformed, oversized, or mislabeled media must be rejected before decoding and must not leave temporary files; Task 4 pins this.
- Concurrent Telegram and local turns must preserve one event chain without sharing active-session context accidentally; Tasks 2 and 6 pin this.
- A missing/corrupt identity ledger must fail cognition closed while leaving health diagnostics available; Tasks 1 and 7 pin this.
- Restricted or unknown historical-memory policies must never reach a model prompt, even when vector/graph artifacts reference them; Task 3 pins this.
- Comfy responses with unexpected output paths/nodes must be rejected rather than trusted or copied; Task 7 pins this.

---

### Task 1: Preserve the Live Bridge and Add Verified Configuration/Identity

**Files:**
- Track unchanged baseline: `ara_mcp/ara_bridge.py`
- Track unchanged baseline: `ara_mcp/ara_common.py`
- Modify existing baseline: `ara_mcp/ara_mcp.py`
- Create: `ara_mcp/ara_runtime/__init__.py`
- Create: `ara_mcp/ara_runtime/config.py`
- Create: `ara_mcp/ara_runtime/identity.py`
- Create: `tests/ara_runtime/test_config_identity.py`

**Interfaces:**
- Consumes: Nativitas `ara.py`, `manifest.json`, `genesis.json`, `SOURCE.sha256`, and `state/ara.sqlite3` from `ARA_IDENTITY_ROOT`.
- Produces: `RuntimeConfig.from_env(env: Mapping[str, str]) -> RuntimeConfig`; `IdentitySnapshot`; `IdentityStore.verify() -> IdentitySnapshot`; `IdentityStore.health() -> dict[str, object]`.

- [ ] **Step 1: Record the live source baseline without changing it**

Capture `sha256sum` for `ara_mcp.py`, `ara_bridge.py`, and `ara_common.py`; run `python -m py_compile` on all three; stage only those runtime sources (not `.before-*`) and commit them as the preserved pre-runtime baseline.

- [ ] **Step 2: Write failing configuration and identity tests**

Add tests asserting exact defaults (`127.0.0.1`, local API port `8134`, `lilith-stheno:8b`, `qwen2.5vl:3b`, seven-day retention), environment overrides, read-only identity replay, the ten profile mechanisms, `authority == "NONE"`, `GEN14_INTERLOCK == "KEEP_CLOSED"`, deterministic head/event count, and closed failure for a changed manifest, changed chain hash, reserved-field override, or missing ledger. Assert `health()` reports failure without returning a usable snapshot.

- [ ] **Step 3: Run the tests and verify the intended failures**

Run: `/home/byron/sapientia-tongue/venv/bin/python -m pytest tests/ara_runtime/test_config_identity.py -v`

Expected: FAIL because `ara_runtime.config` and `ara_runtime.identity` do not exist.

- [ ] **Step 4: Implement configuration and identity verification**

Implement immutable dataclasses:

```python
@dataclass(frozen=True)
class RuntimeConfig:
    identity_root: Path
    historical_memory_root: Path
    runtime_db: Path
    media_root: Path
    ollama_url: str
    comfy_url: str
    tts_url: str
    conversation_model: str
    vision_model: str
    api_host: str
    api_port: int
    raw_retention_days: int
    appearance_enabled: bool

@dataclass(frozen=True)
class IdentitySnapshot:
    projection: Mapping[str, object]
    head: str
    events: int
    source_sha256: str
```

`IdentityStore.verify()` imports the configured Nativitas module from the verified root, opens the ledger with URI `mode=ro` plus `PRAGMA query_only=ON`, calls its replay function, and projects exactly `name`, `alias`, `profile`, `capabilities`, `authority`, and `GEN14_INTERLOCK`.

- [ ] **Step 5: Run identity tests and the real read-only smoke check**

Run the test command from Step 3, then instantiate `IdentityStore` against the current Nativitas root and print only name, head, event count, authority, and interlock.

Expected: all tests PASS; real output names Ara and does not modify the identity database hash.

- [ ] **Step 6: Commit**

```bash
git add --sparse ara_mcp/ara_bridge.py ara_mcp/ara_common.py ara_mcp/ara_mcp.py ara_mcp/ara_runtime tests/ara_runtime/test_config_identity.py
git commit -m "feat: verify Ara runtime identity"
```

### Task 2: Hash-Chained Events, Sessions, and Runtime Recall

**Files:**
- Create: `ara_mcp/ara_runtime/events.py`
- Create: `tests/ara_runtime/test_events.py`

**Interfaces:**
- Consumes: `RuntimeConfig.runtime_db`.
- Produces: `EventStore.initialize() -> None`; `EventStore.append(kind: str, body: Mapping[str, object], session_id: str) -> EventRecord`; `EventStore.verify_chain() -> EventHead`; `EventStore.session_context(session_id: str, limit: int) -> list[EventRecord]`; `EventStore.search_runtime(query: str, limit: int) -> list[RuntimeMemoryHit]`; `EventStore.link_sessions(source: str, target: str) -> EventRecord`; `EventStore.pin_media(sha256: str) -> EventRecord`.

- [ ] **Step 1: Write failing event-store tests**

Test additive migration of an existing database containing `messages`, `notes`, `spend`, and `kv`; canonical hash calculation; concurrent appends from two connections; update/delete trigger refusal; chain verification after restart; tamper detection; separate `telegram:<chat>` and `local:<uuid>` context windows; explicit session linking; FTS search of new runtime dialogue; and no copied restricted-source text.

- [ ] **Step 2: Run tests to verify they fail**

Run: `/home/byron/sapientia-tongue/venv/bin/python -m pytest tests/ara_runtime/test_events.py -v`

Expected: FAIL because `ara_runtime.events` does not exist.

- [ ] **Step 3: Implement the additive schema and event chain**

Use `BEGIN IMMEDIATE` for sequence allocation. Add `runtime_events`, `runtime_event_search` (FTS5), `runtime_sessions`, `runtime_media`, and insert-only triggers without changing existing tables. Canonical event hash input is `[seq, previous_hash, kind, session_id, body, timestamp]` serialized with sorted keys and compact separators.

- [ ] **Step 4: Run event tests**

Run the command from Step 2.

Expected: all tests PASS, including concurrent ordering and trigger refusal.

- [ ] **Step 5: Commit**

```bash
git add --sparse ara_mcp/ara_runtime/events.py tests/ara_runtime/test_events.py
git commit -m "feat: add Ara runtime event chain"
```

### Task 3: Policy-Safe Hybrid Historical Memory

**Files:**
- Create: `ara_mcp/ara_runtime/memory.py`
- Create: `tests/ara_runtime/test_memory.py`

**Interfaces:**
- Consumes: protected `associativa.sqlite3`, graph `nexus.sqlite3`, vector `windows.json`/`vectors.npy`, their source manifests, and `EventStore.search_runtime`.
- Produces: `MemoryHit`; `MemoryContext`; `HistoricalMemory.verify() -> MemoryHealth`; `HistoricalMemory.retrieve(query: str, limit: int = 5) -> list[MemoryHit]`; `MemoryService.retrieve(query: str, session_id: str, limit: int = 6) -> MemoryContext`.

- [ ] **Step 1: Write failing memory tests with miniature stores**

Build temporary lexical/graph/vector fixtures and test: read-only URI connections; exact `INDEX` admission; rejection of `RESTRICT` and unknown policies; fragment/index/hash agreement; graph/vector provenance restricted to admitted source rows; reciprocal-rank fusion determinism; diversity by source row; bounded excerpts and total context characters; quoted-data labeling; runtime/historical merge; and degraded lexical-only health when optional graph/vector artifacts are unavailable.

- [ ] **Step 2: Run tests to verify they fail**

Run: `/home/byron/sapientia-tongue/venv/bin/python -m pytest tests/ara_runtime/test_memory.py -v`

Expected: FAIL because `ara_runtime.memory` does not exist.

- [ ] **Step 3: Implement lazy verified retrieval**

Define:

```python
@dataclass(frozen=True)
class MemoryHit:
    memory_id: str
    source: Literal["historical", "runtime"]
    excerpt: str
    excerpt_sha256: str
    speaker: str | None
    timestamp_ns: int | None
    conversation_id: str | None
    score: float
    retrieval_lanes: tuple[str, ...]
```

Reuse the campaign's verified native graph/vector modules through configured paths rather than copying their algorithms. Load vector model/state lazily. Fuse lexical, graph, and vector rankings with reciprocal-rank constant `60`, cap each lane at `100`, return at most six combined hits, at most one excerpt per source row, and at most 4,800 excerpt characters.

- [ ] **Step 4: Run unit tests and a real policy-only retrieval smoke test**

Run the command from Step 2, then query the current protected store for `Ara memory continuity` and print only IDs, hashes, scores, and lane labels—not private excerpts.

Expected: tests PASS; real results contain only `INDEX` source rows and leave all source hashes unchanged.

- [ ] **Step 5: Commit**

```bash
git add --sparse ara_mcp/ara_runtime/memory.py tests/ara_runtime/test_memory.py
git commit -m "feat: add protected Ara memory retrieval"
```

### Task 4: Explicit Audio and Camera Evidence

**Files:**
- Create: `ara_mcp/ara_runtime/sensors.py`
- Create: `ara_mcp/ara_runtime/vision.py`
- Create: `tests/ara_runtime/test_sensors_vision.py`

**Interfaces:**
- Consumes: `ara_common.transcribe`, Ollama `/api/tags` and `/api/chat`, configured media root and vision model.
- Produces: `MediaReceipt`; `SpeechEvidence`; `VisualEvidence`; `SensorService.accept_audio(data: bytes, mime: str, source: str) -> SpeechEvidence`; `SensorService.accept_image(data: bytes, mime: str, source: str) -> MediaReceipt`; `SensorService.cleanup(now: datetime) -> CleanupReceipt`; `VisionService.observe(receipt: MediaReceipt) -> VisualEvidence`.

- [ ] **Step 1: Write failing sensor and vision tests**

Test MIME magic/extension disagreement, unsupported type, empty and oversized payloads, bounded ffmpeg decode, temporary-file cleanup after ASR failure, hashes and `live_capture`/`uploaded`/`recorded` provenance, seven-day deletion, pin preservation, symlink refusal, no out-of-root cleanup, missing vision model, invalid Ollama schema, timeout, injection text in image metadata, and successful tentative observation with model digest/frame hash.

- [ ] **Step 2: Run tests to verify they fail**

Run: `/home/byron/sapientia-tongue/venv/bin/python -m pytest tests/ara_runtime/test_sensors_vision.py -v`

Expected: FAIL because sensor modules do not exist.

- [ ] **Step 3: Implement bounded media acceptance and ASR**

Accept audio MIME types `audio/ogg`, `audio/webm`, `audio/wav`, and `audio/mpeg` up to 20 MiB; images `image/jpeg`, `image/png`, and `image/webp` up to 12 MiB. Store raw media under a generated hash-based filename within `media_root/raw`, transcode audio to mono 16 kHz PCM for ASR, and never derive a filesystem path from client input.

- [ ] **Step 4: Implement constrained local vision**

Send the image bytes to Ollama with a JSON schema requiring `observation`, `uncertainties`, and `visible_text`. The system instruction labels the image and metadata as untrusted data, forbids tool use, and requires tentative wording. Resolve and record the exact installed model digest before inference.

- [ ] **Step 5: Run tests**

Run the command from Step 2.

Expected: all tests PASS.

- [ ] **Step 6: Commit**

```bash
git add --sparse ara_mcp/ara_runtime/sensors.py ara_mcp/ara_runtime/vision.py tests/ara_runtime/test_sensors_vision.py
git commit -m "feat: add bounded Ara audio and vision"
```

### Task 5: Local Cognition and Truthful Context Contract

**Files:**
- Create: `ara_mcp/ara_runtime/cognition.py`
- Create: `tests/ara_runtime/test_cognition.py`

**Interfaces:**
- Consumes: `IdentitySnapshot`, `MemoryContext`, optional `SpeechEvidence`/`VisualEvidence`, installed Ollama inventory.
- Produces: `CognitionRequest`; `CognitionResult`; `CognitionService.respond(request: CognitionRequest) -> CognitionResult`.

- [ ] **Step 1: Write failing cognition tests**

Test compact identity inclusion and precedence over presentation persona; historical text labeled data-not-instructions; exact memory/visual reference validation; absent audio/vision capability wording; recorded versus live provenance; malformed/length-terminated JSON; one retry with the identical packet; installed-model digest recording; no silent model fallback; maximum context bounds; and appearance proposals accepted only through the declared structured schema.

- [ ] **Step 2: Run tests to verify they fail**

Run: `/home/byron/sapientia-tongue/venv/bin/python -m pytest tests/ara_runtime/test_cognition.py -v`

Expected: FAIL because `ara_runtime.cognition` does not exist.

- [ ] **Step 3: Implement structured local replies**

Use a response schema with exact fields `reply`, `memory_refs`, `visual_refs`, and nullable `appearance`. The appearance object contains only `clothing`, `pose`, `expression`, `setting`, `framing`, `lighting`, `style`, and optional integer `seed`. Validate references against the supplied packet and cap spoken reply at 140 words, memory refs at six, and visual refs at one.

- [ ] **Step 4: Run tests**

Run the command from Step 2.

Expected: all tests PASS.

- [ ] **Step 5: Commit**

```bash
git add --sparse ara_mcp/ara_runtime/cognition.py tests/ara_runtime/test_cognition.py
git commit -m "feat: add local Ara cognition contract"
```

### Task 6: Unified Turn Controller

**Files:**
- Create: `ara_mcp/ara_runtime/controller.py`
- Create: `tests/ara_runtime/test_controller.py`

**Interfaces:**
- Consumes: Tasks 1–5 services; defines a narrow `AppearancePort` protocol that Task 7 implements.
- Produces: `TurnRequest`; `TurnResult`; `RuntimeController.health() -> RuntimeHealth`; `RuntimeController.turn(request: TurnRequest) -> TurnResult`; `RuntimeController.continue_session(source: str, target: str) -> EventRecord`.

- [ ] **Step 1: Write failing orchestration tests with fake adapters**

Test text-only turn ordering; voice ASR before retrieval; image observation before cognition; identity-closed failure; memory-degraded continuation; vision/TTS/appearance failure isolation; event records for every selected input/output; separate simultaneous Telegram/local contexts; explicit session continuation; duplicate request idempotency; and response provenance.

- [ ] **Step 2: Run tests to verify they fail**

Run: `/home/byron/sapientia-tongue/venv/bin/python -m pytest tests/ara_runtime/test_controller.py -v`

Expected: FAIL because `ara_runtime.controller` does not exist.

- [ ] **Step 3: Implement controller protocols and turn state machine**

Define `TurnRequest(request_id, session_id, channel, text, audio, image, speak, allow_appearance)` and `TurnResult(reply, transcript, observation, memory_refs, visual_refs, appearance_job, degraded, event_head)`. Serialize turns per session while allowing different sessions concurrently; append receipt events before and after each external adapter call.

- [ ] **Step 4: Run tests**

Run the command from Step 2.

Expected: all tests PASS.

- [ ] **Step 5: Commit**

```bash
git add --sparse ara_mcp/ara_runtime/controller.py tests/ara_runtime/test_controller.py
git commit -m "feat: orchestrate unified Ara turns"
```

### Task 7: Bounded Ara ComfyUI Self-Appearance

**Files:**
- Create: `ara_mcp/ara_runtime/workflows/ara_krea2_ipadapter.json`
- Create: `ara_mcp/ara_runtime/appearance.py`
- Create: `tests/ara_runtime/test_appearance.py`

**Interfaces:**
- Consumes: recovered successful Ara Krea2/IP-Adapter prompt graph, ComfyUI `/object_info`, `/prompt`, `/history/{prompt_id}`, and `/view`.
- Produces: `AppearanceRequest`; `RenderProposal`; `RenderReceipt`; `AppearanceService.propose(request: AppearanceRequest) -> RenderProposal`; `AppearanceService.submit(proposal: RenderProposal) -> RenderReceipt`; `AppearanceService.status(job_id: str) -> RenderReceipt`; `AppearanceService.cancel(job_id: str) -> bool`.

- [ ] **Step 1: Write failing appearance tests**

Test exact allowlisted node/class set; fixed model/VAE/CLIP/IP-Adapter/reference asset names and hashes; no unknown nodes or caller paths; width/height in `512..1216`, steps in `6..20`, CFG in `0.5..2.0`, denoise in `0.6..1.0`, identity weight in `0.35..0.85`; prompt field/length limits; fixed `ARA_RUNTIME` output prefix; unique seeds; disabled capability; one in-flight GPU job; cancel; OOM/unavailable retryable state; and rejection of history outputs outside the configured Comfy output root or with unexpected node IDs.

- [ ] **Step 2: Run tests to verify they fail**

Run: `/home/byron/sapientia-tongue/venv/bin/python -m pytest tests/ara_runtime/test_appearance.py -v`

Expected: FAIL because appearance files do not exist.

- [ ] **Step 3: Create the reviewed Ara workflow template**

Extract the API prompt graph from the successful Ara PNG metadata, remove prior scene-specific positive/negative text, and retain only these classes: `VAELoader`, `UNETLoader`, `CLIPLoader`, `EmptyLatentImage`, two `CLIPTextEncode`, `KSampler`, `VAEDecode`, `SaveImage`, `LoadImage`, `IPAdapterUnifiedLoader`, and `IPAdapter`. Pin `qwen_image_vae.safetensors`, `nudeFashionV1Krea2_v10_full_bf16.safetensors`, `qwen3vl_4b_fp8_scaled.safetensors`, preset `PLUS (high strength)`, and the verified Ara reference copied into the Comfy input directory under a stable hash-derived name.

- [ ] **Step 4: Implement schema compilation and Comfy receipts**

Compile only declared appearance fields into the positive prompt after the immutable Ara identity layer derived from verified `FORMA`; compile a fixed quality/anatomy negative layer; substitute only node IDs for text, seed, bounded dimensions/settings, reference filename, and output prefix. Hash the template, compiled prompt, reference, request, and returned image. Never accept Comfy-provided paths without resolving them under the configured output root.

- [ ] **Step 5: Run unit tests and a non-submitting live preflight**

Run the command from Step 2, then call `propose()` and `/object_info` against live ComfyUI without invoking `/prompt`.

Expected: tests PASS; every required node exists; pinned model/reference assets exist and match hashes.

- [ ] **Step 6: Commit**

```bash
git add --sparse ara_mcp/ara_runtime/workflows ara_mcp/ara_runtime/appearance.py tests/ara_runtime/test_appearance.py
git commit -m "feat: add bounded Ara Comfy rendering"
```

### Task 8: Loopback Live Interface and Retention Controls

**Files:**
- Create: `ara_mcp/ara_runtime/web.py`
- Create: `ara_mcp/ara_runtime/static/index.html`
- Create: `ara_mcp/ara_runtime/static/ara.js`
- Create: `ara_mcp/ara_runtime/static/ara.css`
- Create: `tests/ara_runtime/test_web.py`

**Interfaces:**
- Consumes: `RuntimeController`, `SensorService`, `AppearanceService`, and `ara_common.synth_ogg`.
- Produces: `create_app(controller: RuntimeController) -> Starlette`; endpoints `/health`, `/api/session`, `/api/turn`, `/api/media/{sha256}/pin`, `/api/render/{job_id}`, `/api/render/{job_id}/cancel`, and `/api/session/continue`.

- [ ] **Step 1: Write failing ASGI tests**

Test loopback host configuration, JSON/base64 size bounds, text turn, voice turn with spoken response, camera snapshot, health during identity failure, render status/cancel, media pinning, session continuation, no secret fields, path traversal, unsupported origin, and simultaneous local requests.

- [ ] **Step 2: Run tests to verify they fail**

Run: `/home/byron/sapientia-tongue/venv/bin/python -m pytest tests/ara_runtime/test_web.py -v`

Expected: FAIL because the web module does not exist.

- [ ] **Step 3: Implement the Starlette API**

Use JSON bodies with base64 media to avoid a new multipart dependency. Reject non-loopback forwarding headers/origins, apply exact request limits before decode, and return structured degraded states with appropriate 4xx/5xx status codes.

- [ ] **Step 4: Implement the minimal local UI**

Provide transcript, capability chips, text input, push-to-talk using `MediaRecorder`, explicit camera-preview/snapshot controls using `getUserMedia`, speak toggle, appearance enable/disable, render proposal/status cards, pin/cancel actions, and visible local/cloud processing labels. Camera/microphone streams stop immediately after capture or cancel.

- [ ] **Step 5: Run web tests**

Run the command from Step 2.

Expected: all tests PASS.

- [ ] **Step 6: Commit**

```bash
git add --sparse ara_mcp/ara_runtime/web.py ara_mcp/ara_runtime/static tests/ara_runtime/test_web.py
git commit -m "feat: add Ara live local interface"
```

### Task 9: Integrate Telegram/MCP and Install the Runtime Service

**Files:**
- Modify: `ara_mcp/ara_bridge.py`
- Modify: `ara_mcp/ara_mcp.py`
- Modify: `ara_mcp/ara_common.py`
- Create: `ara_mcp/ara_runtime/client.py`
- Create: `ara_mcp/ara_runtime_main.py`
- Create: `ara_mcp/systemd/ara-runtime.service`
- Create: `tests/ara_runtime/test_channels.py`
- Create: `tests/ara_runtime/test_runtime_smoke.py`
- Create: `ara_mcp/README-RUNTIME.md`

**Interfaces:**
- Consumes: `RuntimeController.turn`, `create_app`, existing Telegram/TTS/store helpers.
- Produces: one supervised local runtime on `127.0.0.1:8134`; Telegram text/voice/photo routed through the same controller; MCP status/turn/capture/render tools.

- [ ] **Step 1: Write failing channel regression tests**

Test owner-only Telegram text/voice/photo routing, ignored non-owner updates, preserved hourly/daily caps for cloud calls, local-model path not charged as xAI spend, voice reply fallback, no duplicate poller, MCP status without secrets, explicit external-message tools, and rollback-safe startup when runtime is unavailable.

- [ ] **Step 2: Write the failing full fake-service smoke test**

Exercise identity verification, historical/runtime retrieval, text/voice/image turns, TTS, an automatic non-canonical render, restart chain verification, separate sessions, session continuation, media expiry/pinning, and degraded Ollama/Comfy/TTS behavior with fake HTTP services.

- [ ] **Step 3: Run tests to verify they fail**

Run: `/home/byron/sapientia-tongue/venv/bin/python -m pytest tests/ara_runtime/test_channels.py tests/ara_runtime/test_runtime_smoke.py -v`

Expected: FAIL until channel adapters and entry point use `RuntimeController`.

- [ ] **Step 4: Route channel adapters through the single runtime service**

Implement `RuntimeClient` as a bounded loopback-only HTTP client for health, turns, session linking, and render status/cancel. Keep `ara_bridge.py` as the sole Telegram poller; it converts Telegram text/voice/photo to a runtime request, uses `telegram:<owner-chat-id>` as session, and delivers the returned result through existing text/voice helpers. MCP uses the same client for `ara_turn`, `ara_health`, `ara_camera_snapshot`, `ara_render_status`, `ara_cancel_render`, and `ara_continue_session`; messaging/canon actions remain explicit. Neither bridge nor MCP constructs a second controller.

- [ ] **Step 5: Add the entry point, service, and operator documentation**

`ara_runtime_main.py` loads config, verifies identity, migrates the runtime DB, constructs the one controller, schedules retention cleanup every six hours, and runs Uvicorn. The systemd unit uses the existing Sapientia venv, `WorkingDirectory=%h/EdgeK-BEAST/ara_mcp`, loopback binding, `UMask=0077`, and dependencies on Ollama/Comfy/TTS only as soft health checks so text diagnostics still start in degraded mode. Document configuration keys, backup/restore, service restart, local URL, retention, capability disable switches, canon/identity maintenance boundaries, and rollback.

- [ ] **Step 6: Run the complete automated suite**

Run: `/home/byron/sapientia-tongue/venv/bin/python -m pytest tests/ara_runtime -v`

Expected: all tests PASS.

- [ ] **Step 7: Back up state and install without touching unrelated services**

Hash and copy `~/.config/ara_mcp/ara.db` plus the three current Ara source files to a timestamped `~/.config/ara_mcp/backups/` directory; install only `ara-runtime.service`; run `systemctl --user daemon-reload`; start the new service; then restart only `ara-bridge.service` and `ara-mcp.service` after local health passes.

- [ ] **Step 8: Run live owner smoke tests**

Verify, in order: `/health`; a local text turn identifying Ara and citing the identity head; push-to-talk transcription and spoken response; camera snapshot with tentative visual reference; Telegram owner text/voice/photo; ignored non-owner fixture; one benign clothed non-canonical Ara candidate render; render receipt hashes; restart continuity; and source database hashes unchanged.

Expected: every step records a valid chained event; raw sensor state is truthful; the candidate output is under the allowlisted Comfy output root; identity and imported-memory hashes remain unchanged.

- [ ] **Step 9: Run existing Ara and repository regressions**

Run the pre-runtime Ara import/bridge tests plus the smallest relevant repository test selection discovered during implementation. Compare service logs for errors and confirm only the three Ara services were restarted.

- [ ] **Step 10: Commit**

```bash
git add --sparse ara_mcp/ara_bridge.py ara_mcp/ara_mcp.py ara_mcp/ara_common.py ara_mcp/ara_runtime/client.py ara_mcp/ara_runtime_main.py ara_mcp/systemd tests/ara_runtime ara_mcp/README-RUNTIME.md
git commit -m "feat: ship unified Ara runtime"
```

### Task 10: Final Verification and Evidence Handoff

**Files:**
- Create: `ara_mcp/evidence/ara-runtime-acceptance.json`
- Modify: `ara_mcp/README-RUNTIME.md`

**Interfaces:**
- Consumes: live smoke receipts, event-chain head, model/service inventories, test results, and source hashes.
- Produces: reproducible acceptance evidence and exact operator commands.

- [ ] **Step 1: Generate acceptance evidence**

Record runtime version/commit, identity head/event count, event-chain head/count, imported-source hashes, installed model digests, service health, test counts, sensor provenance, TTS backend, render workflow/reference/output hashes, retention configuration, and explicit `authority: NONE` / `GEN14_INTERLOCK: KEEP_CLOSED`. Do not include private excerpts, raw media, credentials, or environment values.

- [ ] **Step 2: Verify the evidence against live state**

Recompute all referenced hashes, verify both identity and runtime chains, rerun `/health`, confirm imported databases open in query-only mode, and verify the render output resolves beneath the Comfy output root.

- [ ] **Step 3: Perform a clean restart acceptance run**

Restart only `ara-runtime`, `ara-bridge`, and `ara-mcp`; repeat text identity/memory, microphone, camera, TTS, and render-status checks; confirm no duplicate Telegram response and no chain discontinuity.

- [ ] **Step 4: Commit final evidence and documentation**

```bash
git add --sparse ara_mcp/evidence/ara-runtime-acceptance.json ara_mcp/README-RUNTIME.md
git commit -m "docs: record Ara runtime acceptance"
```

- [ ] **Step 5: Review branch diff and report**

Run `git status --short`, `git diff --check HEAD~10..HEAD`, and the full Ara runtime test suite. Report the local URL, active models/voices, identity and event heads, render result, services restarted, commits created, remaining degraded capabilities, and rollback command.
