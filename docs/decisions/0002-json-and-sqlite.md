# ADR 0002: JSON records and SQLite first

- Status: Accepted
- Context: The first installable foundation needs local persistence with low operational complexity and safe reconstruction.
- Decision: Use SQLite and JSON-compatible Pydantic records; never pickle. Version the schema with SQLite `user_version`.
- Consequences: Arbitrary objects require caller-defined conversion. Single-connection ownership is synchronous and thread-confined. Distributed coordination is outside scope.
