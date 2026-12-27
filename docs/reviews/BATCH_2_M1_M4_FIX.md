# Batch 2 — M1–M4 Fixes

## Root causes and resolutions

### M1 — `get_run()` accepted inconsistent persisted histories

**Cause:** `RunResult.from_records()` previously skipped malformed completion payloads and applied completion outputs without checking event identity, lifecycle pairing, duplicate steps, or state collisions. SQLite reads validated JSON models but did not compare event JSON identity fields with indexed columns.

**Resolution:** Added `agentreplay.history.validate_event_history()` as the shared event-history contract. It validates contiguous sequence/order, run identity, unique event IDs, run start before steps, step start/completion/failure pairing, terminal lifecycle consistency, completion payloads, strict JSON outputs, and state-key collisions. `RunResult.from_records()` now reconstructs only from a validated history. Runtime-created `WorkflowRun` records persist ordered `step_names`, enabling `get_run()` to validate declared step order. `SQLiteStore.get_run()` and `list_events()` compare JSON identity fields with indexed columns.

### M2 — Direct checkpoint restoration used weaker validation

**Cause:** Checkpoint restoration had a separate prefix-only event loop that did not enforce all lifecycle invariants used by recovery inspection.

**Resolution:** `inspect_recovery()`, `restore_checkpoint()`, and `get_run()` now use the same authoritative validator. Restoration validates both the full persisted history and the historical checkpoint prefix. The validator allows a valid incomplete history to end with an unmatched step start or step failure, so recovery inspection can classify it conservatively; a checkpoint boundary itself still cannot end inside a step.

### M3 — Retry predicate disagreed with side-effect transitions

**Cause:** `may_execute_again()` treated a confirmed failed operation as reusable, while `start_side_effect()` only accepts `PLANNED` records.

**Resolution:** The same operation ID is now eligible only for its initial planned attempt. A confirmed failed attempt stays recorded and cannot transition back to started. A caller choosing another attempt must create a new operation ID. Unknown outcomes remain ineligible. The guard raises a specific message for confirmed failed records.

### M4 — Approval and external outcome verification were conflated

**Cause:** A `NEEDS_APPROVAL` operation could be changed to `VERIFIED_EXTERNALLY` without persisting a distinct approval decision.

**Resolution:** Added `SideEffectApprovalRecord`, `SideEffectApprovalDecision`, and `SideEffectApprovalStatus`, plus `ReplayRuntime.record_side_effect_approval()`. Approval decisions are written transactionally with approver, timestamp, decision, reason, and optional evidence. They do not change the operation outcome. Verification can record an external outcome while approval remains pending; it does not resolve the approval blocker. An approved decision resolves the approval blocker without claiming the external action succeeded. A rejected decision remains blocking. Neither caller-supplied record authenticates its author or independently verifies evidence.

## Shared history-validation architecture

`src/agentreplay/history.py` depends on record types and strict JSON validation, avoiding imports from runtime, storage, checkpoint, or recovery layers. It returns validated completion events, reconstructed outputs/state, and any final active or failed event.

- `RunResult.from_records()` uses it for `get_run()` reconstruction.
- `inspect_recovery_records()` uses it with the current workflow definition.
- `validate_checkpoint_for_restoration()` uses it for the full run and checkpoint prefix.
- SQLite run/event reads reject mismatches between JSON fields and indexed identity columns before higher-level reconstruction.

The additive `WorkflowRun.step_names` field has an empty default for old/manual records. Runtime-created records populate it. Existing stored rows remain readable without a schema migration. For old/manual rows with no step metadata, `get_run()` can validate structural pairing and state integrity, but cannot infer the declaration’s intended step order without a workflow definition; workflow-aware inspection and restoration still validate against the supplied definition.

## Side-effect retry and approval contracts

- A confirmed failed operation is immutable under its existing operation ID. A new caller-elected attempt needs a new ID.
- Only a planned, not-yet-started operation passes `may_execute_again()` for the existing ID.
- `SideEffectApprovalStatus` is `NOT_REQUIRED`, `PENDING`, `APPROVED`, or `REJECTED`. A typed decision record is persisted in the operation JSON record.
- A pending or rejected approval blocks recovery. External outcome verification does not substitute for approval, and approval does not assert success.
- The approval write uses a SQLite transaction. No SQLite schema version bump was needed; the fields are part of the validated JSON record. Legacy approval-required records load as pending through compatibility defaults, not as approved.

## Changed files

- `src/agentreplay/history.py` — shared event-history validator and reconstruction summary.
- `src/agentreplay/types.py` — persisted step-order metadata and typed approval contracts.
- `src/agentreplay/runtime/result.py` — validated run reconstruction.
- `src/agentreplay/runtime/engine.py` — saves step order and exposes approval recording.
- `src/agentreplay/recovery/inspector.py` — shared validation and approval blocker handling; Batch 1 H1 protections retained.
- `src/agentreplay/checkpoint/compatibility.py` — shared full-history and checkpoint-prefix validation.
- `src/agentreplay/storage/sqlite.py` and `src/agentreplay/storage/protocol.py` — JSON/index checks and transactional approval persistence.
- `src/agentreplay/safety/__init__.py` — consistent retry eligibility and guidance.
- `src/agentreplay/__init__.py` — public exports for approval contracts.
- `tests/integration/test_history_validation.py` — malformed-history, ordering, index mismatch, and direct-restoration cases.
- `tests/integration/test_side_effect_lifecycle.py` — immutable failed attempt, approval/verification separation, rejection, and rollback cases.
- `tests/integration/test_recovery_execution.py` — approval blocker and explicit resolution interaction.
- `tests/unit/test_safety.py` and `tests/unit/test_models.py` — retry and legacy approval defaults.
- `docs/architecture/api.md`, `docs/architecture/recovery-safety.md`, and `docs/architecture/storage.md` — updated contracts and compatibility behavior.

## Regression tests added

History tests cover non-contiguous and JSON/index-mismatched sequences, JSON/index event ID mismatch, duplicate event identity, duplicate/mismatched completion, missing `run.started`, conflicting output keys, malformed completion output, declared step order, run-result mismatch, and direct restoration against invalid history. Side-effect tests cover same-ID retry rejection, new-ID attempt creation, approval persistence/rejection/rollback, verification not resolving approval, explicit approval resolving only the approval blocker, and existing successful/uncertain recovery paths.

## Verification results

Executed from the repository root:

- `\.venv\Scripts\python.exe -m pytest -q` — **130 passed**.
- `\.venv\Scripts\ruff.exe check .` — **passed**.
- `\.venv\Scripts\ruff.exe format --check .` — **passed; 52 files already formatted**.
- `\.venv\Scripts\python.exe -m compileall -q src tests` — **passed**.

## Remaining limitations

- Older/manual run records without persisted `step_names` cannot be checked against a declared step order by `get_run()` alone. Recovery inspection and restoration have the workflow definition and check it.
- Side-effect operation IDs and records remain caller-managed. A new ID identifies a new attempt but does not guarantee the external system will behave idempotently.
- Approval and verification identities/evidence are caller assertions. AgentReplay does not authenticate the caller or independently verify an external service.
- Approval may resolve the approval blocker, but it does not establish the external outcome or promise exactly-once behavior.
- Recovery remains multi-call and synchronous; this batch does not add process coordination or automatic retries/resume.

## API compatibility impact

Existing method signatures remain valid. `WorkflowRun.step_names` is an additive field with a backward-compatible empty default. Three approval types and `ReplayRuntime.record_side_effect_approval()` are additive public APIs. Existing schema-v2 side-effect records load without a database migration; older approval-required records are treated as pending, never approved. The deliberate behavior change is that a confirmed failed operation no longer passes `may_execute_again()` under the same ID.
