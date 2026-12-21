# BEAST Proof Booster (additive, opt-in)

Proof Booster is a bolt-on beside SourcePlan, Policy Gates, Evidence Bus, and the existing durable AgentRun store. It does not replace them and introduces no Rattle, SCTP, or AnTT dependency. Runtime imports use only Python's standard library plus BEAST's existing modules. The trace exporter now writes atomically, then launches a separate `verify_trace_bundle.py` process to re-open and re-check the persisted bytes before it registers the Evidence Bus pointer. This is an integrity recheck, not a separate formal proof kernel. The Rattle source review, selected adaptations, and non-equivalence limits are recorded in [`proof_booster_rattle_review.md`](proof_booster_rattle_review.md).

## Rollout / trust boundaries

* `BEAST_PROOF_BOOSTER_MODE=shadow` is the default. IDE session creation, durable AgentRun creation, worktree mission creation, and Zero Desktop Review creation validate/report passport admission but do not block when it fails. A supplied valid cookie nonce is still consumed, so issue separate one-use cookies for each resource-creation request.
* `BEAST_PROOF_BOOSTER_MODE=enforce` rejects those creates with HTTP 401 unless a valid one-use HMAC passport is present. `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` immediately returns behavior to shadow. Any value other than exact `enforce` is non-blocking.
* Set `BEAST_PASSPORT_HMAC_KEY` to at least 32 unpredictable bytes, through the deployment secret manager. Do not use a committed/default key. `scripts/proof_booster/issue_passport.py` prints a short-lived cookie value; transport only over HTTPS, set `HttpOnly; Secure; SameSite=Strict`, and do not log it. `agent_session_create` is bound to `agent_id`, else objective/task; the `agent_run_create` passport is bound to the exact session ID. The signed audience, binding, `iat`, `exp`, version, and random `jti` are validated. Nonces are consumed with SQLite uniqueness at `<workspace>/.beast/proof_booster/passport_replay.sqlite3`.
* Passport issuance is an operator/admin trust boundary; this subsystem does not authenticate the issuer, establish user identity, or set cookies in the browser. The cookie is a proof of possession, not a replacement for upstream authentication/CSRF defenses. Distributed deployments must provide a shared, durable replay DB with appropriate locking; local workspace SQLite has not been proven cross-host safe.
* SkillTree `promote_candidate` consults the machine ledger only in enforce mode. Critical `ASSUMED`/`UNPROVED` rules block promotion. The checked-in ledger intentionally contains unresolved production/deployment and complete-producer-history critical rules, so **enforce-mode promotion remains blocked until reviewers update the ledger with scoped evidence**. Do not relabel a rule merely to bypass the gate.
* `history.verify_history` checks a supplied ordered list for sequence continuity, predecessor hashes, recomputed digest, and conflicting repeated event IDs. A list alone cannot prove that an authenticated final tail was not omitted; the replay fuzzer separately pins expected event count and head hash for each run. The repository AgentRun store remains the source of real events.

## Commands and failure behavior

Run from the repository root with Python 3.10+ (implementation checks were run on 3.11):

| Script | Exact invocation | Failure behavior |
| --- | --- | --- |
| Apply patch | `python3 scripts/proof_booster/apply_patch.py --patch change.patch` | Emits JSON receipt; nonzero if preflight or `git apply` fails; preflight runs before mutation. |
| All repository tests | `python3 scripts/proof_booster/run_all_tests.py` | Runs `python -m pytest -q` across the repository; emits receipt and nonzero if pytest is unavailable or any test fails. |
| Smoke | `python3 scripts/proof_booster/smoke.py --seed 17` | Validates provided JSON (`--events`) or a seeded local synthetic history; nonzero if invariants fail. |
| Stress | `python3 scripts/proof_booster/stress.py --seed 17 --cases 10000 --count 250` | Seeded mutation campaign; nonzero if a mutation is incorrectly accepted; reports first divergence and shrunk counterexample when found. |
| Guard | `python3 scripts/proof_booster/guard.py --seed 17` | Checks history and promotion ledger; nonzero if either gate fails (current checked-in ledger is expected to fail promotion eligibility). |
| Trace replay fuzzer | `python3 scripts/proof_booster/trace_replay_fuzzer.py --events events.json --seed 17 --cases 1000 --output replay.json` or use `--root PATH --run-id ID` | Requires valid event histories; nonzero on first undetected mutation or invalid baseline. JSON includes divergence/shrink details and per-run head map. |
| Canonical trace generator | `python3 scripts/proof_booster/canonical_trace_generator.py --root PATH --run-id ID` | Loads AgentRunStore SQLite events, writes atomically, launches the standalone persisted-artifact rechecker, then registers the verified trace pointer in Evidence Bus. Nonzero if recheck or storage fails. `--events FILE` accepts an explicit event array. |
| Persisted trace verifier | `python3 scripts/proof_booster/verify_trace_bundle.py --events trace-bundle.json` | Reopens an exported bundle and verifies envelope hash, count/order, each run's event chain and recorded head map; nonzero on any mismatch. It is a separate process using the same checker implementation, not an independent proof kernel. |
| Rollback | `python3 scripts/proof_booster/rollback.py --root WORKSPACE --backup-dir BACKUP --paths relative/file1 relative/file2` | Copies only listed paths; rejects absolute/parent-traversal paths and fails if any backup is missing. It is not automatic transactional rollback; back up first. |

All run receipts are JSON with seed, check counts, pass/fail counts, duration, and exit code. `issue_passport.py` is the operator cookie utility: `BEAST_PASSPORT_HMAC_KEY=... python3 scripts/proof_booster/issue_passport.py SUBJECT agent_run_create --bind SESSION_ID --ttl 180`. Session creation uses `agent_session_create --bind AGENT_ID_OR_OBJECTIVE`. The value must be conveyed as the `beast_passport` cookie, not a request parameter.

## Apply / rollback and configuration sequence

1. Snapshot the current branch/worktree and export a secure passport key. Keep a file backup outside the repository for all files touched by a patch.
2. Validate a proposed patch: `python3 scripts/proof_booster/apply_patch.py --patch PATCHFILE` (the script performs `git apply --check` before apply).
3. Run: `python3 scripts/proof_booster/run_all_tests.py`, then `python3 scripts/proof_booster/smoke.py`, `python3 scripts/proof_booster/stress.py --seed 17 --cases 1000`, and `python3 scripts/proof_booster/guard.py`.
4. Deploy `BEAST_PROOF_BOOSTER_MODE=shadow` (or leave unset). Observe admission receipts and ensure one-use cookie flows, key distribution, secure transport, replay persistence, and trace parity are operational.
5. Update and review `app/kernel/proof_booster/assumption_ledger.json` only with evidence references and precise scope. Do not promote while critical unresolved rules remain.
6. Enable `BEAST_PROOF_BOOSTER_MODE=enforce` only after operational prerequisites and ledger review. Keep a tested kill switch: set `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` to resume shadow behavior. Never set secret keys in command history in production; the examples indicate syntax only.
7. Roll back by setting mode to shadow (kill switch works immediately), then restore only the modified files from the captured backup using the rollback script. Verify `git diff`, run the applicable tests, and preserve any evidence files created under `.beast` as operational records unless policy requires otherwise.
