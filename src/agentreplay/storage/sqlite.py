"""SQLite persistence with transactional writes and explicit schema versioning."""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from typing import Any

from agentreplay.checkpoint import CHECKPOINT_SCHEMA_VERSION
from agentreplay.exceptions import (
    RunAlreadyExistsError,
    SerializationError,
    SideEffectAlreadyExistsError,
    SideEffectTransitionError,
    StorageError,
)
from agentreplay.types import (
    Checkpoint,
    ExecutionEvent,
    SideEffectApprovalDecision,
    SideEffectApprovalRecord,
    SideEffectApprovalStatus,
    SideEffectDefinition,
    SideEffectOutcome,
    SideEffectRecord,
    SideEffectStatus,
    SideEffectTransition,
    SideEffectVerification,
    SideEffectVerificationStatus,
    WorkflowRun,
    utc_now,
)

SCHEMA_VERSION = 2


def _validate_json(value: Any, path: str = "$", depth: int = 0) -> None:
    if depth > 64:
        raise SerializationError(f"JSON value exceeds maximum nesting depth at {path}")
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SerializationError(f"Non-finite float at {path}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_json(item, f"{path}[{index}]", depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise SerializationError(f"JSON object key at {path} is not a string")
            _validate_json(item, f"{path}.{key}", depth + 1)
        return
    raise SerializationError(f"Unsupported JSON value {type(value).__name__} at {path}")


def _dump(model: Any) -> str:
    value = model.model_dump(mode="json")
    _validate_json(value)
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise SerializationError(str(exc)) from exc


class SQLiteStore:
    """Thread-confined SQLite store; each public write uses one transaction.

    The transaction boundary is one public write operation, not an entire
    workflow or recovery invocation. SQLite event sequence constraints do not
    coordinate competing recovery executors or side-effect ledger writers.
    """

    def __init__(self, storage: str | Path = ":memory:") -> None:
        self.path = str(storage)
        try:
            self._connection = sqlite3.connect(self.path, timeout=5.0)
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._migrate()
        except Exception as exc:
            connection = getattr(self, "_connection", None)
            if connection is not None:
                connection.close()
            if isinstance(exc, sqlite3.Error):
                raise StorageError(f"Could not initialize SQLite store: {exc}") from exc
            raise

    def _migrate(self) -> None:
        with self._connection:
            version = self._connection.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise StorageError(
                    f"Database schema {version} is newer than supported {SCHEMA_VERSION}"
                )
            if version == 0:
                self._connection.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE workflow_runs (
                        run_id TEXT PRIMARY KEY,
                        workflow_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        record_json TEXT NOT NULL
                    );
                    CREATE TABLE execution_events (
                        run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
                        sequence INTEGER NOT NULL,
                        event_id TEXT NOT NULL UNIQUE,
                        record_json TEXT NOT NULL,
                        PRIMARY KEY (run_id, sequence)
                    );
                    CREATE TABLE checkpoints (
                        run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
                        checkpoint_id TEXT NOT NULL PRIMARY KEY,
                        checkpoint_sequence INTEGER NOT NULL CHECK (checkpoint_sequence >= 0),
                        workflow_id TEXT NOT NULL,
                        workflow_version TEXT NOT NULL,
                        workflow_definition_fingerprint TEXT NOT NULL,
                        completed_step_position INTEGER NOT NULL
                            CHECK (completed_step_position >= -1),
                        schema_version INTEGER NOT NULL CHECK (schema_version >= 0),
                        created_at TEXT NOT NULL,
                        record_json TEXT NOT NULL,
                        UNIQUE (run_id, checkpoint_sequence)
                    );
                    CREATE TABLE side_effects (
                        run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
                        operation_id TEXT NOT NULL PRIMARY KEY,
                        step_id TEXT NOT NULL,
                        outcome TEXT NOT NULL,
                        record_json TEXT NOT NULL
                    );
                    PRAGMA user_version = 2;
                    COMMIT;
                """)
            elif version == 1:
                self._migrate_checkpoints_v1()

    def _migrate_checkpoints_v1(self) -> None:
        """Upgrade Phase 1 checkpoint rows as explicitly unverified legacy records."""
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            self._connection.execute("""
                CREATE TABLE checkpoints_v2 (
                    run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
                    checkpoint_id TEXT NOT NULL PRIMARY KEY,
                    checkpoint_sequence INTEGER NOT NULL CHECK (checkpoint_sequence >= 0),
                    workflow_id TEXT NOT NULL,
                    workflow_version TEXT NOT NULL,
                    workflow_definition_fingerprint TEXT NOT NULL,
                    completed_step_position INTEGER NOT NULL CHECK (completed_step_position >= -1),
                    schema_version INTEGER NOT NULL CHECK (schema_version >= 0),
                    created_at TEXT NOT NULL,
                    record_json TEXT NOT NULL,
                    UNIQUE (run_id, checkpoint_sequence)
                )
            """)
            rows = self._connection.execute(
                "SELECT checkpoint_id, run_id, created_at, record_json FROM checkpoints "
                "ORDER BY run_id, created_at, checkpoint_id"
            ).fetchall()
            sequences: dict[str, int] = {}
            for row in rows:
                run_row = self._connection.execute(
                    "SELECT record_json FROM workflow_runs WHERE run_id=?", (row["run_id"],)
                ).fetchone()
                if run_row is None:
                    raise StorageError(f"Legacy checkpoint run {row['run_id']!r} is missing")
                run = WorkflowRun.model_validate_json(run_row["record_json"])
                data = json.loads(row["record_json"])
                metadata_data = data.get("metadata")
                if not isinstance(metadata_data, dict):
                    raise StorageError("Legacy checkpoint metadata is invalid")
                metadata_data["workflow_version"] = run.workflow_version
                checkpoint_sequence = sequences.get(run.run_id, 0)
                sequences[run.run_id] = checkpoint_sequence + 1
                data.update(
                    checkpoint_sequence=checkpoint_sequence,
                    workflow_id=run.workflow_id,
                    workflow_version=run.workflow_version,
                    workflow_definition_fingerprint="legacy-unverified",
                    completed_step_position=-1,
                    schema_version=0,
                )
                checkpoint = Checkpoint.model_validate(data)
                self._connection.execute(
                    "INSERT INTO checkpoints_v2 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        checkpoint.run_id,
                        checkpoint.checkpoint_id,
                        checkpoint.checkpoint_sequence,
                        checkpoint.workflow_id,
                        checkpoint.workflow_version,
                        checkpoint.workflow_definition_fingerprint,
                        checkpoint.completed_step_position,
                        checkpoint.schema_version,
                        checkpoint.created_at.isoformat(),
                        _dump(checkpoint),
                    ),
                )
            self._connection.execute("DROP TABLE checkpoints")
            self._connection.execute("ALTER TABLE checkpoints_v2 RENAME TO checkpoints")
            self._connection.execute("PRAGMA user_version = 2")
            self._connection.commit()
        except Exception as exc:
            self._connection.rollback()
            if isinstance(exc, StorageError):
                raise
            raise StorageError(f"Could not migrate checkpoint schema: {exc}") from exc

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> SQLiteStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def save_run(self, run: WorkflowRun) -> None:
        try:
            with self._connection:
                self._connection.execute(
                    "INSERT INTO workflow_runs VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(run_id) DO UPDATE SET workflow_id=excluded.workflow_id, "
                    "status=excluded.status, record_json=excluded.record_json",
                    (run.run_id, run.workflow_id, run.status.value, _dump(run)),
                )
        except sqlite3.Error as exc:
            raise StorageError(f"Could not save workflow run: {exc}") from exc

    def create_run(self, run: WorkflowRun) -> None:
        """Insert a new run without replacing any existing record."""
        try:
            with self._connection:
                self._connection.execute(
                    "INSERT INTO workflow_runs VALUES (?, ?, ?, ?)",
                    (run.run_id, run.workflow_id, run.status.value, _dump(run)),
                )
        except sqlite3.IntegrityError as exc:
            if "workflow_runs.run_id" in str(exc):
                raise RunAlreadyExistsError(f"Workflow run {run.run_id!r} already exists") from exc
            raise StorageError(f"Could not create workflow run: {exc}") from exc
        except sqlite3.Error as exc:
            raise StorageError(f"Could not create workflow run: {exc}") from exc

    def create_run_with_event(self, run: WorkflowRun, event: ExecutionEvent) -> None:
        """Atomically insert a run and its first event."""
        if event.run_id != run.run_id:
            raise StorageError("Run and event IDs must match")
        try:
            with self._connection:
                self._connection.execute(
                    "INSERT INTO workflow_runs VALUES (?, ?, ?, ?)",
                    (run.run_id, run.workflow_id, run.status.value, _dump(run)),
                )
                self._check_next_event_sequence(event)
                self._connection.execute(
                    "INSERT INTO execution_events VALUES (?, ?, ?, ?)",
                    (event.run_id, event.sequence, event.event_id, _dump(event)),
                )
        except sqlite3.IntegrityError as exc:
            if "workflow_runs.run_id" in str(exc):
                raise RunAlreadyExistsError(f"Workflow run {run.run_id!r} already exists") from exc
            raise StorageError(f"Could not create workflow run: {exc}") from exc
        except sqlite3.Error as exc:
            raise StorageError(f"Could not create workflow run: {exc}") from exc

    def update_run(self, run: WorkflowRun) -> None:
        """Update an existing run and fail if its record is missing."""
        try:
            with self._connection:
                cursor = self._connection.execute(
                    "UPDATE workflow_runs SET workflow_id=?, status=?, record_json=? "
                    "WHERE run_id=?",
                    (run.workflow_id, run.status.value, _dump(run), run.run_id),
                )
                if cursor.rowcount == 0:
                    raise StorageError(f"Workflow run {run.run_id!r} does not exist")
        except sqlite3.Error as exc:
            raise StorageError(f"Could not update workflow run: {exc}") from exc

    def update_run_with_event(self, run: WorkflowRun, event: ExecutionEvent) -> None:
        """Atomically update a run and append its corresponding lifecycle event."""
        if event.run_id != run.run_id:
            raise StorageError("Run and event IDs must match")
        try:
            with self._connection:
                cursor = self._connection.execute(
                    "UPDATE workflow_runs SET workflow_id=?, status=?, record_json=? "
                    "WHERE run_id=?",
                    (run.workflow_id, run.status.value, _dump(run), run.run_id),
                )
                if cursor.rowcount == 0:
                    raise StorageError(f"Workflow run {run.run_id!r} does not exist")
                self._check_next_event_sequence(event)
                self._connection.execute(
                    "INSERT INTO execution_events VALUES (?, ?, ?, ?)",
                    (event.run_id, event.sequence, event.event_id, _dump(event)),
                )
        except sqlite3.Error as exc:
            raise StorageError(f"Could not update workflow run and append event: {exc}") from exc

    def get_run(self, run_id: str) -> WorkflowRun | None:
        try:
            row = self._connection.execute(
                "SELECT run_id, workflow_id, status, record_json FROM workflow_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if row is None:
                return None
            run = WorkflowRun.model_validate_json(row["record_json"])
            if (
                row["run_id"] != run.run_id
                or row["workflow_id"] != run.workflow_id
                or row["status"] != run.status.value
            ):
                raise StorageError("Persisted run index fields do not match its record")
            return run
        except StorageError:
            raise
        except (sqlite3.Error, ValueError) as exc:
            raise StorageError(f"Could not read workflow run: {exc}") from exc

    def append_event(self, event: ExecutionEvent) -> None:
        try:
            with self._connection:
                self._check_next_event_sequence(event)
                self._connection.execute(
                    "INSERT INTO execution_events VALUES (?, ?, ?, ?)",
                    (event.run_id, event.sequence, event.event_id, _dump(event)),
                )
        except sqlite3.Error as exc:
            raise StorageError(f"Could not append event: {exc}") from exc

    def _check_next_event_sequence(self, event: ExecutionEvent) -> None:
        row = self._connection.execute(
            "SELECT MAX(sequence) FROM execution_events WHERE run_id=?", (event.run_id,)
        ).fetchone()
        last_sequence = row[0]
        expected = 0 if last_sequence is None else last_sequence + 1
        if event.sequence != expected:
            raise StorageError(
                f"Next event sequence for run {event.run_id!r} must be {expected}, "
                f"received {event.sequence}"
            )

    def list_events(self, run_id: str) -> list[ExecutionEvent]:
        try:
            rows = self._connection.execute(
                "SELECT run_id, sequence, event_id, record_json FROM execution_events "
                "WHERE run_id=? ORDER BY sequence",
                (run_id,),
            ).fetchall()
            events: list[ExecutionEvent] = []
            for row in rows:
                event = ExecutionEvent.model_validate_json(row["record_json"])
                if (
                    row["run_id"] != event.run_id
                    or row["sequence"] != event.sequence
                    or row["event_id"] != event.event_id
                ):
                    raise StorageError("Persisted event index fields do not match its record")
                events.append(event)
            return events
        except StorageError:
            raise
        except (sqlite3.Error, ValueError) as exc:
            raise StorageError(f"Could not read events: {exc}") from exc

    def save_checkpoint(self, checkpoint: Checkpoint) -> None:
        """Atomically persist a checkpoint and its ``checkpoint.created`` event."""
        if checkpoint.schema_version != CHECKPOINT_SCHEMA_VERSION:
            raise StorageError(f"Checkpoint schema {checkpoint.schema_version} is not current")
        try:
            with self._connection:
                self._connection.execute("BEGIN IMMEDIATE")
                run_row = self._connection.execute(
                    "SELECT record_json FROM workflow_runs WHERE run_id=?", (checkpoint.run_id,)
                ).fetchone()
                if run_row is None:
                    raise StorageError(f"Workflow run {checkpoint.run_id!r} does not exist")
                try:
                    run = WorkflowRun.model_validate_json(run_row["record_json"])
                except ValueError as exc:
                    raise StorageError(f"Stored workflow run is invalid: {exc}") from exc
                if (
                    checkpoint.workflow_id != run.workflow_id
                    or checkpoint.workflow_version != run.workflow_version
                ):
                    raise StorageError("Checkpoint workflow identity does not match its run")
                sequence_row = self._connection.execute(
                    "SELECT MAX(checkpoint_sequence) FROM checkpoints WHERE run_id=?",
                    (checkpoint.run_id,),
                ).fetchone()
                expected_checkpoint_sequence = 0 if sequence_row[0] is None else sequence_row[0] + 1
                if checkpoint.checkpoint_sequence != expected_checkpoint_sequence:
                    raise StorageError(
                        f"Next checkpoint sequence for run {checkpoint.run_id!r} must be "
                        f"{expected_checkpoint_sequence}, received {checkpoint.checkpoint_sequence}"
                    )
                self._validate_checkpoint_boundary(checkpoint, run)
                self._connection.execute(
                    "INSERT INTO checkpoints VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        checkpoint.run_id,
                        checkpoint.checkpoint_id,
                        checkpoint.checkpoint_sequence,
                        checkpoint.workflow_id,
                        checkpoint.workflow_version,
                        checkpoint.workflow_definition_fingerprint,
                        checkpoint.completed_step_position,
                        checkpoint.schema_version,
                        checkpoint.created_at.isoformat(),
                        _dump(checkpoint),
                    ),
                )
                last_event = self._connection.execute(
                    "SELECT MAX(sequence) FROM execution_events WHERE run_id=?",
                    (checkpoint.run_id,),
                ).fetchone()[0]
                checkpoint_event = ExecutionEvent(
                    run_id=checkpoint.run_id,
                    sequence=0 if last_event is None else last_event + 1,
                    event_type="checkpoint.created",
                    payload={
                        "checkpoint_id": checkpoint.checkpoint_id,
                        "checkpoint_sequence": checkpoint.checkpoint_sequence,
                        "completed_step_position": checkpoint.completed_step_position,
                    },
                )
                self._check_next_event_sequence(checkpoint_event)
                self._connection.execute(
                    "INSERT INTO execution_events VALUES (?, ?, ?, ?)",
                    (
                        checkpoint_event.run_id,
                        checkpoint_event.sequence,
                        checkpoint_event.event_id,
                        _dump(checkpoint_event),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise StorageError(f"Could not create checkpoint: {exc}") from exc
        except sqlite3.Error as exc:
            raise StorageError(f"Could not create checkpoint: {exc}") from exc

    def _validate_checkpoint_boundary(self, checkpoint: Checkpoint, run: WorkflowRun) -> None:
        rows = self._connection.execute(
            "SELECT sequence, record_json FROM execution_events "
            "WHERE run_id=? AND sequence<=? ORDER BY sequence",
            (checkpoint.run_id, checkpoint.metadata.last_event_sequence),
        ).fetchall()
        if not rows or rows[-1]["sequence"] != checkpoint.metadata.last_event_sequence:
            raise StorageError("Checkpoint boundary does not reference a persisted event")
        try:
            events = [ExecutionEvent.model_validate_json(row["record_json"]) for row in rows]
        except ValueError as exc:
            raise StorageError(f"Checkpoint boundary contains an invalid event: {exc}") from exc

        completed_events = [event for event in events if event.event_type == "step.completed"]
        position = checkpoint.completed_step_position
        if len(completed_events) != position:
            raise StorageError(
                "Checkpoint completed-step position does not match its durable event boundary"
            )
        if position and completed_events[-1].sequence != checkpoint.metadata.last_event_sequence:
            raise StorageError("Checkpoint boundary must end on its last completed-step event")
        if not position and events[-1].event_type not in {"run.created", "run.started"}:
            raise StorageError("An input-only checkpoint must end on a run lifecycle event")

        state = dict(run.input)
        for event in completed_events:
            step_name = event.payload.get("step_name")
            output = event.payload.get("output")
            if not isinstance(step_name, str) or not isinstance(output, dict):
                raise StorageError("A completed-step event has an invalid output payload")
            if state.keys() & output.keys():
                raise StorageError("A completed-step event overwrites an existing state key")
            state.update(output)
        if state != checkpoint.state:
            raise StorageError("Checkpoint state does not match the durable event boundary")

    @staticmethod
    def _checkpoint_from_row(row: sqlite3.Row) -> Checkpoint:
        try:
            checkpoint = Checkpoint.model_validate_json(row["record_json"])
        except ValueError as exc:
            raise StorageError(f"Persisted checkpoint data is invalid: {exc}") from exc
        indexed_fields = (
            ("checkpoint_id", checkpoint.checkpoint_id),
            ("run_id", checkpoint.run_id),
            ("checkpoint_sequence", checkpoint.checkpoint_sequence),
            ("workflow_id", checkpoint.workflow_id),
            ("workflow_version", checkpoint.workflow_version),
            ("workflow_definition_fingerprint", checkpoint.workflow_definition_fingerprint),
            ("completed_step_position", checkpoint.completed_step_position),
            ("schema_version", checkpoint.schema_version),
        )
        if any(row[name] != value for name, value in indexed_fields):
            raise StorageError("Persisted checkpoint index fields do not match its record")
        return checkpoint

    def get_checkpoint(self, checkpoint_id: str) -> Checkpoint | None:
        """Retrieve and validate one persisted checkpoint by its ID."""
        try:
            row = self._connection.execute(
                "SELECT * FROM checkpoints WHERE checkpoint_id=?", (checkpoint_id,)
            ).fetchone()
            return self._checkpoint_from_row(row) if row else None
        except sqlite3.Error as exc:
            raise StorageError(f"Could not read checkpoint: {exc}") from exc

    def list_checkpoints(self, run_id: str) -> list[Checkpoint]:
        try:
            rows = self._connection.execute(
                "SELECT * FROM checkpoints WHERE run_id=? ORDER BY checkpoint_sequence",
                (run_id,),
            ).fetchall()
            return [self._checkpoint_from_row(row) for row in rows]
        except sqlite3.Error as exc:
            raise StorageError(f"Could not read checkpoints: {exc}") from exc

    def create_side_effect(self, definition: SideEffectDefinition) -> SideEffectRecord:
        """Persist one planned operation declaration under its stable ID."""
        record = SideEffectRecord(
            operation_id=definition.operation_id,
            run_id=definition.run_id,
            step_id=definition.step_id,
            operation_type=definition.operation_type,
            description=definition.description,
            idempotency_classification=definition.idempotency_classification,
            idempotency_key=definition.idempotency_key,
            request=definition.request,
            provenance=definition.provenance,
        )
        self.save_side_effect(record)
        return record

    def save_side_effect(self, record: SideEffectRecord) -> None:
        """Insert a side-effect record; existing stable IDs are never overwritten."""
        try:
            with self._connection:
                self._connection.execute(
                    "INSERT INTO side_effects VALUES (?, ?, ?, ?, ?)",
                    (
                        record.run_id,
                        record.operation_id,
                        record.step_id,
                        record.outcome.value if record.outcome is not None else "not_started",
                        _dump(record),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            if "side_effects.operation_id" in str(exc):
                raise SideEffectAlreadyExistsError(
                    f"Side-effect operation {record.operation_id!r} already exists"
                ) from exc
            raise StorageError(f"Could not create side effect: {exc}") from exc
        except StorageError:
            raise
        except sqlite3.Error as exc:
            raise StorageError(f"Could not create side effect: {exc}") from exc

    def get_side_effect(self, operation_id: str) -> SideEffectRecord | None:
        try:
            row = self._connection.execute(
                "SELECT * FROM side_effects WHERE operation_id=?", (operation_id,)
            ).fetchone()
            return self._side_effect_from_row(row) if row else None
        except (sqlite3.Error, ValueError) as exc:
            raise StorageError(f"Could not read side effect: {exc}") from exc

    def start_side_effect(self, operation_id: str) -> SideEffectRecord:
        return self._transition_side_effect(
            operation_id,
            expected={SideEffectStatus.PLANNED},
            status=SideEffectStatus.STARTED,
            outcome=SideEffectOutcome.NOT_STARTED,
        )

    def complete_side_effect(self, operation_id: str) -> SideEffectRecord:
        return self._transition_side_effect(
            operation_id,
            expected={SideEffectStatus.STARTED},
            status=SideEffectStatus.COMPLETED,
            outcome=SideEffectOutcome.CONFIRMED_SUCCEEDED,
        )

    def fail_side_effect(self, operation_id: str) -> SideEffectRecord:
        return self._transition_side_effect(
            operation_id,
            expected={SideEffectStatus.STARTED},
            status=SideEffectStatus.FAILED,
            outcome=SideEffectOutcome.CONFIRMED_FAILED,
        )

    def mark_side_effect_unknown(self, operation_id: str) -> SideEffectRecord:
        return self._transition_side_effect(
            operation_id,
            expected={SideEffectStatus.STARTED},
            status=SideEffectStatus.OUTCOME_UNKNOWN,
            outcome=SideEffectOutcome.OUTCOME_UNKNOWN,
            verification_status=SideEffectVerificationStatus.REQUIRED,
        )

    def require_side_effect_approval(self, operation_id: str) -> SideEffectRecord:
        return self._transition_side_effect(
            operation_id,
            expected={SideEffectStatus.STARTED, SideEffectStatus.OUTCOME_UNKNOWN},
            status=SideEffectStatus.NEEDS_APPROVAL,
            outcome=SideEffectOutcome.NEEDS_APPROVAL,
            verification_status=SideEffectVerificationStatus.NEEDS_APPROVAL,
            approval_status=SideEffectApprovalStatus.PENDING,
        )

    def record_side_effect_approval(
        self,
        operation_id: str,
        approval: SideEffectApprovalRecord,
    ) -> SideEffectRecord:
        """Persist one caller-supplied approval decision without changing outcome."""
        try:
            with self._connection:
                self._connection.execute("BEGIN IMMEDIATE")
                row = self._connection.execute(
                    "SELECT * FROM side_effects WHERE operation_id=?", (operation_id,)
                ).fetchone()
                if row is None:
                    raise SideEffectTransitionError(
                        f"Side-effect operation {operation_id!r} does not exist"
                    )
                current = self._side_effect_from_row(row)
                if current.approval_status != SideEffectApprovalStatus.PENDING:
                    raise SideEffectTransitionError(
                        f"Operation {operation_id!r} has no pending approval decision"
                    )
                approval = SideEffectApprovalRecord.model_validate(
                    approval.model_dump(mode="python")
                )
                approval_status = (
                    SideEffectApprovalStatus.APPROVED
                    if approval.decision == SideEffectApprovalDecision.APPROVED
                    else SideEffectApprovalStatus.REJECTED
                )
                updated = SideEffectRecord.model_validate(
                    current.model_dump(mode="python")
                    | {
                        "approval_status": approval_status,
                        "approvals": (*current.approvals, approval),
                        "updated_at": utc_now(),
                    }
                )
                cursor = self._connection.execute(
                    "UPDATE side_effects SET record_json=? WHERE operation_id=?",
                    (_dump(updated), operation_id),
                )
                if cursor.rowcount != 1:
                    raise SideEffectTransitionError(
                        f"Side-effect operation {operation_id!r} changed during approval"
                    )
                return updated
        except (SideEffectTransitionError, StorageError):
            raise
        except sqlite3.Error as exc:
            raise StorageError(f"Could not record side-effect approval: {exc}") from exc

    def verify_side_effect(
        self,
        operation_id: str,
        verification: SideEffectVerification,
    ) -> SideEffectRecord:
        return self._transition_side_effect(
            operation_id,
            expected={SideEffectStatus.OUTCOME_UNKNOWN, SideEffectStatus.NEEDS_APPROVAL},
            status=SideEffectStatus.VERIFIED_EXTERNALLY,
            outcome=verification.outcome,
            verification_status=SideEffectVerificationStatus.VERIFIED,
            verification=verification,
        )

    def _transition_side_effect(
        self,
        operation_id: str,
        *,
        expected: set[SideEffectStatus],
        status: SideEffectStatus,
        outcome: SideEffectOutcome,
        verification_status: SideEffectVerificationStatus = (
            SideEffectVerificationStatus.NOT_REQUIRED
        ),
        verification: SideEffectVerification | None = None,
        approval_status: SideEffectApprovalStatus | None = None,
    ) -> SideEffectRecord:
        try:
            with self._connection:
                row = self._connection.execute(
                    "SELECT * FROM side_effects WHERE operation_id=?", (operation_id,)
                ).fetchone()
                if row is None:
                    raise SideEffectTransitionError(
                        f"Side-effect operation {operation_id!r} does not exist"
                    )
                try:
                    current = self._side_effect_from_row(row)
                except ValueError as exc:
                    raise StorageError(f"Persisted side-effect record is invalid: {exc}") from exc
                if current.status not in expected:
                    expected_names = ", ".join(sorted(item.value for item in expected))
                    raise SideEffectTransitionError(
                        f"Operation {operation_id!r} is {current.status.value}; "
                        f"transition requires {expected_names}"
                    )
                now = utc_now()
                transition = SideEffectTransition(
                    from_status=current.status,
                    to_status=status,
                    occurred_at=now,
                    outcome=outcome,
                )
                data = current.model_dump(mode="python")
                data.update(
                    status=status,
                    outcome=outcome,
                    updated_at=now,
                    started_at=now if status == SideEffectStatus.STARTED else current.started_at,
                    verification_status=verification_status,
                    verification=verification,
                    transitions=(*current.transitions, transition),
                )
                if approval_status is not None:
                    data["approval_status"] = approval_status
                updated = SideEffectRecord.model_validate(data)
                cursor = self._connection.execute(
                    "UPDATE side_effects SET outcome=?, record_json=? WHERE operation_id=?",
                    (outcome.value, _dump(updated), operation_id),
                )
                if cursor.rowcount != 1:
                    raise SideEffectTransitionError(
                        f"Side-effect operation {operation_id!r} changed during transition"
                    )
                return updated
        except (SideEffectTransitionError, StorageError):
            raise
        except sqlite3.Error as exc:
            raise StorageError(f"Could not transition side effect: {exc}") from exc

    def list_side_effects(self, run_id: str) -> list[SideEffectRecord]:
        try:
            rows = self._connection.execute(
                "SELECT * FROM side_effects WHERE run_id=? ORDER BY rowid", (run_id,)
            ).fetchall()
            return [self._side_effect_from_row(row) for row in rows]
        except (sqlite3.Error, ValueError) as exc:
            raise StorageError(f"Could not read side effects: {exc}") from exc

    @staticmethod
    def _side_effect_from_row(row: sqlite3.Row) -> SideEffectRecord:
        try:
            record = SideEffectRecord.model_validate_json(row["record_json"])
        except ValueError as exc:
            raise StorageError(f"Persisted side-effect record is invalid: {exc}") from exc
        if (
            record.run_id != row["run_id"]
            or record.operation_id != row["operation_id"]
            or record.step_id != row["step_id"]
            or (record.outcome.value if record.outcome is not None else "not_started")
            != row["outcome"]
        ):
            raise StorageError("Persisted side-effect index fields do not match its record")
        return record
