import pytest

from agentreplay.exceptions import UnsafeReplayError
from agentreplay.safety import may_execute_again, require_safe_to_execute
from agentreplay.types import (
    IdempotencyClassification,
    OperationOutcome,
    SideEffectRecord,
    SideEffectStatus,
)


def test_planned_operation_allows_first_attempt() -> None:
    assert may_execute_again(SideEffectRecord(run_id="r", step_id="s"))


def test_confirmed_failed_operation_requires_new_operation_id_for_retry() -> None:
    failed = SideEffectRecord(
        run_id="r",
        step_id="s",
        status=SideEffectStatus.FAILED,
        outcome=OperationOutcome.CONFIRMED_FAILED,
    )
    assert not may_execute_again(failed)
    with pytest.raises(UnsafeReplayError, match="new operation ID"):
        require_safe_to_execute(failed)

    new_attempt = SideEffectRecord(run_id="r", step_id="s", operation_id="attempt-2")
    assert may_execute_again(new_attempt)


@pytest.mark.parametrize(
    "outcome",
    [
        OperationOutcome.CONFIRMED_SUCCEEDED,
        OperationOutcome.OUTCOME_UNKNOWN,
        OperationOutcome.NEEDS_VERIFICATION,
        OperationOutcome.NEEDS_APPROVAL,
    ],
)
def test_unknown_or_successful_outcomes_are_blocked(outcome: OperationOutcome) -> None:
    record = SideEffectRecord(run_id="r", step_id="s", outcome=outcome)
    assert not may_execute_again(record)
    with pytest.raises(UnsafeReplayError):
        require_safe_to_execute(record)


def test_declared_idempotency_does_not_override_started_state() -> None:
    operation = SideEffectRecord(
        run_id="r",
        step_id="s",
        status=SideEffectStatus.STARTED,
        idempotency_classification=IdempotencyClassification.IDEMPOTENT_DECLARED,
    )
    assert not may_execute_again(operation)
