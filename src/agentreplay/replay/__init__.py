"""Cached replay contracts."""

from typing import Protocol

from agentreplay.types import WorkflowStep


class CachedStepReplay(Protocol):
    def cached_output(self, step: WorkflowStep, input_fingerprint: str) -> object | None: ...


__all__ = ["CachedStepReplay"]
