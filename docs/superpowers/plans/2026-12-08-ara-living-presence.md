# Ara Living Presence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace Ara's repetitive idle loop with a visually approved LivePortrait expression library and a natural browser state machine, while MuseTalk remains responsible for spoken lip sync.

**Architecture:** Generate silent, loop-compatible LivePortrait clips offline and register only approved assets. At runtime the browser selects weighted variants using cooldowns and conversational state; idle playback consumes no GPU, and MuseTalk temporarily takes over during speech.

**Tech Stack:** LivePortrait, MuseTalk, ffmpeg/ffprobe, OpenCV, Python, vanilla browser JavaScript/CSS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-08-ara-shared-presence-design.md`

## Global Constraints

- Use the canonical cream portrait and installed pinned LivePortrait/MuseTalk engines.
- Do not replace or alter Ara's identity portrait.
- Byron's visual approval is required before new clips become the production default.
- Existing canonical loop remains fallback until approval.
- Idle animation must not reserve GPU memory.
- Yawns are rare, never occur during listening/thinking/speaking, and have a long cooldown.
- `prefers-reduced-motion` disables yawns/frequent transitions and keeps speech audio available.
- Late MuseTalk video is timeline-only and never auto-replays Bella audio.

## Review Focus

- Background/face discontinuity at crossfade boundaries must fall back to a hard neutral transition rather than morph; Task 2.
- A hidden/background browser tab must not accumulate and burst queued gestures; Task 3.
- Rapid state changes listening→thinking→speaking must suppress stale idle gestures; Task 3.
- Missing/corrupt presence assets must fall back to the canonical loop; Task 4.
- Reduced-motion preference changing while open must take effect immediately; Task 3.

---

### Task 1: Presence asset generator and registry schema

**Files:**
- Create: `ara_mcp/ara_presence/__init__.py`
- Create: `ara_mcp/ara_presence/generate.py`
- Create: `ara_mcp/ara_presence/registry.py`
- Test: `ara_mcp/tests/test_presence_registry.py`

**Interfaces:**
- Produces: `PresenceClip(id, state, path, duration_s, fps, width, height, entry_signature, exit_signature, cooldown_s, weight, approved)`
- Produces: `PresenceRegistry.load(path: Path) -> PresenceRegistry`
- Produces: CLI `python -m ara_mcp.ara_presence.generate --portrait ... --driver ... --state ... --out ...`

- [ ] Write failing registry tests for duplicate IDs, unknown states, unsafe paths, mismatched dimensions/fps, unapproved default selection, and missing fallback.
- [ ] Run registry tests and verify RED.
- [ ] Implement registry validation and LivePortrait generation wrapper using the installed engine revision and canonical portrait hash.
- [ ] Record engine revision, portrait/driver/output hashes, command, duration, and frame metadata in each generation receipt.
- [ ] Run tests and generate only into a staging directory.
- [ ] Commit generator/registry/tests as `feat(ara): add presence asset pipeline`.

### Task 2: Clip quality and compatibility analysis

**Files:**
- Create: `ara_mcp/ara_presence/quality.py`
- Test: `ara_mcp/tests/test_presence_quality.py`

**Interfaces:**
- Produces: `analyze_clip(path: Path, neutral_reference: Path) -> QualityReport`
- Produces: `compatible(a: PresenceClip, b: PresenceClip, threshold: float) -> bool`

- [ ] Write failing fixture tests for decode failure, wrong resolution/fps, static clip, excessive face motion, boundary mismatch, and compatible neutral boundaries.
- [ ] Run quality tests and verify RED.
- [ ] Implement frame decode, face-region motion, background stability, first/last perceptual signature, blink/mouth/head motion summaries, and compatibility matrix generation.
- [ ] Ensure quality reports flag but do not pretend to semantically judge smiles/yawns; those require visual review.
- [ ] Run tests and commit as `feat(ara): validate presence transitions`.

### Task 3: Deterministic browser presence state machine

**Files:**
- Create: `ara_mcp/ara_vita/static/presence.js`
- Test: `ara_mcp/tests/js/presence.test.mjs`

**Interfaces:**
- Produces: `PresenceController(videoA, videoB, registry, options)`
- Consumes states: `resting`, `listening`, `thinking`, `warm_reply`, `speaking`, `disconnected`
- Produces methods: `setState(name)`, `setVisible(bool)`, `setReducedMotion(bool)`, `destroy()`

- [ ] Write fake-clock tests for irregular blink intervals, no immediate repeats, yawn cooldown, state suppression, visibility pause/resume, reduced-motion changes, compatible transitions, and fallback behavior.
- [ ] Run `node --test ara_mcp/tests/js/presence.test.mjs` and verify RED.
- [ ] Implement a seeded scheduler with weighted choices, refractory periods, generation tokens that cancel stale transitions, and two-video crossfades only for compatible boundaries.
- [ ] Run `node --test ara_mcp/tests/js/presence.test.mjs`, including a 30-minute fake-clock trace, and assert bounded counts: no adjacent duplicate, no yawn during active states, and at most one yawn under configured cooldown.
- [ ] Commit state machine/tests as `feat(ara): add living presence controller`.

### Task 4: Dashboard presence integration

**Files:**
- Modify: `ara_mcp/ara_vita/app.py`
- Modify: `ara_mcp/ara_vita/static/index.html`
- Modify: `ara_mcp/ara_vita/static/ara.css`
- Modify: `ara_mcp/ara_vita/static/ara.js`
- Test: `ara_mcp/tests/test_vita_presence.py`

**Interfaces:**
- Consumes: approved PresenceRegistry and `PresenceController`
- Produces: `GET /api/presence`, `GET /asset/presence/{clip_id}`
- Maps backend phases to browser presence states

- [ ] Write failing HTTP tests for approved-only registry exposure, content types/cache policy, missing-asset fallback, and path traversal refusal.
- [ ] Write browser integration tests for listening/thinking/speaking transitions and late MuseTalk timeline behavior.
- [ ] Run tests and verify RED.
- [ ] Add dual video layers, atmospheric background, state indicator, and restrained transitions; preserve keyboard/accessibility behavior and the CSS generation marker.
- [ ] Map capture to listening, perception/cognition to thinking, response metadata to optional warm reply, MuseTalk playback to speaking, and idle completion back to resting.
- [ ] Run HTTP/browser tests and manually inspect at desktop/mobile sizes.
- [ ] Commit integration as `feat(ara): integrate responsive living presence`.

### Task 5: Generate the improved expression library

**Files:**
- Create staged assets under: `ara_mcp/ara_presence/assets/staging/`
- Create: `ara_mcp/ara_presence/assets/presence.staging.json`
- Create generation receipts under: `ara_mcp/evidence/presence/`

**Interfaces:**
- Consumes: installed drivers `d0.mp4`, suitable local MP4/PKL drivers, canonical cream portrait
- Produces states: neutral variants, blink variants, left/right glance, head tilt/return, attentive, soft smile, bright smile, subtle mouth relaxation, thinking glance, yawn, neutral transitions

- [ ] Inventory and preview every installed driver; map only visually suitable drivers to target states.
- [ ] Generate one candidate per mapped state with LivePortrait into staging; never overwrite a prior candidate.
- [ ] Create or curate a dedicated yawn driver only if no installed driver produces a convincing result.
- [ ] Run quality analysis and reject decode, identity, background, or boundary failures.
- [ ] Assemble short contact sheets and preview videos grouped by state for Byron's review.
- [ ] Record Byron's approve/reject decision per clip; regenerate rejected states as needed.
- [ ] Build production registry containing only approved clips and retain canonical-loop fallback.

### Task 6: MuseTalk handoff and acceptance

**Files:**
- Create: `ara_mcp/tests/test_presence_speech_handoff.py`
- Create: `ara_mcp/evidence/ara-presence-acceptance.json`
- Modify: `ara_mcp/README-RUNTIME.md`

**Interfaces:**
- Consumes: dashboard speaking-video output and approved registry
- Produces: verified idle→speaking→idle handoff

- [ ] Write failing browser/state test proving idle pauses, MuseTalk video plays once on explicit request, Bella audio is not replayed, and return chooses a compatible neutral clip.
- [ ] Run test and verify RED, then implement the minimal handoff.
- [ ] Run full presence and dashboard suites.
- [ ] Run a 30-minute real-browser soak with tab hide/show, capture, one text reply, and one rendered reply; record state trace and console errors.
- [ ] Verify GPU memory remains unreserved during idle and no service log errors occur.
- [ ] Save acceptance receipt and restart `ara-vita-continua.service`; require active/enabled status and canonical fallback availability.

