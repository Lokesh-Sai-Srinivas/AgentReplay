# Architecture overview

## Current boundary

The synchronous runtime executes declared steps and records workflow lifecycle events. `runtime.Workflow` defines stable workflow and step names; `runtime.ReplayRuntime` executes each step in order; `ExecutionContext` provides copied state snapshots; `RunResult` and `get_run` expose inspection. Phase 3A adds durable checkpoint records and Phase 3B adds explicit adaptive policy evaluation. Phase 4A adds read-only recovery inspection; Phase 4B adds validated checkpoint state restoration; Phase 4C adds explicit side-effect lifecycle records; Phase 4D adds caller-authorized recovery execution. Recovery execution is never automatic and remains blocked by uncertain operations or malformed history.

Records carry workflow version and provenance where applicable. Timestamps must be timezone-aware. IDs supplied by callers remain stable; generated event/checkpoint/operation/decision IDs use UUIDs. Event sequence numbers are contiguous per run through the store API, with SQLite uniqueness constraints rejecting duplicate sequence values. This does not coordinate concurrent recovery callers.

## Risks and constraints

- A Python function decorator cannot infer safe restart points, durable local variables, or side effects. Future execution should require explicit named steps and JSON-compatible step inputs/outputs.
- A crash between an external action and persistence can leave the outcome unknown. The state must be verified or explicitly approved; it cannot be blindly repeated.
- JSON persistence excludes arbitrary Python instances, bytes, sets, and non-finite numbers. Applications must convert values to a stable JSON representation.
- SQLite writes are transactional per public operation, but an application-level sequence of several calls is not atomic unless a future transaction API is added.
- A failure to write an event stops execution. The run can remain in its last recorded status if storage is unavailable while recording failure; inspect durable events before any manual action.
- SQLiteStore owns one synchronous connection and is thread-confined. Recovery execution requires exclusive application-level access to the affected run and side-effect ledger. Competing writers and recovery executors are unsupported; the host application must prevent concurrent modifications. Per-write SQLite transactions do not make the full recovery sequence atomic. Retention, encryption, and backup policies are not addressed here.
- The checkpoint fingerprint covers workflow ID, name, declared version, and ordered step names. It does not hash function bodies, closures, dependencies, or external configuration. Authors must bump the declared version whenever behavior or relevant configuration changes.
- Checkpoints are persisted snapshots, not proof of external side-effect completion. The API supports read-only inspection, explicit state restoration, and explicit caller-authorized execution of eligible remaining steps. None happens automatically; no retries or exactly-once guarantee are provided.
- `RecoveryAuthorization` records caller-provided identity and reason. AgentReplay does not authenticate the caller or determine whether administrator approval occurred; the host application enforces its access policy.
- An unmatched step start has an uncertain outcome. The recovery inspector blocks that step and does not infer that an external operation failed. The current workflow model has no validated idempotency contract, so no step is assumed safe to repeat.
- Recovery execution requires a fresh plan and explicit caller authorization. It executes only listed remaining workflow steps; it does not execute tracked external side effects or retry an interrupted step.

## Comparison (scope only)

This is a high-level comparison of documented product scope, not a benchmark or feature-by-feature audit.

| Project | Documented focus | AgentReplay Phase 1 relationship |
|---|---|---|
| LangGraph | Graph workflow state persistence, thread-scoped checkpoints, stores, and recovery features. | Shares checkpoint/state vocabulary. AgentReplay has no graph runtime or automatic resume path; it has explicit sequential recovery execution. |
| Temporal | Durable workflow execution with event history and replay on a service/worker platform. | Shares durable history concerns. AgentReplay is a local library without a service or distributed durable executor. |
| OpenAI Agents SDK | Agent construction, execution, and built-in tracing/observability. | Events/provenance can complement execution tracing; AgentReplay has no model or SDK integration. |
| OpenHands SDK | SDK for building software agents, with agent components, tools, workspaces, and runtime integration. | AgentReplay has no agent construction, sandbox, or runtime orchestration. |
| AgentRewind | The paper describes recovering long-horizon agents by aligning agent-context checkpoints with controlled-environment state. “AgentRewind” also names unrelated projects, so the comparison is to the paper linked below. | AgentReplay currently stores workflow records/checkpoints only; no environment snapshotting or rewind runtime exists. |
| agrepl | The public repository describes a Go CLI for recording and replaying agent interactions, with file-based JSON traces. Claims in its PRD are project claims, not independently verified results. | AgentReplay currently has no transport interception, deterministic replay, or CLI. Its focus is explicit checkpoint/recovery contracts. |

Documented facts above are linked in the source notes: [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence), [Temporal workflow execution](https://docs.temporal.io/workflow-execution), [OpenAI Agents SDK tracing](https://openai.github.io/openai-agents-python/tracing/), [OpenHands SDK repository](https://github.com/OpenHands/software-agent-sdk), [AgentRewind paper](https://arxiv.org/abs/2608.14380), and [agrepl project repository](https://github.com/Taiwrash/agrepl). No superiority or novelty claim is made; project descriptions may change and have not been exhaustively audited.

## Future work boundary

Distributed recovery coordination, automatic workflow replay, asynchronous execution, integrations, sandboxing, benchmarking, and automatic probability estimation are not implemented. They require separate design and reliability work. Current checkpoint policies are deterministic caller-configured heuristics, not evidence of optimality.
