import json
from pathlib import Path

import pytest

from agentreplay import (
    RecoveryAuthorization,
    RecoveryExecutionBlockedError,
    ReplayRuntime,
    SideEffectApprovalDecision,
    SideEffectApprovalRecord,
    SideEffectDefinition,
    SideEffectOutcome,
    SideEffectVerification,
    StaleRecoveryPlanError,
    Workflow,
    WorkflowPersistenceError,
)
from agentreplay.storage import SQLiteStore
from agentreplay.types import ExecutionEvent, WorkflowRun, WorkflowStatus


def _workflow(calls: list[str], *, version: str = "1", fail_second: bool = False) -> Workflow:
    workflow = Workflow("recovery-exec", version=version)

    @workflow.step(name="first")
    def first(context):
        calls.append("first")
        return {"first": context["seed"] + 1}

    @workflow.step(name="second")
    def second(context):
        calls.append("second")
        if fail_second:
            raise RuntimeError("second failed")
        return {"second": context["first"] + 1}

    @workflow.step(name="third")
    def third(context):
        calls.append("third")
        return {"third": context["second"] + 1}

    return workflow


def _seed_after_first(
    store: SQLiteStore,
    runtime: ReplayRuntime,
    workflow: Workflow,
    run_id: str,
    *,
    interrupted_second: bool = False,
) -> str:
    run = WorkflowRun(
        run_id=run_id,
        workflow_id=workflow.workflow_id,
        workflow_version=workflow.version,
        status=WorkflowStatus.RUNNING,
        input={"seed": 4},
    )
    store.create_run_with_event(
        run,
        ExecutionEvent(
            run_id=run_id,
            sequence=0,
            event_type="run.created",
            payload={"workflow_id": run.workflow_id, "workflow_version": run.workflow_version},
        ),
    )
    running = run.model_copy(update={"status": WorkflowStatus.RUNNING})
    store.update_run_with_event(
        running,
        ExecutionEvent(run_id=run_id, sequence=1, event_type="run.started"),
    )
    store.append_event(
        ExecutionEvent(
            run_id=run_id,
            sequence=2,
            event_type="step.started",
            step_id="first",
            payload={"step_name": "first"},
        )
    )
    store.append_event(
        ExecutionEvent(
            run_id=run_id,
            sequence=3,
            event_type="step.completed",
            step_id="first",
            payload={"step_name": "first", "output": {"first": 5}},
        )
    )
    checkpoint = runtime.create_checkpoint(workflow, run_id=run_id, completed_step_position=1)
    if interrupted_second:
        store.append_event(
            ExecutionEvent(
                run_id=run_id,
                sequence=len(store.list_events(run_id)),
                event_type="step.started",
                step_id="second",
                payload={"step_name": "second"},
            )
        )
    return checkpoint.checkpoint_id


def _authorization() -> RecoveryAuthorization:
    return RecoveryAuthorization(authorized_by="test operator", reason="resume approved")


def _record_successful_operation(
    runtime: ReplayRuntime,
    *,
    run_id: str,
    operation_id: str,
    step_id: str,
    verified: bool = False,
) -> None:
    runtime.create_side_effect(
        SideEffectDefinition(
            operation_id=operation_id,
            run_id=run_id,
            step_id=step_id,
            operation_type="external.operation",
        )
    )
    runtime.start_side_effect(operation_id)
    if verified:
        runtime.mark_side_effect_unknown(operation_id)
        runtime.verify_side_effect(
            operation_id,
            SideEffectVerification(
                verified_by="operator",
                outcome=SideEffectOutcome.CONFIRMED_SUCCEEDED,
                evidence_reference=f"evidence-{operation_id}",
            ),
        )
    else:
        runtime.complete_side_effect(operation_id)


def test_recovery_executes_remaining_steps_from_checkpoint_and_limits_invocation(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "execute-recovery.db")
    runtime = ReplayRuntime(store)
    checkpoint_id = _seed_after_first(store, runtime, workflow, "resume")
    plan = runtime.inspect_recovery(workflow, run_id="resume")
    assert plan.eligible_steps == ("second", "third")

    first_result = runtime.execute_recovery(
        workflow,
        plan,
        authorization=_authorization(),
        max_steps=1,
    )
    assert first_result.checkpoint_id == checkpoint_id
    assert first_result.executed_steps == ("second",)
    assert not first_result.workflow_completed
    assert first_result.state == {"seed": 4, "first": 5, "second": 6}
    assert calls == ["second"]
    assert any(event.event_type == "recovery.authorized" for event in first_result.events)
    assert any(event.event_type == "step.started" for event in first_result.events)
    assert any(event.event_type == "step.completed" for event in first_result.events)

    next_plan = runtime.inspect_recovery(workflow, run_id="resume")
    assert next_plan.eligible_steps == ("third",)
    second_result = runtime.execute_recovery(workflow, next_plan, authorization=_authorization())
    assert second_result.workflow_completed
    assert second_result.run_status == WorkflowStatus.COMPLETED
    assert second_result.executed_steps == ("third",)
    assert second_result.state == {"seed": 4, "first": 5, "second": 6, "third": 7}
    assert calls == ["second", "third"]
    assert runtime.get_run("resume").state["first"] == 5
    store.close()


def test_recovery_requires_explicit_authorization(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "authorization.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "auth")
    plan = runtime.inspect_recovery(workflow, run_id="auth")
    with pytest.raises(RecoveryExecutionBlockedError):
        runtime.execute_recovery(workflow, plan, authorization=None)  # type: ignore[arg-type]
    assert calls == []
    assert not any(
        event.event_type == "recovery.authorized" for event in runtime.get_run("auth").events
    )
    store.close()


def test_authorization_is_caller_supplied_audit_assertion(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "caller-assertion.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "caller-assertion")
    plan = runtime.inspect_recovery(workflow, run_id="caller-assertion")
    authorization = RecoveryAuthorization(
        authorized_by="unverified caller text", reason="caller supplied reason"
    )

    result = runtime.execute_recovery(workflow, plan, authorization=authorization, max_steps=1)

    event = next(event for event in result.events if event.event_type == "recovery.authorized")
    assert event.payload["authorized_by"] == "unverified caller text"
    assert event.payload["authorization_id"] == authorization.authorization_id
    assert calls == ["second"]
    store.close()


@pytest.mark.parametrize(
    ("event_type", "fail_second", "expected_calls", "expected_authorized"),
    [
        ("recovery.authorized", False, [], False),
        ("recovery.execution.started", False, [], True),
        ("step.started", False, [], True),
        ("step.failed", True, ["second"], True),
        ("run.completed", False, ["second", "third"], True),
    ],
)
def test_recovery_persistence_fault_boundaries_stop_correctly(
    tmp_path: Path,
    event_type: str,
    fail_second: bool,
    expected_calls: list[str],
    expected_authorized: bool,
) -> None:
    calls: list[str] = []
    workflow = _workflow(calls, fail_second=fail_second)
    store = SQLiteStore(tmp_path / f"recovery-{event_type.replace('.', '-')}.db")
    runtime = ReplayRuntime(store)
    run_id = "fault-boundary"
    _seed_after_first(store, runtime, workflow, run_id)
    plan = runtime.inspect_recovery(workflow, run_id=run_id)
    store._connection.execute(
        "CREATE TRIGGER reject_boundary_event BEFORE INSERT ON execution_events "
        f"WHEN json_extract(NEW.record_json, '$.event_type') = '{event_type}' "
        "BEGIN SELECT RAISE(ABORT, 'injected recovery persistence failure'); END"
    )
    store._connection.commit()

    with pytest.raises(WorkflowPersistenceError):
        runtime.execute_recovery(workflow, plan, authorization=_authorization())

    assert calls == expected_calls
    event_types = [event.event_type for event in runtime.get_run(run_id).events]
    assert ("recovery.authorized" in event_types) is expected_authorized
    if event_type == "step.failed":
        assert "step.failed" not in event_types
        assert runtime.inspect_recovery(workflow, run_id=run_id).interrupted_steps
    if event_type == "run.completed":
        assert event_types.count("step.completed") == 3
        assert "run.completed" not in event_types
    store.close()


def test_stale_plan_is_rejected_before_steps_execute(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "stale-plan.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "stale")
    plan = runtime.inspect_recovery(workflow, run_id="stale")
    runtime.create_side_effect(
        SideEffectDefinition(
            operation_id="new-side-effect",
            run_id="stale",
            step_id="third",
            operation_type="test",
        )
    )
    with pytest.raises(StaleRecoveryPlanError):
        runtime.execute_recovery(workflow, plan, authorization=_authorization())
    assert calls == []
    store.close()


def test_incompatible_workflow_is_rejected_before_execution(tmp_path: Path) -> None:
    calls: list[str] = []
    original = _workflow(calls)
    store = SQLiteStore(tmp_path / "incompatible-recovery.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, original, "incompatible")
    plan = runtime.inspect_recovery(_workflow(calls, version="2"), run_id="incompatible")
    with pytest.raises(RecoveryExecutionBlockedError):
        runtime.execute_recovery(
            _workflow(calls, version="2"), plan, authorization=_authorization()
        )
    assert calls == []
    store.close()


def test_interrupted_step_and_uncertain_side_effect_block_execution(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "uncertain-recovery.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "uncertain", interrupted_second=True)
    runtime.create_side_effect(
        SideEffectDefinition(
            operation_id="uncertain-op",
            run_id="uncertain",
            step_id="second",
            operation_type="external",
        )
    )
    runtime.start_side_effect("uncertain-op")
    plan = runtime.inspect_recovery(workflow, run_id="uncertain")
    with pytest.raises(RecoveryExecutionBlockedError):
        runtime.execute_recovery(workflow, plan, authorization=_authorization())
    assert calls == []
    store.close()


def test_completed_side_effect_blocks_eligible_step_execution(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "completed-operation-block.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "completed-operation")
    _record_successful_operation(
        runtime,
        run_id="completed-operation",
        operation_id="completed-second",
        step_id="second",
    )

    plan = runtime.inspect_recovery(workflow, run_id="completed-operation")
    assert plan.eligible_steps == ()
    assert any(
        blocker.code == "STEP_HAS_SUCCESSFUL_SIDE_EFFECT"
        and blocker.operation_id == "completed-second"
        for blocker in plan.blockers
    )
    with pytest.raises(RecoveryExecutionBlockedError):
        runtime.execute_recovery(workflow, plan, authorization=_authorization())
    assert calls == []
    store.close()


def test_verified_success_side_effect_blocks_eligible_step_execution(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "verified-operation-block.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "verified-operation")
    _record_successful_operation(
        runtime,
        run_id="verified-operation",
        operation_id="verified-second",
        step_id="second",
        verified=True,
    )

    plan = runtime.inspect_recovery(workflow, run_id="verified-operation")
    assert plan.eligible_steps == ()
    assert any(
        blocker.code == "STEP_HAS_SUCCESSFUL_SIDE_EFFECT"
        and blocker.operation_id == "verified-second"
        for blocker in plan.blockers
    )
    with pytest.raises(RecoveryExecutionBlockedError):
        runtime.execute_recovery(workflow, plan, authorization=_authorization())
    assert calls == []
    store.close()


def test_side_effect_from_another_run_does_not_block_current_run(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "side-effect-run-isolation.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "current-run")
    _seed_after_first(store, runtime, workflow, "other-run")
    _record_successful_operation(
        runtime,
        run_id="other-run",
        operation_id="other-run-second",
        step_id="second",
    )

    plan = runtime.inspect_recovery(workflow, run_id="current-run")
    assert plan.eligible_steps == ("second", "third")
    result = runtime.execute_recovery(workflow, plan, authorization=_authorization(), max_steps=1)
    assert result.executed_steps == ("second",)
    assert calls == ["second"]
    store.close()


def test_all_successful_operations_for_eligible_steps_block_recovery(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "multiple-successful-operations.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "multiple-operations")
    _record_successful_operation(
        runtime,
        run_id="multiple-operations",
        operation_id="second-op-a",
        step_id="second",
    )
    _record_successful_operation(
        runtime,
        run_id="multiple-operations",
        operation_id="second-op-b",
        step_id="second",
        verified=True,
    )
    _record_successful_operation(
        runtime,
        run_id="multiple-operations",
        operation_id="third-op",
        step_id="third",
    )

    plan = runtime.inspect_recovery(workflow, run_id="multiple-operations")
    blocked_ids = {
        blocker.operation_id
        for blocker in plan.blockers
        if blocker.code == "STEP_HAS_SUCCESSFUL_SIDE_EFFECT"
    }
    assert blocked_ids == {"second-op-a", "second-op-b", "third-op"}
    assert plan.eligible_steps == ()
    with pytest.raises(RecoveryExecutionBlockedError):
        runtime.execute_recovery(workflow, plan, authorization=_authorization())
    assert calls == []
    store.close()


def test_contradictory_side_effect_record_blocks_recovery(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "contradictory-side-effect.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "contradictory")
    runtime.create_side_effect(
        SideEffectDefinition(
            operation_id="contradictory-op",
            run_id="contradictory",
            step_id="second",
            operation_type="external.operation",
        )
    )
    row = store._connection.execute(
        "SELECT record_json FROM side_effects WHERE operation_id=?", ("contradictory-op",)
    ).fetchone()
    record = json.loads(row[0])
    record["status"] = "completed"
    record["outcome"] = "confirmed_failed"
    store._connection.execute(
        "UPDATE side_effects SET record_json=? WHERE operation_id=?",
        (json.dumps(record), "contradictory-op"),
    )
    store._connection.commit()

    plan = runtime.inspect_recovery(workflow, run_id="contradictory")
    assert not plan.history_valid
    assert plan.eligible_steps == ()
    with pytest.raises(RecoveryExecutionBlockedError):
        runtime.execute_recovery(workflow, plan, authorization=_authorization())
    assert calls == []
    store.close()


def test_uncorrelatable_side_effect_step_blocks_recovery(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "uncorrelatable-side-effect.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "uncorrelatable")
    runtime.create_side_effect(
        SideEffectDefinition(
            operation_id="unknown-step-op",
            run_id="uncorrelatable",
            step_id="not-declared",
            operation_type="external.operation",
        )
    )

    plan = runtime.inspect_recovery(workflow, run_id="uncorrelatable")
    assert not plan.history_valid
    assert plan.blockers[0].code == "SIDE_EFFECT_STEP_UNCORRELATABLE"
    assert plan.eligible_steps == ()
    with pytest.raises(RecoveryExecutionBlockedError):
        runtime.execute_recovery(workflow, plan, authorization=_authorization())
    assert calls == []
    store.close()


def test_explicit_side_effect_approval_resolves_only_approval_blocker(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "explicit-approval-recovery.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "explicit-approval")
    runtime.create_side_effect(
        SideEffectDefinition(
            operation_id="approved-unknown-op",
            run_id="explicit-approval",
            step_id="second",
            operation_type="external.operation",
        )
    )
    runtime.start_side_effect("approved-unknown-op")
    runtime.require_side_effect_approval("approved-unknown-op")

    pending_plan = runtime.inspect_recovery(workflow, run_id="explicit-approval")
    assert pending_plan.operations_requiring_approval == ("approved-unknown-op",)
    with pytest.raises(RecoveryExecutionBlockedError):
        runtime.execute_recovery(workflow, pending_plan, authorization=_authorization())
    assert calls == []

    approved = runtime.record_side_effect_approval(
        "approved-unknown-op",
        SideEffectApprovalRecord(
            decided_by="operator",
            decision=SideEffectApprovalDecision.APPROVED,
            reason="Caller explicitly accepts the recovery action",
        ),
    )
    assert approved.outcome.value == "needs_approval"
    approved_plan = runtime.inspect_recovery(workflow, run_id="explicit-approval")
    assert not approved_plan.operations_requiring_approval
    assert not approved_plan.blockers
    result = runtime.execute_recovery(
        workflow, approved_plan, authorization=_authorization(), max_steps=1
    )
    assert result.executed_steps == ("second",)
    assert calls == ["second"]
    store.close()


def test_execution_failure_is_reported_and_stops_later_steps(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls, fail_second=True)
    store = SQLiteStore(tmp_path / "failed-recovery.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "failed-recovery")
    plan = runtime.inspect_recovery(workflow, run_id="failed-recovery")
    result = runtime.execute_recovery(workflow, plan, authorization=_authorization())
    assert result.run_status == WorkflowStatus.FAILED
    assert result.failed_step == "second"
    assert result.failure_type == "RuntimeError"
    assert result.failure_message == "second failed"
    assert calls == ["second"]
    store.close()


def test_recovery_step_completion_persistence_failure_stops_execution(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "persistence-failure.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "persistence")
    plan = runtime.inspect_recovery(workflow, run_id="persistence")
    store._connection.execute("""
        CREATE TRIGGER reject_recovery_completion
        BEFORE INSERT ON execution_events
        WHEN json_extract(NEW.record_json, '$.event_type') = 'step.completed'
        BEGIN
            SELECT RAISE(ABORT, 'step completion rejected');
        END
    """)
    store._connection.commit()
    with pytest.raises(WorkflowPersistenceError):
        runtime.execute_recovery(workflow, plan, authorization=_authorization(), max_steps=1)
    assert calls == ["second"]
    assert (
        runtime.inspect_recovery(workflow, run_id="persistence").interrupted_steps[0].step_name
        == "second"
    )
    store.close()


def test_duplicate_recovery_invocation_rejects_stale_plan(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = _workflow(calls)
    store = SQLiteStore(tmp_path / "duplicate-invocation.db")
    runtime = ReplayRuntime(store)
    _seed_after_first(store, runtime, workflow, "duplicate-invocation")
    plan = runtime.inspect_recovery(workflow, run_id="duplicate-invocation")
    runtime.execute_recovery(workflow, plan, authorization=_authorization(), max_steps=1)
    with pytest.raises(StaleRecoveryPlanError):
        runtime.execute_recovery(workflow, plan, authorization=_authorization(), max_steps=1)
    assert calls == ["second"]
    store.close()
