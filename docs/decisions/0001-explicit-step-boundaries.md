# ADR 0001: Require explicit step boundaries

- Status: Accepted; implemented in Phase 2
- Context: Arbitrary function locals and effects cannot be reconstructed from a decorator after process loss.
- Decision: Execution uses explicit, named steps with workflow version and JSON inputs/outputs. The proposed whole-function decorator is deferred.
- Consequences: `ReplayRuntime` executes and records explicit steps. Persisted runs can be inspected, but there is no automatic resume.
