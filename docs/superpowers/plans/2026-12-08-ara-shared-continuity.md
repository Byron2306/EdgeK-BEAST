# Ara Shared Continuity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Telegram and the persistent dashboard use one Ara persona, linked recent dialogue, and scoped long-term memory without rewriting existing history.

**Architecture:** Add canonical session scopes and linked-dialogue queries to the append-only runtime, then extract Telegram's persona/cloud-local routing into a transport-neutral conversation service. Telegram and dashboard adapters supply channel data but share cognition and persistence.

**Tech Stack:** Python 3.13, SQLite/FTS5, Starlette runtime API, requests, pytest.

**Spec:** `docs/superpowers/specs/2026-12-08-ara-shared-presence-design.md`

## Global Constraints

- Preserve the identity ledger, protected-memory policy, append-only event chain, loopback boundary, and `GEN14_INTERLOCK=KEEP_CLOSED`.
- Never update or delete old Telegram, runtime, or dashboard events.
- Serialize all turns in canonical scope `companion:byron`.
- Link existing `telegram:7741224318` and new `dashboard:byron` sessions append-only and idempotently.
- Import legacy dashboard turns idempotently with source `vita-r4-legacy`; retain their original IDs, timestamps, and hashes as provenance.
- Grok remains primary and local cognition remains transparent fallback.
- Do not expose keys, tokens, prompt text, or protected-memory paths to the browser.
- The worktree is already dirty. Never stage or commit pre-existing user changes; inspect the exact staged diff before every commit and leave an overlapping dirty file uncommitted if hunk ownership cannot be isolated safely.

## Review Focus

- A request retried with the same channel request ID must create one logical turn, not duplicate memories; covered in Task 2.
- Simultaneous dashboard and Telegram requests must observe deterministic order; covered in Task 3.
- Linked recall must not leak acceptance/test sessions into Byron's companion scope; covered in Task 1.
- A malformed style-example file must degrade to no examples without losing persona; covered in Task 3.
- Cloud failure after the user event is appended must not append a second user event on local fallback; covered in Task 3.

---

### Task 1: Canonical linked-session queries

**Files:**
- Modify: `ara_mcp/ara_runtime/events.py`
- Modify: `ara_mcp/ara_runtime/memory.py`
- Test: `ara_mcp/tests/test_continuity_scope.py`

**Interfaces:**
- Produces: `EventStore.linked_sessions(target: str) -> tuple[str, ...]`
- Produces: `EventStore.dialogue_context(target: str, limit: int) -> list[EventRecord]`
- Changes: `EventStore.search_runtime(query: str, limit: int, session_ids: tuple[str, ...] | None = None) -> list[RuntimeMemoryHit]`
- Changes: `MemoryService.retrieve(query: str, session_id: str, limit: int = 6, scope_session: str | None = None) -> MemoryContext`

- [ ] **Step 1: Write failing scope tests**

Create real temporary SQLite stores and assert: linked Telegram/dashboard dialogue is globally sequence ordered; an unrelated `local:acceptance` message is excluded; linking the same pair twice returns the original link without adding an event; scoped FTS returns only linked sessions.

- [ ] **Step 2: Run the focused tests and verify RED**

Run: `pytest -q ara_mcp/tests/test_continuity_scope.py`

Expected: failures for missing linked-session and scoped-search interfaces.

- [ ] **Step 3: Implement linked scopes and idempotent linking**

Use recursive traversal of `runtime_session_links` in Python with a visited set, include the target itself, and preserve event sequence order. Change `link_sessions` to return the existing link event when the pair already exists. Apply session predicates to FTS SQL when `session_ids` is supplied.

- [ ] **Step 4: Run focused and runtime tests**

Run: `pytest -q ara_mcp/tests/test_continuity_scope.py`

Expected: all pass with no chain-integrity warning.

- [ ] **Step 5: Checkpoint safely**

Stage only new test files and owned hunks after `git diff -- ara_mcp/ara_runtime/events.py ara_mcp/ara_runtime/memory.py`; commit as `feat(ara): add scoped linked continuity` only if the staged diff excludes pre-existing changes.

### Task 2: Idempotent legacy dashboard import

**Files:**
- Create: `ara_mcp/ara_continuity_import.py`
- Test: `ara_mcp/tests/test_continuity_import.py`

**Interfaces:**
- Consumes: `EventStore`, canonical target `companion:byron`
- Produces: `LegacyTurn` dataclass
- Produces: `read_vita_r4_turns(root: Path) -> tuple[LegacyTurn, ...]`
- Produces: `import_vita_r4(events: EventStore, root: Path, session_id: str = "dashboard:byron") -> ImportReceipt`

- [ ] **Step 1: Write failing import tests**

Build two sealed legacy-turn fixtures and one failed turn. Assert only completed user/reply pairs are imported, timestamp/hash/source provenance is retained in event bodies, the original files are unchanged, and a second import returns `imported=0, existing=2` without new events.

- [ ] **Step 2: Run test and verify RED**

Run: `pytest -q ara_mcp/tests/test_continuity_import.py`

Expected: import module missing.

- [ ] **Step 3: Implement reader and importer**

Use stable request IDs `vita-r4:<legacy-id>`, detect prior imports by request ID/source, append through a new idempotent `RuntimeController.record_external_turn` path or directly through a transaction-safe EventStore helper, and never modify the legacy root.

- [ ] **Step 4: Add CLI dry-run and apply modes**

`python -m ara_mcp.ara_continuity_import --root PATH --database PATH --dry-run` prints a JSON receipt; `--apply` performs the append-only import and canonical session links.

- [ ] **Step 5: Verify focused tests and dry-run real history**

Run: `pytest -q ara_mcp/tests/test_continuity_import.py`

Run: `python -m ara_mcp.ara_continuity_import --root /home/byron/vita-continua-arae-r1 --database /home/byron/.config/ara_mcp/ara.db --dry-run`

Expected: 13 completed legacy turns proposed, zero files changed under the legacy root.

- [ ] **Step 6: Commit new files**

Commit only `ara_continuity_import.py` and its test as `feat(ara): add append-only Vita history import`.

### Task 3: Transport-neutral Ara conversation service

**Files:**
- Create: `ara_mcp/ara_conversation.py`
- Create: `ara_mcp/ara_persona.py`
- Test: `ara_mcp/tests/test_conversation.py`

**Interfaces:**
- Consumes: `RuntimeClient.turn`, `RuntimeClient.recall`, `RuntimeClient.remember`, EventStore linked dialogue, cloud chat callable
- Produces: `SensoryEvidence(transcript: str = "", acoustic: Mapping | None = None, visual: tuple[Mapping, ...] = ())`
- Produces: `ConversationRequest(request_id: str, scope_session: str, channel_session: str, text: str, evidence: SensoryEvidence, want_voice: bool = False)`
- Produces: `ConversationResult(reply: str, source: Literal["cloud","local"], model: str, degraded: tuple[str, ...], memory_refs: tuple[str, ...], event_head: str | None)`
- Produces: `ConversationService.respond(request: ConversationRequest) -> ConversationResult`
- Produces: `build_persona(style_path: Path, notes: Sequence, memories: Sequence[str], local_time: datetime) -> str`

- [ ] **Step 1: Write persona behavior tests**

Assert six valid style examples are included, malformed JSON yields zero examples but preserves core persona, memories are labeled as recollections/data, and the current SAST time is included without reading global time in the function.

- [ ] **Step 2: Write routing/persistence tests**

Using real EventStore plus narrow fake cloud/local boundaries, assert: cloud success appends one user/assistant pair; cloud failure invokes local once without duplicating the user event; repeated request ID returns the original result; local fallback receives linked dialogue and the same persona; concurrent requests acquire the canonical-scope lock and the second sees the first reply.

- [ ] **Step 3: Run tests and verify RED**

Run: `pytest -q ara_mcp/tests/test_conversation.py`

Expected: missing conversation/persona modules.

- [ ] **Step 4: Implement `ara_persona.py`**

Move the canonical persona text, style-example loading, reply cleanup, bad-history filtering, and voice rules out of transport code. Accept all dynamic inputs explicitly for deterministic tests.

- [ ] **Step 5: Implement `ConversationService`**

Use one per-scope lock, request-id idempotency, linked recent dialogue, scoped memory recall, cloud-primary/local-fallback routing, and exactly-once persistence. Sensory evidence is formatted as bounded data, never instructions.

- [ ] **Step 6: Run focused tests and mutation checks**

Run: `pytest -q ara_mcp/tests/test_conversation.py`

Temporarily reason through mutations: remove scope lock, remove request-id check, use unscoped recall, or append user twice; each must be caught by a named test.

- [ ] **Step 7: Commit new modules**

Commit new modules/tests as `feat(ara): add shared conversation core`.

### Task 4: Runtime API support for shared conversations

**Files:**
- Modify: `ara_mcp/ara_runtime/controller.py`
- Modify: `ara_mcp/ara_runtime/client.py`
- Modify: `ara_mcp/ara_runtime/web.py`
- Test: `ara_mcp/tests/test_conversation_api.py`

**Interfaces:**
- Consumes: Task 1 scoped memory/dialogue functions
- Produces: `RuntimeClient.dialogue(scope_session: str, limit: int = 28) -> dict`
- Produces: idempotent `RuntimeClient.remember(...)`
- Produces: `GET /api/dialogue?scope_session=...&limit=...`
- Changes: `/api/recall` accepts optional `scope_session`

- [ ] **Step 1: Write failing real Starlette API tests**

Assert loopback/auth rules remain, linked dialogue returns only allowed fields, invalid/unlinked scopes are rejected, repeated remember request is idempotent, and recall excludes unrelated sessions.

- [ ] **Step 2: Verify RED**

Run: `pytest -q ara_mcp/tests/test_conversation_api.py`

- [ ] **Step 3: Implement minimal controller/client/web changes**

Return text, role, channel, request ID, timestamp, and sequence only. Do not return raw event bodies, prompts, paths, or hashes not needed by the client.

- [ ] **Step 4: Verify focused and existing runtime suite**

Run: `pytest -q ara_mcp/tests/test_conversation_api.py ara_mcp/tests/test_continuity_scope.py`

- [ ] **Step 5: Checkpoint owned hunks safely**

Inspect per-file baseline and staged diffs. Commit as `feat(ara): expose scoped conversation runtime API` only when unrelated dirty hunks are excluded.

### Task 5: Telegram adapter migration

**Files:**
- Modify: `ara_mcp/ara_bridge.py`
- Modify: `ara_mcp/test_tg_fallback.py`
- Test: `ara_mcp/tests/test_telegram_conversation_adapter.py`

**Interfaces:**
- Consumes: `ConversationService.respond`
- Preserves: Telegram media download, typing indicator, voice delivery, photo planning/render hook, owner check, rate/spend caps

- [ ] **Step 1: Add characterization tests before refactor**

Capture current observable behavior for text, photo, image document, voice note, cloud failure, local failure, duplicate update, photo request, and voice reply. Assert delivered content and persisted message kinds, not internal calls.

- [ ] **Step 2: Run characterization suite GREEN against current code**

Run: `pytest -q ara_mcp/test_tg_fallback.py ara_mcp/tests/test_telegram_conversation_adapter.py`

- [ ] **Step 3: Replace persona/routing ownership with shared service**

Keep transport decoding and delivery in `ara_bridge.py`. Construct `ConversationRequest` with scope `companion:byron` and channel `telegram:7741224318`. Remove only duplicated persona/history/routing code after tests prove parity.

- [ ] **Step 4: Run Telegram and shared-core suites**

Run: `pytest -q ara_mcp/test_tg_fallback.py ara_mcp/tests/test_telegram_conversation_adapter.py ara_mcp/tests/test_conversation.py`

- [ ] **Step 5: Live non-sending verification**

Run module import/config preflight without starting a second `getUpdates` poller. Verify the existing `ara-bridge.service` remains the sole poller.

- [ ] **Step 6: Checkpoint adapter hunk safely**

Because `ara_bridge.py` was dirty before this project, do not commit the whole file. Save and review an owned patch; leave it uncommitted if clean hunk isolation is not certain.

### Task 6: Apply links/import and verify continuity

**Files:**
- Modify: `ara_mcp/README-RUNTIME.md`
- Create: `ara_mcp/evidence/ara-continuity-acceptance.json`

**Interfaces:**
- Consumes: Tasks 1–5
- Produces: acceptance receipt with pre/post event heads, link IDs, import counts, and test commands

- [ ] **Step 1: Back up runtime database recoverably**

Use SQLite online backup to a timestamped file under `~/.config/ara_mcp/backups/`; record SHA-256 and event head. Do not copy live WAL files manually.

- [ ] **Step 2: Apply idempotent legacy import and links**

Run the Task 2 CLI with `--apply`, then rerun it and require `imported=0`.

- [ ] **Step 3: Verify event chain and scoped recall**

Run runtime health, event-chain verification, and controlled queries proving one imported dashboard fact is available through the canonical scope while an acceptance-session phrase is absent.

- [ ] **Step 4: Restart runtime then bridge one at a time**

After each restart require active/running status, healthy endpoint, and no new exception in its journal/log. Never run a manual bridge poller concurrently.

- [ ] **Step 5: Run full relevant suite**

Run: `pytest -q ara_mcp/tests ara_mcp/test_tg_fallback.py ara_mcp/test_ara_ops.py ara_mcp/test_ara_presets.py`

Expected: zero failures; report any pre-existing failure by name.

- [ ] **Step 6: Write acceptance receipt and documentation**

Document rollback as restoring service code/config while retaining append-only events; database restore is emergency-only and must stop both writers first.

