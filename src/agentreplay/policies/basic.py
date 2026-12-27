"""Deterministic checkpoint policies with configurable cost estimates."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from math import isfinite
from types import MappingProxyType

from .base import CheckpointContext, CheckpointReason, PolicyDecision


def _validate_costs(costs: Mapping[str, float], missing_step_cost: float) -> None:
    if not isinstance(costs, Mapping):
        raise ValueError("step_costs must be a mapping of step names to costs")
    for name, cost in costs.items():
        if not isinstance(name, str) or not name:
            raise ValueError("step cost names must be non-empty strings")
        _validate_cost("step cost", cost)
    _validate_cost("missing_step_cost", missing_step_cost)


def _validate_cost(name: str, value: float) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite non-negative number")


def _replay_cost(
    context: CheckpointContext,
    step_costs: Mapping[str, float],
    missing_step_cost: float,
) -> tuple[float, bool]:
    if context.expected_replay_cost is not None:
        return float(context.expected_replay_cost), False
    names = context.step_names_since_checkpoint
    if names:
        missing = any(name not in step_costs for name in names)
        cost = sum(step_costs.get(name, missing_step_cost) for name in names)
        return float(cost), missing
    return float(
        context.events_since_checkpoint * missing_step_cost
    ), context.events_since_checkpoint > 0


@dataclass(frozen=True)
class NoCheckpointPolicy:
    def decide(self, context: CheckpointContext) -> PolicyDecision:
        return PolicyDecision(
            False,
            CheckpointReason.DISABLED,
            policy_name="none",
            completed_step_position=context.completed_steps,
        )


@dataclass(frozen=True)
class FixedCheckpointPolicy:
    """Request a checkpoint every ``every_n_steps`` completed steps."""

    every_n_steps: int = 1

    def __post_init__(self) -> None:
        if isinstance(self.every_n_steps, bool) or not isinstance(self.every_n_steps, int):
            raise ValueError("every_n_steps must be an integer")
        if self.every_n_steps < 1:
            raise ValueError("every_n_steps must be at least 1")

    def decide(self, context: CheckpointContext) -> PolicyDecision:
        due = context.completed_steps > 0 and context.completed_steps % self.every_n_steps == 0
        return PolicyDecision(
            due,
            CheckpointReason.THRESHOLD_REACHED if due else CheckpointReason.THRESHOLD_NOT_REACHED,
            policy_name="fixed_interval",
            completed_step_position=context.completed_steps,
            threshold=float(self.every_n_steps),
        )


@dataclass(frozen=True)
class PeriodicCheckpointPolicy:
    """Compatibility policy that counts events since the latest checkpoint."""

    every_n_events: int

    def __post_init__(self) -> None:
        if isinstance(self.every_n_events, bool) or not isinstance(self.every_n_events, int):
            raise ValueError("every_n_events must be an integer")
        if self.every_n_events < 1:
            raise ValueError("every_n_events must be at least 1")

    def decide(self, context: CheckpointContext) -> PolicyDecision:
        due = context.events_since_checkpoint >= self.every_n_events
        return PolicyDecision(
            due,
            CheckpointReason.THRESHOLD_REACHED if due else CheckpointReason.THRESHOLD_NOT_REACHED,
            policy_name="periodic_events",
            completed_step_position=context.completed_steps,
            threshold=float(self.every_n_events),
        )


@dataclass(frozen=True)
class ReplayCostCheckpointPolicy:
    """Checkpoint when estimated replay work reaches configured write cost."""

    checkpoint_cost: float
    step_costs: Mapping[str, float] = field(default_factory=dict)
    missing_step_cost: float = 0.0

    def __post_init__(self) -> None:
        _validate_cost("checkpoint_cost", self.checkpoint_cost)
        _validate_costs(self.step_costs, self.missing_step_cost)
        object.__setattr__(self, "step_costs", MappingProxyType(dict(self.step_costs)))

    def decide(self, context: CheckpointContext) -> PolicyDecision:
        replay_cost, missing = _replay_cost(context, self.step_costs, self.missing_step_cost)
        due = context.completed_steps > 0 and replay_cost >= self.checkpoint_cost
        reason = (
            CheckpointReason.THRESHOLD_REACHED if due else CheckpointReason.THRESHOLD_NOT_REACHED
        )
        if missing:
            reason = f"{reason}; {CheckpointReason.MISSING_ESTIMATE}"
        return PolicyDecision(
            due,
            reason,
            estimated_savings=max(0.0, replay_cost - self.checkpoint_cost) if due else 0.0,
            policy_name="replay_cost",
            completed_step_position=context.completed_steps,
            estimated_replay_cost=replay_cost,
            checkpoint_cost=self.checkpoint_cost,
            threshold=self.checkpoint_cost,
        )


@dataclass(frozen=True)
class RiskAwareCheckpointPolicy:
    """Apply the configurable heuristic p(failure) * replay_cost >= write cost."""

    checkpoint_cost: float
    step_costs: Mapping[str, float] = field(default_factory=dict)
    missing_step_cost: float = 0.0

    def __post_init__(self) -> None:
        _validate_cost("checkpoint_cost", self.checkpoint_cost)
        _validate_costs(self.step_costs, self.missing_step_cost)
        object.__setattr__(self, "step_costs", MappingProxyType(dict(self.step_costs)))

    def decide(self, context: CheckpointContext) -> PolicyDecision:
        probability = context.failure_probability
        if probability is None:
            raise ValueError("risk-aware policy requires failure_probability in its context")
        replay_cost, missing = _replay_cost(context, self.step_costs, self.missing_step_cost)
        weighted_cost = probability * replay_cost
        due = context.completed_steps > 0 and weighted_cost >= self.checkpoint_cost
        reason = (
            CheckpointReason.RISK_THRESHOLD_REACHED
            if due
            else CheckpointReason.RISK_THRESHOLD_NOT_REACHED
        )
        if missing:
            reason = f"{reason}; {CheckpointReason.MISSING_ESTIMATE}"
        return PolicyDecision(
            due,
            reason,
            estimated_savings=max(0.0, weighted_cost - self.checkpoint_cost) if due else 0.0,
            policy_name="risk_aware",
            completed_step_position=context.completed_steps,
            estimated_replay_cost=replay_cost,
            checkpoint_cost=self.checkpoint_cost,
            failure_probability=float(probability),
            threshold=self.checkpoint_cost,
        )
