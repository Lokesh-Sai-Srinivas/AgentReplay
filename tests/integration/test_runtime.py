from pathlib import Path

import pytest

from agentreplay import (
    ReplayRuntime,
    RunAlreadyExistsError,
    StepOutputConflictError,
    Workflow,
    WorkflowDefinitionError,
    WorkflowExecutionError,
    WorkflowPersistenceError,
    WorkflowStatus,
)
from agentreplay.exceptions import StorageError
from agentreplay.storage import SQLiteStore


def test_one_step_workflow_succeeds(tmp_path: Path) -> None:
    runtime = ReplayRuntime(tmp_path / "runs.db")
    workflow = Workflow("single")

    @workflow.step(name="answer")
    def answer(context):
        return {"answer": context["question"]}

    result = runtime.execute(workflow, inputs={"question": "meaning?"}, run_id="run-1")
    assert result.status is WorkflowStatus.COMPLETED
    assert result.state["answer"] == "meaning?"
    assert result.outputs["answer"] == {"answer": "meaning?"}
    runtime.close()


def test_steps_run_in_order_and_share_inputs_and_outputs() -> None:
    runtime = ReplayRuntime()
    workflow = Workflow("ordered")
    seen = []

    @workflow.step(name="first")
    def first(context):
        seen.append(context.current_step)
        assert context.workflow_inputs["topic"] == "systems"
        return {"documents": [context["topic"], "reliability"]}

    @workflow.step(name="second")
    def second(context):
        seen.append(context.current_step)
        assert context.outputs["first"]["documents"] == ["systems", "reliability"]
        return {"summary": ", ".join(context["documents"])}

    result = runtime.execute(workflow, inputs={"topic": "systems"})
    assert seen == ["first", "second"]
    assert result.state["summary"] == "systems, reliability"
    assert [event.sequence for event in result.events] == list(range(len(result.events)))
    runtime.close()


def test_duplicate_and_empty_workflows_are_rejected_before_persistence() -> None:
    runtime = ReplayRuntime()
    workflow = Workflow("duplicate")

    @workflow.step(name="same")
    def first(context):
        return {}

    with pytest.raises(WorkflowDefinitionError):

        @workflow.step(name="same")
        def second(context):
            return {}

    empty = Workflow("empty")
    with pytest.raises(WorkflowDefinitionError):
        runtime.execute(empty, run_id="not-created")
    assert runtime.get_run("not-created") is None

    async_workflow = Workflow("async")
    with pytest.raises(WorkflowDefinitionError):

        @async_workflow.step(name="unsupported")
        async def unsupported(context):
            return {}

    runtime.close()


def test_step_failure_marks_run_failed_and_stops_later_steps() -> None:
    runtime = ReplayRuntime()
    workflow = Workflow("failure")
    later_ran = False

    @workflow.step(name="ok")
    def ok(context):
        return {"saved": 7}

    @workflow.step(name="broken")
    def broken(context):
        raise RuntimeError("offline")

    @workflow.step(name="never")
    def never(context):
        nonlocal later_ran
        later_ran = True
        return {}

    with pytest.raises(WorkflowExecutionError) as raised:
        runtime.execute(workflow, run_id="failed")
    assert raised.value.run_id == "failed"
    assert raised.value.step_name == "broken"
    assert isinstance(raised.value.__cause__, RuntimeError)
    assert not later_ran
    record = runtime.get_run("failed")
    assert record is not None
    assert record.status is WorkflowStatus.FAILED
    assert record.state["saved"] == 7
    assert [event.event_type for event in record.events][-2:] == ["step.failed", "run.failed"]
    runtime.close()


def test_outputs_cannot_overwrite_inputs_or_prior_state() -> None:
    runtime = ReplayRuntime()
    workflow = Workflow("collision")

    @workflow.step(name="clobber")
    def clobber(context):
        return {"topic": "different"}

    with pytest.raises(WorkflowExecutionError) as raised:
        runtime.execute(workflow, inputs={"topic": "original"}, run_id="collision")
    assert isinstance(raised.value.__cause__, StepOutputConflictError)
    assert runtime.get_run("collision").state["topic"] == "original"
    runtime.close()


def test_context_returns_isolated_copies_of_prior_outputs() -> None:
    runtime = ReplayRuntime()
    workflow = Workflow("isolated-context")

    @workflow.step(name="make-list")
    def make_list(context):
        return {"items": ["original"]}

    @workflow.step(name="read-list")
    def read_list(context):
        local_copy = context["items"]
        local_copy.append("mutated")
        return {"item_count": len(context["items"])}

    result = runtime.execute(workflow)
    assert result.state["items"] == ["original"]
    assert result.state["item_count"] == 1
    runtime.close()


def test_invalid_json_inputs_and_outputs_are_rejected() -> None:
    runtime = ReplayRuntime()
    workflow = Workflow("invalid")

    @workflow.step(name="bad")
    def bad(context):
        return {"not_json": object()}

    with pytest.raises(WorkflowDefinitionError):
        runtime.execute(workflow, inputs={"bad": object()})
    with pytest.raises(WorkflowExecutionError):
        runtime.execute(workflow, run_id="invalid-output")
    record = runtime.get_run("invalid-output")
    assert record is not None and record.status is WorkflowStatus.FAILED
    runtime.close()


def test_runs_are_isolated_and_existing_ids_are_never_overwritten() -> None:
    runtime = ReplayRuntime()
    workflow = Workflow("isolated")

    @workflow.step(name="echo")
    def echo(context):
        return {"echoed_value": context["value"]}

    first = runtime.execute(workflow, inputs={"value": "one"}, run_id="one")
    second = runtime.execute(workflow, inputs={"value": "two"}, run_id="two")
    with pytest.raises(RunAlreadyExistsError):
        runtime.execute(workflow, inputs={"value": "replacement"}, run_id="one")
    assert first.state["echoed_value"] == "one"
    assert second.state["echoed_value"] == "two"
    assert runtime.get_run("one").state["echoed_value"] == "one"
    assert all(event.run_id == "one" for event in first.events)
    runtime.close()


def test_run_survives_runtime_reinitialization(tmp_path: Path) -> None:
    path = tmp_path / "persisted.db"
    workflow = Workflow("persisted")

    @workflow.step(name="store")
    def store(context):
        return {"value": [1, 2, 3]}

    with ReplayRuntime(path) as runtime:
        runtime.execute(workflow, run_id="persistent")
    with ReplayRuntime(path) as reopened:
        result = reopened.get_run("persistent")
    assert result is not None
    assert result.state["value"] == [1, 2, 3]
    assert result.status is WorkflowStatus.COMPLETED


def test_temporary_database_runtime_sanity_checks(tmp_path: Path) -> None:
    database = tmp_path / "sanity.db"
    workflow = Workflow("sanity", workflow_id="sanity-workflow", version="2")

    @workflow.step(name="first")
    def first(context):
        return {"intermediate": {"items": [context["topic"]]}}

    @workflow.step(name="second")
    def second(context):
        return {"final": context["intermediate"]["items"][0].upper()}

    with ReplayRuntime(database) as runtime:
        result = runtime.execute(workflow, inputs={"topic": "agentreplay"}, run_id="sanity-run")
        assert result.state["final"] == "AGENTREPLAY"
        assert [event.sequence for event in result.events] == list(range(len(result.events)))
        persisted_events = runtime.get_run("sanity-run").events
        assert [event.event_type for event in persisted_events][-1] == "run.completed"

        failing = Workflow("sanity-failure")

        @failing.step(name="persist-first")
        def persist_first(context):
            return {"kept": "yes"}

        @failing.step(name="fail-second")
        def fail_second(context):
            raise RuntimeError("expected failure")

        with pytest.raises(WorkflowExecutionError):
            runtime.execute(failing, run_id="sanity-failed")
        failed_result = runtime.get_run("sanity-failed")
        assert failed_result is not None
        assert failed_result.state["kept"] == "yes"
        assert failed_result.status is WorkflowStatus.FAILED


def test_event_storage_failure_is_visible_and_stops_execution() -> None:
    store = SQLiteStore(":memory:")
    runtime = ReplayRuntime(store)
    workflow = Workflow("storage-error")
    called = False

    @workflow.step(name="work")
    def work(context):
        nonlocal called
        called = True
        return {"ok": True}

    original_append = store.append_event

    def fail_step_start(event):
        if event.event_type == "step.started":
            raise StorageError("disk unavailable")
        original_append(event)

    store.append_event = fail_step_start
    with pytest.raises(WorkflowPersistenceError):
        runtime.execute(workflow, run_id="storage-failure")
    assert not called
    store.append_event = original_append
    runtime.close()
    store.close()
