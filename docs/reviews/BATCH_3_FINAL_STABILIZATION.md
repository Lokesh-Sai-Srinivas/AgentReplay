# Batch 3 final stabilization

## Findings resolved

- **M5 — Recovery concurrency contract:** Documented that recovery requires exclusive application-level access to the affected run and side-effect ledger for the complete invocation. Competing writers and recovery executors are unsupported. SQLite write transactions and event sequence uniqueness apply at individual operation boundaries and do not make recovery atomic or provide cross-process coordination. Added the contract to runtime and storage docstrings. Existing SQLite sequence-gap/conflict coverage remains in `tests/integration/test_sqlite.py`.
- **M6 — Workflow compatibility:** Documented the exact fingerprint inputs: canonical JSON containing workflow ID, workflow name, declared version, and ordered step names. Function bodies, closures, dependencies, and external configuration are not fingerprinted. Workflow authors must bump the declared version when relevant behavior/configuration changes. Added a test showing distinct step implementations with the same declared definition produce the same fingerprint. No caller digest was added because it would expand the API without an existing definition/configuration contract.
- **L1 — Architecture documentation:** Reconciled policy names and behavior, the risk-aware `>=` boundary, explicit inspection/restoration/recovery execution, approval versus externally verified outcomes, operation ID attempt semantics, fingerprint limits, SQLite transaction/concurrency boundaries, and current capabilities versus future work.
- **L2 — Authorization:** Documented `RecoveryAuthorization` as caller-supplied audit data, not authentication, proof of administrator approval, or side-effect safety. Added a test confirming the supplied identity is recorded as-is. The hosting application remains responsible for enforcing its policy.
- **L3 — Storage API:** Documented that `ReplayStore` is a low-level persistence interface; direct mutation calls can bypass runtime lifecycle validation and place consistency responsibility on their callers.

## Reliability tests

Added deterministic SQLite-trigger fault injection for failures while recording recovery authorization, recovery execution start, step start, step failure, and terminal run completion. The tests verify whether step functions ran and inspect the durable history left at each boundary. Added v1 migration rollback coverage for malformed legacy checkpoint data and a reopen check after successful migration. Added a fingerprint limitation test and a caller-supplied authorization assertion test. Existing stale-plan, duplicate recovery invocation, H1 side-effect blockers, malformed-history, and event-sequence conflict tests remain in the suite.

## Files changed

- `src/agentreplay/checkpoint/compatibility.py`
- `src/agentreplay/runtime/engine.py`
- `src/agentreplay/storage/protocol.py`
- `src/agentreplay/storage/sqlite.py`
- `tests/integration/test_checkpoint.py`
- `tests/integration/test_recovery_execution.py`
- `README.md`
- `docs/architecture/api.md`
- `docs/architecture/checkpoint-policy.md`
- `docs/architecture/overview.md`
- `docs/architecture/recovery-safety.md`
- `docs/architecture/storage.md`
- `docs/reviews/BATCH_3_FINAL_STABILIZATION.md`

There are no public API changes.

## Verification results

- `\.venv\Scripts\python.exe -m pytest -q` — **passed, 138 tests**.
- `\.venv\Scripts\ruff.exe check .` — **passed**.
- `\.venv\Scripts\ruff.exe format --check .` — **passed, 52 files already formatted**.
- `\.venv\Scripts\python.exe -m compileall -q src tests` — **passed**.
- `\.venv\Scripts\python.exe -m pip install -e .` — **not completed**. The isolated build attempted to fetch `hatchling>=1.26` from PyPI, but DNS/network access was unavailable.
- `\.venv\Scripts\python.exe -m pip install -e . --no-build-isolation` — **not completed** because `hatchling` is not installed in the environment.
- Import check — **passed**: `import agentreplay` resolved to this workspace's `src/agentreplay/__init__.py`; `ReplayRuntime` was importable. `pip show` reports an existing editable `agentreplay 0.1.0` installation pointing at this repository. This verifies the existing import, not a fresh install.

## Remaining limitations and deferred work

- Recovery concurrency is not coordinated by AgentReplay. The host must ensure exclusive access; no lock, lease, or cross-process mechanism was added.
- A fingerprint cannot detect implementation/configuration changes unless authors update the declared workflow version. Automatic source hashing and a new caller-supplied digest contract were deferred.
- Authorization values are not authenticated. Side-effect approval and verification are caller assertions and do not independently establish external facts.
- A clean package installation could not be tested in this environment because the build backend dependency is unavailable and network access failed. Re-run installation in an environment with the declared build dependency available.

## Verdict

**Ready after specific remaining fixes:** the implementation and repository checks pass, but verify a fresh package installation in an environment with `hatchling` available before declaring a library freeze. No audit finding was silently waived; concurrency coordination and automatic fingerprinting remain explicit scope limitations rather than implemented guarantees.
