"""Read-only execution context presented to each workflow step."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from copy import deepcopy
from types import MappingProxyType

from agentreplay.types import JsonObject, JsonValue


def _snapshot(value: JsonObject) -> Mapping[str, JsonValue]:
    return MappingProxyType(deepcopy(value))


class ExecutionContext(Mapping[str, JsonValue]):
    """A stable snapshot of workflow state and metadata for one step invocation.

    Mapping lookups expose accumulated state, including inputs and outputs from
    completed steps. Each value is copied so mutations cannot alter later steps.
    """

    __slots__ = (
        "_run_id",
        "_workflow_id",
        "_workflow_version",
        "_current_step",
        "_workflow_inputs",
        "_outputs",
        "_state",
    )

    def __init__(
        self,
        *,
        run_id: str,
        workflow_id: str,
        workflow_version: str,
        current_step: str,
        workflow_inputs: JsonObject,
        outputs: dict[str, JsonObject],
        state: JsonObject,
    ) -> None:
        self._run_id = run_id
        self._workflow_id = workflow_id
        self._workflow_version = workflow_version
        self._current_step = current_step
        self._workflow_inputs = deepcopy(workflow_inputs)
        self._outputs = deepcopy(outputs)
        self._state = deepcopy(state)

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def workflow_id(self) -> str:
        return self._workflow_id

    @property
    def workflow_version(self) -> str:
        return self._workflow_version

    @property
    def current_step(self) -> str:
        return self._current_step

    @property
    def workflow_inputs(self) -> Mapping[str, JsonValue]:
        """Inputs supplied when the run was created."""
        return _snapshot(self._workflow_inputs)

    @property
    def outputs(self) -> Mapping[str, Mapping[str, JsonValue]]:
        """Outputs keyed by completed step name, returned as an isolated copy."""
        copied = deepcopy(self._outputs)
        return MappingProxyType({name: MappingProxyType(output) for name, output in copied.items()})

    @property
    def state(self) -> Mapping[str, JsonValue]:
        """Accumulated input and completed step output values."""
        return _snapshot(self._state)

    def __getitem__(self, key: str) -> JsonValue:
        return deepcopy(self._state[key])

    def __iter__(self) -> Iterator[str]:
        return iter(self._state)

    def __len__(self) -> int:
        return len(self._state)
