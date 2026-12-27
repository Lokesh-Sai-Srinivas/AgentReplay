"""Create, inspect, and explicitly restore a checkpoint using temporary SQLite storage."""

from pathlib import Path
from tempfile import TemporaryDirectory

from agentreplay import ExecutionContext, ReplayRuntime, Workflow


def main() -> None:
    workflow = Workflow("checkpoint_tutorial", version="1")

    @workflow.step(name="collect")
    def collect(context: ExecutionContext) -> dict[str, list[str]]:
        return {"items": [context["topic"], "local note"]}

    @workflow.step(name="summarize")
    def summarize(context: ExecutionContext) -> dict[str, str]:
        return {"summary": ", ".join(context["items"])}

    with TemporaryDirectory(prefix="agentreplay-checkpoint-") as temporary_directory:
        database = Path(temporary_directory) / "tutorial.db"
        with ReplayRuntime(storage=database) as runtime:
            run = runtime.execute(workflow, inputs={"topic": "recovery design"})
            checkpoint = runtime.create_checkpoint(
                workflow,
                run_id=run.run_id,
                completed_step_position=1,
            )

            # Listing discovers records; passing workflow checks compatibility.
            listed = runtime.list_checkpoints(run.run_id, workflow=workflow)
            inspected = runtime.get_checkpoint(checkpoint.checkpoint_id, workflow=workflow)
            # Restoration also validates run association, event boundary, and state
            # integrity, then returns a snapshot. It does not continue the workflow.
            restored = runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)

            assert len(listed) == 1
            assert inspected == checkpoint
            assert restored.state == {
                "topic": "recovery design",
                "items": ["recovery design", "local note"],
            }
            assert restored.completed_step_position == 1
            assert restored.validation.state_matches_event_history

            print(f"Run completed: {run.run_id}")
            print(f"Checkpoint validated: {inspected.checkpoint_id}")
            print(f"Restored state at step 1: {restored.state}")


if __name__ == "__main__":
    main()
