# AgentReplay documentation

Start with the [README quickstart](../README.md) for installation and ordinary workflow execution.

## Guides

- [Checkpoint and restoration tutorial](../examples/tutorials/checkpoint_restore.py)
- [Interrupted-run recovery tutorial](../examples/tutorials/interrupted_recovery.py)
- [Side-effect safety tutorial](../examples/tutorials/side_effect_safety.py)

Run each tutorial from the repository root with `python examples/tutorials/<name>.py`. Each creates and removes its own temporary SQLite database.

## Reference and architecture

- [Runtime API reference](architecture/api.md)
- [Architecture overview](architecture/overview.md)
- [Checkpoint policy design](architecture/checkpoint-policy.md)
- [Recovery and side-effect safety](architecture/recovery-safety.md)
- [Storage design](architecture/storage.md)
- [Runnable basic workflow](../examples/explicit_workflow.py)

There is no separate troubleshooting guide yet. For current failure and persistence behavior, see the [API failures section](architecture/api.md#failures), [recovery safety](architecture/recovery-safety.md), and [storage design](architecture/storage.md).
