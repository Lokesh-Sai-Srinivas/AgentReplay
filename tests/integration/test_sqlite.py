import sqlite3

import pytest
from pydantic import ValidationError

from agentreplay.exceptions import StorageError
from agentreplay.storage import SQLiteStore
from agentreplay.types import (
    Checkpoint,
    CheckpointMetadata,
    ExecutionEvent,
    SideEffectRecord,
    WorkflowRun,
)


def test_schema_initializes_and_persists_run(store: SQLiteStore) -> None:
    run = WorkflowRun(run_id="r1", workflow_id="w", workflow_version="1")
    store.save_run(run)
    assert store.get_run("r1") == run


def test_records_are_isolated_by_run(store: SQLiteStore) -> None:
    for run_id in ("a", "b"):
        store.save_run(WorkflowRun(run_id=run_id, workflow_id="w", workflow_version="1"))
        store.append_event(ExecutionEvent(run_id=run_id, sequence=0, event_type="started"))
    assert [event.run_id for event in store.list_events("a")] == ["a"]
    assert [event.run_id for event in store.list_events("b")] == ["b"]


def test_checkpoint_and_side_effect_persist(store: SQLiteStore) -> None:
    run = WorkflowRun(run_id="r", workflow_id="w", workflow_version="1", input={"count": 2})
    store.create_run_with_event(
        run,
        ExecutionEvent(run_id="r", sequence=0, event_type="run.created"),
    )
    checkpoint = Checkpoint(
        run_id="r",
        checkpoint_sequence=0,
        workflow_id="w",
        workflow_version="1",
        workflow_definition_fingerprint="a" * 64,
        completed_step_position=0,
        schema_version=1,
        state={"count": 2},
        metadata=CheckpointMetadata(workflow_version="1", last_event_sequence=0),
    )
    effect = SideEffectRecord(run_id="r", step_id="send", request={"to": "x"})
    store.save_checkpoint(checkpoint)
    store.save_side_effect(effect)
    assert store.list_checkpoints("r") == [checkpoint]
    assert store.list_side_effects("r") == [effect]


def test_duplicate_event_rolls_back(store: SQLiteStore) -> None:
    store.save_run(WorkflowRun(run_id="r", workflow_id="w", workflow_version="1"))
    store.append_event(ExecutionEvent(run_id="r", sequence=0, event_id="e", event_type="first"))
    with pytest.raises(StorageError):
        store.append_event(
            ExecutionEvent(run_id="r", sequence=0, event_id="e2", event_type="duplicate")
        )
    assert [e.event_type for e in store.list_events("r")] == ["first"]


def test_event_sequence_must_be_contiguous(store: SQLiteStore) -> None:
    store.save_run(WorkflowRun(run_id="r", workflow_id="w", workflow_version="1"))
    store.append_event(ExecutionEvent(run_id="r", sequence=0, event_type="first"))
    with pytest.raises(StorageError):
        store.append_event(ExecutionEvent(run_id="r", sequence=2, event_type="gap"))
    store.append_event(ExecutionEvent(run_id="r", sequence=1, event_type="second"))
    assert [event.sequence for event in store.list_events("r")] == [0, 1]


def test_missing_run_foreign_key_rejects_and_rolls_back(store: SQLiteStore) -> None:
    with pytest.raises(StorageError):
        store.append_event(ExecutionEvent(run_id="missing", sequence=0, event_type="orphan"))
    assert store.list_events("missing") == []


def test_unsupported_state_value_rejected(tmp_path) -> None:
    store = SQLiteStore(tmp_path / "invalid.db")
    store.save_run(WorkflowRun(run_id="r", workflow_id="w", workflow_version="1"))
    with pytest.raises(ValueError):
        checkpoint = Checkpoint(
            run_id="r",
            checkpoint_sequence=0,
            workflow_id="w",
            workflow_version="1",
            workflow_definition_fingerprint="a" * 64,
            completed_step_position=0,
            schema_version=1,
            state={"bad": object()},
            metadata=CheckpointMetadata(workflow_version="1", last_event_sequence=0),
        )
        store.save_checkpoint(checkpoint)
    store.close()


def test_non_finite_state_value_rejected_before_storage_write(tmp_path) -> None:
    store = SQLiteStore(tmp_path / "non-finite.db")
    store.save_run(WorkflowRun(run_id="r", workflow_id="w", workflow_version="1"))
    with pytest.raises(ValidationError):
        Checkpoint(
            run_id="r",
            checkpoint_sequence=0,
            workflow_id="w",
            workflow_version="1",
            workflow_definition_fingerprint="a" * 64,
            completed_step_position=0,
            schema_version=1,
            state={"bad": float("nan")},
            metadata=CheckpointMetadata(workflow_version="1", last_event_sequence=0),
        )
    assert store.list_checkpoints("r") == []
    store.close()


def test_newer_schema_is_rejected(tmp_path) -> None:
    path = tmp_path / "future.db"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version = 999")
    connection.close()
    with pytest.raises(StorageError):
        SQLiteStore(path)
