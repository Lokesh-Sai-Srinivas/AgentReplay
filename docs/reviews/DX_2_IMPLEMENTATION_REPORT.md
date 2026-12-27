# DX-2 Implementation Report — Guided Tutorials

## Files created or modified

- `docs/README.md` — documentation landing page linking only to existing docs and tutorials.
- `examples/tutorials/checkpoint_restore.py` — checkpoint discovery, compatibility inspection, validation, and isolated restoration.
- `examples/tutorials/interrupted_recovery.py` — explicitly authorized recovery from controlled persisted interrupted-run history.
- `examples/tutorials/side_effect_safety.py` — fake local operation records, unknown outcome, caller verification, approval, and blocked replay.
- `examples/tutorials/tutorial_support.py` — tiny helper that seeds consistent local interrupted-run history for the two recovery-focused tutorials.
- `tests/integration/test_tutorial_examples.py` — subprocess smoke tests that run each tutorial twice in separate temporary working directories.
- `docs/reviews/DX_2_IMPLEMENTATION_REPORT.md` — this report.

No runtime implementation, public API, dependency, packaging metadata, or library freeze report was modified.

## Tutorials and how to run them

From the repository root, run:

```powershell
python examples/tutorials/checkpoint_restore.py
python examples/tutorials/interrupted_recovery.py
python examples/tutorials/side_effect_safety.py
```

Every script creates a temporary directory and SQLite database, then removes them when it exits. The two recovery tutorials seed durable records to represent an interrupted process; they do not terminate a process or perform external operations.

- **Checkpoint and restoration:** executes a two-step local workflow, creates a checkpoint after step one, lists and retrieves it with workflow compatibility validation, then calls `restore_checkpoint()`. It checks restored state and validation fields. Comments distinguish checkpoint discovery/compatibility checks from restoration’s run, event-boundary, and state-integrity validation. Restoration returns a snapshot and does not resume execution.
- **Interrupted-run recovery:** seeds a completed `prepare` step and a running workflow with `finish` unstarted, creates a checkpoint, inspects status/eligible steps/decisions/blockers, and calls `execute_recovery()` with an explicit `RecoveryAuthorization`. It explains that authorization is caller-supplied audit data and the host enforces policy. It also states that the host must hold exclusive application-level access to the run and side-effect ledger.
- **Side-effect safety:** uses only local ledger records and an in-memory invocation counter. An unknown operation blocks recovery; a caller-supplied confirmed-success verification also blocks invocation of the associated uncompleted step. A separate approval-required operation shows that approval and external outcome verification are distinct records. The tutorial does not contact or independently verify an external service and does not claim exactly-once execution.

Expected behaviors include the restored checkpoint state, a recovery result that executes only `finish`, and printed blockers for uncertain/successful side-effect states. Exact temporary IDs and paths vary per run.

## Verification results

Executed after the tutorial and test changes:

- `\.venv\Scripts\python.exe -m pytest -q` — exit 0; **141 passed in 5.33s**. The new parametrized smoke test launches each of the three tutorial scripts twice in isolated temporary working directories, without network access.
- `\.venv\Scripts\ruff.exe check .` — exit 0; **All checks passed!**
- `\.venv\Scripts\ruff.exe format --check .` — exit 0; **62 files already formatted**.
- `\.venv\Scripts\python.exe -m compileall -q src tests examples` — exit 0; no errors.

The repeated subprocess runs exercise each tutorial independently and verify expected output. The side-effect tutorial asserts recovery is blocked for unknown and confirmed-success outcomes and that the `publish` invocation counter remains unchanged.

## Remaining limitations

- Interrupted runs are represented by controlled persisted history rather than a process-level crash. This avoids flaky crash tests and makes the tutorial deterministic; it does not claim to test operating-system crash behavior.
- Side-effect verification and approval are caller-supplied assertions. The examples use local fake outcomes and do not establish external facts.
- Recovery remains opt-in, subject to the existing safety checks and host-enforced exclusive-access precondition. The tutorials do not add recovery coordination or automatic resume.

DX-2 is complete. DX-3, sandbox development, and benchmarking were not started.
