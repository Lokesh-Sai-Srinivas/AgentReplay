"""Shared validation and reconstruction for persisted workflow event history."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from agentreplay.serialization import validate_json_object
from agentreplay.types import (
    ExecutionEvent,
    JsonObject,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowStatus,
)


class HistoryValidationError(ValueError):
    """Persisted workflow events are malformed or contradict their run record."""


@dataclass(frozen=True)
class ValidatedEventHistory:
    """Validated durable completions and the final open lifecycle boundary, if any."""

    completed_events: tuple[ExecutionEvent, ...]
    outputs: dict[str, JsonObject]
    state: JsonObject
    active_event: ExecutionEvent | None
    failed_event: ExecutionEvent | None
    terminal_event_type: str | None


def validate_event_history(
    run: WorkflowRun,
    events: list[ExecutionEvent],
    definition: WorkflowDefinition | None = None,
    *,
    check_run_status: bool = True,
) -> ValidatedEventHistory:
    """Validate event identity, ordering, lifecycle transitions, and reconstructed state.

    An unmatched final ``step.started`` or ``step.failed`` is valid incomplete
    history. Callers can classify that state conservatively. When a workflow
    definition is available, declared step order and completion count are also
    checked. ``check_run_status=False`` is intended for validating a historical
    prefix ending before the current run status was recorded.
    """
    if definition is not None and (
        run.workflow_id != definition.workflow_id or run.workflow_version != definition.version
    ):
        raise HistoryValidationError("Run identity does not match the supplied workflow")
    declared_steps = definition.steps if definition is not None else run.step_names or None
    if definition is not None and run.step_names and run.step_names != definition.steps:
        raise HistoryValidationError("Persisted run step names do not match the supplied workflow")
    if not events:
        raise HistoryValidationError("Persisted run has no lifecycle events")

    normalized: list[ExecutionEvent] = []
    event_ids: set[str] = set()
    for expected_sequence, raw_event in enumerate(events):
        try:
            event = ExecutionEvent.model_validate(raw_event.model_dump(mode="python"))
        except (AttributeError, TypeError, ValueError) as exc:
            raise HistoryValidationError(f"Persisted event is malformed: {exc}") from exc
        if event.run_id != run.run_id or event.sequence != expected_sequence:
            raise HistoryValidationError("Event run ID or sequence is inconsistent")
        if event.event_id in event_ids:
            raise HistoryValidationError("Event IDs are duplicated")
        event_ids.add(event.event_id)
        normalized.append(event)

    first = normalized[0]
    if first.event_type != "run.created":
        raise HistoryValidationError("Run history does not begin with run.created")
    if (
        first.payload.get("workflow_id") != run.workflow_id
        or first.payload.get("workflow_version") != run.workflow_version
    ):
        raise HistoryValidationError("run.created identity does not match the persisted run")

    active_event: ExecutionEvent | None = None
    completed_events: list[ExecutionEvent] = []
    completed_names: set[str] = set()
    failed_event: ExecutionEvent | None = None
    terminal_event_type: str | None = None
    run_started = False
    for event in normalized[1:]:
        event_type = event.event_type
        if terminal_event_type is not None:
            if event_type != "checkpoint.created":
                raise HistoryValidationError("Unexpected event appears after a terminal run event")
            continue
        if failed_event is not None and event_type != "run.failed":
            raise HistoryValidationError("Event appears after step.failed before run.failed")

        if event_type == "run.started":
            if run_started or active_event is not None or completed_events or failed_event:
                raise HistoryValidationError("run.started is duplicated or out of order")
            run_started = True
        elif event_type == "step.started":
            if not run_started:
                raise HistoryValidationError("Step started before run.started")
            name = event.payload.get("step_name")
            if not isinstance(name, str) or not name:
                raise HistoryValidationError("step.started has no valid step_name")
            if event.step_id is not None and event.step_id != name:
                raise HistoryValidationError("step.started step_id does not match step_name")
            if active_event is not None:
                raise HistoryValidationError("Step starts overlap")
            if name in completed_names:
                raise HistoryValidationError("A completed step was started more than once")
            if declared_steps is not None:
                position = len(completed_events)
                if position >= len(declared_steps) or name != declared_steps[position]:
                    raise HistoryValidationError(
                        "Step start does not match declared workflow order"
                    )
            active_event = event
        elif event_type == "step.completed":
            name = event.payload.get("step_name")
            if active_event is None or name != active_event.payload.get("step_name"):
                raise HistoryValidationError(
                    "Step completion has no matching active start or has a different step name"
                )
            if event.step_id is not None and event.step_id != name:
                raise HistoryValidationError("step.completed step_id does not match step_name")
            if not isinstance(event.payload.get("output"), dict):
                raise HistoryValidationError("step.completed has no JSON object output")
            if declared_steps is not None and name != declared_steps[len(completed_events)]:
                raise HistoryValidationError(
                    "Step completion does not match declared workflow order"
                )
            completed_events.append(event)
            completed_names.add(name)
            active_event = None
        elif event_type == "step.failed":
            name = event.payload.get("step_name")
            if active_event is None or name != active_event.payload.get("step_name"):
                raise HistoryValidationError("Step failure has no matching active start")
            if event.step_id is not None and event.step_id != name:
                raise HistoryValidationError("step.failed step_id does not match step_name")
            failed_event = event
            active_event = None
        elif event_type == "run.completed":
            if active_event is not None or failed_event is not None:
                raise HistoryValidationError(
                    "run.completed conflicts with active or failed step history"
                )
            if declared_steps is not None and len(completed_events) != len(declared_steps):
                raise HistoryValidationError("run.completed conflicts with declared step count")
            step_count = event.payload.get("step_count")
            if step_count is not None and step_count != len(completed_events):
                raise HistoryValidationError("run.completed step_count conflicts with history")
            terminal_event_type = event_type
        elif event_type == "run.failed":
            if active_event is not None or failed_event is None:
                raise HistoryValidationError("run.failed has no preceding durable step.failed")
            failed_name = failed_event.payload.get("step_name")
            run_failed_name = event.payload.get("step_name")
            if run_failed_name is not None and run_failed_name != failed_name:
                raise HistoryValidationError("run.failed step_name conflicts with step.failed")
            terminal_event_type = event_type
        elif event_type == "checkpoint.created":
            continue
        elif event_type in {
            "recovery.authorized",
            "recovery.execution.started",
            "recovery.execution.completed",
        }:
            if active_event is not None or failed_event is not None:
                raise HistoryValidationError("Recovery audit event conflicts with an active step")
        else:
            raise HistoryValidationError(f"Unknown event type {event_type!r} in persisted history")

    if declared_steps is not None and len(completed_events) > len(declared_steps):
        raise HistoryValidationError("Completed-step count exceeds the workflow definition")
    if check_run_status:
        if run.status == WorkflowStatus.COMPLETED and terminal_event_type != "run.completed":
            raise HistoryValidationError("Run record is completed without run.completed")
        if run.status == WorkflowStatus.FAILED and terminal_event_type != "run.failed":
            raise HistoryValidationError("Run record is failed without run.failed")
        if terminal_event_type == "run.completed" and run.status != WorkflowStatus.COMPLETED:
            raise HistoryValidationError("run.completed conflicts with the persisted run status")
        if terminal_event_type == "run.failed" and run.status != WorkflowStatus.FAILED:
            raise HistoryValidationError("run.failed conflicts with the persisted run status")

    state = deepcopy(run.input)
    outputs: dict[str, JsonObject] = {}
    for event in completed_events:
        name = event.payload["step_name"]
        try:
            output = validate_json_object(event.payload["output"])
        except (TypeError, ValueError) as exc:
            raise HistoryValidationError(
                f"Completed step {name!r} output is invalid: {exc}"
            ) from exc
        collisions = state.keys() & output.keys()
        if collisions:
            raise HistoryValidationError(
                f"Completed step {name!r} output conflicts with existing state keys: "
                f"{', '.join(sorted(collisions))}"
            )
        copied = deepcopy(output)
        outputs[name] = copied
        state.update(copied)

    if terminal_event_type == "run.completed" and completed_events:
        final_name = completed_events[-1].payload["step_name"]
        if run.result != outputs[final_name]:
            raise HistoryValidationError(
                "Completed run result does not match its final step output"
            )

    return ValidatedEventHistory(
        completed_events=tuple(completed_events),
        outputs=outputs,
        state=state,
        active_event=active_event,
        failed_event=failed_event,
        terminal_event_type=terminal_event_type,
    )
