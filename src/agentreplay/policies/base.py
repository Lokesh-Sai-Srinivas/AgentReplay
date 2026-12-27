"""Typed checkpoint policy input/output contract."""

from dataclasses import dataclass
from math import isfinite
from typing import Protocol


def _non_negative_finite(name: str, value: float | None) -> None:
    if value is not None and (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite non-negative number")


@dataclass(frozen=True)
class CheckpointContext:
    """Inputs observed at one durable completed-step boundary."""

    completed_steps: int
    events_since_checkpoint: int
    expected_replay_cost: float | None = None
    failure_probability: float | None = None
    checkpoint_cost: float | None = None
    completed_operations_reusable: bool = False
    step_names_since_checkpoint: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            isinstance(self.completed_steps, bool)
            or not isinstance(self.completed_steps, int)
            or self.completed_steps < 0
        ):
            raise ValueError("completed_steps must be a non-negative integer")
        if (
            isinstance(self.events_since_checkpoint, bool)
            or not isinstance(self.events_since_checkpoint, int)
            or self.events_since_checkpoint < 0
        ):
            raise ValueError("events_since_checkpoint must be a non-negative integer")
        _non_negative_finite("expected_replay_cost", self.expected_replay_cost)
        _non_negative_finite("checkpoint_cost", self.checkpoint_cost)
        if self.failure_probability is not None and (
            isinstance(self.failure_probability, bool)
            or not isinstance(self.failure_probability, (int, float))
            or not isfinite(self.failure_probability)
            or not 0 <= self.failure_probability <= 1
        ):
            raise ValueError("failure_probability must be between 0 and 1")
        if any(not isinstance(name, str) or not name for name in self.step_names_since_checkpoint):
            raise ValueError("step_names_since_checkpoint must contain non-empty strings")


@dataclass(frozen=True)
class PolicyDecision:
    """Reproducible policy result with the estimates used to make it."""

    should_checkpoint: bool
    reason: str
    estimated_savings: float | None = None
    policy_name: str = "custom"
    completed_step_position: int = 0
    estimated_replay_cost: float | None = None
    checkpoint_cost: float | None = None
    failure_probability: float | None = None
    threshold: float | None = None
    checkpoint_created: bool = False
    checkpoint_id: str | None = None


class CheckpointPolicy(Protocol):
    """A deterministic policy that recommends checkpoints at safe boundaries."""

    def decide(self, context: CheckpointContext) -> PolicyDecision: ...


class CheckpointReason:
    """Shared reason strings for inspectable policy results."""

    DISABLED = "checkpointing disabled by policy"
    THRESHOLD_REACHED = "configured checkpoint threshold reached"
    THRESHOLD_NOT_REACHED = "configured checkpoint threshold not reached"
    NO_COMPLETED_STEPS = "no completed steps are available to checkpoint"
    MISSING_ESTIMATE = "missing step costs use the configured fallback estimate"
    RISK_THRESHOLD_REACHED = "failure-weighted replay cost reached checkpoint cost"
    RISK_THRESHOLD_NOT_REACHED = "failure-weighted replay cost is below checkpoint cost"
