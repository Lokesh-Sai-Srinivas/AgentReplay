# AgentReplay Complete Library Audit

## Executive summary

This read-only audit reviewed the actual source, storage implementation, tests, public exports, and architecture/API documentation for the completed Phase 1–4D library. No implementation or test files were changed. The only intended file change from this task is this report.

The core sequential runtime, strict JSON contract, checkpoint persistence, basic restoration checks, and uncertainty handling have sensible conservative boundaries. Event writes are unique and ordered per run at the SQLite constraint level, and checkpoint plus checkpoint event insertion is transactional. The code does not establish exactly-once external execution.

The principal stabilization blocker is that recovery planning does not account for a completed or externally verified side-effect record attached to a step that remains eligible. Since the recovery executor invokes the Python step function, this can re-run an operation whose ledger says it already succeeded. There is also a material distinction between the claimed `get_run()` reconstruction and its implementation: it accepts malformed event sequences and state conflicts rather than validating the event history.

Severity totals: **0 Critical, 1 High, 6 Medium, 3 Low**. The suite has 88 test functions (107 cases with current parameterization, per the last reported run). It covers many nominal and selected failure paths, but does not cover the primary side-effect/eligible-step conflict, process-level crash windows, several malformed-history paths, or cross-connection recovery races.

**Verdict: Ready after high-priority fixes.** Fix the High finding before calling the library stabilized. Resolve or explicitly accept the Medium findings before a final freeze. The audit did not rerun pytest/Ruff/compileall; it inspected the repository and test inventory only. The 107-pass result above is the previously reported result, not a new audit verification.

## Architecture assessment

### Core execution

`ReplayRuntime.execute()` runs declared steps in order, validates each output as strict JSON, writes `step.started` before invoking user code, and writes `step.completed` before proceeding to the next step. Successful step outputs are available from durable completion events. A failure during step code attempts to append `step.failed` and atomically update the run with `run.failed`; if that second transaction fails, history is left in a conservative incomplete state and inspection blocks it.

Each operation is persisted separately. A crash after user code or an external action but before `step.completed` leaves an unmatched start and an unknown outcome. This is the correct conservative representation; it is not a transaction around user code or external systems.

`ExecutionContext` copies state at construction and on mapping access. The snapshots are isolated from runtime state, though values within a returned copy can be mutated by the step itself.

### Checkpointing and restoration

Checkpoint creation derives state from durable step-completion events. SQLite uses a write transaction for checkpoint plus `checkpoint.created`; schema/identity/index fields and event boundary are checked on retrieval/restoration. The SHA-256 fingerprint is stable for its declared inputs, but those inputs are workflow ID, name, declared version, and ordered step names. It cannot detect changed function bodies or changed closure/configuration behavior unless the author changes the declared version.

Restoration checks identity, schema, run association, the event prefix through the checkpoint boundary, step order, state equivalence, and JSON validity. The direct restoration validator is less strict than recovery inspection about lifecycle/history invariants, as described below.

### Policies

Fixed interval and replay-cost policy calculations are straightforward and deterministic. Missing estimates use the configured fallback (zero by default). Risk-aware policy uses `failure_probability * replay_cost >= checkpoint_cost`. These outputs are caller-estimate-driven heuristics; the implementation has no estimator, calibration, or evidence that the rule is optimal. Runtime policy application only evaluates at a persisted boundary and avoids a duplicate checkpoint at the same completed-step position.

### Recovery and side effects

Inspection validates main step event order and detects unmatched starts. It produces a plan, not authorization. Recovery execution requires a `RecoveryAuthorization` value, compares the supplied plan to a fresh inspection, validates a checkpoint, checks durable completed steps, and executes the remaining ordered steps. This is a useful opt-in boundary, but it is not an authorization system: the model is publicly constructible and records caller-supplied identity/reason without authenticating either.

Side-effect records are a separate ledger. Their transitions are transactionally persisted and do not cause external activity. A record is associated with a run and step string, but creation does not validate the step against a persisted workflow definition or event history, and transitions are not atomically tied to workflow step events.

### Persistence and concurrency

SQLite uses foreign keys, unique IDs/sequences, and transactions for individual public writes. `append_event()` checks the expected next sequence and the table primary key rejects duplicate `(run_id, sequence)` values. Concurrent separate connections can therefore cause a writer to fail on stale sequence allocation; the implementation has no cross-process coordinator or retry protocol. A multi-call recovery sequence is not one transaction. Documentation correctly describes the connection as thread-confined and cross-process behavior as unsupported/not addressed.

Schema version 1 checkpoint migration rewrites legacy checkpoints as schema-0 unverified records and preserves them as non-restorable. Newer schemas are rejected. Existing migration coverage is a single constructed v1 fixture; broader migration failure and compatibility behavior is not exercised.

## Findings by subsystem

### High

#### H1 — Recovery may re-execute a step with a completed side effect

- **Location:** [inspector.py](../../src/agentreplay/recovery/inspector.py), lines 168–203 and 310–324; [engine.py](../../src/agentreplay/runtime/engine.py), lines 306–326 and 432–459.
- **Finding:** The inspector blocks side-effect statuses `STARTED`, `OUTCOME_UNKNOWN`, and approval/verification-required states. It categorizes `COMPLETED`, `FAILED`, and `VERIFIED_EXTERNALLY`, but does not use those records to constrain `eligible_steps`. The executor then invokes the entire Python step function for each eligible step.
- **Scenario:** An application records an operation for step `charge`, starts it, and marks it completed, but there is no durable `step.completed` event (for example, the caller recorded the operation independently, or the step event was lost/never appended). If the step itself has no unmatched `step.started` event, inspection can still report it eligible. Recovery execution invokes `charge` again. The same risk applies to a verified-success operation. The side-effect API permits records to be created/transitioned independently of workflow lifecycle.
- **Impact:** A previously confirmed external operation can be repeated. The API does not promise exactly-once execution, but this path also fails to conservatively block a known successful operation.
- **Recommended fix:** Before stabilization, correlate operations to the exact durable step attempt and prevent execution of an eligible step with a completed/verified-success operation unless a separately documented state-reconciliation contract proves the step body will not repeat it. Add a regression test where an eligible step has a completed operation record.

### Medium

#### M1 — `get_run()` silently reconstructs inconsistent event histories

- **Location:** [result.py](../../src/agentreplay/runtime/result.py), lines 42–54; [sqlite.py](../../src/agentreplay/storage/sqlite.py), lines 332–340.
- **Finding:** `RunResult.from_records()` accepts any events passed to it, skips malformed completion payloads, permits duplicate or out-of-order step completions, and updates accumulated state without checking key collisions. `SQLiteStore.list_events()` validates each Pydantic event record but does not compare its JSON `run_id`, `sequence`, and `event_id` with the indexed columns. Recovery inspection performs stronger checks, but `get_run()` does not call them.
- **Scenario:** A persisted `step.completed` record with an incorrect sequence, duplicate `step_name`, or output key overwriting an earlier value can be returned as a plausible `RunResult`; later output silently wins in `state`. A JSON row/index mismatch can also be returned by ordinary inspection.
- **Recommended fix:** Share an event-history validator between inspection and `get_run()`, and compare event JSON identity/order fields to row columns during storage reads. Add malformed sequence, duplicate completion, collision, and row/JSON mismatch tests.

#### M2 — Direct checkpoint restoration accepts a narrower history contract than recovery inspection

- **Location:** [compatibility.py](../../src/agentreplay/checkpoint/compatibility.py), lines 71–123.
- **Finding:** Checkpoint restoration validates sequence continuity and start/completion pairing through the checkpoint boundary, but does not validate uniqueness of persisted event IDs or require `run.started` before a step starts. `inspect_recovery()` has additional lifecycle checks, but `restore_checkpoint()` calls the compatibility validator directly.
- **Scenario:** If persisted JSON is manually corrupted to have unique indexed `event_id` values but duplicate IDs inside the JSON records, or a `step.started` appears without a preceding `run.started`, direct restore can accept the checkpoint prefix if the remaining boundary/state conditions match. Recovery inspection may reject the same history.
- **Recommended fix:** Reuse one authoritative history validator for restore and inspection, with explicit documented exceptions only where necessary. Add direct-restore malformed-history tests.

#### M3 — Side-effect “safe to execute again” contract disagrees with transition API

- **Location:** [safety/__init__.py](../../src/agentreplay/safety/__init__.py), lines 17–33; [sqlite.py](../../src/agentreplay/storage/sqlite.py), lines 544–565; [recovery-safety.md](../architecture/recovery-safety.md), line 3.
- **Finding:** `may_execute_again()` returns true for `SideEffectStatus.FAILED` with a confirmed failure, and the recovery-safety document says confirmed-failed outcomes permit another attempt. But `start_side_effect()` accepts only `PLANNED`, not `FAILED`; the transition API rejects that next attempt. A new operation ID is possible, but this requirement is not stated by the guard or docs.
- **Scenario:** A caller consults `require_safe_to_execute()` after a confirmed failure, receives no error, then calls `runtime.start_side_effect(operation_id)` and gets `SideEffectTransitionError`.
- **Recommended fix:** Define whether failed operations are retryable under the same ID or require a new attempt/operation ID, then align the guard, transition graph, and documentation. Do not let a safety predicate promise an action the lifecycle API rejects.

#### M4 — Approval state has no distinct approval-resolution API

- **Location:** [sqlite.py](../../src/agentreplay/storage/sqlite.py), lines 577–598; [types.py](../../src/agentreplay/types.py), `SideEffectVerification` and `SideEffectRecord` contracts; [contracts.py](../../src/agentreplay/recovery/contracts.py), `UncertainOperationApproval`.
- **Finding:** The public runtime can create `NEEDS_APPROVAL`, but has no API that records approval. `verify_side_effect()` accepts `NEEDS_APPROVAL` and changes it to `VERIFIED_EXTERNALLY`, requiring an outcome verification record. This conflates outcome verification with human/application approval. The declared `UncertainOperationApproval` protocol is not connected to the runtime or a persisted resolution contract.
- **Scenario:** Inspection reports `SIDE_EFFECT_APPROVAL_REQUIRED`. The caller cannot resolve it by recording an approval decision; it must provide a `SideEffectVerification` and call that external verification, even when no external outcome verification is what was needed.
- **Recommended fix:** Keep approval and outcome verification as separate persisted transitions with approver, time, decision, and optional evidence, or explicitly document that approval is only an application-owned precondition and cannot unblock runtime recovery.

#### M5 — Recovery validation is not atomic with execution admission

- **Location:** [engine.py](../../src/agentreplay/runtime/engine.py), lines 296–345 and 403–444; [sqlite.py](../../src/agentreplay/storage/sqlite.py), lines 67–76 and 600–657.
- **Finding:** Recovery compares a plan against several separate reads, restores a checkpoint, and then writes audit and step events in separate transactions. A side-effect transition or other connection can change between validation and first step execution. Event sequence uniqueness prevents some duplicate event writes, but it does not make the entire validation-to-execution interval atomic or re-check side-effect records before each step.
- **Scenario:** A second process opens the same database and records a step operation as started/unknown after the recovery executor’s fresh inspection but before the executor invokes that step. The executor can proceed on the previously validated plan. Cross-process coordination is expressly not supported, so callers must not assume this is safe under competing writers.
- **Recommended fix:** Either formalize single-writer/exclusive recovery as a required application contract and state the risk prominently, or add an atomic recovery lease/admission mechanism before claiming concurrent safety. A deterministic two-connection race test is currently absent.

#### M6 — Workflow fingerprints cannot detect implementation changes under the same declared identity

- **Location:** [compatibility.py](../../src/agentreplay/checkpoint/compatibility.py), lines 20–36; [workflow.py](../../src/agentreplay/runtime/workflow.py), workflow definition fields.
- **Finding:** Fingerprints include ID, display name, declared version, and ordered step names; step function code, dependency/configuration versions, and closure values are not included.
- **Scenario:** A workflow author changes the body of `step_b` but retains the same workflow version and names. Existing checkpoints validate as compatible and recovery can run the changed body against old state.
- **Recommended fix:** Keep the current simple contract if appropriate, but make declared-version discipline a hard public compatibility rule and add a test demonstrating that code changes are intentionally invisible to the fingerprint. Consider explicit user-supplied definition/configuration digests later; automatic source hashing is not reliable for all Python callables.

### Low

#### L1 — Architecture documents contradict the implemented Phase 3B/4D APIs

- **Location:** [checkpoint-policy.md](../architecture/checkpoint-policy.md), lines 5–17; [recovery-safety.md](../architecture/recovery-safety.md), line 1; [overview.md](../architecture/overview.md), lines 18 and 37–40.
- **Finding:** `checkpoint-policy.md` describes only no/fixed/periodic policies, says adaptive implementation is future work, and gives a strict `>` equation, while code implements replay-cost and risk-aware policies using `>=`. `recovery-safety.md` says no automatic executor is provided, which is true but misleading after the explicit executor was added. `overview.md` says checkpoints do not provide recovery/resume and contains a roadmap describing phases already completed.
- **Scenario:** A reader uses the architecture documents to decide what policy types exist or whether explicit recovery is available and receives conflicting information from the API/README.
- **Recommended fix:** Reconcile these documents against current code before freeze. No new feature is required.

#### L2 — Public authorization is an audit assertion, not an access-control mechanism

- **Location:** [types.py](../../src/agentreplay/types.py), `RecoveryAuthorization`; [engine.py](../../src/agentreplay/runtime/engine.py), lines 292–298 and 403–414.
- **Finding:** Any caller able to invoke the runtime can construct an authorization object with any non-empty `authorized_by` and `reason`. The runtime records those fields but does not authenticate the caller or enforce one-time use.
- **Scenario:** A program creates `RecoveryAuthorization(authorized_by="admin", reason="approved")` without an administrator approving anything. Recovery proceeds if the plan is otherwise safe.
- **Recommended fix:** Document this as an explicit caller assertion/audit record, not a security boundary. Leave authentication to the hosting application unless access control becomes an explicit product requirement.

#### L3 — Some lifecycle surfaces bypass the stronger invariant-preserving APIs

- **Location:** [protocol.py](../../src/agentreplay/storage/protocol.py), `save_run`, `update_run`, and `save_side_effect`; [sqlite.py](../../src/agentreplay/storage/sqlite.py), lines 216–277 and 510–533.
- **Finding:** Low-level public store methods can replace a run record or write a side-effect record without runtime transition checks. These are useful persistence primitives but allow callers to bypass lifecycle and event consistency. `save_run()` also uses upsert and does not append a lifecycle event.
- **Scenario:** A caller using `ReplayStore` directly can change a run to completed without `run.completed`, or overwrite a side-effect record without a transition entry; subsequent inspection then blocks or sees inconsistent history.
- **Recommended fix:** Clarify that the protocol is a low-level persistence API and that callers own consistency, or narrow/rename mutation methods in a future compatibility-reviewed change.

## Research, reliability, and design limitations

- Replay-cost and risk-aware decisions depend on caller-supplied costs and failure probabilities. The repository has no estimator or calibration dataset. The rule is a heuristic, not a validated optimum.
- A workflow fingerprint is an explicit declaration fingerprint, not a code/content fingerprint. Workflow authors must bump versions whenever step behavior or relevant configuration changes.
- A step can perform an external action before its completion event is durable. A process crash in that gap leaves an uncertain outcome; AgentReplay cannot infer external state.
- Side-effect `VERIFIED_EXTERNALLY` means a caller supplied a verification assertion. AgentReplay does not verify evidence authenticity or contact the service.
- SQLite transaction guarantees apply to individual public writes. Multiple calls in execution/recovery are not atomic together. Thread sharing is unsupported; separate-process coordination and recovery leases do not exist.
- SQLite durability still depends on SQLite configuration, host filesystem/storage behavior, and backup policy. The code does not configure a backup or prove survival of hardware/filesystem failure.
- The authorization object records caller intent but does not authenticate identity or provide access control.
- Recovery execution invokes Python functions again for steps without durable completion records. It is only safe when the application’s side-effect ledger and step semantics make those steps safe to execute. The current completed-side-effect gap is recorded as H1.
- No caching, retries, async workflow execution, external service integration, sandboxing, or benchmarking is implemented. These are scope limits, not defects in the current advertised core.

## Test audit

The repository has 88 test functions; parametrization produces 107 cases in the last reported pytest run. Good existing coverage includes strict nested JSON behavior, runtime ordering and step output conflicts, basic SQLite transaction rollback, checkpoint round-trip/ordering and legacy v1 migration, checkpoint restoration isolation and incompatibility, recovery-plan determinism and malformed main event history, side-effect lifecycle transitions, and selected recovery execution failure/staleness cases.

Important gaps:

1. **Side-effect/recovery cross-product:** no test places a completed or verified-success operation on a step still eligible for recovery. This leaves H1 uncovered. Planned/started/unknown/approval/completed categories are tested, but not their interaction with executor eligibility.
2. **Crash windows:** tests seed events or install SQLite triggers. They do not terminate a subprocess after external action, after `step.started`, after `step.completed`, during `run.failed`, or during `run.completed` persistence.
3. **Malformed persisted data:** no broad test matrix corrupts event JSON/index identity, duplicate JSON event IDs, absent `run.started`, duplicate step completions, conflicting output keys, recovery audit payloads, or recovery authorization order. Direct `get_run()` and direct restoration paths need distinct checks.
4. **Recovery persistence failures:** completion persistence is covered. Authorization append, execution-start append, step-start append, failure-event append, recovery partial-completion append, and final `run.completed` persistence failures are not all covered.
5. **Concurrency:** no test uses two SQLiteStore connections/processes for event sequence allocation, side-effect transition races, stale-plan validation, or competing recovery execution.
6. **Migration:** one v1 checkpoint fixture is covered. Invalid legacy JSON rollback, partial migration schema, compatibility of actual older side-effect JSON, and migration repeat/open cycles are not broadly tested.
7. **Boundary/property cases:** there are selected examples for policy thresholds and JSON rejection, but no property-based tests for nested JSON/depth boundaries, large integers, step permutations, event histories, fingerprint inputs, or numeric cost edge cases.
8. **Recovery authorization and approval:** no test demonstrates that authorization is only caller-asserted, and there is no test for a distinct approval resolution because no such API exists.
9. **Persistence index integrity:** checkpoints and side-effect rows compare indexed columns with JSON records; run and event reads do not have equivalent index-to-record consistency tests.

Passing the existing suite demonstrates selected examples, not process-crash safety, multi-process coordination, code-identity compatibility, or external-operation exactly-once behavior.

## Recommended fix sequence

1. **Resolve H1:** connect side-effect outcomes to step eligibility and prevent recovery from invoking a step when a known completed/verified-success operation would be repeated. Add a failing regression test first.
2. **Unify persisted-history validation (M1/M2):** validate records on `get_run()` and direct restore; compare row/index fields and reject malformed ordering, duplicate completions, and conflicting state.
3. **Align side-effect lifecycle semantics (M3/M4):** choose retry identity rules and distinguish external outcome verification from approval resolution; align functions, typed records, and docs.
4. **State the concurrency contract (M5):** either guarantee a single writer during recovery in docs/API or implement an atomic lease/admission protocol and test two-connection races. Do not imply the current multi-call sequence is atomic.
5. **Make compatibility discipline explicit (M6/L2):** document version bump and caller-authentication responsibilities; add tests that pin the documented limits.
6. **Reconcile documentation (L1) and low-level storage API contract (L3).**
7. Expand crash-window, malformed-data, migration, and boundary tests before final freeze. Then rerun the complete verification commands.

## Items that can safely be deferred

- An automated failure-probability estimator, cost telemetry, and empirical policy evaluation; current policies can remain explicit caller-estimate heuristics.
- Automatic hashing of Python source or dependency state; it is not reliable for all callables. A caller-provided digest contract can be considered later.
- Distributed leases, process-safe recovery coordination, event compaction, retention, encryption, and backups, provided single-writer/local SQLite limits remain explicit.
- Cached replay, automatic retry, automatic resume, async execution, adapters, sandboxing, and benchmarking.
- Public API cleanup of low-level store methods, if their invariant-bypassing nature is documented and no unsupported guarantees are claimed.

## Readiness verdict

**Ready after high-priority fixes.** The implementation has a coherent local, synchronous foundation and substantial nominal test coverage, but recovery execution should not be considered stabilized while an eligible step can be run despite a recorded successful side effect. The `get_run()` and direct restoration validation gaps should be addressed or explicitly scoped before a final library freeze. No claim of exactly-once execution, process-safe recovery coordination, or empirically optimal checkpointing is supported by this audit.
