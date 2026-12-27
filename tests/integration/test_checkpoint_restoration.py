from pathlib import Path

import pytest

from agentreplay import (
    CheckpointCompatibilityError,
    CheckpointIntegrityError,
    CheckpointNotFoundError,
    RecoveryStatus,
    ReplayRuntime,
    Workflow,
)
from agentreplay.storage import SQLiteStore


def _workflow(
    version: str = "1",
    steps: tuple[str, ...] = ("first", "second"),
    workflow_id: str = "restore-flow",
) -> Workflow:
    workflow = Workflow("restore-flow", workflow_id=workflow_id, version=version)

    @workflow.step(name=steps[0])
    def first(context):
        return {"nested": {"values": [context["seed"], {"ok": True}]}}

    @workflow.step(name=steps[1])
    def second(context):
        return {"finished": True}

    return workflow


def test_checkpoint_restoration_returns_validated_nested_isolated_state(tmp_path: Path) -> None:
    workflow = _workflow()
    with ReplayRuntime(tmp_path / "restore.db") as runtime:
        runtime.execute(workflow, inputs={"seed": 7}, run_id="restore-run")
        checkpoint = runtime.create_checkpoint(
            workflow, run_id="restore-run", completed_step_position=1
        )
        first = runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
        second = runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
        assert first.run_id == "restore-run"
        assert first.checkpoint_id == checkpoint.checkpoint_id
        assert first.completed_step_position == 1
        assert first.workflow_id == workflow.workflow_id
        assert first.workflow_version == workflow.version
        assert first.workflow_definition_fingerprint == checkpoint.workflow_definition_fingerprint
        assert first.state == {"seed": 7, "nested": {"values": [7, {"ok": True}]}}
        assert all(first.validation.model_dump().values())
        assert first == second

        first.state["nested"]["values"][1]["ok"] = False
        third = runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
        assert third.state["nested"]["values"][1]["ok"] is True
        assert (
            runtime.get_checkpoint(checkpoint.checkpoint_id).state["nested"]["values"][1]["ok"]
            is True
        )


@pytest.mark.parametrize(
    "workflow",
    [
        _workflow(version="2"),
        _workflow(steps=("second", "first")),
        _workflow(workflow_id="different-flow"),
    ],
)
def test_wrong_workflow_version_or_order_is_rejected(tmp_path: Path, workflow: Workflow) -> None:
    original = _workflow()
    with ReplayRuntime(tmp_path / "incompatible.db") as runtime:
        runtime.execute(original, inputs={"seed": 1}, run_id="incompatible")
        checkpoint = runtime.create_checkpoint(
            original, run_id="incompatible", completed_step_position=1
        )
        with pytest.raises(CheckpointCompatibilityError):
            runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)


def test_missing_checkpoint_is_rejected_without_fallback() -> None:
    with ReplayRuntime() as runtime:
        with pytest.raises(CheckpointNotFoundError):
            runtime.restore_checkpoint(_workflow(), checkpoint_id="missing")


def test_legacy_checkpoint_is_rejected(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "legacy-checkpoint.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="legacy")
    checkpoint = runtime.create_checkpoint(workflow, run_id="legacy", completed_step_position=1)
    legacy = checkpoint.model_copy(
        update={
            "schema_version": 0,
            "workflow_definition_fingerprint": "legacy-unverified",
            "completed_step_position": -1,
        }
    )
    store._connection.execute(
        "UPDATE checkpoints SET schema_version=0, workflow_definition_fingerprint=?, "
        "completed_step_position=-1, record_json=? WHERE checkpoint_id=?",
        (
            legacy.workflow_definition_fingerprint,
            legacy.model_dump_json(),
            checkpoint.checkpoint_id,
        ),
    )
    store._connection.commit()
    with pytest.raises(CheckpointCompatibilityError):
        runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
    store.close()


def test_malformed_checkpoint_record_is_rejected(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "malformed-checkpoint.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="malformed")
    checkpoint = runtime.create_checkpoint(workflow, run_id="malformed", completed_step_position=1)
    store._connection.execute(
        "UPDATE checkpoints SET record_json=? WHERE checkpoint_id=?",
        ("{invalid", checkpoint.checkpoint_id),
    )
    store._connection.commit()
    with pytest.raises(CheckpointIntegrityError):
        runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
    store.close()


def test_corrupted_persisted_state_is_rejected_and_recovery_blocks(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "corrupt-state.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"seed": 1}, run_id="corrupt")
    checkpoint = runtime.create_checkpoint(workflow, run_id="corrupt", completed_step_position=1)
    corrupted = checkpoint.model_copy(update={"state": {"seed": 1, "nested": {"values": []}}})
    store._connection.execute(
        "UPDATE checkpoints SET record_json=? WHERE checkpoint_id=?",
        (corrupted.model_dump_json(), checkpoint.checkpoint_id),
    )
    store._connection.commit()
    with pytest.raises(CheckpointIntegrityError):
        runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
    plan = runtime.inspect_recovery(workflow, run_id="corrupt")
    assert plan.status == RecoveryStatus.BLOCKED
    assert plan.blockers[0].code == "CHECKPOINT_INTEGRITY_FAILURE"
    store.close()


def test_restore_does_not_execute_workflow_steps(tmp_path: Path) -> None:
    calls: list[str] = []
    workflow = Workflow("no-execute")

    @workflow.step(name="step")
    def step(context):
        calls.append("executed")
        return {"done": True}

    with ReplayRuntime(tmp_path / "read-only.db") as runtime:
        runtime.execute(workflow, run_id="read-only")
        checkpoint = runtime.create_checkpoint(
            workflow, run_id="read-only", completed_step_position=1
        )
        before = len(calls)
        runtime.restore_checkpoint(workflow, checkpoint_id=checkpoint.checkpoint_id)
        assert len(calls) == before
