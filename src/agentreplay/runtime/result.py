"""Inspectable output returned after successful workflow execution."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType

from agentreplay.history import validate_event_history
from agentreplay.types import ExecutionEvent, JsonValue, WorkflowRun, WorkflowStatus


@dataclass(frozen=True)
class RunResult:
    """Completed run metadata, accumulated state, step outputs, and event history."""

    run: WorkflowRun
    state: Mapping[str, JsonValue]
    outputs: Mapping[str, Mapping[str, JsonValue]]
    events: tuple[ExecutionEvent, ...]

    @property
    def run_id(self) -> str:
        return self.run.run_id

    @property
    def workflow_id(self) -> str:
        return self.run.workflow_id

    @property
    def workflow_version(self) -> str:
        return self.run.workflow_version

    @property
    def status(self) -> WorkflowStatus:
        return self.run.status

    @property
    def result(self) -> JsonValue:
        return self.run.result

    @classmethod
    def from_records(cls, run: WorkflowRun, events: list[ExecutionEvent]) -> RunResult:
        """Reconstruct inspection state from durable step-completion events."""
        history = validate_event_history(run, events)
        readonly_outputs = {
            name: MappingProxyType(deepcopy(output)) for name, output in history.outputs.items()
        }
        return cls(
            run,
            MappingProxyType(deepcopy(history.state)),
            MappingProxyType(readonly_outputs),
            tuple(events),
        )
