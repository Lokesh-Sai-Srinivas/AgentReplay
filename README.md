# AgentReplay

AgentReplay is a framework-independent Python library for explicit-step workflow execution, persistent run history, checkpointing contracts, and safe recovery design. The runtime can inspect recovery plans and execute remaining steps only through an explicit caller-authorized API. It does not claim exactly-once execution or automatically resume runs.

## Install

```powershell
python -m pip install agentreplaykit
```

The distribution on PyPI is named `agentreplaykit`; the Python import package remains `agentreplay`.

Python 3.11+ is required. For development, install `python -m pip install -e ".[dev]"`.
To try the quickstart from a file, save it as `quickstart.py` and run
`python quickstart.py` from the directory where you want `agentreplay.db` created.
Relative SQLite paths are resolved from the process's current working directory.

## Explicit-step workflow

```python
from agentreplay import ExecutionContext, ReplayRuntime, Workflow

workflow = Workflow("research_workflow", version="1")


@workflow.step(name="collect_documents")
def collect_documents(context: ExecutionContext) -> dict[str, list[str]]:
    return {"documents": [f"source for {context['topic']}"]}


@workflow.step(name="summarize")
def summarize(context: ExecutionContext) -> dict[str, str]:
    return {"summary": "; ".join(context["documents"])}


with ReplayRuntime(storage="agentreplay.db") as runtime:
    run = runtime.execute(
        workflow,
        inputs={"topic": "AI agent reliability"},
    )
    print(f"{run.status.value}: {run.state['summary']}")
```

Expected output (the exact summary is stable):

```text
completed: source for AI agent reliability
```

Because no `run_id` is passed, each execution receives a generated ID and can be
run repeatedly against the same database without a run-ID collision. Pass a
caller-supplied ID only when your application needs to refer to a specific run;
IDs must be unique in that database. The database file is created at
`agentreplay.db` relative to the working directory from which Python was
started, not automatically beside the installed package.

Steps run in declaration order and accept one `ExecutionContext`. Inputs and outputs must be JSON objects. A step output may add new keys to accumulated state; it cannot overwrite an input or an earlier output. Context access supports `context.get("key")`, `context["key"]`, and read-only metadata such as `context.run_id`, `context.current_step`, `context.workflow_inputs`, and `context.outputs`.

`runtime.get_run(run_id)` reconstructs persisted state and event history for inspection after a runtime is reopened. It does not resume execution.

## Execution lifecycle

Each run is created with a `run.created` event, transitions to running with `run.started`, records each `step.started` and `step.completed`, then records `run.completed`. Step outputs are stored in completion event payloads. A step exception records `step.failed` and `run.failed`, preserves prior outputs, and raises `WorkflowExecutionError` with the original exception as its cause. Failed steps are not retried.

If event persistence fails, the runtime raises `WorkflowPersistenceError` and does not execute the step or subsequent steps whose start/completion event could not be recorded. A storage outage may leave the run in its last successfully persisted status; inspect its event history before taking action.

## Current capabilities and limitations

- Synchronous sequential execution with explicit unique step names.
- SQLite-backed runs and append-only event history with per-run sequence numbers.
- Validated JSON inputs/outputs and protected accumulated state.
- Run and read-only recovery inspection after runtime reinitialization.
- Explicit durable checkpoints and caller-triggered fixed, replay-cost, and risk-aware policy decisions.
- Typed recovery plans that report compatible checkpoints, interrupted steps, blockers, and conservative next-step eligibility.
- Explicit caller-authorized recovery execution from a validated checkpoint, with step limits and durable audit events.
- Explicit side-effect records with transactional lifecycle transitions and caller-supplied external verification evidence.
- No automatic workflow resume, retries, side-effect execution or replay, async execution, LLM integrations, adapters, sandbox, or benchmark system.
- Recovery requires exclusive application-level access to the run and side-effect ledger. The host must prevent concurrent writers and recovery executors; SQLite writes are transactional individually, not as one recovery sequence.
- `RecoveryAuthorization` is caller-supplied audit data, not authentication or access control. The host application enforces authorization policy.
- SQLiteStore uses a synchronous thread-confined connection; it is not distributed coordination.

## Documentation and contribution

Browse the [documentation index](docs/README.md), [architecture](docs/architecture/overview.md), [API design](docs/architecture/api.md), [storage](docs/architecture/storage.md), and [recovery safety](docs/architecture/recovery-safety.md). The runnable example is [examples/explicit_workflow.py](examples/explicit_workflow.py).

For editable setup, focused/full tests, Ruff and compile checks, isolated wheel verification, and the release checklist, see [CONTRIBUTING.md](CONTRIBUTING.md).
