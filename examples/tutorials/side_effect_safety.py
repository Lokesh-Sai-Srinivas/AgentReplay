"""Use fake local outcomes to demonstrate side-effect verification and blockers."""

from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from tutorial_support import seed_interrupted_run

from agentreplay import (
    ExecutionContext,
    RecoveryAuthorization,
    RecoveryExecutionBlockedError,
    ReplayRuntime,
    SideEffectApprovalDecision,
    SideEffectApprovalRecord,
    SideEffectDefinition,
    SideEffectOutcome,
    SideEffectVerification,
    SQLiteStore,
    Workflow,
)


def main() -> None:
    invocations: list[str] = []
    workflow = Workflow("side_effect_tutorial", version="1")

    @workflow.step(name="prepare")
    def prepare(context: ExecutionContext) -> dict[str, str]:
        return {"prepared": "local data"}

    @workflow.step(name="publish")
    def publish(context: ExecutionContext) -> dict[str, str]:
        # This is only a local counter. No network or external service is called.
        invocations.append("publish")
        return {"published": context["prepared"]}

    run_id = str(uuid4())
    operation_id = str(uuid4())
    with TemporaryDirectory(prefix="agentreplay-side-effect-") as temporary_directory:
        database = Path(temporary_directory) / "tutorial.db"
        with SQLiteStore(database) as store:
            runtime = ReplayRuntime(store)
            seed_interrupted_run(
                store,
                workflow,
                run_id=run_id,
                inputs={},
                completed_step="prepare",
                completed_output={"prepared": "local data"},
            )
            runtime.create_side_effect(
                SideEffectDefinition(
                    operation_id=operation_id,
                    run_id=run_id,
                    step_id="publish",
                    operation_type="local.demo",
                    description="A fake local publish outcome for this tutorial",
                )
            )

            # A started operation with no known result is uncertain, not failed.
            runtime.start_side_effect(operation_id)
            runtime.mark_side_effect_unknown(operation_id)
            uncertain_plan = runtime.inspect_recovery(workflow, run_id=run_id)
            assert uncertain_plan.operations_requiring_verification == (operation_id,)
            print(
                "Unknown outcome requires verification: "
                f"{uncertain_plan.operations_requiring_verification}"
            )
            try:
                runtime.execute_recovery(
                    workflow,
                    uncertain_plan,
                    authorization=RecoveryAuthorization(
                        authorized_by="tutorial operator",
                        reason="demonstrate that an unknown outcome blocks execution",
                    ),
                )
            except RecoveryExecutionBlockedError as error:
                print(f"Recovery blocked for unknown outcome: {error}")
            else:
                raise AssertionError("An unknown side-effect outcome must block recovery")
            assert invocations == []

            # The verifier is the caller; AgentReplay stores this assertion and does
            # not contact or independently verify any external system.
            runtime.verify_side_effect(
                operation_id,
                SideEffectVerification(
                    verified_by="tutorial operator",
                    outcome=SideEffectOutcome.CONFIRMED_SUCCEEDED,
                    evidence_reference="local-demo-record-1",
                ),
            )
            verified_plan = runtime.inspect_recovery(workflow, run_id=run_id)
            assert any(
                blocker.code == "STEP_HAS_SUCCESSFUL_SIDE_EFFECT"
                for blocker in verified_plan.blockers
            )
            try:
                runtime.execute_recovery(
                    workflow,
                    verified_plan,
                    authorization=RecoveryAuthorization(
                        authorized_by="tutorial operator",
                        reason="demonstrate that a successful operation blocks repeating its step",
                    ),
                )
            except RecoveryExecutionBlockedError as error:
                print(f"Recovery blocked after confirmed success: {error}")
            else:
                raise AssertionError("A confirmed successful operation must block this step")
            assert invocations == []

            # Approval and outcome verification are distinct persisted assertions.
            approval_operation_id = str(uuid4())
            runtime.create_side_effect(
                SideEffectDefinition(
                    operation_id=approval_operation_id,
                    run_id=run_id,
                    step_id="publish",
                    operation_type="local.demo",
                    description="Separate local approval demonstration",
                )
            )
            runtime.start_side_effect(approval_operation_id)
            runtime.mark_side_effect_unknown(approval_operation_id)
            runtime.require_side_effect_approval(approval_operation_id)
            pending_plan = runtime.inspect_recovery(workflow, run_id=run_id)
            assert approval_operation_id in pending_plan.operations_requiring_approval
            print(f"Approval is separately pending: {pending_plan.operations_requiring_approval}")

            approved = runtime.record_side_effect_approval(
                approval_operation_id,
                SideEffectApprovalRecord(
                    decided_by="tutorial operator",
                    decision=SideEffectApprovalDecision.APPROVED,
                    reason="local tutorial decision only",
                ),
            )
            assert approved.outcome == SideEffectOutcome.NEEDS_APPROVAL
            print(
                "Approval recorded; operation outcome remains needs_approval. "
                "Approval did not verify external completion."
            )
            assert invocations == []

            print("No publish step was invoked; no external operation was performed.")
            print(
                "Operation IDs identify these ledger records; they do not guarantee "
                "exactly-once behavior."
            )


if __name__ == "__main__":
    main()
