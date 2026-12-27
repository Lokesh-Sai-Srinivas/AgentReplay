"""Explicit-step workflow declarations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from inspect import iscoroutinefunction

from agentreplay.exceptions import WorkflowDefinitionError
from agentreplay.runtime.context import ExecutionContext
from agentreplay.types import JsonObject, WorkflowDefinition

StepFunction = Callable[[ExecutionContext], JsonObject]


@dataclass(frozen=True)
class Step:
    """A named, synchronous Python function registered in a workflow."""

    name: str
    function: StepFunction


class Workflow:
    """An ordered workflow composed of explicitly named synchronous steps."""

    def __init__(self, name: str, *, workflow_id: str | None = None, version: str = "1") -> None:
        normalized_name = name.strip()
        normalized_id = (workflow_id or normalized_name).strip()
        if not normalized_name or not normalized_id or not version.strip():
            raise WorkflowDefinitionError("Workflow name, ID, and version must be non-empty")
        self.name = normalized_name
        self.workflow_id = normalized_id
        self.version = version.strip()
        self._steps: list[Step] = []

    @property
    def steps(self) -> tuple[Step, ...]:
        """Registered steps in deterministic declaration order."""
        return tuple(self._steps)

    def step(self, *, name: str) -> Callable[[StepFunction], StepFunction]:
        """Register a step under a stable unique name and return its function."""
        normalized_name = name.strip()
        if not normalized_name:
            raise WorkflowDefinitionError("Step name must be non-empty")

        def register(function: StepFunction) -> StepFunction:
            if any(step.name == normalized_name for step in self._steps):
                raise WorkflowDefinitionError(
                    f"Workflow {self.workflow_id!r} already has a step named {normalized_name!r}"
                )
            if not callable(function):
                raise WorkflowDefinitionError("Workflow steps must be callable")
            if iscoroutinefunction(function):
                raise WorkflowDefinitionError("Async workflow steps are not supported")
            self._steps.append(Step(normalized_name, function))
            return function

        return register

    def definition(self) -> WorkflowDefinition:
        """Validate and return the stable, serializable workflow definition."""
        if not self._steps:
            raise WorkflowDefinitionError("A workflow must contain at least one step")
        names = tuple(step.name for step in self._steps)
        if len(set(names)) != len(names):
            raise WorkflowDefinitionError("Step names must be unique within a workflow")
        return WorkflowDefinition(
            workflow_id=self.workflow_id,
            name=self.name,
            version=self.version,
            steps=names,
        )
