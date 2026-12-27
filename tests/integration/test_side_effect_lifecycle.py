from pathlib import Path

import pytest
from pydantic import ValidationError

from agentreplay import (
    IdempotencyClassification,
    OperationOutcome,
    ReplayRuntime,
    SideEffectAlreadyExistsError,
    SideEffectApprovalDecision,
    SideEffectApprovalRecord,
    SideEffectApprovalStatus,
    SideEffectDefinition,
    SideEffectOutcome,
    SideEffectStatus,
    SideEffectTransitionError,
    SideEffectVerification,
    Workflow,
)
from agentreplay.exceptions import StorageError
from agentreplay.storage import SQLiteStore
from agentreplay.types import ExecutionEvent, WorkflowRun, WorkflowStatus


def _run(runtime: ReplayRuntime, workflow: Workflow, run_id: str) -> None:
    runtime.execute(workflow, run_id=run_id)


def _single_step() -> Workflow:
    workflow = Workflow("side-effects")

    @workflow.step(name="send")
    def send(context):
        return {"sent": True}

    return workflow


def test_side_effect_lifecycle_is_explicit_and_transactionally_persisted(tmp_path: Path) -> None:
    workflow = _single_step()
    definition = SideEffectDefinition(
        operation_id="stable-op",
        run_id="lifecycle",
        step_id="send",
        operation_type="message.send",
        description="Send an outbound message",
        idempotency_classification=IdempotencyClassification.IDEMPOTENT_DECLARED,
        idempotency_key="message-123",
        request={"recipient": "user-1"},
    )
    with ReplayRuntime(tmp_path / "lifecycle.db") as runtime:
        _run(runtime, workflow, "lifecycle")
        planned = runtime.create_side_effect(definition)
        assert planned.status == SideEffectStatus.PLANNED
        assert planned.outcome == SideEffectOutcome.NOT_STARTED
        assert planned.idempotency_classification == IdempotencyClassification.IDEMPOTENT_DECLARED
        with pytest.raises(SideEffectAlreadyExistsError):
            runtime.create_side_effect(definition)

        started = runtime.start_side_effect("stable-op")
        assert started.status == SideEffectStatus.STARTED
        assert started.started_at is not None
        completed = runtime.complete_side_effect("stable-op")
        assert completed.status == SideEffectStatus.COMPLETED
        assert completed.outcome == SideEffectOutcome.CONFIRMED_SUCCEEDED
        assert [transition.to_status for transition in completed.transitions] == [
            SideEffectStatus.STARTED,
            SideEffectStatus.COMPLETED,
        ]
        assert runtime.get_side_effect("stable-op") == completed


def test_failed_operation_records_confirmed_failure() -> None:
    workflow = _single_step()
    with ReplayRuntime() as runtime:
        _run(runtime, workflow, "failed-effect")
        runtime.create_side_effect(
            SideEffectDefinition(
                operation_id="failed-op",
                run_id="failed-effect",
                step_id="send",
                operation_type="send",
            )
        )
        runtime.start_side_effect("failed-op")
        failed = runtime.fail_side_effect("failed-op")
        assert failed.status == SideEffectStatus.FAILED
        assert failed.outcome == OperationOutcome.CONFIRMED_FAILED
        with pytest.raises(SideEffectTransitionError):
            runtime.start_side_effect("failed-op")
        retry = runtime.create_side_effect(
            SideEffectDefinition(
                operation_id="failed-op-attempt-2",
                run_id="failed-effect",
                step_id="send",
                operation_type="send",
            )
        )
        assert retry.status == SideEffectStatus.PLANNED
        assert runtime.start_side_effect("failed-op-attempt-2").status == SideEffectStatus.STARTED


def test_conflicting_side_effect_transitions_are_rejected() -> None:
    workflow = _single_step()
    with ReplayRuntime() as runtime:
        _run(runtime, workflow, "conflict")
        runtime.create_side_effect(
            SideEffectDefinition(
                operation_id="conflict-op", run_id="conflict", step_id="send", operation_type="send"
            )
        )
        with pytest.raises(SideEffectTransitionError):
            runtime.complete_side_effect("conflict-op")
        runtime.start_side_effect("conflict-op")
        with pytest.raises(SideEffectTransitionError):
            runtime.start_side_effect("conflict-op")
        runtime.complete_side_effect("conflict-op")
        with pytest.raises(SideEffectTransitionError):
            runtime.fail_side_effect("conflict-op")


def test_external_verification_records_verifier_time_outcome_and_evidence() -> None:
    workflow = _single_step()
    with ReplayRuntime() as runtime:
        _run(runtime, workflow, "verify-effect")
        runtime.create_side_effect(
            SideEffectDefinition(
                operation_id="verify-op",
                run_id="verify-effect",
                step_id="send",
                operation_type="send",
            )
        )
        runtime.start_side_effect("verify-op")
        runtime.mark_side_effect_unknown("verify-op")
        verified = runtime.verify_side_effect(
            "verify-op",
            SideEffectVerification(
                verified_by="operator:alice",
                outcome=SideEffectOutcome.CONFIRMED_SUCCEEDED,
                evidence_reference="ticket-882",
                evidence={"source": "provider dashboard"},
            ),
        )
        assert verified.status == SideEffectStatus.VERIFIED_EXTERNALLY
        assert verified.verification is not None
        assert verified.verification.verified_by == "operator:alice"
        assert verified.verification.verified_at is not None
        assert verified.verification.evidence_reference == "ticket-882"
        assert verified.verification.outcome == SideEffectOutcome.CONFIRMED_SUCCEEDED


def test_approval_decision_is_persisted_separately_from_external_outcome() -> None:
    workflow = _single_step()
    with ReplayRuntime() as runtime:
        _run(runtime, workflow, "approval-record")
        runtime.create_side_effect(
            SideEffectDefinition(
                operation_id="approval-op",
                run_id="approval-record",
                step_id="send",
                operation_type="send",
            )
        )
        runtime.start_side_effect("approval-op")
        runtime.mark_side_effect_unknown("approval-op")
        pending = runtime.require_side_effect_approval("approval-op")
        assert pending.approval_status == SideEffectApprovalStatus.PENDING

        approved = runtime.record_side_effect_approval(
            "approval-op",
            SideEffectApprovalRecord(
                decided_by="operator:alice",
                decision=SideEffectApprovalDecision.APPROVED,
                reason="Proceed under the application recovery procedure",
                evidence_reference="approval-42",
            ),
        )
        assert approved.approval_status == SideEffectApprovalStatus.APPROVED
        assert approved.approvals[0].decided_by == "operator:alice"
        assert approved.approvals[0].reason.startswith("Proceed")
        assert approved.approvals[0].evidence_reference == "approval-42"
        assert approved.status == SideEffectStatus.NEEDS_APPROVAL
        assert approved.outcome == SideEffectOutcome.NEEDS_APPROVAL
        assert approved.verification is None


def test_external_verification_does_not_resolve_pending_approval() -> None:
    workflow = _single_step()
    with ReplayRuntime() as runtime:
        _run(runtime, workflow, "verification-and-approval")
        runtime.create_side_effect(
            SideEffectDefinition(
                operation_id="verify-and-approve-op",
                run_id="verification-and-approval",
                step_id="send",
                operation_type="send",
            )
        )
        runtime.start_side_effect("verify-and-approve-op")
        runtime.mark_side_effect_unknown("verify-and-approve-op")
        runtime.require_side_effect_approval("verify-and-approve-op")
        verified = runtime.verify_side_effect(
            "verify-and-approve-op",
            SideEffectVerification(
                verified_by="external reviewer",
                outcome=SideEffectOutcome.CONFIRMED_FAILED,
            ),
        )
        assert verified.status == SideEffectStatus.VERIFIED_EXTERNALLY
        assert verified.approval_status == SideEffectApprovalStatus.PENDING

        plan = runtime.inspect_recovery(workflow, run_id="verification-and-approval")
        assert plan.operations_requiring_approval == ("verify-and-approve-op",)
        assert any(blocker.code == "SIDE_EFFECT_APPROVAL_REQUIRED" for blocker in plan.blockers)


def test_rejected_side_effect_approval_is_durable_and_remains_blocking() -> None:
    workflow = _single_step()
    with ReplayRuntime() as runtime:
        _run(runtime, workflow, "rejected-approval")
        runtime.create_side_effect(
            SideEffectDefinition(
                operation_id="rejected-op",
                run_id="rejected-approval",
                step_id="send",
                operation_type="send",
            )
        )
        runtime.start_side_effect("rejected-op")
        runtime.require_side_effect_approval("rejected-op")
        rejected = runtime.record_side_effect_approval(
            "rejected-op",
            SideEffectApprovalRecord(
                decided_by="operator:bob",
                decision=SideEffectApprovalDecision.REJECTED,
                reason="Do not repeat this operation",
            ),
        )
        assert rejected.approval_status == SideEffectApprovalStatus.REJECTED
        plan = runtime.inspect_recovery(workflow, run_id="rejected-approval")
        assert any(blocker.code == "SIDE_EFFECT_APPROVAL_REJECTED" for blocker in plan.blockers)


def test_side_effect_approval_write_rolls_back_on_sqlite_failure(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "rollback-approval.db")
    run = WorkflowRun(run_id="approval-rollback", workflow_id="wf", workflow_version="1")
    store.save_run(run)
    store.create_side_effect(
        SideEffectDefinition(
            operation_id="approval-rollback-op",
            run_id=run.run_id,
            step_id="step",
            operation_type="external",
        )
    )
    store.start_side_effect("approval-rollback-op")
    store.require_side_effect_approval("approval-rollback-op")
    pending = store.get_side_effect("approval-rollback-op")
    store._connection.execute("""
        CREATE TRIGGER reject_side_effect_approval
        BEFORE UPDATE ON side_effects
        BEGIN
            SELECT RAISE(ABORT, 'approval rejected');
        END
    """)
    store._connection.commit()
    with pytest.raises(StorageError):
        store.record_side_effect_approval(
            "approval-rollback-op",
            SideEffectApprovalRecord(
                decided_by="operator",
                decision=SideEffectApprovalDecision.APPROVED,
            ),
        )
    assert store.get_side_effect("approval-rollback-op") == pending
    store.close()


def test_invalid_external_verification_records_are_rejected() -> None:
    with pytest.raises(ValidationError):
        SideEffectVerification(verified_by="", outcome=SideEffectOutcome.CONFIRMED_FAILED)
    with pytest.raises(ValidationError):
        SideEffectVerification(verified_by="operator", outcome=SideEffectOutcome.OUTCOME_UNKNOWN)


def test_process_interruption_after_start_is_unknown_to_recovery(tmp_path: Path) -> None:
    workflow = _single_step()
    store = SQLiteStore(tmp_path / "interrupted-operation.db")
    runtime = ReplayRuntime(store)
    run = WorkflowRun(
        run_id="interrupted-operation",
        workflow_id=workflow.workflow_id,
        workflow_version=workflow.version,
        status=WorkflowStatus.RUNNING,
    )
    store.create_run_with_event(
        run,
        ExecutionEvent(
            run_id=run.run_id,
            sequence=0,
            event_type="run.created",
            payload={"workflow_id": run.workflow_id, "workflow_version": run.workflow_version},
        ),
    )
    store.update_run_with_event(
        run.model_copy(update={"status": WorkflowStatus.RUNNING}),
        ExecutionEvent(run_id=run.run_id, sequence=1, event_type="run.started"),
    )
    store.append_event(
        ExecutionEvent(
            run_id=run.run_id,
            sequence=2,
            event_type="step.started",
            step_id="send",
            payload={"step_name": "send"},
        )
    )
    runtime.create_side_effect(
        SideEffectDefinition(
            operation_id="interrupted-op",
            run_id=run.run_id,
            step_id="send",
            operation_type="message.send",
        )
    )
    runtime.start_side_effect("interrupted-op")

    plan = runtime.inspect_recovery(workflow, run_id=run.run_id)
    assert plan.side_effects_started == ("interrupted-op",)
    assert plan.side_effects_uncertain == ("interrupted-op",)
    assert plan.operations_requiring_verification == ("interrupted-op",)
    assert plan.eligible_steps == ()
    store.close()


def test_recovery_plan_categorizes_side_effect_lifecycle_states() -> None:
    workflow = _single_step()
    with ReplayRuntime() as runtime:
        _run(runtime, workflow, "categories")
        for operation_id in (
            "planned",
            "started",
            "completed",
            "failed",
            "unknown",
            "approval",
            "verified",
        ):
            runtime.create_side_effect(
                SideEffectDefinition(
                    operation_id=operation_id,
                    run_id="categories",
                    step_id="send",
                    operation_type="test",
                )
            )
        runtime.start_side_effect("started")
        runtime.start_side_effect("completed")
        runtime.complete_side_effect("completed")
        runtime.start_side_effect("failed")
        runtime.fail_side_effect("failed")
        runtime.start_side_effect("unknown")
        runtime.mark_side_effect_unknown("unknown")
        runtime.start_side_effect("approval")
        runtime.require_side_effect_approval("approval")
        runtime.start_side_effect("verified")
        runtime.mark_side_effect_unknown("verified")
        runtime.verify_side_effect(
            "verified",
            SideEffectVerification(
                verified_by="operator",
                outcome=SideEffectOutcome.CONFIRMED_FAILED,
                evidence_reference="case-9",
            ),
        )
        plan = runtime.inspect_recovery(workflow, run_id="categories")
        assert plan.side_effects_planned == ("planned",)
        assert plan.side_effects_started == ("started",)
        assert plan.side_effects_completed == ("completed",)
        assert plan.side_effects_failed == ("failed",)
        assert set(plan.side_effects_uncertain) == {"started", "unknown", "approval"}
        assert plan.side_effects_verified == ("verified",)
        assert set(plan.operations_requiring_verification) == {"started", "unknown"}
        assert plan.operations_requiring_approval == ("approval",)


def test_side_effect_transition_rolls_back_on_sqlite_failure(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "rollback-side-effect.db")
    run = WorkflowRun(run_id="rollback", workflow_id="wf", workflow_version="1")
    store.save_run(run)
    record = store.create_side_effect(
        SideEffectDefinition(
            operation_id="rollback-op",
            run_id="rollback",
            step_id="send",
            operation_type="send",
        )
    )
    store._connection.execute("""
        CREATE TRIGGER reject_side_effect_transition
        BEFORE UPDATE ON side_effects
        BEGIN
            SELECT RAISE(ABORT, 'transition rejected');
        END
    """)
    store._connection.commit()
    with pytest.raises(StorageError):
        store.start_side_effect("rollback-op")
    assert store.get_side_effect("rollback-op") == record
    store.close()
