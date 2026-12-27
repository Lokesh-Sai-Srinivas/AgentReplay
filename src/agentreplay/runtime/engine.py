"""Synchronous explicit-step workflow execution."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from uuid import uuid4

from agentreplay.checkpoint import (
    CHECKPOINT_SCHEMA_VERSION,
    assert_checkpoint_compatible,
    validate_checkpoint_for_restoration,
    workflow_definition_fingerprint,
)
from agentreplay.exceptions import (
    CheckpointBoundaryError,
    CheckpointCompatibilityError,
    CheckpointIntegrityError,
    CheckpointNotFoundError,
    CheckpointRunNotFoundError,
    RecoveryExecutionBlockedError,
    RunAlreadyExistsError,
    SideEffectAlreadyExistsError,
    StaleRecoveryPlanError,
    StepOutputConflictError,
    StorageError,
    WorkflowDefinitionError,
    WorkflowExecutionError,
    WorkflowPersistenceError,
)
from agentreplay.policies import CheckpointContext, CheckpointPolicy, PolicyDecision
from agentreplay.recovery import inspect_recovery_records
from agentreplay.runtime.context import ExecutionContext
from agentreplay.runtime.result import RunResult
from agentreplay.runtime.workflow import Workflow
from agentreplay.serialization import validate_json_object
from agentreplay.storage import ReplayStore, SQLiteStore
from agentreplay.types import (
    Checkpoint,
    CheckpointMetadata,
    CheckpointRestorationResult,
    ExecutionEvent,
    JsonObject,
    JsonValue,
    RecoveryAuthorization,
    RecoveryBlocker,
    RecoveryExecutionResult,
    RecoveryPlan,
    RecoveryStatus,
    SideEffectApprovalRecord,
    SideEffectDefinition,
    SideEffectRecord,
    SideEffectVerification,
    WorkflowRun,
    WorkflowStatus,
)


def _readonly_mapping(value: JsonObject) -> Mapping[str, JsonValue]:
    return MappingProxyType(deepcopy(value))


class ReplayRuntime:
    """Execute synchronous workflows with named steps and durable event history.

    ``storage`` may be a database path or an object implementing ``ReplayStore``.
    This runtime does not automatically resume runs or retry failed steps.
    Checkpoints are explicit snapshots. Recovery execution is opt-in and
    requires the hosting application to ensure exclusive access to the run and
    its side-effect ledger for the entire invocation; competing writers or
    recovery executors are unsupported. Individual SQLite transactions do not
    make a multi-call recovery invocation atomic.
    """

    def __init__(self, storage: str | Path | ReplayStore = ":memory:") -> None:
        if isinstance(storage, (str, Path)):
            self._store: ReplayStore = SQLiteStore(storage)
            self._owns_store = True
        else:
            self._store = storage
            self._owns_store = False

    def close(self) -> None:
        """Close the SQLite connection when this runtime created it."""
        if self._owns_store and isinstance(self._store, SQLiteStore):
            self._store.close()

    def __enter__(self) -> ReplayRuntime:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def execute(
        self,
        workflow: Workflow,
        *,
        inputs: Mapping[str, object] | None = None,
        run_id: str | None = None,
    ) -> RunResult:
        """Run a validated workflow in declaration order and persist each boundary."""
        if not isinstance(workflow, Workflow):
            raise WorkflowDefinitionError("workflow must be a Workflow instance")
        definition = workflow.definition()
        try:
            workflow_inputs = validate_json_object(dict(inputs or {}))
        except (TypeError, ValueError) as exc:
            raise WorkflowDefinitionError(f"Workflow inputs must be a JSON object: {exc}") from exc

        actual_run_id = run_id or str(uuid4())
        run = WorkflowRun(
            run_id=actual_run_id,
            workflow_id=definition.workflow_id,
            workflow_version=definition.version,
            step_names=definition.steps,
            status=WorkflowStatus.CREATED,
            input=workflow_inputs,
        )
        sequence = 0
        created_event = self._event(
            actual_run_id,
            sequence,
            "run.created",
            payload={"workflow_id": definition.workflow_id, "workflow_version": definition.version},
        )
        try:
            self._store.create_run_with_event(run, created_event)
        except RunAlreadyExistsError:
            raise
        except StorageError as exc:
            raise WorkflowPersistenceError(actual_run_id, "run creation", str(exc)) from exc
        sequence += 1

        running = run.model_copy(
            update={"status": WorkflowStatus.RUNNING, "updated_at": self._now()}
        )
        started_event = self._event(actual_run_id, sequence, "run.started")
        try:
            self._store.update_run_with_event(running, started_event)
        except StorageError as exc:
            raise WorkflowPersistenceError(actual_run_id, "run start", str(exc)) from exc
        sequence += 1

        state: JsonObject = deepcopy(workflow_inputs)
        outputs: dict[str, JsonObject] = {}
        completed_events: list[ExecutionEvent] = [created_event, started_event]

        for step in workflow.steps:
            start_event = self._event(
                actual_run_id,
                sequence,
                "step.started",
                step_id=step.name,
                payload={"step_name": step.name},
            )
            self._append_event(actual_run_id, "step start", start_event)
            completed_events.append(start_event)
            sequence += 1

            context = ExecutionContext(
                run_id=actual_run_id,
                workflow_id=definition.workflow_id,
                workflow_version=definition.version,
                current_step=step.name,
                workflow_inputs=workflow_inputs,
                outputs=outputs,
                state=state,
            )
            try:
                raw_output = step.function(context)
                step_output = validate_json_object(raw_output)
                collisions = state.keys() & step_output.keys()
                if collisions:
                    keys = ", ".join(sorted(collisions))
                    raise StepOutputConflictError(
                        f"Step {step.name!r} output would overwrite existing state key(s): {keys}"
                    )
            except Exception as exc:
                self._record_step_failure(
                    run=running,
                    step_name=step.name,
                    error=exc,
                    sequence=sequence,
                )
                raise WorkflowExecutionError(actual_run_id, step.name, str(exc)) from exc

            completed_event = self._event(
                actual_run_id,
                sequence,
                "step.completed",
                step_id=step.name,
                payload={"step_name": step.name, "output": step_output},
            )
            self._append_event(actual_run_id, "step completion", completed_event)
            completed_events.append(completed_event)
            sequence += 1
            outputs[step.name] = deepcopy(step_output)
            state.update(deepcopy(step_output))

        final_result: JsonValue = deepcopy(outputs[workflow.steps[-1].name])
        completed = running.model_copy(
            update={
                "status": WorkflowStatus.COMPLETED,
                "updated_at": self._now(),
                "result": final_result,
            }
        )
        final_event = self._event(
            actual_run_id,
            sequence,
            "run.completed",
            payload={"step_count": len(workflow.steps)},
        )
        try:
            self._store.update_run_with_event(completed, final_event)
        except StorageError as exc:
            raise WorkflowPersistenceError(actual_run_id, "run completion", str(exc)) from exc
        completed_events.append(final_event)
        return RunResult(
            run=completed,
            state=_readonly_mapping(state),
            outputs=MappingProxyType(
                {name: _readonly_mapping(output) for name, output in outputs.items()}
            ),
            events=tuple(completed_events),
        )

    def get_run(self, run_id: str) -> RunResult | None:
        """Inspect a persisted run and reconstruct state from completion events.

        This is read-only inspection; it does not resume execution.
        """
        try:
            run = self._store.get_run(run_id)
            if run is None:
                return None
            return RunResult.from_records(run, self._store.list_events(run_id))
        except StorageError as exc:
            raise WorkflowPersistenceError(run_id, "run inspection", str(exc)) from exc

    def inspect_recovery(self, workflow: Workflow, *, run_id: str) -> RecoveryPlan:
        """Inspect durable history and return a deterministic, read-only recovery plan."""
        if not isinstance(workflow, Workflow):
            raise WorkflowDefinitionError("workflow must be a Workflow instance")
        definition = workflow.definition()
        try:
            run = self._store.get_run(run_id)
            if run is None:
                return RecoveryPlan(
                    run_id=run_id,
                    status=RecoveryStatus.BLOCKED,
                    history_valid=False,
                    blockers=(
                        RecoveryBlocker(
                            code="RUN_NOT_FOUND",
                            reason=f"Workflow run {run_id!r} does not exist",
                        ),
                    ),
                )
            events = self._store.list_events(run_id)
            checkpoints = self._store.list_checkpoints(run_id)
            side_effects = self._store.list_side_effects(run_id)
            return inspect_recovery_records(run, events, checkpoints, side_effects, definition)
        except StorageError as exc:
            return RecoveryPlan(
                run_id=run_id,
                workflow_id=definition.workflow_id,
                workflow_version=definition.version,
                status=RecoveryStatus.BLOCKED,
                history_valid=False,
                blockers=(
                    RecoveryBlocker(
                        code="PERSISTED_HISTORY_UNREADABLE",
                        reason=f"Persisted records could not be validated: {exc}",
                    ),
                ),
            )

    def execute_recovery(
        self,
        workflow: Workflow,
        recovery_plan: RecoveryPlan,
        *,
        authorization: RecoveryAuthorization,
        max_steps: int | None = None,
    ) -> RecoveryExecutionResult:
        """Explicitly execute remaining eligible steps from a validated checkpoint.

        This method requires a caller-created authorization record and a fresh
        inspection plan. It never executes a step that already has a durable
        completion event and never operates on an interrupted active step.
        The caller must ensure exclusive application-level access to this run
        and its side-effect ledger until this call returns. Concurrent writers
        and recovery executors are unsupported; the event sequence constraint
        is not a coordination mechanism for the complete recovery operation.
        """
        if not isinstance(workflow, Workflow):
            raise WorkflowDefinitionError("workflow must be a Workflow instance")
        if not isinstance(recovery_plan, RecoveryPlan):
            raise RecoveryExecutionBlockedError("A typed recovery plan is required")
        if not isinstance(authorization, RecoveryAuthorization):
            raise RecoveryExecutionBlockedError("Explicit RecoveryAuthorization is required")
        if max_steps is not None and (
            isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1
        ):
            raise ValueError("max_steps must be a positive integer when provided")

        definition = workflow.definition()
        current_plan = self.inspect_recovery(workflow, run_id=recovery_plan.run_id)
        if current_plan != recovery_plan:
            raise StaleRecoveryPlanError(
                "Recovery plan no longer matches persisted run, checkpoint, or side-effect state"
            )
        if not recovery_plan.history_valid:
            raise RecoveryExecutionBlockedError(
                "Persisted history is invalid", blockers=recovery_plan.blockers
            )
        if recovery_plan.blockers:
            raise RecoveryExecutionBlockedError(
                "Recovery plan has unresolved blockers", blockers=recovery_plan.blockers
            )
        if recovery_plan.terminal or recovery_plan.persisted_run_status in {
            WorkflowStatus.COMPLETED,
            WorkflowStatus.FAILED,
        }:
            raise RecoveryExecutionBlockedError(
                "Terminal workflow runs cannot be recovery-executed"
            )
        if (
            recovery_plan.interrupted_steps
            or recovery_plan.operations_requiring_verification
            or recovery_plan.operations_requiring_approval
        ):
            raise RecoveryExecutionBlockedError(
                "Recovery plan contains unresolved operation outcomes"
            )
        checkpoint = recovery_plan.latest_checkpoint
        if checkpoint is None:
            raise RecoveryExecutionBlockedError(
                "Recovery execution requires a compatible persisted checkpoint",
                blockers=(
                    RecoveryBlocker(
                        code="MISSING_COMPATIBLE_CHECKPOINT",
                        reason="No compatible checkpoint is available for state restoration",
                    ),
                ),
            )

        restored = self.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
        if restored.run_id != recovery_plan.run_id:
            raise RecoveryExecutionBlockedError("Checkpoint run association changed")
        if restored.state != checkpoint.state:
            raise RecoveryExecutionBlockedError("Restored checkpoint state changed")

        try:
            run = self._store.get_run(recovery_plan.run_id)
            if run is None:
                raise StaleRecoveryPlanError("Persisted run disappeared after inspection")
            persisted_events = self._store.list_events(run.run_id)
        except StorageError as exc:
            raise WorkflowPersistenceError(
                recovery_plan.run_id, "recovery pre-execution validation", str(exc)
            ) from exc

        completed_events = [
            event for event in persisted_events if event.event_type == "step.completed"
        ]
        completed_names = tuple(event.payload.get("step_name") for event in completed_events)
        if completed_names != recovery_plan.durable_completed_steps:
            raise StaleRecoveryPlanError("Durable completed-step history changed")
        expected_remaining = definition.steps[len(completed_names) :]
        if recovery_plan.eligible_steps != expected_remaining:
            raise RecoveryExecutionBlockedError(
                "Recovery plan does not identify the exact ordered remaining steps"
            )

        outputs: dict[str, JsonObject] = {}
        for event in completed_events:
            step_name = event.payload["step_name"]
            outputs[step_name] = deepcopy(event.payload["output"])
        state: JsonObject = deepcopy(restored.state)
        for event in completed_events[restored.completed_step_position :]:
            output = event.payload["output"]
            if state.keys() & output.keys():
                raise RecoveryExecutionBlockedError(
                    "Durable outputs after the checkpoint conflict with restored state"
                )
            state.update(deepcopy(output))
        if state != recovery_plan.restored_state:
            raise StaleRecoveryPlanError(
                "Recovery plan restored state differs from persisted history"
            )

        selected_steps = recovery_plan.eligible_steps
        if max_steps is not None:
            selected_steps = selected_steps[:max_steps]
        if run.status in {WorkflowStatus.CREATED, WorkflowStatus.PENDING}:
            started = run.model_copy(
                update={"status": WorkflowStatus.RUNNING, "updated_at": self._now()}
            )
            start_event = self._event(run.run_id, len(persisted_events), "run.started")
            try:
                self._store.update_run_with_event(started, start_event)
            except StorageError as exc:
                raise WorkflowPersistenceError(run.run_id, "recovery run start", str(exc)) from exc
            run = started
            persisted_events.append(start_event)

        invocation_start = len(persisted_events)
        authorization_event = self._event(
            run.run_id,
            invocation_start,
            "recovery.authorized",
            payload={
                "authorization_id": authorization.authorization_id,
                "authorized_by": authorization.authorized_by,
                "reason": authorization.reason,
                "checkpoint_id": checkpoint.checkpoint_id,
                "selected_steps": list(selected_steps),
            },
        )
        self._append_event(run.run_id, "recovery authorization", authorization_event)
        execution_started = self._event(
            run.run_id,
            invocation_start + 1,
            "recovery.execution.started",
            payload={
                "authorization_id": authorization.authorization_id,
                "checkpoint_id": checkpoint.checkpoint_id,
                "max_steps": max_steps,
            },
        )
        self._append_event(run.run_id, "recovery execution start", execution_started)

        sequence = invocation_start + 2
        executed: list[str] = []
        invocation_events = [authorization_event, execution_started]
        for step_name in selected_steps:
            step = workflow.steps[definition.steps.index(step_name)]
            start_event = self._event(
                run.run_id,
                sequence,
                "step.started",
                step_id=step.name,
                payload={
                    "step_name": step.name,
                    "recovery_authorization_id": authorization.authorization_id,
                },
            )
            self._append_event(run.run_id, "recovery step start", start_event)
            invocation_events.append(start_event)
            sequence += 1
            context = ExecutionContext(
                run_id=run.run_id,
                workflow_id=definition.workflow_id,
                workflow_version=definition.version,
                current_step=step.name,
                workflow_inputs=run.input,
                outputs=outputs,
                state=state,
            )
            try:
                step_output = validate_json_object(step.function(context))
                collisions = state.keys() & step_output.keys()
                if collisions:
                    raise StepOutputConflictError(
                        f"Step {step.name!r} output would overwrite existing state key(s): "
                        f"{', '.join(sorted(collisions))}"
                    )
            except Exception as exc:
                self._record_step_failure(
                    run=run,
                    step_name=step.name,
                    error=exc,
                    sequence=sequence,
                    recovery_authorization_id=authorization.authorization_id,
                )
                try:
                    failed_run = self._store.get_run(run.run_id)
                    final_events = self._store.list_events(run.run_id)
                except StorageError as storage_error:
                    raise WorkflowPersistenceError(
                        run.run_id, "recovery failure inspection", str(storage_error)
                    ) from storage_error
                if failed_run is None:
                    raise WorkflowPersistenceError(
                        run.run_id, "recovery failure inspection", "Persisted run disappeared"
                    ) from None
                invocation_events = final_events[invocation_start:]
                return RecoveryExecutionResult(
                    run_id=run.run_id,
                    authorization_id=authorization.authorization_id,
                    checkpoint_id=checkpoint.checkpoint_id,
                    executed_steps=tuple(executed),
                    run_status=failed_run.status,
                    state=state,
                    failed_step=step.name,
                    failure_type=type(exc).__name__,
                    failure_message=str(exc),
                    events=tuple(invocation_events),
                )
            completed_event = self._event(
                run.run_id,
                sequence,
                "step.completed",
                step_id=step.name,
                payload={
                    "step_name": step.name,
                    "output": step_output,
                    "recovery_authorization_id": authorization.authorization_id,
                },
            )
            self._append_event(run.run_id, "recovery step completion", completed_event)
            invocation_events.append(completed_event)
            sequence += 1
            outputs[step.name] = deepcopy(step_output)
            state.update(deepcopy(step_output))
            executed.append(step.name)

        workflow_completed = len(completed_names) + len(executed) == len(definition.steps)
        if workflow_completed:
            result = deepcopy(outputs[definition.steps[-1]])
            completed_run = run.model_copy(
                update={
                    "status": WorkflowStatus.COMPLETED,
                    "updated_at": self._now(),
                    "result": result,
                }
            )
            final_event = self._event(
                run.run_id,
                sequence,
                "run.completed",
                payload={
                    "step_count": len(definition.steps),
                    "recovery_authorization_id": authorization.authorization_id,
                },
            )
            try:
                self._store.update_run_with_event(completed_run, final_event)
            except StorageError as exc:
                raise WorkflowPersistenceError(
                    run.run_id, "recovery run completion", str(exc)
                ) from exc
            invocation_events.append(final_event)
            run = completed_run
        else:
            invocation_completed = self._event(
                run.run_id,
                sequence,
                "recovery.execution.completed",
                payload={
                    "authorization_id": authorization.authorization_id,
                    "executed_steps": list(executed),
                    "remaining_steps": list(
                        definition.steps[len(completed_names) + len(executed) :]
                    ),
                },
            )
            self._append_event(run.run_id, "recovery execution completion", invocation_completed)
            invocation_events.append(invocation_completed)

        return RecoveryExecutionResult(
            run_id=run.run_id,
            authorization_id=authorization.authorization_id,
            checkpoint_id=checkpoint.checkpoint_id,
            executed_steps=tuple(executed),
            run_status=run.status,
            state=state,
            workflow_completed=workflow_completed,
            events=tuple(invocation_events),
        )

    def create_checkpoint(
        self,
        workflow: Workflow,
        *,
        run_id: str,
        completed_step_position: int,
    ) -> Checkpoint:
        """Persist state at a durable completed-step boundary; this never resumes a run.

        ``completed_step_position`` is a count: zero snapshots workflow inputs,
        one snapshots state after the first declared step, and so on.
        """
        definition = workflow.definition()
        if isinstance(completed_step_position, bool) or not isinstance(
            completed_step_position, int
        ):
            raise CheckpointBoundaryError("Completed-step position must be an integer")
        if completed_step_position < 0 or completed_step_position > len(definition.steps):
            raise CheckpointBoundaryError(
                "Completed-step position is outside the workflow definition"
            )
        try:
            run = self._store.get_run(run_id)
            if run is None:
                raise CheckpointRunNotFoundError(f"Workflow run {run_id!r} does not exist")
            if (
                run.workflow_id != definition.workflow_id
                or run.workflow_version != definition.version
            ):
                raise CheckpointCompatibilityError(
                    "Workflow ID or declared version does not match the persisted run"
                )
            events = self._store.list_events(run_id)
            completed_events = [event for event in events if event.event_type == "step.completed"]
            if len(completed_events) < completed_step_position:
                raise CheckpointBoundaryError(
                    "Requested checkpoint position has no durable completed-step events"
                )

            state = deepcopy(run.input)
            for position, event in enumerate(completed_events[:completed_step_position], start=1):
                expected_step_name = definition.steps[position - 1]
                step_name = event.payload.get("step_name")
                output = event.payload.get("output")
                if step_name != expected_step_name or not isinstance(output, dict):
                    raise CheckpointBoundaryError(
                        "Persisted completed-step events do not match the workflow definition"
                    )
                if state.keys() & output.keys():
                    raise CheckpointBoundaryError(
                        "Persisted step output conflicts with accumulated workflow state"
                    )
                state.update(deepcopy(output))

            if completed_step_position:
                boundary_event = completed_events[completed_step_position - 1]
            else:
                boundary_event = next(
                    (event for event in events if event.event_type == "run.started"),
                    next((event for event in events if event.event_type == "run.created"), None),
                )
                if boundary_event is None:
                    raise CheckpointBoundaryError("Run has no durable creation event")

            existing = self._store.list_checkpoints(run_id)
            checkpoint = Checkpoint(
                run_id=run_id,
                checkpoint_sequence=len(existing),
                workflow_id=definition.workflow_id,
                workflow_version=definition.version,
                workflow_definition_fingerprint=workflow_definition_fingerprint(definition),
                completed_step_position=completed_step_position,
                schema_version=CHECKPOINT_SCHEMA_VERSION,
                state=state,
                metadata=CheckpointMetadata(
                    workflow_version=definition.version,
                    last_event_sequence=boundary_event.sequence,
                ),
            )
            self._store.save_checkpoint(checkpoint)
            return checkpoint
        except StorageError as exc:
            raise WorkflowPersistenceError(run_id, "checkpoint creation", str(exc)) from exc

    def get_checkpoint(
        self,
        checkpoint_id: str,
        *,
        workflow: Workflow | None = None,
    ) -> Checkpoint | None:
        """Retrieve one checkpoint, optionally requiring workflow compatibility."""
        try:
            checkpoint = self._store.get_checkpoint(checkpoint_id)
            if checkpoint is not None and workflow is not None:
                assert_checkpoint_compatible(checkpoint, workflow.definition())
            return checkpoint
        except StorageError as exc:
            raise WorkflowPersistenceError(checkpoint_id, "checkpoint retrieval", str(exc)) from exc

    def restore_checkpoint(
        self,
        workflow: Workflow,
        *,
        checkpoint_id: str,
    ) -> CheckpointRestorationResult:
        """Return an isolated checkpoint snapshot after validating its full contract.

        This method does not resume a run, execute a step, or fall back to another
        checkpoint. The requested checkpoint ID is the only restoration candidate.
        """
        if not isinstance(workflow, Workflow):
            raise WorkflowDefinitionError("workflow must be a Workflow instance")
        definition = workflow.definition()
        try:
            checkpoint = self._store.get_checkpoint(checkpoint_id)
            if checkpoint is None:
                raise CheckpointNotFoundError(f"Checkpoint {checkpoint_id!r} does not exist")
            run = self._store.get_run(checkpoint.run_id)
            if run is None:
                raise CheckpointIntegrityError("Checkpoint references a missing workflow run")
            events = self._store.list_events(checkpoint.run_id)
        except StorageError as exc:
            raise CheckpointIntegrityError(
                f"Persisted checkpoint or run history could not be validated: {exc}"
            ) from exc
        return validate_checkpoint_for_restoration(checkpoint, run, events, definition)

    def create_side_effect(self, definition: SideEffectDefinition) -> SideEffectRecord:
        """Persist a planned external operation without executing it."""
        try:
            return self._store.create_side_effect(definition)
        except SideEffectAlreadyExistsError:
            raise
        except StorageError as exc:
            raise WorkflowPersistenceError(
                definition.run_id, "side-effect creation", str(exc)
            ) from exc

    def start_side_effect(self, operation_id: str) -> SideEffectRecord:
        """Record that the caller is about to perform an external operation."""
        return self._side_effect_transition(operation_id, "start", self._store.start_side_effect)

    def complete_side_effect(self, operation_id: str) -> SideEffectRecord:
        """Record a caller-confirmed successful operation outcome."""
        return self._side_effect_transition(
            operation_id, "completion", self._store.complete_side_effect
        )

    def fail_side_effect(self, operation_id: str) -> SideEffectRecord:
        """Record a caller-confirmed failed operation outcome."""
        return self._side_effect_transition(operation_id, "failure", self._store.fail_side_effect)

    def mark_side_effect_unknown(self, operation_id: str) -> SideEffectRecord:
        """Record that an operation started but its external outcome is unknown."""
        return self._side_effect_transition(
            operation_id, "unknown outcome", self._store.mark_side_effect_unknown
        )

    def require_side_effect_approval(self, operation_id: str) -> SideEffectRecord:
        """Record that an operation needs explicit human or application approval."""
        return self._side_effect_transition(
            operation_id, "approval requirement", self._store.require_side_effect_approval
        )

    def record_side_effect_approval(
        self,
        operation_id: str,
        approval: SideEffectApprovalRecord,
    ) -> SideEffectRecord:
        """Persist a caller-supplied approval/rejection without asserting an outcome."""
        try:
            return self._store.record_side_effect_approval(operation_id, approval)
        except StorageError as exc:
            raise WorkflowPersistenceError(operation_id, "side-effect approval", str(exc)) from exc

    def verify_side_effect(
        self,
        operation_id: str,
        verification: SideEffectVerification,
    ) -> SideEffectRecord:
        """Persist caller-supplied external outcome verification and its evidence."""
        try:
            return self._store.verify_side_effect(operation_id, verification)
        except StorageError as exc:
            raise WorkflowPersistenceError(
                operation_id, "side-effect verification", str(exc)
            ) from exc

    def get_side_effect(self, operation_id: str) -> SideEffectRecord | None:
        try:
            return self._store.get_side_effect(operation_id)
        except StorageError as exc:
            raise WorkflowPersistenceError(
                operation_id, "side-effect inspection", str(exc)
            ) from exc

    def list_side_effects(self, run_id: str) -> list[SideEffectRecord]:
        """List persisted operation records for one workflow run."""
        try:
            return self._store.list_side_effects(run_id)
        except StorageError as exc:
            raise WorkflowPersistenceError(run_id, "side-effect listing", str(exc)) from exc

    def _side_effect_transition(self, operation_id: str, operation: str, transition):
        try:
            return transition(operation_id)
        except StorageError as exc:
            raise WorkflowPersistenceError(
                operation_id, f"side-effect {operation}", str(exc)
            ) from exc

    def list_checkpoints(
        self,
        run_id: str,
        *,
        workflow: Workflow | None = None,
    ) -> list[Checkpoint]:
        """List checkpoints in sequence order, optionally checking compatibility."""
        try:
            checkpoints = self._store.list_checkpoints(run_id)
            if workflow is not None:
                definition = workflow.definition()
                for checkpoint in checkpoints:
                    assert_checkpoint_compatible(checkpoint, definition)
            return checkpoints
        except StorageError as exc:
            raise WorkflowPersistenceError(run_id, "checkpoint listing", str(exc)) from exc

    def apply_checkpoint_policy(
        self,
        workflow: Workflow,
        *,
        run_id: str,
        completed_step_position: int,
        policy: CheckpointPolicy,
        failure_probability: float | None = None,
    ) -> PolicyDecision:
        """Evaluate a policy at a durable boundary and create a checkpoint if due.

        Execution remains caller-controlled. Repeated calls at an existing
        checkpoint boundary return the same recommendation without duplicate writes.
        """
        definition = workflow.definition()
        if isinstance(completed_step_position, bool) or not isinstance(
            completed_step_position, int
        ):
            raise CheckpointBoundaryError("Completed-step position must be an integer")
        if completed_step_position < 0 or completed_step_position > len(definition.steps):
            raise CheckpointBoundaryError(
                "Completed-step position is outside the workflow definition"
            )
        try:
            run = self._store.get_run(run_id)
            if run is None:
                raise CheckpointRunNotFoundError(f"Workflow run {run_id!r} does not exist")
            if (
                run.workflow_id != definition.workflow_id
                or run.workflow_version != definition.version
            ):
                raise CheckpointCompatibilityError(
                    "Workflow ID or declared version does not match the persisted run"
                )
            events = self._store.list_events(run_id)
            completed = [event for event in events if event.event_type == "step.completed"]
            if len(completed) < completed_step_position:
                raise CheckpointBoundaryError(
                    "Requested policy position has no durable completed-step events"
                )
            for position, event in enumerate(completed[:completed_step_position]):
                if event.payload.get("step_name") != definition.steps[position]:
                    raise CheckpointBoundaryError(
                        "Persisted completed-step events do not match the workflow definition"
                    )

            checkpoints = self._store.list_checkpoints(run_id)
            latest = checkpoints[-1] if checkpoints else None
            previous_position = latest.completed_step_position if latest else 0
            if completed_step_position < previous_position:
                raise CheckpointBoundaryError(
                    "Policy position cannot precede the latest checkpoint boundary"
                )
            start = previous_position
            step_names = tuple(
                event.payload["step_name"] for event in completed[start:completed_step_position]
            )
            if latest is None:
                boundary_sequence = (
                    completed[completed_step_position - 1].sequence
                    if completed_step_position
                    else 1
                )
                events_since = sum(event.sequence <= boundary_sequence for event in events)
            else:
                created_event = next(
                    (
                        event
                        for event in reversed(events)
                        if event.event_type == "checkpoint.created"
                        and event.payload.get("checkpoint_id") == latest.checkpoint_id
                    ),
                    None,
                )
                events_since = sum(
                    created_event is None or event.sequence > created_event.sequence
                    for event in events
                )

            context = CheckpointContext(
                completed_steps=completed_step_position,
                events_since_checkpoint=events_since,
                failure_probability=failure_probability,
                step_names_since_checkpoint=step_names,
            )
            decision = policy.decide(context)
            if not decision.should_checkpoint:
                return decision
            existing = next(
                (
                    item
                    for item in checkpoints
                    if item.completed_step_position == completed_step_position
                ),
                None,
            )
            if existing is not None:
                return replace(decision, checkpoint_id=existing.checkpoint_id)
            checkpoint = self.create_checkpoint(
                workflow,
                run_id=run_id,
                completed_step_position=completed_step_position,
            )
            return replace(
                decision,
                checkpoint_created=True,
                checkpoint_id=checkpoint.checkpoint_id,
            )
        except StorageError as exc:
            raise WorkflowPersistenceError(
                run_id, "checkpoint policy application", str(exc)
            ) from exc

    def _record_step_failure(
        self,
        *,
        run: WorkflowRun,
        step_name: str,
        error: Exception,
        sequence: int,
        recovery_authorization_id: str | None = None,
    ) -> None:
        failure_payload: JsonObject = {
            "step_name": step_name,
            "error_type": type(error).__name__,
            "message": str(error),
        }
        if recovery_authorization_id is not None:
            failure_payload["recovery_authorization_id"] = recovery_authorization_id
        failure_event = self._event(
            run.run_id,
            sequence,
            "step.failed",
            step_id=step_name,
            payload=failure_payload,
        )
        try:
            self._store.append_event(failure_event)
            failed_run = run.model_copy(
                update={"status": WorkflowStatus.FAILED, "updated_at": self._now()}
            )
            self._store.update_run_with_event(
                failed_run,
                self._event(
                    run.run_id,
                    sequence + 1,
                    "run.failed",
                    payload={
                        "step_name": step_name,
                        **(
                            {"recovery_authorization_id": recovery_authorization_id}
                            if recovery_authorization_id is not None
                            else {}
                        ),
                    },
                ),
            )
        except StorageError as storage_error:
            persistence_error = WorkflowPersistenceError(
                run.run_id,
                "step failure recording",
                str(storage_error),
                storage_error=storage_error,
            )
            raise persistence_error from error

    def _append_event(self, run_id: str, operation: str, event: ExecutionEvent) -> None:
        try:
            self._store.append_event(event)
        except StorageError as exc:
            raise WorkflowPersistenceError(run_id, operation, str(exc)) from exc

    @staticmethod
    def _event(
        run_id: str,
        sequence: int,
        event_type: str,
        *,
        step_id: str | None = None,
        payload: JsonObject | None = None,
    ) -> ExecutionEvent:
        return ExecutionEvent(
            run_id=run_id,
            sequence=sequence,
            event_type=event_type,
            occurred_at=ReplayRuntime._now(),
            step_id=step_id,
            payload=payload or {},
        )

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)
