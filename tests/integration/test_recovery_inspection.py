from pathlib import Path

from agentreplay import (
    OperationOutcome,
    RecoveryStatus,
    ReplayRuntime,
    SideEffectRecord,
    Workflow,
)
from agentreplay.storage import SQLiteStore


def _workflow(version: str = "1") -> Workflow:
    workflow = Workflow("inspect-flow", version=version)

    @workflow.step(name="first")
    def first(context):
        return {"first": context["value"] + 1}

    @workflow.step(name="second")
    def second(context):
        return {"second": context["first"] + 1}

    return workflow


def test_completed_run_inspection_is_terminal_and_deterministic(tmp_path: Path) -> None:
    workflow = _workflow()
    with ReplayRuntime(tmp_path / "completed.db") as runtime:
        runtime.execute(workflow, inputs={"value": 2}, run_id="completed")
        first = runtime.inspect_recovery(workflow, run_id="completed")
        second = runtime.inspect_recovery(workflow, run_id="completed")
        assert first.status == RecoveryStatus.COMPLETED
        assert first.terminal
        assert first.restored_state == {"value": 2, "first": 3, "second": 4}
        assert first.eligible_steps == ()
        assert first == second


def test_failed_workflow_is_detected_without_retry_proposal() -> None:
    workflow = Workflow("failed-flow")

    @workflow.step(name="fails")
    def fails(context):
        raise RuntimeError("failed")

    with ReplayRuntime() as runtime:
        try:
            runtime.execute(workflow, run_id="failed")
        except Exception:
            pass
        plan = runtime.inspect_recovery(workflow, run_id="failed")
        assert plan.status == RecoveryStatus.FAILED
        assert plan.terminal
        assert plan.eligible_steps == ()
        assert any(decision.action.value == "stop" for decision in plan.decisions)


def test_interrupted_started_step_is_unknown_and_not_eligible(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "interrupted.db")
    runtime = ReplayRuntime(store)
    _seed_interrupted_run(store, workflow, "interrupted", started_step="first")
    plan = runtime.inspect_recovery(workflow, run_id="interrupted")
    assert plan.status == RecoveryStatus.INTERRUPTED
    assert plan.interrupted_steps[0].step_name == "first"
    assert plan.interrupted_steps[0].outcome_uncertain
    assert plan.eligible_steps == ()
    assert any(blocker.code == "INTERRUPTED_STEP_OUTCOME_UNKNOWN" for blocker in plan.blockers)
    store.close()


def test_started_step_without_completion_is_not_inferred_failed(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "unknown.db")
    runtime = ReplayRuntime(store)
    _seed_interrupted_run(store, workflow, "unknown", started_step="first")
    plan = runtime.inspect_recovery(workflow, run_id="unknown")
    assert plan.interrupted_steps[0].outcome_uncertain
    assert not any(blocker.code == "STEP_FAILED" for blocker in plan.blockers)
    store.close()


def test_multiple_checkpoints_select_latest_compatible_checkpoint(tmp_path: Path) -> None:
    workflow = _workflow()
    with ReplayRuntime(tmp_path / "checkpoints.db") as runtime:
        runtime.execute(workflow, inputs={"value": 0}, run_id="checkpoints")
        first = runtime.create_checkpoint(workflow, run_id="checkpoints", completed_step_position=1)
        after_first = runtime.inspect_recovery(workflow, run_id="checkpoints")
        assert after_first.latest_checkpoint == first
        assert after_first.durable_completed_steps_after_checkpoint == ("second",)
        second = runtime.create_checkpoint(
            workflow, run_id="checkpoints", completed_step_position=2
        )
        plan = runtime.inspect_recovery(workflow, run_id="checkpoints")
        assert plan.latest_checkpoint == second
        assert plan.latest_checkpoint != first
        assert plan.durable_completed_steps_after_checkpoint == ()
        assert plan.restored_state == {"value": 0, "first": 1, "second": 2}


def test_incompatible_workflow_definition_blocks_recovery() -> None:
    original = _workflow()
    with ReplayRuntime() as runtime:
        runtime.execute(original, inputs={"value": 0}, run_id="versioned")
        plan = runtime.inspect_recovery(_workflow(version="2"), run_id="versioned")
        assert plan.status == RecoveryStatus.INCOMPATIBLE
        assert not plan.eligible_steps
        assert plan.blockers[0].code == "WORKFLOW_DEFINITION_INCOMPATIBLE"


def test_malformed_history_is_blocked(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "malformed.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"value": 0}, run_id="malformed")
    row = store._connection.execute(
        "SELECT record_json FROM execution_events WHERE run_id=? AND sequence=2", ("malformed",)
    ).fetchone()
    event_json = row[0].replace('"step_name":"first"', '"step_name":"unexpected"')
    store._connection.execute(
        "UPDATE execution_events SET record_json=? WHERE run_id=? AND sequence=2",
        (event_json, "malformed"),
    )
    store._connection.commit()
    plan = runtime.inspect_recovery(workflow, run_id="malformed")
    assert plan.status == RecoveryStatus.BLOCKED
    assert not plan.history_valid
    assert plan.blockers[0].code == "MALFORMED_HISTORY"
    store.close()


def test_uncertain_external_operation_requires_verification(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "verify.db")
    runtime = ReplayRuntime(store)
    _seed_interrupted_run(store, workflow, "verify", started_step="first")
    store.save_side_effect(
        SideEffectRecord(
            run_id="verify",
            step_id="first",
            outcome=OperationOutcome.OUTCOME_UNKNOWN,
        )
    )
    plan = runtime.inspect_recovery(workflow, run_id="verify")
    assert plan.status == RecoveryStatus.NEEDS_VERIFICATION
    assert len(plan.operations_requiring_verification) == 1
    assert plan.interrupted_steps[0].operation_ids == plan.operations_requiring_verification
    store.close()


def test_human_approval_requirement_is_reported(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "approval.db")
    runtime = ReplayRuntime(store)
    _seed_interrupted_run(store, workflow, "approval", started_step="first")
    store.save_side_effect(
        SideEffectRecord(
            run_id="approval",
            step_id="first",
            outcome=OperationOutcome.NEEDS_APPROVAL,
        )
    )
    plan = runtime.inspect_recovery(workflow, run_id="approval")
    assert plan.status == RecoveryStatus.NEEDS_APPROVAL
    assert len(plan.operations_requiring_approval) == 1
    assert any(decision.action.value == "request_approval" for decision in plan.decisions)
    store.close()


def test_next_unstarted_step_is_the_only_eligible_step(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "next-step.db")
    runtime = ReplayRuntime(store)
    _seed_interrupted_run(store, workflow, "next-step", started_step=None, completed_first=True)
    plan = runtime.inspect_recovery(workflow, run_id="next-step")
    assert plan.status == RecoveryStatus.INTERRUPTED
    assert plan.durable_completed_steps == ("first",)
    assert plan.eligible_steps == ("second",)
    store.close()


def _seed_interrupted_run(
    store: SQLiteStore,
    workflow: Workflow,
    run_id: str,
    *,
    started_step: str | None = "second",
    completed_first: bool = False,
) -> None:
    from agentreplay.types import ExecutionEvent, WorkflowRun, WorkflowStatus

    definition = workflow.definition()
    run = WorkflowRun(
        run_id=run_id,
        workflow_id=definition.workflow_id,
        workflow_version=definition.version,
        status=WorkflowStatus.RUNNING,
    )
    event = ExecutionEvent(
        run_id=run_id,
        sequence=0,
        event_type="run.created",
        payload={"workflow_id": definition.workflow_id, "workflow_version": definition.version},
    )
    store.create_run_with_event(run, event)
    running = run.model_copy(update={"status": WorkflowStatus.RUNNING})
    store.update_run_with_event(
        running,
        ExecutionEvent(run_id=run_id, sequence=1, event_type="run.started"),
    )
    sequence = 2
    if completed_first:
        store.append_event(
            ExecutionEvent(
                run_id=run_id,
                sequence=sequence,
                event_type="step.started",
                step_id="first",
                payload={"step_name": "first"},
            )
        )
        store.append_event(
            ExecutionEvent(
                run_id=run_id,
                sequence=sequence + 1,
                event_type="step.completed",
                step_id="first",
                payload={"step_name": "first", "output": {"first": 1}},
            )
        )
        sequence += 2
    if started_step is not None:
        store.append_event(
            ExecutionEvent(
                run_id=run_id,
                sequence=sequence,
                event_type="step.started",
                step_id=started_step,
                payload={"step_name": started_step},
            )
        )
