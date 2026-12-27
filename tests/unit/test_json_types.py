import pytest
from pydantic import ValidationError

from agentreplay.types import Checkpoint, CheckpointMetadata, ExecutionEvent, WorkflowRun


def test_recursive_json_values_accept_nested_objects_and_arrays() -> None:
    nested = {
        "profile": {
            "labels": ["research", {"enabled": True, "score": 1.25}],
            "nothing": None,
            "count": 3,
        }
    }
    run = WorkflowRun(
        run_id="nested-run",
        workflow_id="research",
        workflow_version="1",
        input=nested,
    )
    event = ExecutionEvent(
        run_id="nested-run",
        sequence=0,
        event_type="nested",
        payload=nested,
    )
    checkpoint = Checkpoint(
        run_id="nested-run",
        checkpoint_sequence=0,
        workflow_id="research",
        workflow_version="1",
        workflow_definition_fingerprint="a" * 64,
        completed_step_position=0,
        schema_version=1,
        state=nested,
        metadata=CheckpointMetadata(workflow_version="1", last_event_sequence=0),
    )

    assert run.input == nested
    assert event.payload == nested
    assert checkpoint.state == nested
    assert WorkflowRun.model_validate_json(run.model_dump_json()).input == nested


def test_recursive_json_aliases_generate_named_schema_references() -> None:
    schema = WorkflowRun.model_json_schema()

    assert "JsonObject" in schema["$defs"]
    assert "JsonValue" in schema["$defs"]
    assert schema["properties"]["input"]["$ref"].endswith("/JsonObject")


@pytest.mark.parametrize(
    "invalid_value",
    [
        object(),
        b"bytes",
        float("nan"),
        float("inf"),
        {"nested": [object()]},
        {"nested": {1: "non-string key"}},
    ],
)
def test_recursive_json_values_reject_unsupported_nested_values(invalid_value: object) -> None:
    with pytest.raises(ValidationError):
        WorkflowRun(
            run_id="invalid-run",
            workflow_id="research",
            workflow_version="1",
            input={"value": invalid_value},
        )
