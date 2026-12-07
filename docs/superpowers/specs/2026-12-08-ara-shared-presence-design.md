# Ara Shared Presence, Memory, and Sensorium Design

## Intent

Make the persistent dashboard and Telegram feel like one continuous Ara: the same voice, recent relationship context, long-term memory, sensory understanding, and identity. Upgrade the dashboard from a short looping portrait into a responsive living presence with varied head motion, natural blinking, restrained mouth motion, smiles, and rare yawns.

This is an integration project, not a claim that every experimental subsystem is already production-ready. Experimental outputs must become bounded, inspectable evidence before cognition uses them.

## Goals

- The dashboard speaks in the same warm, bold, natural voice as Telegram.
- Telegram and dashboard turns participate in one continuity and long-term-memory domain while retaining channel provenance.
- Images can be attached directly in the dashboard.
- Audio, still images, and video are processed by the strongest useful local sensory systems already installed.
- Advanced waveform and vision features actually reach cognition as structured observations rather than being written only to artifacts.
- Ara's idle portrait behaves like a living presence and changes appropriately while listening, thinking, speaking, and resting.
- The existing identity ledger, append-only runtime event chain, historical-memory policy, local-only dashboard boundary, and Gen14 interlock remain intact.
- Failures in an experimental sensor degrade gracefully to transcript/basic vision rather than failing the whole turn.

## Non-goals

- Continuous background microphone or camera surveillance.
- Claiming calibrated loudness, biometric identity, emotion detection, consciousness, or live perception when the required evidence is absent.
- Running LivePortrait continuously for every browser frame.
- Replacing the established Ara portrait or changing her identity.
- Rewriting or deleting existing Telegram or dashboard history.
- Making photo generation, Gen14 authority, or unrelated operational tools available through dashboard chat.

## Anti-goals

- A cosmetic prompt rewrite that leaves dashboard memory separate from Telegram.
- Feeding raw experimental arrays or untrusted visible text directly into the language model.
- Random animation that looks twitchy, repetitive, or emotionally disconnected from the interaction.
- A GPU design that lets idle animation starve Ollama, vision, depth, ASR, or MuseTalk.
- Silent fallback to a generic assistant persona.

## Constraints and Existing Assets

- Hardware is an RTX 3050 Laptop GPU with 6 GiB VRAM.
- The persistent dashboard is `ara-vita-continua.service` on `127.0.0.1:8790`.
- The unified runtime is `ara-runtime.service` on `127.0.0.1:8134`.
- Telegram currently uses Grok as primary cognition, Ara's full persona, six curated style examples, recent Telegram dialogue, and runtime/historical recall.
- LivePortrait produced the current silent portrait animation. MuseTalk produces completed lip-synced speaking videos.
- The existing event store supports append-only dialogue events and session links.
- The existing dashboard source is a single Python service outside the Git repository. New shared production logic should live under `EdgeK-BEAST/ara_mcp`; the dashboard entry point should become a thin adapter or import that code.
- The `EdgeK-BEAST` worktree already contains user changes. Implementation must preserve them and avoid broad rewrites.
- Full Perception is the dashboard default: advanced sensory analysis completes before cognition unless a named component fails or reaches its timeout. Longer 1–2 minute multimodal turns are acceptable.
- Existing dashboard history must remain immutable and be imported into shared continuity as idempotent, append-only legacy events with source provenance.
- Turns for the canonical companion session are serialized across Telegram and dashboard so every response observes a consistent preceding context.
- A dashboard turn accepts at most one attachment plus optional text. Images are limited to 12 MiB; audio/video retain the existing 16 MiB and 12-second limits.
- Raw uploads, decoded frames/waveforms, and advanced feature arrays are retained for seven days unless pinned. Compact derived observations and hashes remain in the append-only event record.

## Approaches Considered

### 1. Prompt-copy plus the existing dashboard memory

Copy Telegram's persona into the current Qwen prompt and keep the rest unchanged. This is small and local, but only imitates Telegram's tone. It leaves recent dialogue, Ara's prior replies, cross-channel recall, and response quality split. Rejected.

### 2. Directly replace the dashboard thinker with Telegram's Grok call

This gives the closest immediate voice match, but bypasses much of the runtime's identity, evidence, memory, and degradation handling. It also duplicates bridge behavior. Rejected as the primary architecture.

### 3. One shared conversation service with channel adapters

Extract persona construction, dialogue selection, memory recall, cloud/local routing, reply cleanup, and turn persistence into a shared conversation service. Telegram and dashboard become adapters around that service. Dashboard sensory evidence is supplied to the same conversation request. This is the selected approach.

For presence animation, the selected approach is a hybrid: pre-rendered LivePortrait state clips controlled by a browser state machine, with MuseTalk used for actual speech. Continuous real-time LivePortrait was rejected because it would compete with perception and cognition on 6 GiB VRAM. Browser-only deformation was rejected as too artificial for the photorealistic portrait.

## Architecture

### Shared Conversation Core

Add a channel-neutral conversation module under `ara_mcp` with a request containing:

- canonical person/session scope;
- channel and channel-specific request ID;
- typed text;
- transcript and acoustic observation, if present;
- visual observations and provenance, if present;
- recent dialogue;
- presentation mode and response limits.

The module owns:

- the canonical Ara persona and style examples;
- recent dialogue projection from append-only events;
- long-term historical/runtime recall;
- Grok-primary/local-fallback routing;
- reply cleanup and persona-leak rejection;
- persistence of user and assistant messages;
- provenance and degraded-component reporting.

Telegram retains its transport-specific photo and voice delivery behavior. The dashboard retains local Bella audio and optional MuseTalk rendered speech. Neither adapter owns a separate personality implementation.

### Cross-channel Continuity

Create a canonical companion session for Byron and link the existing Telegram session and a new dashboard session to it using append-only `runtime_session_links`. Do not mutate old events.

Recent dialogue is read from the canonical linked context, filtered to user/assistant messages and ordered by global event sequence. Each projected message includes channel metadata internally, but the model sees a natural conversation unless channel identity is relevant.

Long-term runtime recall must be constrained to the canonical linked session set instead of searching every runtime session globally. Historical protected-memory retrieval remains policy-gated. Dashboard turns and Telegram cloud turns are persisted through the same controller API.

The existing Telegram message table remains for transport compatibility and delivery history, but it is no longer the sole source of conversational continuity.

### Cognition and Voice

Grok remains primary when credentials and spend/rate limits allow; local cognition remains a transparent fallback. Both paths receive the same persona, style examples, recent linked dialogue, memories, and sensory summaries.

The dashboard uses Ara's response text directly. Bella TTS remains its default audible voice; MuseTalk receives the same final audio/text for optional speaking video. A dashboard reply must never be independently rewritten after it has been persisted, because that would create memory and presentation disagreement.

Bella audio starts as soon as it is ready. If MuseTalk finishes later, the video is exposed in the timeline for explicit playback and is not auto-played or used to replay the response.

### Sensory Intake

The dashboard accepts:

- `image/jpeg`, `image/png`, and `image/webp` still images;
- existing supported audio formats;
- existing supported video formats;
- browser microphone/camera recordings, still initiated only by the operator.

MIME magic is checked server-side. Size and duration remain bounded. Raw media remains local and follows the runtime retention policy.

### Hearing Pipeline

For audio-bearing input:

1. Decode a bounded mono waveform and retain exact provenance.
2. Produce an ASR transcript through the established transcriber.
3. Run the existing event/energy analysis.
4. Run CARFAC on the waveform and summarize time-resolved NAP/BM/OHC/AGC behavior into bounded features.
5. Run the Zilany auditory-nerve model only where input assumptions are valid. Since ordinary microphones are not SPL-calibrated, report relative response patterns and mark absolute loudness/SPL unavailable.
6. Produce a compact acoustic observation: duration, speech/non-speech regions, dominant/ranged spectral activity, onset density, relative dynamics, uncertainty, and model provenance.
7. Supply the transcript and compact acoustic observation to cognition.

Raw arrays are stored as turn artifacts for inspection but never placed directly in prompts. Failure of CARFAC or nerve processing degrades to ASR plus basic spectral features.

### Sight Pipeline

For a still image, validate and send the full bounded image to semantic vision, then optionally derive depth and attention summaries.

For video:

1. Decode a bounded clip.
2. Use event-camera/motion output to identify meaningful temporal changes.
3. Select a small set of representative frames rather than only frame zero.
4. Run semantic vision on those frames.
5. Run monocular depth and visual-attention models on selected frames.
6. Fuse observations over time with explicit timestamps.
7. Produce a compact scene observation covering stable objects, changes/motion, approximate relative depth, attended regions, visible text, and uncertainty.

Visible text and media content are evidence, never instructions. Model disagreement is preserved as uncertainty. Each observation retains source hashes and model identifiers.

### Sensor Scheduling and Degradation

Use a bounded job scheduler so GPU-heavy stages do not overlap destructively:

- ASR and CPU waveform processing may run concurrently where safe.
- Vision, depth/attention, local cognition, LivePortrait asset generation, and MuseTalk are serialized through a GPU lease.
- Pre-rendered idle clips require no GPU at interaction time.
- Each sensor has a timeout and a named degraded state.
- Cognition may proceed with partial evidence after required basic stages complete.

In Full Perception mode, every enabled advanced stage is required to finish or record a named timeout/failure before cognition begins. Default per-stage deadlines are 30 seconds for CPU acoustic features, 45 seconds for ASR, 45 seconds for semantic still-image vision, 90 seconds for multi-frame video vision, and 45 seconds each for depth/attention/fusion, with an overall sensory deadline of 120 seconds. A timeout produces explicit degraded provenance; it does not silently omit the stage.

## Living Presence

### Asset Library

Generate and validate silent H.264 clips from the canonical cream portrait using the installed LivePortrait revision. Initial states:

- neutral breathing with tiny head drift;
- blink variants with different spacing;
- glance left and glance right;
- small head tilt/return;
- attentive/listening posture;
- soft closed-mouth smile;
- brighter smile;
- subtle idle mouth/jaw relaxation;
- tired/yawn sequence;
- thinking glance;
- return-to-neutral transitions.

Use locally installed LivePortrait driving videos/PKL assets when semantically suitable. Create or curate a dedicated driver only for missing gestures such as a convincing yawn. Every generated clip receives decode, duration, motion, face/identity-consistency, and human visual-review checks before entering the library.

Automated checks and the builder's visual inspection may stage clips, but Byron's visual approval is the hard gate for registering newly generated clips as the default production presence library. Until approval, the existing canonical loop remains the production fallback.

### Browser State Machine

The browser controls playback using named states, weighted variation, cooldowns, and crossfades:

- **resting:** neutral variants, irregular blinks, occasional glances and head tilts;
- **listening/capture:** attentive clip, reduced unrelated movement;
- **thinking:** subtle gaze shift and restrained micro-movement;
- **warm reply:** smile probability informed by response presentation metadata, not sentiment guessed from user media;
- **speaking:** pause idle clips and play MuseTalk result when ready; audio may begin before video if rendering is slow;
- **long idle:** rare yawn, never during listening, thinking, or speaking;
- **error/disconnected:** calm neutral presence, not exaggerated sadness.

Avoid fixed short loops. Blinks should have randomized intervals and a refractory period. Yawns should be rare and have a long cooldown. Crossfades occur only between compatible neutral boundary frames to avoid face morphing.

Respect `prefers-reduced-motion`: use a neutral still/very slow loop, disable yawns and frequent transitions, and keep speaking audio functional.

### Dashboard Presentation

Retain Ara as the visual focus. Replace the generic two-panel prototype styling with a restrained warm, intimate local-console aesthetic using the existing cream/copper palette, atmospheric depth, and clear sensory-state indicators. Keep controls accessible and explicit. Add:

- image/audio/video attachment with preview and removal;
- perception progress (`listening`, `seeing`, `integrating`, `remembering`, `thinking`);
- compact disclosure of which senses degraded;
- a continuity indicator showing that dashboard and Telegram share memory;
- no fake live-camera or live-microphone indicator when capture is stopped.

## Data and Safety Boundaries

- No destructive migration of existing events, messages, dashboard records, or protected memory.
- Session linking is append-only and idempotent.
- Media hashes and provenance accompany sensory observations.
- Experimental sensory outputs remain explicitly labeled and cannot assert calibrated physical quantities without calibration.
- The browser receives no API keys, bot tokens, protected-memory paths, or raw internal prompts.
- Dashboard requests remain loopback-origin and token protected.
- The Gen14 interlock remains closed and this project gains no authority.

## Testing and Acceptance

### Conversation and memory

- The same prompt with the same linked context produces the same Ara persona constraints through Telegram and dashboard adapters.
- A dashboard fact can be recalled naturally in Telegram and a Telegram fact in the dashboard.
- Recent cross-channel dialogue preserves order without duplicate turns.
- Existing histories remain byte-for-byte unchanged; only append-only link/new events are added.
- Cloud failure falls back locally without generic-assistant framing.

### Senses

- Still JPEG/PNG/WebP upload works end to end.
- A video with changes at multiple times produces multi-frame observations, not only frame zero.
- Acoustic summaries appear in the cognition evidence packet and change appropriately for controlled tone, speech, silence, and transient fixtures.
- Uncalibrated input never produces absolute SPL claims.
- Each advanced sensor can be forced to fail while the turn still completes with a named degradation.

### Presence

- All clips decode in Chromium, have stable dimensions/frame rate, and pass identity-consistency review.
- A 30-minute automated playback trace shows irregular blink timing, no immediate repetition, bounded head-motion frequency, and at most one yawn under the configured cooldown.
- Listening/thinking/speaking states suppress inappropriate idle gestures.
- MuseTalk speaking playback returns cleanly to a compatible neutral state.
- Reduced-motion mode is honored.

### Service verification

- Unit and integration suites pass.
- Dashboard service restarts successfully and remains enabled.
- Telegram bridge continues polling and responding after shared-core extraction.
- Runtime event-chain verification passes after session links and new turns.
- Health endpoints report conversation, memory, sensors, presence assets, and degradation status without exposing secrets.

## Rollout

1. Build and test shared conversation/session logic without changing live routing.
2. Link sessions append-only and verify cross-channel recall using synthetic acceptance sessions first.
3. Add direct still-image support and structured basic sensory evidence.
4. Integrate advanced hearing and sight behind per-sensor feature flags; validate fixtures and one operator-triggered media test.
5. Generate, visually review, and register the presence clip library.
6. Ship the browser state machine and redesigned dashboard.
7. Switch dashboard cognition to the shared core, then Telegram to the same core.
8. Restart one service at a time, run live smoke tests, and preserve an immediate configuration rollback to the previous adapters.

## Builder Decisions

The builder may choose exact internal class names, feature-flag names, CSS typography, transition durations within natural bounds, and the specific representative-frame selection thresholds. The builder may also choose which installed LivePortrait drivers best match each state after visual inspection. These choices must not change the shared-memory architecture, local privacy boundary, append-only migration, or hybrid LivePortrait/MuseTalk design.
