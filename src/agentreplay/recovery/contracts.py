"""Interfaces separating planning, verification, approval, and execution."""

from typing import Protocol

from agentreplay.types import RecoveryDecision, SideEffectRecord, WorkflowRun


class RecoveryPlanner(Protocol):
    def plan(
        self, run: WorkflowRun, side_effects: tuple[SideEffectRecord, ...]
    ) -> tuple[RecoveryDecision, ...]: ...


class SideEffectVerifier(Protocol):
    def verify(self, operation: SideEffectRecord) -> bool | None:
        """Return True/False only with evidence; None means outcome remains unknown."""
        ...


class UncertainOperationApproval(Protocol):
    def approve(self, operation: SideEffectRecord) -> bool:
        """Obtain explicit application/user approval before a risky live action."""
        ...
