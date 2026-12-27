# Runtime API

## Workflow declaration

`Workflow(name, workflow_id=None, version="1")` uses its name as the default stable workflow ID. Steps are registered with `@workflow.step(name="...")` and run sequentially in declaration order. Empty workflows, blank names/versions, and duplicate step names are rejected before a run is created.

```python
workflow = Workflow("research", version="1")


@workflow.step(name="collect")
def collect(context):
    return {"documents": [context["topic"]]}


@workflow.step(name="summarize")
def summarize(context):
    return {"summary": ", ".join(context.get("documents"))}
```

Each step takes one `ExecutionContext` and returns a JSON object. Output keys add to accumulated state. A collision with workflow inputs or any prior step output raises `StepOutputConflictError`; it never silently overwrites values.

## Execution and inspection

`ReplayRuntime(storage=":memory:")` accepts a database path or a `ReplayStore`. `execute(workflow, *, inputs=None, run_id=None)` returns `RunResult` for successful runs. `inputs` is typed as `Mapping[str, object] | None`; omitting it behaves as an empty input mapping. A supplied mapping must still contain only strict JSON values. If `run_id` is omitted, the runtime generates a UUID; caller-supplied run IDs must be unique, and reusing one raises `RunAlreadyExistsError`. `get_run(run_id)` reconstructs persisted event history and state for inspection only. Runtime-created run records retain ordered step names so reconstruction validates declared order without a workflow argument; older or manually created records without that metadata receive structural event validation, while workflow-aware recovery and restoration validate against the supplied definition.

`ExecutionContext` implements read-only mapping access to accumulated state and also exposes `run_id`, `workflow_id`, `workflow_version`, `current_step`, `workflow_inputs`, `outputs`, and `state`. Accessors return copied snapshots so changes in a step cannot mutate recorded state.

`RunResult` exposes `run`, `run_id`, `workflow_id`, `workflow_version`, `status`, `result`, `state`, `outputs`, and ordered `events`. Successful runs use the final step output as `result`.

## Checkpoints

`runtime.create_checkpoint(workflow, run_id=..., completed_step_position=...)` explicitly snapshots a durable boundary. The position is a count: zero means workflow inputs, one means state after the first declared step, and so on. The runtime derives state from persisted events; callers cannot submit arbitrary checkpoint state. Creation fails for an unknown run, a position without corresponding durable step completion, or a run whose workflow ID/version does not match.

`runtime.get_checkpoint(checkpoint_id, workflow=None)` retrieves one validated record. `runtime.list_checkpoints(run_id, workflow=None)` lists records in checkpoint-sequence order. Supplying a workflow to either method checks its ID, declared version, ordered-step definition fingerprint, schema version, and checkpoint position. `workflow_definition_fingerprint(definition)` exposes the stable SHA-256 fingerprint contract.

Checkpoint creation atomically stores the checkpoint and a `checkpoint.created` event. This API does not resume or replay a workflow, retry a step, or establish exactly-once external execution. A completed-step event records the step result; it does not independently prove the outcome of an external side effect.

`runtime.restore_checkpoint(workflow, checkpoint_id=...)` validates the exact requested checkpoint and returns a `CheckpointRestorationResult` containing an isolated state snapshot, workflow identity/fingerprint, completed-step position, and validation flags. It rejects missing, legacy, malformed, corrupted, or incompatible checkpoints; it never falls back to another checkpoint. Restoration reads and validates state only. It does not invoke workflow steps or external operations.

The workflow fingerprint is SHA-256 over canonical `workflow_id`, `name`, declared `version`, and ordered step names. It does not include step function bodies, closures, dependencies, or external configuration. Authors must increment the declared version when those change in a way that affects behavior or compatibility. `RecoveryAuthorization.authorized_by` is supplied by the caller and is an audit assertion, not authenticated identity or access control. The hosting application must enforce authorization; an authorization record does not establish side-effect safety.

## Failures

A step exception or invalid/colliding output during ordinary `execute()` stops execution, records failure events, marks the run failed, and raises `WorkflowExecutionError(run_id, step_name)` from the original exception. Prior successful output events remain available through `get_run`. Ordinary execution has no retries or implicit resume behavior; the separate recovery executor is explicit and caller-authorized.

Required persistence failures raise `WorkflowPersistenceError`; they are never ignored. When storage fails, the run may remain at its last persisted status. Storage failures during failure recording carry the step exception as the cause and expose the storage error as `storage_error` on the persistence exception.

## Adaptive checkpoint policies

Policies are explicit decision helpers; they do not alter `execute()`. `FixedCheckpointPolicy(every_n_steps=...)` recommends at positive step positions divisible by the interval. `ReplayCostCheckpointPolicy(checkpoint_cost, step_costs={}, missing_step_cost=0.0)` sums configured estimates for completed steps since the latest checkpoint. Missing estimates deterministically use the configured fallback, which defaults to zero and is called out in the decision reason.

`RiskAwareCheckpointPolicy` uses the configurable heuristic `failure_probability * estimated_replay_cost >= checkpoint_cost`. Pass the probability to `ReplayRuntime.apply_checkpoint_policy(..., failure_probability=...)`; it must be between zero and one. This is an inspectable heuristic, not an optimality claim. Cost estimates and checkpoint overhead use caller-defined units.

`PolicyDecision` reports the recommendation, policy name, reason, current completed-step position, replay and checkpoint cost estimates, threshold, and probability when applicable. `apply_checkpoint_policy(workflow, run_id=..., completed_step_position=..., policy=...)` evaluates at a persisted boundary and creates the checkpoint only when recommended. Repeating an application at an already checkpointed boundary does not create a duplicate. The caller controls when to evaluate; execution does not resume or replay.

## Recovery inspection

`runtime.inspect_recovery(workflow, run_id=...)` reads the persisted run, ordered events, checkpoints, and side-effect records. It returns a typed `RecoveryPlan` with run status, latest compatible checkpoint, validated restored state, durable completions after the checkpoint, interrupted steps, the ordered remaining steps eligible for an explicitly authorized invocation, decisions, and blockers. A mismatched workflow version or identity is reported as incompatible; malformed or inconsistent history is blocked.

Checkpoint selection in recovery inspection uses the same compatibility, run-association, boundary, and state-integrity validation as `restore_checkpoint()`.

An unmatched `step.started` is marked outcome-uncertain. The inspector does not infer failure or list that step for execution. Side-effect records in started, unknown, or verification-required states produce verification blockers; approval-required records produce approval blockers. The current `Workflow` API has no validated idempotency declaration, so inspection does not assume any step can safely be repeated.

`runtime.execute_recovery(workflow, recovery_plan, authorization=..., max_steps=None)` is the explicit opt-in execution API. `authorization` must be a `RecoveryAuthorization` with caller identity and reason. The method compares the supplied plan with a fresh inspection, validates its checkpoint, restored state, and ordered remaining steps, then executes at most `max_steps` remaining steps (all eligible steps by default). It persists authorization and execution audit events plus each ordinary step start/completion boundary. Stale plans and unresolved blockers are rejected. A step or persistence failure stops the invocation; step failures return a structured `RecoveryExecutionResult` with the failed step and error details. This API does not retry or repeat interrupted steps, execute tracked side effects, or guarantee exactly-once behavior. Each repeated invocation requires a fresh plan and new explicit authorization.

The hosting application must provide exclusive access to the affected run and its side-effect ledger for the entire recovery invocation. Concurrent writers and recovery executors are unsupported. SQLite uniqueness and per-write transactions do not make the multi-call recovery sequence atomic or provide cross-process coordination.

## Side-effect records

`SideEffectDefinition` declares a stable operation ID, run/step association, operation type, description, optional idempotency classification/key, request, and provenance. `runtime.create_side_effect(definition)` persists it in the planned state; it does not run the external operation. The caller explicitly records lifecycle transitions with `start_side_effect()`, `complete_side_effect()`, `fail_side_effect()`, `mark_side_effect_unknown()`, or `require_side_effect_approval()`. Transitions must follow the persisted state machine and are retained in the operation record.

`runtime.verify_side_effect(operation_id, SideEffectVerification(...))` records an outcome supplied by the caller, including `verified_by`, time, confirmed outcome, and optional evidence reference/data. AgentReplay stores that assertion; it does not contact or independently verify an external service. `runtime.record_side_effect_approval(operation_id, SideEffectApprovalRecord(...))` stores a distinct approved/rejected application decision, identity, timestamp, reason, and optional evidence. Verification does not resolve pending approval; approval does not assert that an operation succeeded. A pending or rejected approval continues to block recovery. Neither record authenticates the caller.

Low-level `ReplayStore` mutation methods persist records and events but can bypass runtime lifecycle validation. Direct storage callers own run/event/status consistency. Prefer runtime methods for workflow-aware operations.

The first operation attempt uses its planned operation ID. A confirmed failed attempt remains immutable under that ID; a caller-elected later attempt must use a new operation ID. The guard `require_safe_to_execute()` only permits starting a planned, not-yet-started operation and does not perform an attempt. `IdempotencyClassification` is descriptive metadata and does not authorize retries or guarantee external behavior.

Step output and checkpoint state must be plain JSON objects: finite numbers, strings, booleans, null, lists, and string-keyed objects. Tuples, custom objects, non-finite numbers, and excessively nested data are rejected. A persisted run can be inspected after restart; continuation is available only through the explicit recovery API after its safety checks.
