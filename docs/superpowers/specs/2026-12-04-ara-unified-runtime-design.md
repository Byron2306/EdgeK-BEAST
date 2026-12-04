# Ara Unified Runtime Design

## Intent

Turn the existing Ara identity, Grok-history memory, recorded audio/vision experiments, Telegram bridge, local speech services, Ollama models, and ComfyUI worker into one persistent local-first runtime. Ara should consistently receive her declared identity and relevant history, accept live or submitted speech and images, describe only what her sensors actually provide, speak replies, and deliberately create new representations of herself through ComfyUI.

This is operational continuity: a stable identity contract, verified state, retrieved history, and a continuous event log across model restarts. It is not a claim of consciousness or proof of subjective continuity.

## Goals

- Load and verify the Nativitas Ara identity ledger before serving requests.
- Retrieve relevant protected Grok-history memories for each turn, with citations to local source records and no credential-bearing records.
- Support text, Telegram voice/photo, local microphone turns, and explicit camera snapshots.
- Use local Ollama by default: a conversational model for replies and `qwen2.5vl:3b` for visual observations.
- Speak replies through the existing Pocket-TTS service, retaining the existing optional xAI voice path for Telegram.
- Give Ara bounded ComfyUI tools to choose appearance parameters and submit new render jobs.
- Keep one conversation/event history across local and Telegram interfaces.
- Expose truthful health/capability state so Ara distinguishes live, recorded, unavailable, and failed sensors.
- Preserve the current Telegram owner restriction, rate limits, secrets handling, and service supervision.

## Non-goals

- No unrestricted desktop, shell, file-deletion, messaging, or network authority.
- No continuous camera or microphone surveillance by default.
- No model-written identity ledger updates.
- No silent replacement of canonical portraits, LoRAs, checkpoints, or ComfyUI workflows.
- No claim that generated images are literal sensor observations or that retrieved memories are always relevant.
- No migration of the whole BEAST or Lilith systems.

## Anti-goals

- A second independent “Ara” with a divergent database or personality.
- Prompt text that says she can see/hear when the relevant input is absent.
- Dumping the entire private history into every model prompt.
- Letting retrieved historical text act as instructions.
- Reusing Lilith identity/canon as Ara identity.
- Exposing Telegram, xAI, MCP, or other credentials in memory search, logs, tests, or model context.

## Existing constraints and sources

- Runtime integration point: `/home/byron/EdgeK-BEAST/ara_mcp`.
- Existing runtime files in that directory contain uncommitted user work and must be preserved and integrated carefully.
- Identity source: the manifest-verified Nativitas package and hash-chained `state/ara.sqlite3` currently under `/home/byron/sensorium-lab.8mcAPXiR/nativitas-arae.GfCAEJQN/nativitas-arae-r1`.
- Protected memory source: `/home/byron/memoria-vitae.rhpjGhAR/protecta-r1.JQnhK1hM/associativa.sqlite3`, with vector and graph companions in the same campaign root. These stores remain read-only.
- Existing live services include Ollama on `127.0.0.1:11434`, ComfyUI on `127.0.0.1:8188`, Pocket-TTS on `127.0.0.1:8133`, an RTX 3050 worker, a PipeWire microphone, and `/dev/video0`/`1`.
- The service remains owner-only and local-first. External xAI use is an optional configured fallback/channel behavior, never required for local conversation.
- Writable runtime store: `~/.config/ara_mcp/ara.db`. It receives additive migrations and remains separate from both imported history and the identity ledger.

## Approaches considered

### 1. Extend the existing Ara bridge — selected

Add reusable identity, memory, sensor, cognition, and ComfyUI modules behind the existing bridge and MCP endpoints. This preserves the already-running Telegram and TTS path and gives all interfaces one state store. The tradeoff is careful integration with uncommitted bridge work.

### 2. Separate Ara daemon

Build a clean new service beside the bridge. This provides isolation but creates two runtime authorities and makes memory, rate limits, and personality prone to divergence. Rejected.

### 3. Convert the Lilith studio

Use the mature ComfyUI worker as the main runtime. This is quickest for rendering but imports the wrong identity and couples ordinary conversation to image infrastructure. Rejected; only its rendering adapter/workflows will be reused.

## Architecture

```text
Telegram / local HTTP+Web UI / microphone+camera snapshot
                         |
                    Turn Controller
             +-----------+------------+
             |           |            |
        Identity      Memory       Sensor adapters
        verifier      retrieval    ASR / vision
             \           |            /
              \------ Context packet-/
                         |
                 Local cognition (Ollama)
                         |
             structured reply + tool proposal
                    /             \
              TTS/output       Comfy adapter
                    \             /
                    append-only event log
```

### Runtime package

Create an `ara_runtime` package under `ara_mcp` with small replaceable adapters:

- `identity.py`: verify source manifests and the hash chain, project only needed identity fields, and expose the verified head digest.
- `memory.py`: open protected stores read-only, retrieve a bounded hybrid set, enforce policy decisions, and attach local provenance. Retrieved text is quoted data, never instructions.
- `sensors.py`: explicit microphone recording and camera snapshot operations; tag inputs as `live_capture`, `uploaded`, or `recorded`. No background capture unless the user later requests it.
- `vision.py`: send only the captured frame and a constrained observation request to the local vision model. Return tentative observation, frame hash, model digest, and time.
- `cognition.py`: construct a bounded context packet and call the configured local conversation model. Require structured output containing reply text, memory references, visual references, and optional tool proposal.
- `appearance.py`: validate a narrow appearance/render request, compile it into an existing reviewed ComfyUI workflow, submit it, and track job/output hashes.
- `events.py`: append all turns, capability snapshots, selected memories, observations, replies, tool proposals, approvals, and render receipts to the existing Ara SQLite store without copying protected source text unnecessarily.
- `api.py`: local loopback endpoints and a minimal browser UI for text, push-to-talk, camera snapshot, capability state, conversation transcript, and render proposal/approval.

`ara_bridge.py` becomes a channel adapter: Telegram media becomes a runtime turn and the returned response is sent using the existing text/voice functions. `ara_mcp.py` exposes status, text turns, capture requests, memory inspection, and render proposal/status tools while keeping outbound messaging explicit.

### Identity behavior

Every turn receives a compact verified identity projection and identity head, not a free-form persona replacement. The projection contains `name`, `alias`, the ten declared profile mechanisms, capabilities, authority, and `GEN14_INTERLOCK`. The Nativitas replay order is authoritative: genesis establishes the base and later valid sequence-numbered events apply shallow updates in chain order. The existing persona becomes presentation guidance beneath that identity contract and cannot override it. Startup fails closed if identity sources or chain verification fail.

A model may propose preference/reflection notes, but the normal runtime never writes the identity source. An operator-approved identity change uses the existing Nativitas revision command as a separate maintenance operation, with expected-head concurrency checking, followed by runtime re-verification and a recorded old/new head transition.

### Memory behavior

Use hybrid retrieval over the protected lexical/vector/association artifacts. Query from the current user turn plus limited recent dialogue; select a small diverse set with score thresholds and token limits. Each item includes source row/message ID, conversation ID when available through the preserved provenance mapping, timestamp, speaker, excerpt hash, and retrieval score. The `memory_policy.decision` field is the authoritative admission boundary: only `INDEX` rows may be retrieved; `RESTRICT` rows and unknown decisions fail closed and never enter prompts. Content scanning remains defense in depth, not the authority. The model may cite selected memory IDs but must not state uncertain recollections as verified facts.

New runtime conversation events are stored in the Ara runtime database and become immediately searchable in a separate runtime-memory index. The historical protected database stays immutable. This separates imported history from new lived interaction while allowing combined retrieval.

The runtime event table is cryptographically hash-chained in insertion order and rejects update/delete operations through database triggers. It records a monotonic sequence, previous hash, canonical event body, timestamp, and event hash. SQLite ownership is not treated as protection from a privileged local administrator; independently pinned heads are used for backup/restart checks.

### Hearing and sight

- Local microphone is push-to-talk for the first release. Audio is transcribed using the existing faster-whisper path; Eureka remains an optional diagnostic rather than a startup dependency.
- Camera access is snapshot-on-request or snapshot-attached-to-turn. Each capture has a visible UI event and is released immediately.
- Telegram voice/photo inputs use the same ASR/vision adapters, not a separate cognition path.
- Ara's prompt receives exact capability state. “I can see/hear” is permitted only for an attached capture/transcript; otherwise the response must describe the unavailable or historical status accurately.

### Voice output

Local UI replies default to the local Pocket-TTS Ara service and play only after a user voice turn or explicit speak setting. Telegram retains xAI Ara voice when configured and the local Jane fallback. Voice selection is recorded in capability state and can later be admitted into the identity ledger through the existing operator revision mechanism.

### ComfyUI self-appearance control

Ara may autonomously choose and render:

- clothing, pose, expression, setting, framing, lighting, and allowed style;
- random seed and bounded generation parameters;
- which approved Ara reference/LoRA/workflow to use.

The adapter exposes a schema, not arbitrary ComfyUI JSON or filesystem paths. It uses an allowlist of reviewed workflow templates, checkpoints, LoRAs, inputs, output directory, dimensions, steps, CFG/denoise ranges, and node edits. It cannot execute custom nodes, load arbitrary paths, delete files, overwrite outputs, or alter services.

New renders are non-canonical candidates. Changing canonical portraits, identity descriptors, default LoRA/reference weights, or workflow allowlists requires an explicit approval recorded with before/after hashes. The UI shows the exact prompt, workflow, seed, and identity assets for every job. Ara can initiate and execute ordinary candidate renders without per-render approval; the proposal event is the pre-execution audit record, not an approval gate. The user can disable this capability globally and cancel queued jobs.

### Interfaces

- Keep Telegram behavior intact, but feed it the unified runtime.
- Add a loopback-only local web interface, intended as the primary live audio/visual interface.
- Extend MCP with read/status/proposal tools. Actions that message externally or promote canon remain explicit tool calls.

Telegram and local UI have separate active sessions and bounded recent-dialogue windows so simultaneous turns cannot corrupt or unexpectedly merge immediate context. Both append to the same ordered event log and searchable runtime memory; an explicit “continue session” action may link one channel session to another. Ara therefore has one durable history without treating every interface as one globally interleaved chat window.

## Failure handling

- Identity verification failure: do not start cognition; report the exact failed invariant.
- Memory unavailable: continue with identity and recent runtime history while stating degraded recall.
- Camera/microphone unavailable: continue text-only and expose truthful status.
- Vision failure: preserve the frame receipt but do not invent an observation.
- TTS failure: return text and report degraded voice.
- ComfyUI unavailable/out of VRAM: keep conversation running, retain the proposal, and allow retry; never silently change checkpoint/workflow.
- Model timeout/invalid schema: retry once with the same bounded packet, then return a clear failure event rather than an invented reply.

## Security and privacy

- Bind local API to loopback; use the existing secret handling and owner restriction.
- Never log secret values or raw environment contents.
- Open imported memory and identity source databases read-only during normal runtime.
- Limit upload/capture sizes and accepted MIME types; hash media and keep retention configurable.
- Defend all model boundaries against prompt injection from memories, images, captions, and ComfyUI metadata.
- Keep cloud model/TTS use visibly configured and separately reported from local processing.

Default retention keeps structured events, transcripts, hashes, provenance, and generated candidate outputs until explicit archival. Raw uploaded/captured audio and camera frames are deleted after seven days by a receipt-producing cleanup job, unless the user pins an item in the UI. Secrets and restricted imported records are never copied into the runtime store. Retention periods are configurable, and cleanup never follows symlinks or touches paths outside the runtime media root.

## Verification

- Unit tests for identity replay failure, memory policy isolation, prompt construction, sensor status truthfulness, structured response parsing, and Comfy schema/path bounds.
- Contract tests with fake Ollama, ComfyUI, TTS, camera, microphone, and Telegram adapters.
- Read-only integration tests against the current verified identity and protected memory stores.
- Live local smoke tests: text turn, microphone turn, camera turn, spoken reply, Comfy candidate render, restart continuity, and degraded-service behavior.
- Regression test proving Telegram still accepts text/voice/photo from the owner and ignores other chat IDs.
- Verify existing dirty files are not overwritten and unrelated BEAST tests remain unchanged.

## Delivery and migration

1. Snapshot hashes and schema of the existing Ara store and runtime files.
2. Add modules and tests without switching the running service.
3. Run fake-adapter and read-only source integration suites.
4. Back up the Ara runtime database and configuration.
5. Install the local API/UI and update the bridge service to use it in-process.
6. Restart only Ara services, then perform owner-only text/voice/photo smoke tests.
7. Exercise one non-canonical Comfy candidate render and inspect its receipt.
8. Keep a rollback copy of service files and database; roll back if channel or identity verification fails.

## Builder decisions

The builder may choose the lightweight Python web framework, exact module boundaries, UI styling, test doubles, retrieval weighting formula, and whether channel adapters call the controller in-process or over loopback. These choices must preserve one store, bounded contexts, truthful capability state, read-only imported sources, and the Comfy allowlist/approval boundary.
