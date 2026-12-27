# Checkpoint policy design

`CheckpointPolicy.decide(context)` is a deterministic decision contract. A decision contains a recommendation, policy name, reason, the configured or estimated costs, and the completed-step position. Evaluating a policy does not persist a checkpoint. `ReplayRuntime.checkpoint_if_recommended()` evaluates at a completed-step boundary and persists only when recommended; repeated checkpointing at the same run boundary is deduplicated.

The public policies are `NoCheckpointPolicy`, `FixedCheckpointPolicy` (every configured number of completed steps), `PeriodicCheckpointPolicy` (compatibility policy counting events), `ReplayCostCheckpointPolicy`, and `RiskAwareCheckpointPolicy`. Replay-cost policies sum configured per-step estimates since the latest checkpoint. Missing estimates use the explicitly configured `missing_step_cost` (zero by default), and the decision explanation identifies when that fallback was used.

The risk-aware policy uses the configurable heuristic:

`failure_probability × expected_replay_cost >= checkpoint_cost`

Equality recommends a checkpoint. Both cost terms must share units, and the probability must refer to a defined interval. This heuristic is not proven optimal and is not empirically established as superior. It omits correlated failures, checkpoint failure, persistence latency variance, state size, non-reusable operations, and side-effect value. AgentReplay does not estimate probability; the caller supplies it.

Policy decisions are recommendations, not safety proofs. In particular, a recommendation does not establish that replaying an operation is safe. Recovery inspection and execution apply separate history and side-effect safety checks. Execution does not automatically evaluate a policy or create checkpoints.
