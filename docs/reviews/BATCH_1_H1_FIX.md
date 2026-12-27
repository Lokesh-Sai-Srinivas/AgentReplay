# Batch 1 — Recovery Side-Effect Safety (H1)

## Root cause

Recovery inspection categorized side-effect records but did not use `COMPLETED` or externally verified success to constrain `eligible_steps`. `execute_recovery()` invokes each eligible Python step function. A success record attached to an uncompleted step could therefore coexist with a plan that reran the function and repeated its external action.

The existing side-effect contract identifies operations by `run_id` and `step_id`; it has no durable step-attempt identifier. The fix does not infer or invent an attempt association. It conservatively blocks an uncompleted step whenever any successful operation is associated with that exact run and declared step.

## Changed files

- `src/agentreplay/recovery/inspector.py`
  - Revalidates every side-effect model before using it.
  - Fails closed for invalid records, cross-run records, undeclared step names, and duplicate operation IDs.
  - Adds `STEP_HAS_SUCCESSFUL_SIDE_EFFECT` blockers and deterministic stop decisions for every `COMPLETED` operation, and every `VERIFIED_EXTERNALLY` operation with confirmed success, associated with a step that has no durable completion event.
  - Checks all operation records, so one or more successful records block the associated step.
  - Existing uncertain and approval-required handling remains in place.
- `tests/integration/test_recovery_execution.py`
  - Adds recovery inspection/execution regressions for completed success, externally verified success, run isolation, multiple successful operations, contradictory persisted state, and uncorrelatable step IDs.
  - Asserts blocked recovery leaves the workflow step invocation counter unchanged.
- `docs/architecture/recovery-safety.md`
  - Documents run/step correlation, conservative blocking, malformed-record behavior, and the lack of per-attempt correlation.

## Safety behavior

Before the fix, a successful operation record could be reported in the plan while its uncompleted step remained eligible. After the fix, that step is absent from `eligible_steps` and the plan contains a blocker. `execute_recovery()` already rejects plans with blockers, so the workflow function is not invoked.

Records belonging to another run are isolated by `list_side_effects(run_id)`. If a cross-run record is supplied to inspection despite that scope, inspection blocks rather than associating it with the current run. An operation that references a step name not present in the workflow also blocks inspection.

All associated records are evaluated. If multiple operations for one eligible step exist, every successful operation is reported as a blocker. Malformed or contradictory persisted records cause inspection to return a blocked plan through the existing persistence validation path.

A successful operation attached to a step that already has a durable `step.completed` event does not block later steps: that completed step is not eligible for execution. The implementation does not independently verify an operation or reconstruct its step output.

## Regression tests added

- Completed side-effect blocks eligible step execution.
- Externally verified confirmed success blocks eligible step execution.
- A successful operation on another run does not affect the current run.
- Multiple successful operations for eligible steps all produce blockers.
- Contradictory persisted status/outcome blocks inspection and execution.
- An operation referencing an undeclared step blocks inspection and execution.
- Each blocked execution case verifies no step invocation occurred.
- Existing safe recovery tests continue to pass.

## Verification results

Executed from the repository root:

- `\.venv\Scripts\python.exe -m pytest -q` — **113 passed**.
- `\.venv\Scripts\ruff.exe check .` — **passed**.
- `\.venv\Scripts\ruff.exe format --check .` — **passed; 48 files already formatted**.
- `\.venv\Scripts\python.exe -m compileall -q src tests` — **passed**.

## Remaining limitations

- Side-effect records have run/step association but no attempt ID. The conservative block can stop recovery even when an operation was performed outside the currently contemplated attempt; the caller must reconcile this state outside automatic execution.
- Recovery still cannot prove external service state or exactly-once execution. Verification remains caller-supplied.
- The existing multi-call recovery path is not an atomic transaction across processes; this batch does not change concurrency guarantees.

## API compatibility

No public signatures, model fields, database schema, or dependencies changed. Existing APIs remain source-compatible. Recovery plans can now contain an additional blocker code, `STEP_HAS_SUCCESSFUL_SIDE_EFFECT`, and inspection fails closed for malformed or uncorrelatable operation records.
