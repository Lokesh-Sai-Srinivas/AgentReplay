"""Library exception types."""


class AgentReplayError(Exception):
    """Base class for AgentReplay errors."""


class SerializationError(AgentReplayError, ValueError):
    """A value cannot be represented safely as JSON."""


class StorageError(AgentReplayError):
    """A persistence operation failed."""


class RunAlreadyExistsError(StorageError):
    """A new workflow run cannot use an existing run ID."""


class WorkflowDefinitionError(AgentReplayError, ValueError):
    """A workflow definition is invalid and cannot be executed."""


class StepOutputConflictError(AgentReplayError, ValueError):
    """A step output would overwrite a key already present in workflow state."""


class WorkflowExecutionError(AgentReplayError):
    """A step failed during execution; inspect ``run_id`` and ``step_name``."""

    def __init__(self, run_id: str, step_name: str, message: str) -> None:
        self.run_id = run_id
        self.step_name = step_name
        super().__init__(f"Workflow run {run_id!r} failed in step {step_name!r}: {message}")


class WorkflowPersistenceError(AgentReplayError):
    """Execution stopped because required run/event persistence failed."""

    def __init__(
        self,
        run_id: str,
        operation: str,
        message: str,
        *,
        storage_error: BaseException | None = None,
    ) -> None:
        self.run_id = run_id
        self.operation = operation
        self.storage_error = storage_error
        super().__init__(f"Could not persist {operation} for workflow run {run_id!r}: {message}")


class CheckpointError(AgentReplayError):
    """Base class for checkpoint contract violations."""


class CheckpointCompatibilityError(CheckpointError):
    """A checkpoint does not match the requested workflow definition."""


class CheckpointIntegrityError(CheckpointError):
    """A persisted checkpoint fails its run, event-boundary, or state validation."""


class CheckpointNotFoundError(CheckpointError, LookupError):
    """The requested checkpoint ID is not present in storage."""


class CheckpointBoundaryError(CheckpointError, ValueError):
    """A checkpoint does not correspond to a durable completed-step boundary."""


class CheckpointRunNotFoundError(CheckpointError, LookupError):
    """A checkpoint cannot be created for an unknown workflow run."""


class UnsafeReplayError(AgentReplayError):
    """An operation with uncertain external effects cannot be repeated safely."""


class SideEffectAlreadyExistsError(StorageError):
    """A stable side-effect operation ID is already present in storage."""


class SideEffectTransitionError(AgentReplayError, ValueError):
    """A side-effect transition conflicts with its currently persisted state."""


class RecoveryExecutionBlockedError(AgentReplayError):
    """A recovery plan contains safety blockers or cannot be executed safely."""

    def __init__(self, message: str, *, blockers: tuple[object, ...] = ()) -> None:
        self.blockers = blockers
        super().__init__(message)


class StaleRecoveryPlanError(RecoveryExecutionBlockedError):
    """A supplied recovery plan no longer matches persisted run history."""
