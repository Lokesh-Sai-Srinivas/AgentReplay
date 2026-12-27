"""Inspect and explicitly continue a locally seeded interrupted run."""

from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from tutorial_support import seed_interrupted_run

from agentreplay import (
    ExecutionContext,
    RecoveryAuthorization,
    ReplayRuntime,
    SQLiteStore,
    Workflow,
)


def main() -> None:
    calls: list[str] = []
    workflow = Workflow("recovery_tutorial", version="1")

    @workflow.step(name="prepare")
    def prepare(context: ExecutionContext) -> dict[str, int]:
        return {"prepared": context["input_value"] + 1}

    @workflow.step(name="finish")
    def finish(context: ExecutionContext) -> dict[str, int]:
        calls.append("finish")
        return {"answer": context["prepared"] * 2}

    run_id = str(uuid4())
    with TemporaryDirectory(prefix="agentreplay-recovery-") as temporary_directory:
        database = Path(temporary_directory) / "tutorial.db"
        with SQLiteStore(database) as store:
            runtime = ReplayRuntime(store)
            # Represent a process interruption with durable history: prepare completed,
            # while finish has not started. No process kill or external action is needed.
            seed_interrupted_run(
                store,
                workflow,
                run_id=run_id,
                inputs={"input_value": 20},
                completed_step="prepare",
                completed_output={"prepared": 21},
            )
            checkpoint = runtime.create_checkpoint(
                workflow, run_id=run_id, completed_step_position=1
            )
            plan = runtime.inspect_recovery(workflow, run_id=run_id)
            print(f"Inspection status: {plan.status.value}")
            print(f"Eligible steps: {plan.eligible_steps}")
            print(f"Decisions: {plan.decisions}")
            print(f"Blockers: {plan.blockers}")
            assert plan.eligible_steps == ("finish",)
            assert not plan.blockers

            # This is an audit assertion, not authentication. The host application
            # must enforce its own authorization policy before constructing it.
            authorization = RecoveryAuthorization(
                authorized_by="tutorial operator",
                reason="approved locally for this demonstration",
            )
            result = runtime.execute_recovery(
                workflow,
                plan,
                authorization=authorization,
            )
            assert result.workflow_completed
            assert result.state["answer"] == 42
            assert calls == ["finish"]
            print(f"Executed steps: {result.executed_steps}")
            print(f"Final state: {result.state}")
            print(f"Checkpoint used: {checkpoint.checkpoint_id}")
            print("Note: recovery execution was explicit, not automatic.")
            print(
                "The host must hold exclusive application-level access to this run "
                "and its side-effect ledger during recovery."
            )


if __name__ == "__main__":
    main()
