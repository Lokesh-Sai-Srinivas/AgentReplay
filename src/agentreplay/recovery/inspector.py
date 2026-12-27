"""Read-only recovery inspection over durable run records."""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from pydantic import ValidationError

from agentreplay.checkpoint import validate_checkpoint_for_restoration
from agentreplay.exceptions import CheckpointCompatibilityError, CheckpointIntegrityError
from agentreplay.history import HistoryValidationError, validate_event_history
from agentreplay.types import (
    Checkpoint,
    ExecutionEvent,
    InterruptedStep,
    RecoveryAction,
    RecoveryBlocker,
    RecoveryDecision,
    RecoveryPlan,
    RecoveryStatus,
    SideEffectApprovalStatus,
    SideEffectOutcome,
    SideEffectRecord,
    SideEffectStatus,
    SideEffectVerificationStatus,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowStatus,
)


def _decision(
    run: WorkflowRun,
    action: RecoveryAction,
    reason: str,
    *,
    step_name: str | None = None,
    evidence: dict | None = None,
) -> RecoveryDecision:
    identity = f"{run.run_id}:{action.value}:{step_name or ''}:{reason}"
    return RecoveryDecision(
        decision_id=str(uuid5(NAMESPACE_URL, f"agentreplay:recovery:{identity}")),
        run_id=run.run_id,
        action=action,
        reason=reason,
        step_id=step_name,
        evidence=evidence or {},
        decided_at=run.updated_at,
    )


def _blocked_plan(run_id: str, reason: str, code: str) -> RecoveryPlan:
    blocker = RecoveryBlocker(code=code, reason=reason)
    return RecoveryPlan(
        run_id=run_id,
        status=RecoveryStatus.BLOCKED,
        blockers=(blocker,),
        history_valid=False,
    )


def inspect_recovery_records(
    run: WorkflowRun,
    events: list[ExecutionEvent],
    checkpoints: list[Checkpoint],
    side_effects: list[SideEffectRecord],
    definition: WorkflowDefinition,
) -> RecoveryPlan:
    """Validate history and produce a deterministic, non-executable recovery plan."""
    if run.workflow_id != definition.workflow_id or run.workflow_version != definition.version:
        return RecoveryPlan(
            run_id=run.run_id,
            workflow_id=run.workflow_id,
            workflow_version=run.workflow_version,
            status=RecoveryStatus.INCOMPATIBLE,
            persisted_run_status=run.status,
            blockers=(
                RecoveryBlocker(
                    code="WORKFLOW_DEFINITION_INCOMPATIBLE",
                    reason="Supplied workflow ID or declared version does not match the run",
                ),
            ),
            decisions=(
                _decision(
                    run,
                    RecoveryAction.STOP,
                    "Supplied workflow ID or declared version does not match the run",
                ),
            ),
        )

    try:
        history = validate_event_history(run, events, definition)
    except HistoryValidationError as exc:
        return _blocked_plan(run.run_id, str(exc), "MALFORMED_HISTORY")

    completed_events = list(history.completed_events)
    completed_names = tuple(event.payload["step_name"] for event in completed_events)
    failed_event = history.failed_event
    active_event = history.active_event

    compatible: list[Checkpoint] = []
    validated_states: dict[str, dict] = {}
    checkpoint_ids = {checkpoint.checkpoint_id for checkpoint in checkpoints}
    for event in events:
        if event.event_type == "checkpoint.created":
            checkpoint_id = event.payload.get("checkpoint_id")
            if checkpoint_id not in checkpoint_ids:
                return _blocked_plan(
                    run.run_id,
                    "Checkpoint event has no persisted checkpoint record",
                    "ORPHAN_CHECKPOINT_EVENT",
                )
            checkpoint = next(item for item in checkpoints if item.checkpoint_id == checkpoint_id)
            if (
                event.payload.get("checkpoint_sequence") != checkpoint.checkpoint_sequence
                or event.payload.get("completed_step_position")
                != checkpoint.completed_step_position
            ):
                return _blocked_plan(
                    run.run_id,
                    "Checkpoint event does not match its persisted record",
                    "CHECKPOINT_EVENT_MISMATCH",
                )
    for checkpoint in checkpoints:
        try:
            restoration = validate_checkpoint_for_restoration(checkpoint, run, events, definition)
        except CheckpointCompatibilityError:
            continue
        except CheckpointIntegrityError as exc:
            return _blocked_plan(
                run.run_id,
                str(exc),
                "CHECKPOINT_INTEGRITY_FAILURE",
            )
        compatible.append(checkpoint)
        validated_states[checkpoint.checkpoint_id] = dict(restoration.state)

    latest = max(compatible, key=lambda item: item.checkpoint_sequence, default=None)
    checkpoint_position = latest.completed_step_position if latest else 0
    if latest:
        base_state = validated_states[latest.checkpoint_id]
    else:
        base_state = dict(run.input)
    after_names = completed_names[checkpoint_position:]
    for event in completed_events[checkpoint_position:]:
        output = event.payload["output"]
        if base_state.keys() & output.keys():
            return _blocked_plan(
                run.run_id, "Completed step output overwrites restored state", "STATE_CONFLICT"
            )
        base_state.update(output)

    operation_by_step: dict[str, list[SideEffectRecord]] = {}
    blockers: list[RecoveryBlocker] = []
    decisions: list[RecoveryDecision] = []
    verify: list[str] = []
    approval: list[str] = []
    planned: list[str] = []
    started: list[str] = []
    completed: list[str] = []
    failed: list[str] = []
    uncertain: list[str] = []
    verified: list[str] = []
    operation_ids: set[str] = set()
    remaining_steps = set(definition.steps[len(completed_names) :])
    for raw_operation in side_effects:
        try:
            operation = SideEffectRecord.model_validate(raw_operation.model_dump(mode="python"))
        except (AttributeError, TypeError, ValueError, ValidationError) as exc:
            return _blocked_plan(
                run.run_id,
                f"Side-effect record is malformed and cannot be trusted: {exc}",
                "INVALID_SIDE_EFFECT_RECORD",
            )
        if operation.run_id != run.run_id:
            return _blocked_plan(
                run.run_id,
                "Side-effect record is associated with another run",
                "SIDE_EFFECT_RUN_MISMATCH",
            )
        if operation.step_id not in definition.steps:
            return _blocked_plan(
                run.run_id,
                f"Side-effect operation {operation.operation_id!r} references undeclared "
                f"step {operation.step_id!r}",
                "SIDE_EFFECT_STEP_UNCORRELATABLE",
            )
        if operation.operation_id in operation_ids:
            return _blocked_plan(
                run.run_id,
                f"Side-effect operation ID {operation.operation_id!r} is duplicated",
                "DUPLICATE_SIDE_EFFECT_OPERATION_ID",
            )
        operation_ids.add(operation.operation_id)
        operation_by_step.setdefault(operation.step_id, []).append(operation)
        if operation.status == SideEffectStatus.PLANNED:
            planned.append(operation.operation_id)
        elif operation.status == SideEffectStatus.STARTED:
            started.append(operation.operation_id)
        elif operation.status == SideEffectStatus.COMPLETED:
            completed.append(operation.operation_id)
        elif operation.status == SideEffectStatus.FAILED:
            failed.append(operation.operation_id)
        elif operation.status == SideEffectStatus.VERIFIED_EXTERNALLY:
            verified.append(operation.operation_id)
        succeeded = operation.status == SideEffectStatus.COMPLETED or (
            operation.status == SideEffectStatus.VERIFIED_EXTERNALLY
            and operation.outcome == SideEffectOutcome.CONFIRMED_SUCCEEDED
        )
        if succeeded and operation.step_id in remaining_steps:
            reason = (
                f"Operation {operation.operation_id!r} for step {operation.step_id!r} "
                "has a recorded successful outcome; the step cannot be invoked again"
            )
            blockers.append(
                RecoveryBlocker(
                    code="STEP_HAS_SUCCESSFUL_SIDE_EFFECT",
                    reason=reason,
                    step_name=operation.step_id,
                    operation_id=operation.operation_id,
                )
            )
            decisions.append(
                _decision(
                    run,
                    RecoveryAction.STOP,
                    reason,
                    step_name=operation.step_id,
                    evidence={
                        "operation_id": operation.operation_id,
                        "status": operation.status.value,
                        "outcome": operation.outcome.value,
                    },
                )
            )
        if operation.status in {
            SideEffectStatus.STARTED,
            SideEffectStatus.OUTCOME_UNKNOWN,
            SideEffectStatus.NEEDS_APPROVAL,
        } or operation.verification_status in {
            SideEffectVerificationStatus.REQUIRED,
            SideEffectVerificationStatus.NEEDS_APPROVAL,
        }:
            uncertain.append(operation.operation_id)
        if (
            operation.status
            in {
                SideEffectStatus.STARTED,
                SideEffectStatus.OUTCOME_UNKNOWN,
            }
            or operation.verification_status == SideEffectVerificationStatus.REQUIRED
        ):
            verify.append(operation.operation_id)
            blockers.append(
                RecoveryBlocker(
                    code="SIDE_EFFECT_OUTCOME_UNCERTAIN",
                    reason="External operation outcome requires verification before proceeding",
                    step_name=operation.step_id,
                    operation_id=operation.operation_id,
                )
            )
            decisions.append(
                _decision(
                    run,
                    RecoveryAction.VERIFY_SIDE_EFFECT,
                    "Verify the persisted external operation outcome",
                    step_name=operation.step_id,
                    evidence={
                        "operation_id": operation.operation_id,
                        "outcome": operation.outcome.value,
                    },
                )
            )
        elif operation.approval_status == SideEffectApprovalStatus.PENDING:
            approval.append(operation.operation_id)
            blockers.append(
                RecoveryBlocker(
                    code="SIDE_EFFECT_APPROVAL_REQUIRED",
                    reason="External operation requires explicit approval before proceeding",
                    step_name=operation.step_id,
                    operation_id=operation.operation_id,
                )
            )
            decisions.append(
                _decision(
                    run,
                    RecoveryAction.REQUEST_APPROVAL,
                    "Obtain explicit approval for the persisted external operation",
                    step_name=operation.step_id,
                    evidence={"operation_id": operation.operation_id},
                )
            )
        elif operation.approval_status == SideEffectApprovalStatus.REJECTED:
            blockers.append(
                RecoveryBlocker(
                    code="SIDE_EFFECT_APPROVAL_REJECTED",
                    reason="Caller/application approval was explicitly rejected",
                    step_name=operation.step_id,
                    operation_id=operation.operation_id,
                )
            )
            decisions.append(
                _decision(
                    run,
                    RecoveryAction.STOP,
                    "Do not execute a step after its side-effect approval was rejected",
                    step_name=operation.step_id,
                    evidence={"operation_id": operation.operation_id},
                )
            )

    interrupted: tuple[InterruptedStep, ...] = ()
    if failed_event is not None and run.status != WorkflowStatus.FAILED:
        failed_name = failed_event.payload.get("step_name")
        blockers.append(
            RecoveryBlocker(
                code="FAILURE_TRANSITION_INCOMPLETE",
                reason="A step failure is durable but the run failure transition is not",
                step_name=failed_name if isinstance(failed_name, str) else None,
            )
        )
        decisions.append(
            _decision(
                run,
                RecoveryAction.STOP,
                "Do not advance after a durable step failure with an incomplete run transition",
                step_name=failed_name if isinstance(failed_name, str) else None,
            )
        )
    if active_event is not None:
        name = active_event.payload["step_name"]
        operation_ids = tuple(item.operation_id for item in operation_by_step.get(name, []))
        interrupted = (
            InterruptedStep(
                step_name=name,
                step_position=len(completed_events),
                started_event_sequence=active_event.sequence,
                operation_ids=operation_ids,
                outcome_uncertain=True,
            ),
        )
        blockers.append(
            RecoveryBlocker(
                code="INTERRUPTED_STEP_OUTCOME_UNKNOWN",
                reason=(
                    "Step started without a durable completion or failure record; "
                    "its outcome is unknown"
                ),
                step_name=name,
            )
        )
        decisions.append(
            _decision(
                run,
                RecoveryAction.STOP,
                "Do not repeat the started step until its effects are reconciled",
                step_name=name,
                evidence={"started_event_sequence": active_event.sequence},
            )
        )

    terminal = run.status in {WorkflowStatus.COMPLETED, WorkflowStatus.FAILED}
    if run.status == WorkflowStatus.COMPLETED:
        status = RecoveryStatus.COMPLETED
        decisions.append(_decision(run, RecoveryAction.STOP, "Run is already completed"))
    elif run.status == WorkflowStatus.FAILED:
        status = RecoveryStatus.FAILED
        decisions.append(
            _decision(
                run, RecoveryAction.STOP, "Run is durably marked failed; Phase 4A does not retry it"
            )
        )
    elif verify:
        status = RecoveryStatus.NEEDS_VERIFICATION
    elif approval:
        status = RecoveryStatus.NEEDS_APPROVAL
    elif interrupted:
        status = RecoveryStatus.INTERRUPTED
    elif run.status not in {WorkflowStatus.COMPLETED, WorkflowStatus.FAILED}:
        status = RecoveryStatus.INTERRUPTED
    else:
        status = RecoveryStatus.READY

    eligible: tuple[str, ...] = ()
    if not terminal and not blockers and not failed_event and active_event is None:
        if run.status in {WorkflowStatus.RUNNING, WorkflowStatus.CREATED, WorkflowStatus.PENDING}:
            if len(completed_names) < len(definition.steps):
                eligible = definition.steps[len(completed_names) :]
                for step_name in eligible:
                    decisions.append(
                        _decision(
                            run,
                            RecoveryAction.EXECUTE_LIVE,
                            "Declared step follows durable completed steps and has no "
                            "persisted start or unresolved side-effect blocker",
                            step_name=step_name,
                        )
                    )
    if not blockers and latest is not None:
        decisions.insert(
            0,
            _decision(
                run,
                RecoveryAction.RESUME_FROM_CHECKPOINT,
                "Checkpoint state is compatible and anchored to durable history",
                evidence={"checkpoint_id": latest.checkpoint_id},
            ),
        )
    elif not blockers and not decisions:
        decisions.append(
            _decision(run, RecoveryAction.STOP, "No safe next step is currently identified")
        )

    return RecoveryPlan(
        run_id=run.run_id,
        workflow_id=run.workflow_id,
        workflow_version=run.workflow_version,
        status=status,
        persisted_run_status=run.status,
        latest_checkpoint=latest,
        restored_state=base_state,
        durable_completed_steps=completed_names,
        durable_completed_steps_after_checkpoint=after_names,
        interrupted_steps=interrupted,
        eligible_steps=eligible,
        operations_requiring_verification=tuple(verify),
        operations_requiring_approval=tuple(approval),
        side_effects_planned=tuple(planned),
        side_effects_started=tuple(started),
        side_effects_completed=tuple(completed),
        side_effects_failed=tuple(failed),
        side_effects_uncertain=tuple(uncertain),
        side_effects_verified=tuple(verified),
        decisions=tuple(decisions),
        blockers=tuple(blockers),
        history_valid=True,
        terminal=terminal,
    )
