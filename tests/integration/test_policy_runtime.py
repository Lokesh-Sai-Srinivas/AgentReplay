from pathlib import Path

from agentreplay import ReplayRuntime, RiskAwareCheckpointPolicy, Workflow


def _workflow() -> Workflow:
    workflow = Workflow("policy-flow")

    @workflow.step(name="first")
    def first(context):
        return {"first": context["input"] + 1}

    @workflow.step(name="second")
    def second(context):
        return {"second": context["first"] + 1}

    return workflow


def test_policy_application_persists_at_safe_boundary_and_skips_duplicate(
    tmp_path: Path,
) -> None:
    workflow = _workflow()
    policy = RiskAwareCheckpointPolicy(
        checkpoint_cost=4,
        step_costs={"first": 5},
    )
    with ReplayRuntime(tmp_path / "policy.db") as runtime:
        runtime.execute(workflow, inputs={"input": 2}, run_id="policy-run")
        decision = runtime.apply_checkpoint_policy(
            workflow,
            run_id="policy-run",
            completed_step_position=1,
            policy=policy,
            failure_probability=0.8,
        )
        assert decision.should_checkpoint
        assert decision.checkpoint_created
        assert decision.checkpoint_id is not None
        assert runtime.get_checkpoint(decision.checkpoint_id) is not None

        repeated = runtime.apply_checkpoint_policy(
            workflow,
            run_id="policy-run",
            completed_step_position=1,
            policy=policy,
            failure_probability=0.8,
        )
        assert not repeated.should_checkpoint
        assert not repeated.checkpoint_created
        assert len(runtime.list_checkpoints("policy-run")) == 1


def test_policy_application_does_not_checkpoint_before_a_completed_step() -> None:
    workflow = _workflow()
    with ReplayRuntime() as runtime:
        runtime.execute(workflow, inputs={"input": 1}, run_id="empty-boundary")
        decision = runtime.apply_checkpoint_policy(
            workflow,
            run_id="empty-boundary",
            completed_step_position=0,
            policy=RiskAwareCheckpointPolicy(checkpoint_cost=0),
            failure_probability=1,
        )
        assert not decision.should_checkpoint
        assert not runtime.list_checkpoints("empty-boundary")
