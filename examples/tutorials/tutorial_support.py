"""Small local helpers for tutorials that need durable interrupted-run history."""

from agentreplay import ExecutionEvent, SQLiteStore, Workflow, WorkflowRun, WorkflowStatus


def seed_interrupted_run(
    store: SQLiteStore,
    workflow: Workflow,
    *,
    run_id: str,
    inputs: dict[str, object],
    completed_step: str,
    completed_output: dict[str, object],
) -> None:
    """Persist one completed step and leave the following step unstarted."""
    definition = workflow.definition()
    run = WorkflowRun(
        run_id=run_id,
        workflow_id=definition.workflow_id,
        workflow_version=definition.version,
        step_names=definition.steps,
        input=inputs,
    )
    store.create_run_with_event(
        run,
        ExecutionEvent(
            run_id=run_id,
            sequence=0,
            event_type="run.created",
            payload={"workflow_id": definition.workflow_id, "workflow_version": definition.version},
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
            step_id=completed_step,
            payload={"step_name": completed_step},
        )
    )
    store.append_event(
        ExecutionEvent(
            run_id=run_id,
            sequence=3,
            event_type="step.completed",
            step_id=completed_step,
            payload={"step_name": completed_step, "output": completed_output},
        )
    )
