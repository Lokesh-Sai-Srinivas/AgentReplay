"""Stable workflow-definition fingerprinting and checkpoint compatibility."""

from __future__ import annotations

import hashlib
import json

from pydantic import ValidationError

from agentreplay.exceptions import CheckpointCompatibilityError, CheckpointIntegrityError
from agentreplay.history import HistoryValidationError, validate_event_history
from agentreplay.serialization import SerializationError, validate_json_object
from agentreplay.types import (
    Checkpoint,
    CheckpointRestorationResult,
    CheckpointRestorationValidation,
    ExecutionEvent,
    WorkflowDefinition,
    WorkflowRun,
)

CHECKPOINT_SCHEMA_VERSION = 1


def workflow_definition_fingerprint(definition: WorkflowDefinition) -> str:
    """Return SHA-256 over workflow ID, name, declared version, and ordered step names.

    Function bodies, closures, dependencies, and external configuration are not
    inspected. Workflow authors must increment the declared version whenever
    those can change workflow behavior or checkpoint compatibility.
    """
    identity = {
        "workflow_id": definition.workflow_id,
        "name": definition.name,
        "version": definition.version,
        "steps": list(definition.steps),
    }
    canonical = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def assert_checkpoint_compatible(
    checkpoint: Checkpoint,
    definition: WorkflowDefinition,
) -> None:
    """Raise when a checkpoint cannot be associated with the supplied definition."""
    if checkpoint.schema_version != CHECKPOINT_SCHEMA_VERSION:
        raise CheckpointCompatibilityError(
            f"Checkpoint schema {checkpoint.schema_version} is not current"
        )
    if checkpoint.workflow_id != definition.workflow_id:
        raise CheckpointCompatibilityError("Checkpoint workflow ID does not match")
    if checkpoint.workflow_version != definition.version:
        raise CheckpointCompatibilityError("Checkpoint workflow version does not match")
    if checkpoint.workflow_definition_fingerprint != workflow_definition_fingerprint(definition):
        raise CheckpointCompatibilityError(
            "Checkpoint workflow definition fingerprint does not match"
        )
    if checkpoint.completed_step_position > len(definition.steps):
        raise CheckpointCompatibilityError(
            "Checkpoint completed-step position exceeds the workflow definition"
        )


def validate_checkpoint_for_restoration(
    checkpoint: Checkpoint,
    run: WorkflowRun,
    events: list[ExecutionEvent],
    definition: WorkflowDefinition,
) -> CheckpointRestorationResult:
    """Validate compatibility, run association, history anchor, and state snapshot."""
    try:
        checkpoint = Checkpoint.model_validate(checkpoint.model_dump(mode="python"))
    except ValidationError as exc:
        raise CheckpointIntegrityError(f"Checkpoint record is invalid: {exc}") from exc
    assert_checkpoint_compatible(checkpoint, definition)
    if checkpoint.run_id != run.run_id:
        raise CheckpointIntegrityError("Checkpoint run ID does not match its persisted run")
    if (
        checkpoint.workflow_id != run.workflow_id
        or checkpoint.workflow_version != run.workflow_version
    ):
        raise CheckpointIntegrityError("Checkpoint workflow identity does not match its run")
    if run.workflow_id != definition.workflow_id or run.workflow_version != definition.version:
        raise CheckpointCompatibilityError("Persisted run does not match the supplied workflow")

    try:
        validate_event_history(run, events, definition)
    except HistoryValidationError as exc:
        raise CheckpointIntegrityError(f"Persisted run history is invalid: {exc}") from exc

    boundary = checkpoint.metadata.last_event_sequence
    prefix = [event for event in events if event.sequence <= boundary]
    if not prefix or prefix[-1].sequence != boundary:
        raise CheckpointIntegrityError("Checkpoint event boundary is missing")
    if any(
        event.run_id != run.run_id or event.sequence != index for index, event in enumerate(prefix)
    ):
        raise CheckpointIntegrityError(
            "Checkpoint event boundary has inconsistent event identity or ordering"
        )
    try:
        prefix_history = validate_event_history(run, prefix, definition, check_run_status=False)
    except HistoryValidationError as exc:
        raise CheckpointIntegrityError(f"Checkpoint event prefix is invalid: {exc}") from exc

    completed = list(prefix_history.completed_events)
    position = checkpoint.completed_step_position
    if len(completed) != position:
        raise CheckpointIntegrityError("Checkpoint position does not match durable completed steps")
    if prefix_history.active_event is not None or prefix_history.failed_event is not None:
        raise CheckpointIntegrityError("Checkpoint boundary ends with an unfinished step")
    if position:
        if prefix[-1].event_type != "step.completed":
            raise CheckpointIntegrityError("Checkpoint must end on a durable step completion")
    elif prefix[-1].event_type not in {"run.created", "run.started"}:
        raise CheckpointIntegrityError("Input checkpoint has an invalid lifecycle event boundary")

    state = prefix_history.state
    try:
        persisted_state = validate_json_object(dict(checkpoint.state))
    except (SerializationError, TypeError, ValueError) as exc:
        raise CheckpointIntegrityError(f"Checkpoint state is not strict JSON: {exc}") from exc
    if state != persisted_state:
        raise CheckpointIntegrityError("Checkpoint state does not match its durable event history")

    validation = CheckpointRestorationValidation(
        schema_version_valid=True,
        workflow_id_matches=True,
        workflow_version_matches=True,
        workflow_fingerprint_matches=True,
        run_association_valid=True,
        event_boundary_valid=True,
        state_matches_event_history=True,
        strict_json_valid=True,
    )
    return CheckpointRestorationResult(
        run_id=checkpoint.run_id,
        checkpoint_id=checkpoint.checkpoint_id,
        state=persisted_state,
        completed_step_position=checkpoint.completed_step_position,
        workflow_id=checkpoint.workflow_id,
        workflow_version=checkpoint.workflow_version,
        workflow_definition_fingerprint=checkpoint.workflow_definition_fingerprint,
        validation=validation,
    )
