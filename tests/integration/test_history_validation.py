import json
from pathlib import Path

import pytest

from agentreplay import CheckpointIntegrityError, ReplayRuntime, Workflow, WorkflowPersistenceError
from agentreplay.history import HistoryValidationError, validate_event_history
from agentreplay.storage import SQLiteStore
from agentreplay.types import ExecutionEvent, WorkflowRun, WorkflowStatus


def _workflow() -> Workflow:
    workflow = Workflow("validated-history")

    @workflow.step(name="first")
    def first(context):
        return {"first": context.get("seed", 0) + 1}

    @workflow.step(name="second")
    def second(context):
        return {"second": context["first"] + 1}

    return workflow


def _replace_event(store: SQLiteStore, run_id: str, row_sequence: int, **updates: object) -> None:
    row = store._connection.execute(
        "SELECT record_json FROM execution_events WHERE run_id=? AND sequence=?",
        (run_id, row_sequence),
    ).fetchone()
    data = json.loads(row[0])
    data.update(updates)
    store._connection.execute(
        "UPDATE execution_events SET record_json=? WHERE run_id=? AND sequence=?",
        (json.dumps(data), run_id, row_sequence),
    )
    store._connection.commit()


def test_get_run_rejects_event_json_sequence_mismatch(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "sequence-mismatch.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="sequence-mismatch")
    _replace_event(store, "sequence-mismatch", 2, sequence=22)

    with pytest.raises(WorkflowPersistenceError, match="index fields"):
        runtime.get_run("sequence-mismatch")
    plan = runtime.inspect_recovery(workflow, run_id="sequence-mismatch")
    assert not plan.history_valid
    store.close()


def test_get_run_rejects_noncontiguous_event_sequence(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "sequence-gap.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="sequence-gap")
    row = store._connection.execute(
        "SELECT record_json FROM execution_events WHERE run_id=? AND sequence=2",
        ("sequence-gap",),
    ).fetchone()
    data = json.loads(row[0])
    data["sequence"] = 22
    store._connection.execute(
        "UPDATE execution_events SET sequence=22, record_json=? WHERE run_id=? AND sequence=2",
        (json.dumps(data), "sequence-gap"),
    )
    store._connection.commit()

    with pytest.raises(HistoryValidationError, match="sequence is inconsistent"):
        runtime.get_run("sequence-gap")
    assert not runtime.inspect_recovery(workflow, run_id="sequence-gap").history_valid
    store.close()


def test_get_run_rejects_event_json_id_mismatch(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "event-id-mismatch.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="event-id-mismatch")
    _replace_event(store, "event-id-mismatch", 2, event_id="different-event-id")

    with pytest.raises(WorkflowPersistenceError, match="index fields"):
        runtime.get_run("event-id-mismatch")
    assert not runtime.inspect_recovery(workflow, run_id="event-id-mismatch").history_valid
    store.close()


def test_shared_validator_rejects_duplicate_event_identity(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "duplicate-identity.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="duplicate-identity")
    run = store.get_run("duplicate-identity")
    events = store.list_events("duplicate-identity")
    events[2] = events[2].model_copy(update={"event_id": events[1].event_id})

    with pytest.raises(HistoryValidationError, match="Event IDs are duplicated"):
        validate_event_history(run, events, workflow.definition())
    store.close()


def test_get_run_rejects_duplicate_step_completion(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "duplicate-completion.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="duplicate-completion")
    _replace_event(
        store,
        "duplicate-completion",
        5,
        step_id="first",
        payload={"step_name": "first", "output": {"second": 3}},
    )

    with pytest.raises(HistoryValidationError, match="no matching active start"):
        runtime.get_run("duplicate-completion")
    plan = runtime.inspect_recovery(workflow, run_id="duplicate-completion")
    assert not plan.history_valid
    store.close()


def test_get_run_rejects_steps_outside_persisted_declared_order(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "declared-order.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="declared-order")
    _replace_event(
        store,
        "declared-order",
        2,
        step_id="second",
        payload={"step_name": "second"},
    )
    _replace_event(
        store,
        "declared-order",
        3,
        step_id="second",
        payload={"step_name": "second", "output": {"second": 3}},
    )
    _replace_event(
        store,
        "declared-order",
        4,
        step_id="first",
        payload={"step_name": "first"},
    )
    _replace_event(
        store,
        "declared-order",
        5,
        step_id="first",
        payload={"step_name": "first", "output": {"first": 2}},
    )

    with pytest.raises(HistoryValidationError, match="declared workflow order"):
        runtime.get_run("declared-order")
    store.close()


def test_get_run_rejects_run_result_inconsistent_with_final_completion(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "result-mismatch.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="result-mismatch")
    row = store._connection.execute(
        "SELECT record_json FROM workflow_runs WHERE run_id=?", ("result-mismatch",)
    ).fetchone()
    run_data = json.loads(row[0])
    run_data["result"] = {"second": 999}
    store._connection.execute(
        "UPDATE workflow_runs SET record_json=? WHERE run_id=?",
        (json.dumps(run_data), "result-mismatch"),
    )
    store._connection.commit()

    with pytest.raises(HistoryValidationError, match="final step output"):
        runtime.get_run("result-mismatch")
    assert not runtime.inspect_recovery(workflow, run_id="result-mismatch").history_valid
    store.close()


def test_history_rejects_step_events_without_run_started(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "missing-run-start.db")
    runtime = ReplayRuntime(store)
    run = WorkflowRun(
        run_id="missing-run-start",
        workflow_id=workflow.workflow_id,
        workflow_version=workflow.version,
        status=WorkflowStatus.RUNNING,
        input={"seed": 1},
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
    checkpoint = runtime.create_checkpoint(workflow, run_id=run.run_id, completed_step_position=0)
    store.append_event(
        ExecutionEvent(
            run_id=run.run_id,
            sequence=2,
            event_type="step.started",
            step_id="first",
            payload={"step_name": "first"},
        )
    )

    with pytest.raises(HistoryValidationError, match="before run.started"):
        runtime.get_run(run.run_id)
    with pytest.raises(CheckpointIntegrityError, match="run history is invalid"):
        runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
    plan = runtime.inspect_recovery(workflow, run_id=run.run_id)
    assert not plan.history_valid
    store.close()


@pytest.mark.parametrize(
    ("case", "payload"),
    [
        ("collision", {"step_name": "second", "output": {"first": 100}}),
        ("malformed-output", {"step_name": "second", "output": ["not", "an", "object"]}),
    ],
)
def test_get_run_and_restore_reject_conflicting_or_malformed_completion(
    tmp_path: Path,
    case: str,
    payload: dict[str, object],
) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / f"bad-completion-{case}.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="bad-completion")
    checkpoint = runtime.create_checkpoint(
        workflow, run_id="bad-completion", completed_step_position=1
    )
    _replace_event(store, "bad-completion", 5, payload=payload)

    with pytest.raises(HistoryValidationError):
        runtime.get_run("bad-completion")
    with pytest.raises(CheckpointIntegrityError, match="run history is invalid"):
        runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
    plan = runtime.inspect_recovery(workflow, run_id="bad-completion")
    assert not plan.history_valid
    store.close()


def test_inspection_and_restore_share_declared_step_order_validation(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "step-order.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="step-order")
    checkpoint = runtime.create_checkpoint(workflow, run_id="step-order", completed_step_position=1)
    _replace_event(
        store,
        "step-order",
        5,
        step_id="first",
        payload={"step_name": "first", "output": {"second": 3}},
    )

    with pytest.raises(CheckpointIntegrityError):
        runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
    plan = runtime.inspect_recovery(workflow, run_id="step-order")
    assert not plan.history_valid
    store.close()
