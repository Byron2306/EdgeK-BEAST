# Task 4 report — Full Perception scheduler and GPU lease

## Status and commits

Recovered implementation commit:

- `cd00f431 feat(ara): orchestrate full perception`

Containment audit/fix commit:

- `1f09af7c fix(ara): contain timed-out perception artifacts`
- `d1842638 fix(ara): bound end-to-end perception deadline`
- `da1cad91 fix(ara): schedule visual perception stages independently`

The recovery began after the original worker had committed Task 4 but had not written its report. The recovered code split CPU acoustics and killable ASR so they can overlap, added a bounded stage scheduler and process-local GPU lease, fused compact acoustic/visual observations into `SensoryEvidence`, and returned stage timings/degradations/artifacts.

## Hard-containment audit and fix

The recovered fence closed its API on timeout, but every child shared the visible artifact root. A non-cooperative worker could bypass the API and mutate visible files after `run()` returned; artifacts written before a later failure/timeout were also already published.

The follow-up fix gives every stage an unguessable sibling generation directory. Workers never receive the visible result directory. A successful future atomically renames its complete generation under the result root and then records published paths. Failed and timed-out generations are closed and removed; a completion callback repeats cleanup after a non-cooperative late writer finally exits. Direct late writes can affect only an unpublished generation and cannot mutate `PerceptionResult.artifacts` or visible files.

Pipeline adapter workdirs now live inside their stage generation, not beside the fence. This contains CARFAC/auditory-nerve/sight partial files as well as the scheduler's compact JSON. Only atomically published stage artifacts are returned.

Default deadlines are pinned to the plan:

- overall: 120 seconds
- CPU acoustics: 30 seconds
- ASR: 45 seconds
- still semantic vision: 45 seconds
- video semantic vision: 90 seconds
- depth, attention, and fusion: 45 seconds each

The real `SightPipeline` adapters are now scheduled as separate semantic, depth, attention, and fusion stages. Semantic vision receives 45 seconds for a still or 90 for video; depth, attention, and CPU fusion each receive 45 seconds. Semantic/depth/attention acquire the shared GPU lease under stable stage names and run sequentially, while CPU acoustics and ASR overlap the first semantic stage. Fusion replays only bounded adapter results into the Task 3 typed `VisualObservation`; unavailable/timed-out components retain stable named degradation and uncertainty.

Validation and decode time are deducted from the same 120-second budget before stages are submitted. A clock-controlled test advances decode by 7.5 seconds and verifies the scheduler receives 112.5 seconds, preventing the former decode-plus-120-seconds overrun.

## Coverage

`ara_mcp/tests/test_sensorium_scheduler.py` covers:

- clock-controlled 120-second overall deadline
- exact per-stage default budgets
- simultaneous CPU hearing/ASR work
- exclusive GPU lease and bounded lease acquisition
- successful, failed, and terminal-timeout statuses before return
- cooperative cancellation
- atomic path-confined writes
- cleanup of a partial artifact written before failure
- a malicious non-cooperative writer which writes a partial, waits beyond timeout, bypasses the fence, and attempts a late file mutation; the visible tree and committed paths remain byte-for-byte unchanged and its staging directory is removed
- text-only/no-media behavior
- compact acoustic/visual fusion, JSON-safe normalized attention `box_norm`, media hashes, timings, and stable degradations

## Verification

Scheduler suite after the containment fix:

```bash
.venv/bin/python -m pytest -o addopts= -q --tb=short -r f ara_mcp/tests/test_sensorium_scheduler.py
```

```text
15 passed in 0.67s
```

All Task 1–4 sensor suites:

```bash
.venv/bin/python -m pytest -o addopts= -q --tb=short -r f ara_mcp/tests/test_sensorium_scheduler.py ara_mcp/tests/test_sensorium_media.py ara_mcp/tests/test_sensorium_hearing.py ara_mcp/tests/test_sensorium_sight.py
```

```text
90 passed in 9.34s
```

Sensor plus shared conversation boundary suites:

```bash
.venv/bin/python -m pytest -o addopts= -q --tb=short -r f ara_mcp/tests/test_sensorium_scheduler.py ara_mcp/tests/test_sensorium_media.py ara_mcp/tests/test_sensorium_hearing.py ara_mcp/tests/test_sensorium_sight.py ara_mcp/tests/test_conversation.py ara_mcp/tests/test_conversation_api.py ara_mcp/tests/test_telegram_conversation_adapter.py
```

```text
186 passed, 43 warnings in 13.88s
```

Warnings are the existing pytest-asyncio default-scope and Starlette TestClient deprecations.

## Environment-adjusted broad comparison

The new, unrelated untracked capability test was deliberately excluded and its implementation/persona files were not touched:

```bash
PYTHONPATH="$PWD/.venv/lib/python3.13/site-packages:/home/byron/.local/share/dio-pocket-tts/venv/lib/python3.13/site-packages" \
  .venv/bin/python -m pytest -o addopts= -q --tb=short -r f \
  --ignore=ara_mcp/tests/test_capabilities.py \
  tests/ara_runtime ara_mcp/tests ara_mcp/test_tg_fallback.py ara_mcp/test_ara_ops.py ara_mcp/test_ara_presets.py
```

```text
14 failed, 299 passed, 42 warnings in 16.64s
```

Six failures are the established pre-existing cognition failures. The other eight are environment-only: seven identity tests reference the now-missing `/home/byron/sensorium-lab.8mcAPXiR/nativitas-arae.GfCAEJQN/nativitas-arae-r1` fixture, and the runtime smoke test references the now-missing `/home/byron/sapientia-tongue/venv/bin/python`. The first broad attempt also stopped at collection because the current worktree venv lacks Torch; adding the existing Python 3.13 Torch site-packages produced the result above. No Task 4 or capability failure occurred.

## Boundary and self-review

Only Task 4-owned files were committed. Existing unrelated changes remain untouched and unstaged:

- modified `ara_mcp/ara_persona.py`
- untracked `ara_mcp/ara_capabilities.py`
- untracked `ara_mcp/tests/test_capabilities.py`

Self-review confirmed no raw arrays, raw media, or filesystem paths enter `SensoryEvidence`; media is represented by the compact receipt/hash. Attention regions retain bounded normalized `box_norm` coordinates. Artifact publication is atomic and result paths name only successful stages. `git diff --check` was clean. No live service, database, network, or model call was used.

## Review fix round 1 — hard process and publication containment

The review findings were reproducible: validation/decode ran synchronously outside the deadline, stages ran in threads that survived timeout, and successful generations were renamed directly into the visible tree. The replacement scheduler uses spawn-safe process/session groups for every stage, including validation and decode. The parent owns stage and cumulative deadlines, holds the GPU lease until the complete child group has been terminated, and compares the child's actual monotonic completion timestamp with its due time before accepting a result. Non-picklable injected callables fail closed as `StageNotSpawnSafe`; there is no thread fallback.

Workers receive only private staging directories. After the worker group is gone, the parent opens staging and publication directories with `O_NOFOLLOW`, rejects links/special/unregistered files, copies regular files into a fresh parent-owned directory, hashes and fsyncs them, changes files/directories to read-only, then atomically publishes. Worker-owned inodes are never exposed. Root and ancestor links are rejected, nested links are rejected, and the real publish-race test either publishes the sealed inside bytes or fails closed without touching the outside sentinel.

Validation and decode are now ordinary contained stages under the same cumulative 120-second deadline. Stable degradations distinguish `media_validation_timeout`, `media_decode_timeout`, and `perception_overall_timeout`. Successful decode artifacts are rebased onto their sealed publication paths before hearing stages receive them.

### Exact RED evidence

```bash
.venv/bin/python -m pytest -o addopts= -q --tb=short -r f ara_mcp/tests/test_sensorium_scheduler_containment.py
```

```text
13 failed, 1 passed, 1 warning in 0.42s
```

The failures covered surviving timeout/success descendants, unsafe root/nested links, missing GPU scheduling, invalid lease/name acceptance, and unsafe callable thread fallback.

The cumulative-timeout naming regression was also observed before implementation:

```bash
.venv/bin/python -m pytest -o addopts= -q --tb=short -r f ara_mcp/tests/test_sensorium_scheduler.py -k 'hard_bounded'
```

```text
2 failed, 6 deselected in 0.62s
```

### Exact GREEN evidence

Adversarial scheduler and pipeline regressions:

```bash
.venv/bin/python -m pytest -o addopts= -q --tb=short -r f ara_mcp/tests/test_sensorium_scheduler.py ara_mcp/tests/test_sensorium_scheduler_containment.py
```

```text
23 passed in 4.09s
```

All sensor suites, including the pre-existing ASR descendant-containment tests:

```bash
.venv/bin/python -m pytest -o addopts= -q --tb=short -r f ara_mcp/tests/test_sensorium_scheduler.py ara_mcp/tests/test_sensorium_scheduler_containment.py ara_mcp/tests/test_sensorium_media.py ara_mcp/tests/test_sensorium_hearing.py ara_mcp/tests/test_sensorium_sight.py
```

```text
98 passed in 12.87s
```

Sensor and conversation boundary suites:

```bash
.venv/bin/python -m pytest -o addopts= -q --tb=short -r f ara_mcp/tests/test_sensorium_scheduler.py ara_mcp/tests/test_sensorium_scheduler_containment.py ara_mcp/tests/test_sensorium_media.py ara_mcp/tests/test_sensorium_hearing.py ara_mcp/tests/test_sensorium_sight.py ara_mcp/tests/test_conversation.py ara_mcp/tests/test_conversation_api.py ara_mcp/tests/test_telegram_conversation_adapter.py
```

```text
194 passed, 43 warnings in 16.47s
```

Environment-adjusted broad comparison (the unrelated capability test remains excluded):

```bash
PYTHONPATH="$PWD/.venv/lib/python3.13/site-packages:/home/byron/.local/share/dio-pocket-tts/venv/lib/python3.13/site-packages" \
  .venv/bin/python -m pytest -o addopts= -q --tb=short -r f \
  --ignore=ara_mcp/tests/test_capabilities.py \
  tests/ara_runtime ara_mcp/tests ara_mcp/test_tg_fallback.py ara_mcp/test_ara_ops.py ara_mcp/test_ara_presets.py
```

```text
14 failed, 307 passed, 42 warnings in 19.72s
```

The 14 failures are unchanged from the pre-fix comparison: six established cognition failures, seven tests whose external identity fixture is absent, and one runtime smoke test whose external Python path is absent. No scheduler, perception, conversation, Telegram, or capability failure occurred.
