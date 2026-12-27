import pytest

from agentreplay.policies import (
    CheckpointContext,
    FixedCheckpointPolicy,
    NoCheckpointPolicy,
    PeriodicCheckpointPolicy,
    ReplayCostCheckpointPolicy,
    RiskAwareCheckpointPolicy,
)


def test_no_checkpoint_policy() -> None:
    decision = NoCheckpointPolicy().decide(CheckpointContext(1, 10))
    assert not decision.should_checkpoint
    assert decision.policy_name == "none"
    assert decision.completed_step_position == 1


def test_fixed_interval_policy_handles_first_step_and_threshold() -> None:
    policy = FixedCheckpointPolicy(every_n_steps=3)
    assert not policy.decide(CheckpointContext(0, 0)).should_checkpoint
    assert not policy.decide(CheckpointContext(1, 1)).should_checkpoint
    assert not policy.decide(CheckpointContext(2, 2)).should_checkpoint
    decision = policy.decide(CheckpointContext(3, 3))
    assert decision.should_checkpoint
    assert decision.policy_name == "fixed_interval"
    assert decision.threshold == 3


@pytest.mark.parametrize("value", [0, -1, 1.5, True])
def test_fixed_interval_rejects_invalid_configuration(value: object) -> None:
    with pytest.raises(ValueError):
        FixedCheckpointPolicy(value)  # type: ignore[arg-type]


def test_periodic_policy_threshold() -> None:
    policy = PeriodicCheckpointPolicy(3)
    assert not policy.decide(CheckpointContext(3, 2)).should_checkpoint
    assert policy.decide(CheckpointContext(3, 3)).should_checkpoint
    with pytest.raises(ValueError):
        PeriodicCheckpointPolicy(0)


def test_replay_cost_policy_accumulates_configured_step_estimates() -> None:
    policy = ReplayCostCheckpointPolicy(
        checkpoint_cost=5,
        step_costs={"fetch": 2, "transform": 3},
    )
    context = CheckpointContext(
        completed_steps=2,
        events_since_checkpoint=5,
        step_names_since_checkpoint=("fetch", "transform"),
    )
    decision = policy.decide(context)
    assert decision.should_checkpoint
    assert decision.estimated_replay_cost == 5
    assert decision.checkpoint_cost == 5
    assert decision.reason == "configured checkpoint threshold reached"


def test_missing_replay_cost_estimate_uses_configured_fallback() -> None:
    policy = ReplayCostCheckpointPolicy(
        checkpoint_cost=4,
        step_costs={"known": 2},
        missing_step_cost=1,
    )
    decision = policy.decide(
        CheckpointContext(2, 2, step_names_since_checkpoint=("known", "missing"))
    )
    assert not decision.should_checkpoint
    assert decision.estimated_replay_cost == 3
    assert "missing step costs use the configured fallback estimate" in decision.reason


def test_missing_replay_cost_defaults_to_zero_deterministically() -> None:
    policy = ReplayCostCheckpointPolicy(checkpoint_cost=0)
    decision = policy.decide(CheckpointContext(1, 1, step_names_since_checkpoint=("unestimated",)))
    assert decision.should_checkpoint
    assert decision.estimated_replay_cost == 0
    assert "missing step costs" in decision.reason


def test_risk_aware_policy_zero_and_high_failure_probability() -> None:
    policy = RiskAwareCheckpointPolicy(
        checkpoint_cost=8,
        step_costs={"expensive": 10},
    )
    base = dict(
        completed_steps=1, events_since_checkpoint=1, step_names_since_checkpoint=("expensive",)
    )
    zero = policy.decide(CheckpointContext(**base, failure_probability=0))
    assert not zero.should_checkpoint
    assert zero.estimated_replay_cost == 10
    assert zero.failure_probability == 0
    high = policy.decide(CheckpointContext(**base, failure_probability=0.8))
    assert high.should_checkpoint
    assert high.reason == "failure-weighted replay cost reached checkpoint cost"
    assert high.estimated_savings == 0


def test_risk_aware_threshold_and_decisions_are_reproducible() -> None:
    policy = RiskAwareCheckpointPolicy(checkpoint_cost=2, step_costs={"work": 4})
    context = CheckpointContext(
        completed_steps=1,
        events_since_checkpoint=1,
        failure_probability=0.5,
        step_names_since_checkpoint=("work",),
    )
    assert policy.decide(context) == policy.decide(context)
    assert policy.decide(context).should_checkpoint


@pytest.mark.parametrize("probability", [-0.1, 1.1, float("nan")])
def test_invalid_failure_probabilities_are_rejected(probability: float) -> None:
    with pytest.raises(ValueError):
        CheckpointContext(1, 1, failure_probability=probability)


def test_risk_policy_requires_failure_probability() -> None:
    with pytest.raises(ValueError):
        RiskAwareCheckpointPolicy(1).decide(CheckpointContext(1, 1))


@pytest.mark.parametrize(
    "factory",
    [
        lambda: ReplayCostCheckpointPolicy(-1),
        lambda: ReplayCostCheckpointPolicy(1, {"step": float("inf")}),
        lambda: ReplayCostCheckpointPolicy(1, missing_step_cost=-1),
        lambda: RiskAwareCheckpointPolicy(-1),
    ],
)
def test_cost_policies_reject_invalid_configuration(factory) -> None:
    with pytest.raises(ValueError):
        factory()
