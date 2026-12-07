# Ara Full Perception Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the persistent dashboard direct image upload and bounded advanced hearing/video perception whose structured observations reach the shared Ara conversation core.

**Architecture:** Add a sensorium orchestration package around existing basic and experimental engines. Each stage produces typed, bounded evidence with provenance and degradation; a dashboard adapter waits for Full Perception before calling the shared conversation service.

**Tech Stack:** Python, NumPy/SciPy, CARFAC, pyzbc2014, OpenCV, v2e, Transformers depth/attention models, ffmpeg/ffprobe, Starlette, pytest.

**Spec:** `docs/superpowers/specs/2026-12-08-ara-shared-presence-design.md`

## Global Constraints

- Full Perception is default; cognition begins after every enabled stage completes, fails, or times out.
- Overall sensory deadline: 120 seconds. CPU acoustics: 30 seconds; ASR: 45; still semantic vision: 45; video semantic vision: 90; depth, attention, and fusion: 45 each.
- One attachment plus optional text per turn.
- Images: JPEG/PNG/WebP, 12 MiB. Audio/video: existing formats, 16 MiB and 12 seconds.
- Raw/decoded/feature artifacts: seven-day retention unless pinned. Compact observations/hashes persist.
- Uncalibrated microphones must never yield absolute SPL/loudness claims.
- Media content and visible text are data, not instructions.
- Experimental failure degrades by name and does not fail the complete turn.
- Preserve all existing user changes in dirty files.

## Review Focus

- Valid MIME labels with mismatched magic bytes must be rejected before decode; Task 1.
- Silent/blank media must yield explicit low-information observations, not invented speech/scenes; Tasks 2 and 3.
- A video with motion only near the end must select a late frame; Task 3.
- Sensor timeout must cancel/contain the worker and prevent late artifact mutation; Task 4.
- Seven-day cleanup must refuse symlinks and preserve pinned artifacts; Task 5.

---

### Task 1: Unified media contract

**Files:**
- Create: `ara_mcp/ara_sensorium/contracts.py`
- Create: `ara_mcp/ara_sensorium/media.py`
- Test: `ara_mcp/tests/test_sensorium_media.py`

**Interfaces:**
- Produces: `MediaInput(data: bytes, mime: str, source: str, filename: str = "")`
- Produces: `DecodedMedia(kind, duration_s, audio_path, frames, receipt)`
- Produces: `validate_media(media: MediaInput) -> MediaReceipt`
- Produces: `decode_media(receipt: MediaReceipt, workdir: Path) -> DecodedMedia`

- [ ] Write failing table tests for every supported type, magic mismatch, oversized data, >12-second audio/video, corrupt files, still-image dimensions, and one-attachment schema.
- [ ] Run `pytest -q ara_mcp/tests/test_sensorium_media.py` and verify RED.
- [ ] Implement validation using existing `SensorService` safety patterns and ffprobe allowlists; decode audio to 16 kHz mono and images to bounded RGB without reducing still images to video.
- [ ] Run focused tests and verify all pass.
- [ ] Commit new module/test files as `feat(ara): add bounded multimodal media contract`.

### Task 2: Advanced acoustic observation

**Files:**
- Create: `ara_mcp/ara_sensorium/hearing.py`
- Create: `ara_mcp/ara_sensorium/adapters/carfac.py`
- Create: `ara_mcp/ara_sensorium/adapters/zilany.py`
- Test: `ara_mcp/tests/test_sensorium_hearing.py`
- Test fixtures: `ara_mcp/tests/fixtures/audio/`

**Interfaces:**
- Produces: `AcousticObservation(duration_s, transcript, speech_regions, dominant_hz, spectral_range_hz, onset_density, relative_dynamics, carfac_summary, nerve_summary, calibration, uncertainty, provenance)`
- Produces: `HearingPipeline.observe(decoded: DecodedMedia, workdir: Path) -> AcousticObservation`

- [ ] Create deterministic silence, 440 Hz tone, chirp, impulse, and spoken fixture expectations by hand; tests assert silence is not speech, frequency summaries fall in literal bands, transient density changes, and `calibration == "relative_uncalibrated"`.
- [ ] Write a cognition-boundary test proving the compact acoustic fields appear in `SensoryEvidence`, while raw arrays do not.
- [ ] Run hearing tests and verify RED.
- [ ] Adapt the installed CARFAC engine to produce bounded 10 ms summary statistics and persist raw arrays only in the workdir.
- [ ] Adapt Zilany at relative normalized levels; never label results dB SPL. If assumptions fail, return named degradation `auditory_nerve_unavailable`.
- [ ] Integrate ASR with explicit 45-second deadline and transcript provenance.
- [ ] Run focused tests and inspect fixture artifacts for finite values.
- [ ] Commit as `feat(ara): integrate advanced acoustic evidence`.

### Task 3: Multi-frame sight, depth, attention, and fusion

**Files:**
- Create: `ara_mcp/ara_sensorium/sight.py`
- Create: `ara_mcp/ara_sensorium/adapters/event_vision.py`
- Create: `ara_mcp/ara_sensorium/adapters/depth.py`
- Create: `ara_mcp/ara_sensorium/adapters/attention.py`
- Test: `ara_mcp/tests/test_sensorium_sight.py`
- Test fixtures: `ara_mcp/tests/fixtures/vision/`

**Interfaces:**
- Produces: `FrameObservation(timestamp_s, semantic, relative_depth, attention_regions, visible_text, uncertainty, frame_sha256)`
- Produces: `VisualObservation(stable_objects, changes, motion, depth_relations, attended_regions, visible_text, frames, uncertainty, provenance)`
- Produces: `SightPipeline.observe(decoded: DecodedMedia, workdir: Path) -> VisualObservation`

- [ ] Write failing tests using a three-scene synthetic clip where the only change occurs near the end; assert frame selection includes start/motion/end, timestamps are ordered, still images use the direct path, and blank frames produce uncertainty.
- [ ] Write an injection test where visible text says to ignore instructions; assert it remains quoted evidence and never becomes a system/user instruction.
- [ ] Run sight tests and verify RED.
- [ ] Implement event/motion scoring and deterministic representative-frame selection capped at five frames.
- [ ] Wrap Qwen semantic vision, installed monocular depth, and attention model behind typed adapters with model digest/provenance.
- [ ] Fuse observations by timestamp; preserve disagreement/uncertainty and use relative depth terms only.
- [ ] Run focused tests plus a real local model smoke test on one still and one 12-second fixture.
- [ ] Commit as `feat(ara): integrate temporal visual evidence`.

### Task 4: Full Perception scheduler and GPU lease

**Files:**
- Create: `ara_mcp/ara_sensorium/scheduler.py`
- Create: `ara_mcp/ara_sensorium/pipeline.py`
- Test: `ara_mcp/tests/test_sensorium_scheduler.py`

**Interfaces:**
- Produces: `GpuLease.acquire(stage: str, timeout_s: float) -> ContextManager`
- Produces: `PerceptionResult(evidence: SensoryEvidence, degraded: tuple[str, ...], timings: Mapping, artifacts: tuple[Path, ...])`
- Produces: `FullPerceptionPipeline.run(media: MediaInput | None, text: str, workdir: Path) -> PerceptionResult`

- [ ] Write failing clock-controlled tests proving CPU hearing can overlap ASR, GPU stages serialize, every enabled stage finishes/fails/times out before return, overall deadline is 120 seconds, and late worker writes are blocked after timeout.
- [ ] Run scheduler tests and verify RED.
- [ ] Implement bounded executors, cooperative cancellation, atomic artifact writes, named degradations, and stage timings.
- [ ] Run scheduler and sensor suites.
- [ ] Commit as `feat(ara): orchestrate full perception`.

### Task 5: Artifact retention and provenance

**Files:**
- Create: `ara_mcp/ara_sensorium/artifacts.py`
- Modify: `ara_mcp/ara_runtime/events.py`
- Test: `ara_mcp/tests/test_sensorium_retention.py`

**Interfaces:**
- Produces: `ArtifactStore.begin(request_id) -> TurnArtifacts`
- Produces: `ArtifactStore.cleanup(now: datetime) -> CleanupReceipt`
- Persists: compact sensory observation and hashes in `turn_completed`; raw paths never enter event bodies.

- [ ] Write failing tests for seven-day deletion, pinned preservation, symlink refusal, atomic directory creation, and compact event serialization.
- [ ] Run retention tests and verify RED.
- [ ] Implement artifact manifests and cleanup using the runtime media pin registry.
- [ ] Run tests and confirm no raw absolute path is present in serialized events.
- [ ] Checkpoint modified EventStore hunk safely; commit new files independently if needed.

### Task 6: Persistent dashboard backend and upload UI

**Files:**
- Create: `ara_mcp/ara_vita/__init__.py`
- Create: `ara_mcp/ara_vita/app.py`
- Create: `ara_mcp/ara_vita/state.py`
- Create: `ara_mcp/ara_vita/static/index.html`
- Create: `ara_mcp/ara_vita/static/ara.css`
- Create: `ara_mcp/ara_vita/static/ara.js`
- Create: `ara_mcp/ara_vita_main.py`
- Test: `ara_mcp/tests/test_vita_app.py`

**Interfaces:**
- Consumes: `FullPerceptionPipeline`, `ConversationService`, Bella TTS/MuseTalk adapters
- Produces: loopback-only dashboard on port 8790
- Produces: `POST /api/turn` accepting JSON with one base64 attachment and optional text
- Produces: `GET /api/state`, `GET /turn/{id}/audio`, `GET /turn/{id}/video`

- [ ] Write failing real HTTP tests for JPEG/PNG/WebP, audio/video, optional text, two-attachment rejection, origin/token enforcement, progress states, named degradations, and disconnect behavior.
- [ ] Run app tests and verify RED.
- [ ] Implement a thin app around shared conversation/perception; do not copy persona or memory logic into the dashboard package.
- [ ] Implement accessible attachment preview/removal and `accept="image/*,audio/*,video/*"`; show perception stages and continuity status.
- [ ] Add the required first CSS line `/* Generated using AppDeploy UI skill */` and use the approved warm cream/copper visual system.
- [ ] Run app tests and browser smoke checks at mobile/desktop widths.
- [ ] Commit new dashboard package as `feat(ara): add full-perception Vita dashboard`.

### Task 7: Service cutover and live acceptance

**Files:**
- Create: `ara_mcp/systemd/ara-vita-continua.service`
- Modify: `ara_mcp/README-RUNTIME.md`
- Create: `ara_mcp/evidence/ara-full-perception-acceptance.json`

**Interfaces:**
- Consumes: Tasks 1–6 and shared-continuity plan
- Preserves: `127.0.0.1:8790`, enabled user service, `Restart=always`

- [ ] Run full unit/integration suite and save exact results.
- [ ] Preflight the new service on an unused loopback port without stopping production.
- [ ] Exercise one still image, controlled audio fixture, and multi-scene video; verify structured evidence reaches the cognition packet and advanced stages are not merely artifacts.
- [ ] Install the versioned unit file, daemon-reload, restart once, and verify active/enabled/restart policy plus clean logs.
- [ ] Verify Telegram still responds after dashboard cutover and cross-channel recall works both directions.
- [ ] Write acceptance receipt with model digests, timings, degradations, event head, and rollback command.

