import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentreplay import (
    Checkpoint,
    CheckpointBoundaryError,
    CheckpointCompatibilityError,
    CheckpointMetadata,
    CheckpointRunNotFoundError,
    ReplayRuntime,
    StorageError,
    Workflow,
    WorkflowDefinition,
    WorkflowPersistenceError,
)
from agentreplay.checkpoint import (
    assert_checkpoint_compatible,
    workflow_definition_fingerprint,
)
from agentreplay.storage import SQLiteStore
from agentreplay.types import WorkflowRun


def _workflow(name: str = "checkpoint-flow", version: str = "1") -> Workflow:
    workflow = Workflow(name, version=version)

    @workflow.step(name="collect")
    def collect(context):
        return {"collected": {"items": [context["topic"], 2]}}

    @workflow.step(name="finish")
    def finish(context):
        return {"finished": True}

    return workflow


def test_checkpoint_round_trip_and_ordered_retrieval(tmp_path: Path) -> None:
    database = tmp_path / "checkpoints.db"
    workflow = _workflow()
    with ReplayRuntime(database) as runtime:
        runtime.execute(workflow, inputs={"topic": "research"}, run_id="checkpoint-run")
        first = runtime.create_checkpoint(
            workflow, run_id="checkpoint-run", completed_step_position=1
        )
        second = runtime.create_checkpoint(
            workflow, run_id="checkpoint-run", completed_step_position=1
        )
        assert first.state == {"topic": "research", "collected": {"items": ["research", 2]}}
        assert [
            item.checkpoint_sequence for item in runtime.list_checkpoints("checkpoint-run")
        ] == [0, 1]
        assert runtime.get_checkpoint(first.checkpoint_id, workflow=workflow) == first
        persisted_events = runtime.get_run("checkpoint-run").events
        assert sum(event.event_type == "checkpoint.created" for event in persisted_events) == 2

    with ReplayRuntime(database) as reopened:
        assert reopened.get_checkpoint(second.checkpoint_id) == second
        assert [item.checkpoint_id for item in reopened.list_checkpoints("checkpoint-run")] == [
            first.checkpoint_id,
            second.checkpoint_id,
        ]


def test_checkpoint_state_is_deeply_copied_from_input() -> None:
    source = {"nested": {"items": [1, {"ok": True}]}}
    checkpoint = Checkpoint(
        run_id="r",
        checkpoint_sequence=0,
        workflow_id="w",
        workflow_version="1",
        workflow_definition_fingerprint="a" * 64,
        completed_step_position=0,
        schema_version=1,
        state=source,
        metadata=CheckpointMetadata(workflow_version="1", last_event_sequence=0),
    )

    source["nested"]["items"][1]["ok"] = False
    source["nested"]["items"].append(3)
    assert checkpoint.state == {"nested": {"items": [1, {"ok": True}]}}


def test_invalid_checkpoint_fields_and_nested_state_are_rejected() -> None:
    common = {
        "run_id": "r",
        "checkpoint_sequence": 0,
        "workflow_id": "w",
        "workflow_version": "1",
        "workflow_definition_fingerprint": "not-a-fingerprint",
        "completed_step_position": 0,
        "schema_version": 1,
        "state": {"valid": [{"nested": 1}]},
        "metadata": CheckpointMetadata(workflow_version="1", last_event_sequence=0),
    }
    with pytest.raises(ValidationError):
        Checkpoint(**common)
    common["workflow_definition_fingerprint"] = "a" * 64
    common["state"] = {"invalid": [object()]}
    with pytest.raises(ValidationError):
        Checkpoint(**common)


def test_duplicate_checkpoint_ids_are_rejected(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "duplicate.db")
    runtime = ReplayRuntime(store)
    try:
        runtime.execute(workflow, inputs={"topic": "x"}, run_id="r")
        first = runtime.create_checkpoint(workflow, run_id="r", completed_step_position=1)
        duplicate = first.model_copy(update={"checkpoint_sequence": 1})
        with pytest.raises(StorageError):
            store.save_checkpoint(duplicate)
        assert [item.checkpoint_id for item in runtime.list_checkpoints("r")] == [
            first.checkpoint_id
        ]
    finally:
        store.close()


def test_unknown_run_and_uncompleted_boundary_are_rejected() -> None:
    workflow = _workflow()
    with ReplayRuntime() as runtime:
        with pytest.raises(CheckpointRunNotFoundError):
            runtime.create_checkpoint(workflow, run_id="missing", completed_step_position=0)
        runtime.execute(workflow, inputs={"topic": "x"}, run_id="r")
        with pytest.raises(CheckpointBoundaryError):
            runtime.create_checkpoint(workflow, run_id="r", completed_step_position=3)


def test_fingerprint_is_stable_and_changes_with_order_or_version() -> None:
    base = WorkflowDefinition(workflow_id="w", name="flow", version="1", steps=("one", "two"))
    same = WorkflowDefinition(workflow_id="w", name="flow", version="1", steps=("one", "two"))
    reordered = WorkflowDefinition(workflow_id="w", name="flow", version="1", steps=("two", "one"))
    newer = WorkflowDefinition(workflow_id="w", name="flow", version="2", steps=("one", "two"))

    fingerprint = workflow_definition_fingerprint(base)
    assert fingerprint == workflow_definition_fingerprint(same)
    assert fingerprint != workflow_definition_fingerprint(reordered)
    assert fingerprint != workflow_definition_fingerprint(newer)


def test_fingerprint_does_not_claim_to_cover_python_implementation() -> None:
    first = Workflow("same", version="1")
    second = Workflow("same", version="1")

    @first.step(name="step")
    def first_implementation(context):
        return {"value": "one"}

    @second.step(name="step")
    def second_implementation(context):
        return {"value": "different"}

    assert first_implementation is not second_implementation
    assert workflow_definition_fingerprint(first.definition()) == (
        workflow_definition_fingerprint(second.definition())
    )


def test_incompatible_workflow_definition_is_rejected() -> None:
    workflow = _workflow()
    with ReplayRuntime() as runtime:
        runtime.execute(workflow, inputs={"topic": "x"}, run_id="r")
        checkpoint = runtime.create_checkpoint(workflow, run_id="r", completed_step_position=1)
        incompatible = _workflow(version="2")
        with pytest.raises(CheckpointCompatibilityError):
            assert_checkpoint_compatible(checkpoint, incompatible.definition())
        with pytest.raises(CheckpointCompatibilityError):
            runtime.get_checkpoint(checkpoint.checkpoint_id, workflow=incompatible)


def test_checkpoint_and_creation_event_roll_back_together(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "rollback.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"topic": "x"}, run_id="r")
    store._connection.execute("""
        CREATE TRIGGER fail_checkpoint_event
        BEFORE INSERT ON execution_events
        WHEN NEW.sequence = 7
        BEGIN
            SELECT RAISE(ABORT, 'checkpoint event rejected');
        END
    """)
    store._connection.commit()

    with pytest.raises(WorkflowPersistenceError):
        runtime.create_checkpoint(workflow, run_id="r", completed_step_position=1)
    assert runtime.list_checkpoints("r") == []
    assert runtime.get_run("r").events[-1].event_type == "run.completed"
    runtime.close()
    store.close()


def test_persisted_checkpoint_json_is_validated(tmp_path: Path) -> None:
    workflow = _workflow()
    store = SQLiteStore(tmp_path / "corrupt.db")
    runtime = ReplayRuntime(store)
    runtime.execute(workflow, inputs={"topic": "x"}, run_id="r")
    checkpoint = runtime.create_checkpoint(workflow, run_id="r", completed_step_position=1)
    store._connection.execute(
        "UPDATE checkpoints SET record_json=? WHERE checkpoint_id=?",
        ("{invalid", checkpoint.checkpoint_id),
    )
    store._connection.commit()
    with pytest.raises(WorkflowPersistenceError):
        runtime.get_checkpoint(checkpoint.checkpoint_id)
    runtime.close()
    store.close()


def test_v1_checkpoint_rows_migrate_as_unverified_legacy(tmp_path: Path) -> None:
    database = tmp_path / "legacy.db"
    connection = sqlite3.connect(database)
    run = WorkflowRun(run_id="legacy-run", workflow_id="legacy-flow", workflow_version="1")
    connection.executescript("""
        CREATE TABLE workflow_runs (
            run_id TEXT PRIMARY KEY,
            workflow_id TEXT NOT NULL,
            status TEXT NOT NULL,
            record_json TEXT NOT NULL
        );
        CREATE TABLE checkpoints (
            run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
            checkpoint_id TEXT NOT NULL PRIMARY KEY,
            created_at TEXT NOT NULL,
            record_json TEXT NOT NULL
        );
        CREATE TABLE execution_events (
            run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
            sequence INTEGER NOT NULL,
            event_id TEXT NOT NULL UNIQUE,
            record_json TEXT NOT NULL,
            PRIMARY KEY (run_id, sequence)
        );
        CREATE TABLE side_effects (
            run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
            operation_id TEXT NOT NULL PRIMARY KEY,
            step_id TEXT NOT NULL,
            outcome TEXT NOT NULL,
            record_json TEXT NOT NULL
        );
        PRAGMA user_version = 1;
    """)
    old_checkpoint = {
        "checkpoint_id": "legacy-checkpoint",
        "run_id": "legacy-run",
        "created_at": datetime.now(UTC).isoformat(),
        "state": {"old": True},
        "metadata": {
            "format_version": "1",
            "workflow_version": "1",
            "last_event_sequence": 0,
            "created_by": "legacy",
            "provenance": {},
        },
    }
    connection.execute(
        "INSERT INTO workflow_runs VALUES (?, ?, ?, ?)",
        (run.run_id, run.workflow_id, run.status.value, run.model_dump_json()),
    )
    connection.execute(
        "INSERT INTO checkpoints VALUES (?, ?, ?, ?)",
        (
            run.run_id,
            "legacy-checkpoint",
            old_checkpoint["created_at"],
            json.dumps(old_checkpoint),
        ),
    )
    connection.commit()
    connection.close()

    store = SQLiteStore(database)
    assert store._connection.execute("PRAGMA user_version").fetchone()[0] == 2
    migrated = store.get_checkpoint("legacy-checkpoint")
    assert migrated is not None
    assert migrated.schema_version == 0
    assert migrated.completed_step_position == -1
    assert migrated.workflow_definition_fingerprint == "legacy-unverified"
    with pytest.raises(CheckpointCompatibilityError):
        assert_checkpoint_compatible(migrated, _workflow("legacy-flow").definition())
    store.close()

    reopened = SQLiteStore(database)
    assert reopened.get_checkpoint("legacy-checkpoint") == migrated
    assert reopened._connection.execute("PRAGMA user_version").fetchone()[0] == 2
    reopened.close()


def test_v1_migration_failure_rolls_back_schema_changes(tmp_path: Path) -> None:
    database = tmp_path / "failed-migration.db"
    connection = sqlite3.connect(database)
    run = WorkflowRun(run_id="bad-legacy", workflow_id="legacy-flow", workflow_version="1")
    connection.executescript("""
        CREATE TABLE workflow_runs (
            run_id TEXT PRIMARY KEY,
            workflow_id TEXT NOT NULL,
            status TEXT NOT NULL,
            record_json TEXT NOT NULL
        );
        CREATE TABLE checkpoints (
            run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
            checkpoint_id TEXT NOT NULL PRIMARY KEY,
            created_at TEXT NOT NULL,
            record_json TEXT NOT NULL
        );
        CREATE TABLE execution_events (
            run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
            sequence INTEGER NOT NULL,
            event_id TEXT NOT NULL UNIQUE,
            record_json TEXT NOT NULL,
            PRIMARY KEY (run_id, sequence)
        );
        CREATE TABLE side_effects (
            run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
            operation_id TEXT NOT NULL PRIMARY KEY,
            step_id TEXT NOT NULL,
            outcome TEXT NOT NULL,
            record_json TEXT NOT NULL
        );
        PRAGMA user_version = 1;
    """)
    connection.execute(
        "INSERT INTO workflow_runs VALUES (?, ?, ?, ?)",
        (run.run_id, run.workflow_id, run.status.value, run.model_dump_json()),
    )
    connection.execute(
        "INSERT INTO checkpoints VALUES (?, ?, ?, ?)",
        (run.run_id, "invalid-legacy", datetime.now(UTC).isoformat(), "{malformed"),
    )
    connection.commit()
    connection.close()

    with pytest.raises(StorageError, match="migrate checkpoint schema"):
        SQLiteStore(database)

    connection = sqlite3.connect(database)
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
    tables = {
        row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "checkpoints" in tables
    assert "checkpoints_v2" not in tables
    assert connection.execute("SELECT record_json FROM checkpoints").fetchone()[0] == "{malformed"
    connection.close()
