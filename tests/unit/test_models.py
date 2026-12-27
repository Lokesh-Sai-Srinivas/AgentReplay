import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from agentreplay.types import (
    ExecutionEvent,
    OperationOutcome,
    SideEffectRecord,
    SideEffectStatus,
    SideEffectVerificationStatus,
    WorkflowRun,
    WorkflowStatus,
)


def test_workflow_run_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        WorkflowRun(run_id="r1", workflow_id="w", workflow_version="1", surprise=True)


def test_event_round_trip_json() -> None:
    event = ExecutionEvent(run_id="r1", sequence=0, event_type="step.completed", payload={"n": 2})
    restored = ExecutionEvent.model_validate_json(event.model_dump_json())
    assert restored == event


def test_timestamp_must_be_timezone_aware() -> None:
    with pytest.raises(ValidationError):
        WorkflowRun(
            run_id="r",
            workflow_id="w",
            workflow_version="1",
            status=WorkflowStatus.RUNNING,
            created_at=datetime(2026, 1, 1),
        )


def test_side_effect_time_order_is_checked() -> None:
    with pytest.raises(ValidationError):
        SideEffectRecord(
            run_id="r",
            step_id="s",
            started_at=datetime(2026, 1, 2, tzinfo=UTC),
            updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        )


def test_legacy_side_effect_record_loads_with_conservative_status() -> None:
    timestamp = datetime(2026, 1, 1, tzinfo=UTC).isoformat()
    legacy_record = {
        "operation_id": "legacy-op",
        "run_id": "r",
        "step_id": "s",
        "idempotency_key": None,
        "outcome": OperationOutcome.OUTCOME_UNKNOWN.value,
        "started_at": timestamp,
        "updated_at": timestamp,
        "request": {},
        "observation": {},
        "provenance": {},
    }
    record = SideEffectRecord.model_validate_json(json.dumps(legacy_record))
    assert record.status == SideEffectStatus.OUTCOME_UNKNOWN
    assert record.verification_status == SideEffectVerificationStatus.REQUIRED


def test_legacy_approval_required_side_effect_defaults_to_pending_approval() -> None:
    record = SideEffectRecord.model_validate(
        {
            "run_id": "r",
            "step_id": "s",
            "status": SideEffectStatus.NEEDS_APPROVAL,
            "outcome": OperationOutcome.NEEDS_APPROVAL,
            "verification_status": SideEffectVerificationStatus.NEEDS_APPROVAL,
        }
    )
    assert record.approval_status.value == "pending"
