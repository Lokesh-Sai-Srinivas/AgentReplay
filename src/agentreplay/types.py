"""Validated domain records and JSON-compatible payload types."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)
from typing_extensions import TypeAliasType

_JsonFloat = TypeAliasType(
    "_JsonFloat",
    Annotated[StrictFloat, Field(allow_inf_nan=False)],
)
JsonValue = TypeAliasType(
    "JsonValue",
    "None | StrictBool | StrictInt | _JsonFloat | StrictStr | "
    "list[JsonValue] | dict[StrictStr, JsonValue]",
)
JsonObject = TypeAliasType("JsonObject", "dict[StrictStr, JsonValue]")


def utc_now() -> datetime:
    return datetime.now(UTC)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator(
        "created_at",
        "updated_at",
        "occurred_at",
        "started_at",
        "decided_at",
        mode="after",
        check_fields=False,
    )
    @classmethod
    def timestamps_are_aware(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must include a timezone")
        return value


class WorkflowStatus(StrEnum):
    CREATED = "created"
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    PAUSED = "paused"
    NEEDS_ATTENTION = "needs_attention"


class StepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    OUTCOME_UNKNOWN = "outcome_unknown"
    NEEDS_VERIFICATION = "needs_verification"
    NEEDS_APPROVAL = "needs_approval"
    SKIPPED = "skipped"


class OperationOutcome(StrEnum):
    NOT_STARTED = "not_started"
    CONFIRMED_SUCCEEDED = "confirmed_succeeded"
    CONFIRMED_FAILED = "confirmed_failed"
    OUTCOME_UNKNOWN = "outcome_unknown"
    NEEDS_VERIFICATION = "needs_verification"
    NEEDS_APPROVAL = "needs_approval"


class SideEffectStatus(StrEnum):
    PLANNED = "planned"
    STARTED = "started"
    COMPLETED = "completed"
    FAILED = "failed"
    OUTCOME_UNKNOWN = "outcome_unknown"
    NEEDS_APPROVAL = "needs_approval"
    VERIFIED_EXTERNALLY = "verified_externally"


class SideEffectOutcome(StrEnum):
    NOT_STARTED = "not_started"
    CONFIRMED_SUCCEEDED = "confirmed_succeeded"
    CONFIRMED_FAILED = "confirmed_failed"
    OUTCOME_UNKNOWN = "outcome_unknown"
    NEEDS_VERIFICATION = "needs_verification"
    NEEDS_APPROVAL = "needs_approval"


class SideEffectVerificationStatus(StrEnum):
    NOT_REQUIRED = "not_required"
    REQUIRED = "required"
    NEEDS_APPROVAL = "needs_approval"
    VERIFIED = "verified"


class SideEffectApprovalStatus(StrEnum):
    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class IdempotencyClassification(StrEnum):
    UNDECLARED = "undeclared"
    IDEMPOTENT_DECLARED = "idempotent_declared"
    NON_IDEMPOTENT = "non_idempotent"


class RecoveryAction(StrEnum):
    RESUME_FROM_CHECKPOINT = "resume_from_checkpoint"
    REPLAY_CACHED = "replay_cached"
    EXECUTE_LIVE = "execute_live"
    VERIFY_SIDE_EFFECT = "verify_side_effect"
    REQUEST_APPROVAL = "request_approval"
    STOP = "stop"


class RecoveryStatus(StrEnum):
    READY = "ready"
    INTERRUPTED = "interrupted"
    FAILED = "failed"
    COMPLETED = "completed"
    INCOMPATIBLE = "incompatible"
    NEEDS_VERIFICATION = "needs_verification"
    NEEDS_APPROVAL = "needs_approval"
    BLOCKED = "blocked"


class WorkflowDefinition(Record):
    """Stable workflow identity and the code/schema version that produced it."""

    workflow_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    steps: tuple[str, ...] = ()
    provenance: JsonObject = Field(default_factory=dict)


class WorkflowRun(Record):
    """One isolated execution; timestamps and status describe its lifecycle."""

    run_id: str = Field(min_length=1)
    workflow_id: str = Field(min_length=1)
    workflow_version: str = Field(min_length=1)
    step_names: tuple[str, ...] = ()
    status: WorkflowStatus = WorkflowStatus.PENDING
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    input: JsonObject = Field(default_factory=dict)
    result: JsonValue = None
    provenance: JsonObject = Field(default_factory=dict)

    @field_validator("step_names")
    @classmethod
    def unique_run_step_names(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not name for name in value) or len(set(value)) != len(value):
            raise ValueError("persisted run step names must be non-empty and unique")
        return value


class WorkflowStep(Record):
    """A declared step boundary and its most recent persisted outcome."""

    step_id: str = Field(min_length=1)
    workflow_id: str = Field(min_length=1)
    workflow_version: str = Field(min_length=1)
    name: str = Field(min_length=1)
    sequence: int = Field(ge=0)
    status: StepStatus = StepStatus.PENDING
    idempotent: bool = False
    side_effecting: bool = False
    provenance: JsonObject = Field(default_factory=dict)


class ExecutionEvent(Record):
    """Append-only event; sequence is monotonic within one run."""

    event_id: str = Field(default_factory=lambda: str(uuid4()))
    run_id: str = Field(min_length=1)
    sequence: int = Field(ge=0)
    event_type: str = Field(min_length=1)
    occurred_at: datetime = Field(default_factory=utc_now)
    step_id: str | None = None
    payload: JsonObject = Field(default_factory=dict)
    provenance: JsonObject = Field(default_factory=dict)


class CheckpointMetadata(Record):
    """Describes checkpoint source, format, position, and workflow compatibility."""

    format_version: str = "1"
    workflow_version: str = Field(min_length=1)
    last_event_sequence: int = Field(ge=0)
    created_by: str = "agentreplay"
    provenance: JsonObject = Field(default_factory=dict)


class Checkpoint(Record):
    """A workflow state snapshot tied to one persisted completed-step boundary."""

    checkpoint_id: str = Field(default_factory=lambda: str(uuid4()))
    run_id: str = Field(min_length=1)
    checkpoint_sequence: int = Field(ge=0)
    workflow_id: str = Field(min_length=1)
    workflow_version: str = Field(min_length=1)
    workflow_definition_fingerprint: str = Field(min_length=1)
    completed_step_position: int = Field(ge=-1)
    schema_version: int = Field(ge=0)
    created_at: datetime = Field(default_factory=utc_now)
    state: JsonObject
    metadata: CheckpointMetadata

    @field_validator("state", mode="before")
    @classmethod
    def isolate_state_snapshot(cls, value: JsonObject) -> JsonObject:
        return deepcopy(value)

    @field_validator("schema_version")
    @classmethod
    def supported_checkpoint_schema(cls, value: int) -> int:
        if value not in {0, 1}:
            raise ValueError(f"unsupported checkpoint schema version: {value}")
        return value

    @model_validator(mode="after")
    def validate_current_checkpoint_contract(self) -> Checkpoint:
        if self.schema_version == 1:
            if len(self.workflow_definition_fingerprint) != 64 or any(
                character not in "0123456789abcdef"
                for character in self.workflow_definition_fingerprint
            ):
                raise ValueError("current checkpoint fingerprints must be lowercase SHA-256 hex")
            if self.completed_step_position < 0:
                raise ValueError(
                    "current checkpoints require a non-negative completed-step position"
                )
            if self.metadata.workflow_version != self.workflow_version:
                raise ValueError(
                    "checkpoint metadata workflow version must match checkpoint workflow version"
                )
        return self


class RecoveryDecision(Record):
    """Inspectable proposed action and its evidence; it does not execute it."""

    decision_id: str = Field(default_factory=lambda: str(uuid4()))
    run_id: str = Field(min_length=1)
    action: RecoveryAction
    reason: str = Field(min_length=1)
    step_id: str | None = None
    evidence: JsonObject = Field(default_factory=dict)
    decided_at: datetime = Field(default_factory=utc_now)


class InterruptedStep(Record):
    """A step start with no durable completion or failure record."""

    step_name: str = Field(min_length=1)
    step_position: int = Field(ge=0)
    started_event_sequence: int = Field(ge=0)
    operation_ids: tuple[str, ...] = ()
    outcome_uncertain: bool = True


class RecoveryBlocker(Record):
    """Evidence that prevents a proposed recovery action from being considered safe."""

    code: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    step_name: str | None = None
    operation_id: str | None = None


class RecoveryPlan(Record):
    """Read-only, explainable inspection result; it contains no executor behavior."""

    run_id: str = Field(min_length=1)
    workflow_id: str | None = None
    workflow_version: str | None = None
    status: RecoveryStatus
    persisted_run_status: WorkflowStatus | None = None
    latest_checkpoint: Checkpoint | None = None
    restored_state: JsonObject = Field(default_factory=dict)
    durable_completed_steps: tuple[str, ...] = ()
    durable_completed_steps_after_checkpoint: tuple[str, ...] = ()
    interrupted_steps: tuple[InterruptedStep, ...] = ()
    eligible_steps: tuple[str, ...] = ()
    operations_requiring_verification: tuple[str, ...] = ()
    operations_requiring_approval: tuple[str, ...] = ()
    side_effects_planned: tuple[str, ...] = ()
    side_effects_started: tuple[str, ...] = ()
    side_effects_completed: tuple[str, ...] = ()
    side_effects_failed: tuple[str, ...] = ()
    side_effects_uncertain: tuple[str, ...] = ()
    side_effects_verified: tuple[str, ...] = ()
    decisions: tuple[RecoveryDecision, ...] = ()
    blockers: tuple[RecoveryBlocker, ...] = ()
    history_valid: bool = True
    terminal: bool = False

    @field_validator("restored_state", mode="before")
    @classmethod
    def isolate_restored_state(cls, value: JsonObject) -> JsonObject:
        return deepcopy(value)


class RecoveryAuthorization(Record):
    """Explicit caller authorization for one recovery execution invocation."""

    authorization_id: str = Field(default_factory=lambda: str(uuid4()))
    authorized_by: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    authorized_at: datetime = Field(default_factory=utc_now)


class RecoveryExecutionResult(Record):
    """Outcome of one explicitly authorized recovery invocation."""

    run_id: str = Field(min_length=1)
    authorization_id: str = Field(min_length=1)
    checkpoint_id: str = Field(min_length=1)
    executed_steps: tuple[str, ...] = ()
    run_status: WorkflowStatus
    state: JsonObject = Field(default_factory=dict)
    workflow_completed: bool = False
    failed_step: str | None = None
    failure_type: str | None = None
    failure_message: str | None = None
    blockers: tuple[RecoveryBlocker, ...] = ()
    events: tuple[ExecutionEvent, ...] = ()

    @field_validator("state", mode="before")
    @classmethod
    def isolate_result_state(cls, value: JsonObject) -> JsonObject:
        return deepcopy(value)


class CheckpointRestorationValidation(Record):
    """Checks completed before a checkpoint snapshot is returned for restoration."""

    schema_version_valid: bool
    workflow_id_matches: bool
    workflow_version_matches: bool
    workflow_fingerprint_matches: bool
    run_association_valid: bool
    event_boundary_valid: bool
    state_matches_event_history: bool
    strict_json_valid: bool


class CheckpointRestorationResult(Record):
    """Validated isolated state snapshot; it does not execute or resume a workflow."""

    run_id: str = Field(min_length=1)
    checkpoint_id: str = Field(min_length=1)
    state: JsonObject
    completed_step_position: int = Field(ge=0)
    workflow_id: str = Field(min_length=1)
    workflow_version: str = Field(min_length=1)
    workflow_definition_fingerprint: str = Field(min_length=64, max_length=64)
    validation: CheckpointRestorationValidation

    @field_validator("state", mode="before")
    @classmethod
    def isolate_restored_state(cls, value: JsonObject) -> JsonObject:
        return deepcopy(value)


class RecoveryResult(Record):
    run_id: str = Field(min_length=1)
    status: WorkflowStatus
    decisions: tuple[RecoveryDecision, ...] = ()
    result: JsonValue = None
    message: str | None = None


class SideEffectRecord(Record):
    """External operation ledger; uncertain outcomes require verification/approval."""

    operation_id: str = Field(default_factory=lambda: str(uuid4()))
    run_id: str = Field(min_length=1)
    step_id: str = Field(min_length=1)
    operation_type: str = Field(default="unspecified", min_length=1)
    description: str = ""
    idempotency_classification: IdempotencyClassification = IdempotencyClassification.UNDECLARED
    status: SideEffectStatus = SideEffectStatus.PLANNED
    idempotency_key: str | None = None
    outcome: SideEffectOutcome | OperationOutcome | None = SideEffectOutcome.NOT_STARTED
    started_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utc_now)
    request: JsonObject = Field(default_factory=dict)
    observation: JsonObject = Field(default_factory=dict)
    verification_status: SideEffectVerificationStatus = SideEffectVerificationStatus.NOT_REQUIRED
    verification: SideEffectVerification | None = None
    approval_status: SideEffectApprovalStatus = SideEffectApprovalStatus.NOT_REQUIRED
    approvals: tuple[SideEffectApprovalRecord, ...] = ()
    transitions: tuple[SideEffectTransition, ...] = ()
    provenance: JsonObject = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def infer_legacy_side_effect_state(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        if "status" in value:
            value = dict(value)
            raw_status = value.get("status")
            status = raw_status.value if isinstance(raw_status, StrEnum) else raw_status
            raw_verification_status = value.get("verification_status")
            verification_status = (
                raw_verification_status.value
                if isinstance(raw_verification_status, StrEnum)
                else raw_verification_status
            )
            if status == SideEffectStatus.NEEDS_APPROVAL.value or (
                verification_status == SideEffectVerificationStatus.NEEDS_APPROVAL.value
            ):
                value.setdefault("approval_status", SideEffectApprovalStatus.PENDING)
            return value
        raw_outcome = value.get("outcome", OperationOutcome.NOT_STARTED)
        outcome = raw_outcome.value if isinstance(raw_outcome, StrEnum) else raw_outcome
        status_by_outcome = {
            "not_started": SideEffectStatus.PLANNED,
            "confirmed_succeeded": SideEffectStatus.COMPLETED,
            "confirmed_failed": SideEffectStatus.FAILED,
            "outcome_unknown": SideEffectStatus.OUTCOME_UNKNOWN,
            "needs_verification": SideEffectStatus.OUTCOME_UNKNOWN,
            "needs_approval": SideEffectStatus.NEEDS_APPROVAL,
        }
        value = dict(value)
        value["status"] = status_by_outcome.get(outcome, SideEffectStatus.PLANNED)
        if outcome in {"outcome_unknown", "needs_verification"}:
            value.setdefault("verification_status", SideEffectVerificationStatus.REQUIRED)
        elif outcome == "needs_approval":
            value.setdefault("verification_status", SideEffectVerificationStatus.NEEDS_APPROVAL)
            value.setdefault("approval_status", SideEffectApprovalStatus.PENDING)
        return value

    @model_validator(mode="after")
    def validate_side_effect_state(self) -> SideEffectRecord:
        expected_outcomes = {
            SideEffectStatus.PLANNED: {SideEffectOutcome.NOT_STARTED},
            SideEffectStatus.STARTED: {SideEffectOutcome.NOT_STARTED},
            SideEffectStatus.COMPLETED: {SideEffectOutcome.CONFIRMED_SUCCEEDED},
            SideEffectStatus.FAILED: {SideEffectOutcome.CONFIRMED_FAILED},
            SideEffectStatus.OUTCOME_UNKNOWN: {
                SideEffectOutcome.OUTCOME_UNKNOWN,
                SideEffectOutcome.NEEDS_VERIFICATION,
            },
            SideEffectStatus.NEEDS_APPROVAL: {SideEffectOutcome.NEEDS_APPROVAL},
            SideEffectStatus.VERIFIED_EXTERNALLY: {
                SideEffectOutcome.CONFIRMED_SUCCEEDED,
                SideEffectOutcome.CONFIRMED_FAILED,
            },
        }
        if self.outcome not in expected_outcomes[self.status]:
            raise ValueError("side-effect status and outcome are inconsistent")
        if self.status == SideEffectStatus.OUTCOME_UNKNOWN and (
            self.verification_status != SideEffectVerificationStatus.REQUIRED
        ):
            raise ValueError("unknown outcomes require external verification")
        if self.status == SideEffectStatus.NEEDS_APPROVAL and (
            self.verification_status != SideEffectVerificationStatus.NEEDS_APPROVAL
        ):
            raise ValueError("approval-required operations must record that requirement")
        if (
            self.status == SideEffectStatus.NEEDS_APPROVAL
            and self.approval_status == SideEffectApprovalStatus.NOT_REQUIRED
        ):
            raise ValueError(
                "approval-required operations must have a pending or resolved decision"
            )
        if len(self.approvals) > 1:
            raise ValueError("an operation may have at most one durable approval decision")
        if self.approval_status == SideEffectApprovalStatus.NOT_REQUIRED:
            if self.approvals:
                raise ValueError("approval records require an approval status")
        elif self.approval_status == SideEffectApprovalStatus.PENDING:
            if self.approvals:
                raise ValueError("pending approval cannot contain a decision record")
        else:
            if not self.approvals:
                raise ValueError("resolved approval status requires a decision record")
            expected_status = (
                SideEffectApprovalStatus.APPROVED
                if self.approvals[-1].decision == SideEffectApprovalDecision.APPROVED
                else SideEffectApprovalStatus.REJECTED
            )
            if self.approval_status != expected_status:
                raise ValueError("approval status does not match its decision record")
        if self.status == SideEffectStatus.VERIFIED_EXTERNALLY:
            if (
                self.verification is None
                or self.verification_status != SideEffectVerificationStatus.VERIFIED
                or self.verification.outcome != self.outcome
            ):
                raise ValueError(
                    "externally verified outcomes require a matching verification record"
                )
        elif self.verification is not None:
            raise ValueError("verification details are only valid for externally verified outcomes")
        previous = SideEffectStatus.PLANNED
        allowed_transitions = {
            SideEffectStatus.PLANNED: {SideEffectStatus.STARTED},
            SideEffectStatus.STARTED: {
                SideEffectStatus.COMPLETED,
                SideEffectStatus.FAILED,
                SideEffectStatus.OUTCOME_UNKNOWN,
                SideEffectStatus.NEEDS_APPROVAL,
            },
            SideEffectStatus.OUTCOME_UNKNOWN: {
                SideEffectStatus.NEEDS_APPROVAL,
                SideEffectStatus.VERIFIED_EXTERNALLY,
            },
            SideEffectStatus.NEEDS_APPROVAL: {SideEffectStatus.VERIFIED_EXTERNALLY},
        }
        for transition in self.transitions:
            if (
                transition.from_status != previous
                or transition.to_status not in allowed_transitions.get(previous, set())
            ):
                raise ValueError("side-effect transition history is inconsistent")
            previous = transition.to_status
        if self.transitions and previous != self.status:
            raise ValueError("side-effect transition history does not reach current status")
        return self

    @field_validator("updated_at")
    @classmethod
    def updated_not_before_started(cls, value: datetime, info: Any) -> datetime:
        started = info.data.get("started_at")
        if started is not None and value < started:
            raise ValueError("updated_at must not precede started_at")
        return value


class SideEffectDefinition(Record):
    """Explicit declaration for one externally managed operation."""

    operation_id: str = Field(default_factory=lambda: str(uuid4()))
    run_id: str = Field(min_length=1)
    step_id: str = Field(min_length=1)
    operation_type: str = Field(min_length=1)
    description: str = ""
    idempotency_classification: IdempotencyClassification = IdempotencyClassification.UNDECLARED
    idempotency_key: str | None = None
    request: JsonObject = Field(default_factory=dict)
    provenance: JsonObject = Field(default_factory=dict)


class SideEffectTransition(Record):
    """One persisted, explicit state transition for an operation record."""

    from_status: SideEffectStatus
    to_status: SideEffectStatus
    occurred_at: datetime = Field(default_factory=utc_now)
    outcome: SideEffectOutcome | None = None


class SideEffectVerification(Record):
    """Evidence supplied by an external verifier; AgentReplay does not verify it."""

    verified_by: str = Field(min_length=1)
    verified_at: datetime = Field(default_factory=utc_now)
    outcome: SideEffectOutcome
    evidence_reference: str | None = None
    evidence: JsonObject = Field(default_factory=dict)

    @field_validator("outcome")
    @classmethod
    def verification_must_resolve_outcome(cls, value: SideEffectOutcome) -> SideEffectOutcome:
        if value not in {
            SideEffectOutcome.CONFIRMED_SUCCEEDED,
            SideEffectOutcome.CONFIRMED_FAILED,
        }:
            raise ValueError("external verification must confirm success or failure")
        return value


class SideEffectApprovalDecision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class SideEffectApprovalRecord(Record):
    """Caller-supplied approval decision, not an external outcome verification."""

    approval_id: str = Field(default_factory=lambda: str(uuid4()))
    decided_by: str = Field(min_length=1)
    decided_at: datetime = Field(default_factory=utc_now)
    decision: SideEffectApprovalDecision
    reason: str = ""
    evidence_reference: str | None = None
    evidence: JsonObject = Field(default_factory=dict)


SideEffectRecord.model_rebuild()
