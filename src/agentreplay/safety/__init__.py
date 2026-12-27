"""Safety rules for operation execution."""

from agentreplay.exceptions import UnsafeReplayError
from agentreplay.types import (
    IdempotencyClassification,
    OperationOutcome,
    SideEffectDefinition,
    SideEffectOutcome,
    SideEffectRecord,
    SideEffectStatus,
    SideEffectTransition,
    SideEffectVerification,
    SideEffectVerificationStatus,
)


def may_execute_again(operation: SideEffectRecord) -> bool:
    """Report whether this operation ID is still in its not-started state.

    A confirmed failed attempt remains immutable and cannot be started again with
    the same operation ID. Callers that choose to make another attempt must
    declare a new operation ID. This predicate does not execute either attempt.
    """
    return operation.status == SideEffectStatus.PLANNED and (
        operation.outcome == OperationOutcome.NOT_STARTED
    )


def require_safe_to_execute(operation: SideEffectRecord) -> None:
    if not may_execute_again(operation):
        if (
            operation.status == SideEffectStatus.FAILED
            and operation.outcome == OperationOutcome.CONFIRMED_FAILED
        ):
            raise UnsafeReplayError(
                f"Operation {operation.operation_id} is a confirmed failed attempt; "
                "a caller-elected retry must use a new operation ID"
            )
        raise UnsafeReplayError(
            f"Operation {operation.operation_id} has outcome {operation.outcome.value}; "
            "do not restart it with this operation ID; resolve uncertainty or obtain "
            "explicit approval before any new attempt"
        )


__all__ = [
    "IdempotencyClassification",
    "OperationOutcome",
    "SideEffectDefinition",
    "SideEffectOutcome",
    "SideEffectRecord",
    "SideEffectStatus",
    "SideEffectTransition",
    "SideEffectVerification",
    "SideEffectVerificationStatus",
    "UnsafeReplayError",
    "may_execute_again",
    "require_safe_to_execute",
]
