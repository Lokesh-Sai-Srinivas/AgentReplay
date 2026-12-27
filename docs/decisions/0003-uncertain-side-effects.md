# ADR 0003: Block uncertain side-effect replay

- Status: Accepted
- Context: A process can fail after an external operation succeeds but before success is persisted.
- Decision: Represent unknown outcomes explicitly; do not repeat them without verification or explicit approval.
- Consequences: Recovery can pause for operator/application action. The library makes no exactly-once claim.
