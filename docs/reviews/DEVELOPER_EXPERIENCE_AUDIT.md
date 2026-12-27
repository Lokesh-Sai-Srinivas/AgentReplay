# AgentReplay Developer Experience Audit

## Executive summary

AgentReplay has a sound frozen foundation for a small synchronous Python library: installation metadata is explicit, the package uses a conventional `src/` layout, the README contains a runnable first workflow, public symbols are gathered at the package root, and the architecture documents explain important safety boundaries. The freeze report records successful Hatchling builds, a non-editable install and external-directory import, and passing quality checks.

The main DX weakness is that the docs describe a broad and safety-sensitive API without a matching set of task-oriented tutorials. A new user can run one simple workflow quickly, but has to move into architecture prose and source to learn checkpoints, policy decisions, recovery execution, approval, and persistence. A few documentation and discoverability inconsistencies add avoidable friction. No critical or high-severity user-facing defect was identified in this read-only review.

Severity here measures developer friction and likely impact, not runtime safety. Recommendations are distinguished from defects.

## Findings

### Critical

None found in the reviewed materials.

### High

None found in the reviewed materials. The freeze report records a successful package build and install, external-directory import, and full test and lint checks at `docs/reviews/LIBRARY_FREEZE_READINESS.md:32-68`. This audit did not rerun those checks.

### Medium

#### M1 — No task-oriented checkpoint/recovery tutorial

**Evidence:** `README.md:13-42` shows only ordinary two-step execution and inspection. `examples/explicit_workflow.py:1-30` adds a third step but remains an ordinary execution example. Checkpoint, recovery, and side-effect behavior are explained in `docs/architecture/api.md:28-79` and `docs/architecture/recovery-safety.md:1-21`, but there is no runnable example in `examples/` for those workflows.

**Friction and impact:** A developer looking to use the library’s defining checkpoint/recovery behavior must assemble several APIs and safety rules from reference prose. They may not know the required order of inspection, restoration, authorization, approval, and recovery execution, or which records are caller assertions.

**Recommendation:** Add short, independently runnable tutorials for (1) checkpoint plus restore, (2) interrupted-run inspection and explicitly authorized recovery, and (3) a side-effect outcome that requires verification or approval. Show outputs and annotate expected blockers. Keep examples conservative and do not imply automatic resume or external verification.

#### M2 — API prose gives an inaccurate execution default

**Evidence:** `docs/architecture/api.md:20` describes `execute(workflow, inputs={}, run_id=None)`. The implementation signature in `src/agentreplay/runtime/engine.py:94-101` uses `inputs: Mapping[str, object] | None = None`. The default behavior is effectively empty inputs, but the displayed signature is not the actual signature and uses a mutable literal.

**Friction and impact:** Readers comparing documentation to IDE signatures see an apparent API mismatch and may copy the mutable default form into their own code.

**Recommendation:** Document the actual typed signature (or a concise signature with `inputs=None`) and state that omitted inputs mean an empty object. Add a docs example or lightweight assertion that keeps the documented signature aligned.

#### M3 — Public JSON typing contract is less discoverable than the runtime API

**Evidence:** `src/agentreplay/__init__.py:49-75` exports the runtime and model contracts but not `JsonObject`/`JsonValue`. The sole example imports `JsonObject` through `agentreplay.types` at `examples/explicit_workflow.py:3-4`, while the README quickstart leaves step functions unannotated at `README.md:21-28`. `Workflow` itself publishes `StepFunction = Callable[[ExecutionContext], JsonObject]` in `src/agentreplay/runtime/workflow.py:12`.

**Friction and impact:** Developers seeking annotations and IDE help must discover a lower-level module path. The `types` module can look implementation-oriented, and the README does not demonstrate the typed workflow style already used by the example.

**Recommendation:** Decide and document whether JSON aliases are supported public API. If they are, expose them deliberately in a future API change; if not, provide a documented annotation pattern using standard Python types or a stable public typing module. Update quickstart/example typing consistently. This audit does not recommend changing exports during the audit itself.

#### M4 — Local development commands do not reproduce the release checks

**Evidence:** `README.md:65-70` lists pytest, Ruff lint, and Ruff format only. The freeze report records `compileall` as an additional check at `docs/reviews/LIBRARY_FREEZE_READINESS.md:64-69`. `pyproject.toml:20-28` configures pytest and Ruff but no CI, static type checker, docs builder, or task runner was found in the reviewed repository inventory.

**Friction and impact:** A contributor following the README can pass the listed checks while missing the compile check used for the freeze gate. The repository also offers no automated pull-request signal or declared static typing/docs validation workflow.

**Recommendation:** Document one canonical local check sequence and decide separately whether CI, static typing, or generated API docs are warranted. Add a minimal CI workflow only in a later implementation batch, and use the same commands as the documented local workflow.

### Low

#### L1 — Quickstart does not show expected output or make run identity obvious

**Evidence:** `README.md:31-37` executes with a fixed `run_id` and prints status/result, but does not show representative output or explain that the SQLite file is created in the current working directory. The separate script at `examples/explicit_workflow.py:24-30` omits a run ID, so its generated ID differs from the README example.

**Friction and impact:** A first-time user cannot tell at a glance what successful execution looks like or where persisted data will appear. The examples vary in whether the ID is stable.

**Recommendation:** Show a short sample output and state the database path behavior. Explain that omitting `run_id` generates an ID, while a supplied ID is useful when an application needs to retain a reference.

#### L2 — No dedicated troubleshooting or concept map

**Evidence:** The documentation inventory includes architecture, API design, policy, recovery safety, storage, decisions, and review reports, but no tutorial index or troubleshooting page. `README.md:73` links to four architecture documents without describing which question each answers.

**Friction and impact:** Users must infer where to look for common errors such as JSON validation failures, output collisions, stale plans, incompatible checkpoints, or SQLite persistence errors.

**Recommendation:** Add a small docs index and troubleshooting guide mapping common exception types to likely causes and next inspection steps. Keep safety limits visible and avoid encouraging bypasses.

#### L3 — Development and release workflow lacks contribution/versioning guidance

**Evidence:** The README has a short development command block at `README.md:65-73`; `pyproject.toml:6-18` sets a static version and package target, but no contribution guide or release checklist is present in the reviewed file inventory.

**Friction and impact:** A contributor does not have one place to learn the expected test set, changelog/version policy, or how to build and inspect a wheel. This is a process gap, not a packaging defect; the freeze report records successful build/install checks.

**Recommendation:** Add a concise contribution/release guide in a later batch describing supported Python, editable install, checks, wheel build, version bump, and review-report expectations.

## Area-by-area assessment

| Area | Assessment | Evidence |
| --- | --- | --- |
| Installation/setup | Good metadata and conventional build; README gives install and editable-dev commands. It could explain isolated environments and the build backend more directly. | `pyproject.toml:1-18`, `README.md:5-11`; freeze evidence `LIBRARY_FREEZE_READINESS.md:32-53` |
| First use | A compact, readable quickstart exists and is plausibly copy-paste runnable after installation. Expected output and database location are not shown. | `README.md:13-42` |
| API usability | Root exports make core runtime APIs discoverable. The API is feature-rich and synchronous; detailed signatures and side-effect lifecycle take effort to learn. JSON aliases are not root exports. | `src/agentreplay/__init__.py:49-126`, `src/agentreplay/runtime/engine.py`, `src/agentreplay/types.py` |
| Errors | Exception hierarchy has a common `AgentReplayError`, and specialized errors expose useful fields in several cases. No user-facing troubleshooting map exists. | `src/agentreplay/exceptions.py:4-100`, `docs/architecture/api.md:43-48` |
| Documentation | Architecture coverage is unusually strong for a small library, including concurrency, fingerprint, policy, and side-effect caveats. Tutorials and a landing/index page are missing, and one signature is inaccurate. | `docs/architecture/*.md`, `docs/architecture/api.md:20` |
| Examples | One clear synchronous workflow demonstrates context typing and SQLite use. No end-to-end checkpoint/recovery/approval example exists. | `examples/explicit_workflow.py:1-30` |
| Test/tooling | Pytest and Ruff are configured; tests are separated into unit and integration directories. No configured type checker, documentation builder, or CI workflow was found. | `pyproject.toml:20-28`, `tests/unit/`, `tests/integration/` |
| Maintainability | The narrow dependency set and explicit protocol/storage/runtime separation are easy to understand. An additional static type check could help protect the heavily typed public surface, subject to a later tool choice. | `pyproject.toml:12-15`, `src/agentreplay/storage/protocol.py`, `src/agentreplay/runtime/` |

## Prioritized implementation roadmap

### Batch DX-1 — Correct and sharpen the first-use path

**Scope:** Fix the documented `execute()` signature/default; add expected quickstart output and clarify database location/generated run ID; make README example annotations consistent with the supported public typing story.

**Acceptance criteria:**

- Every displayed signature agrees with the implementation or is explicitly marked illustrative.
- Fresh-environment quickstart commands work on supported Python versions.
- README shows representative output and identifies the SQLite file location.
- The example can be copied into a file and run from the documented directory.
- No runtime behavior, dependency, or safety contract changes.

**Regression protection:** Run the existing full test suite and compileall; execute the README and example snippets as smoke checks; keep ordinary execution and JSON-validation tests unchanged.

### Batch DX-2 — Add guided checkpoint and conservative recovery tutorials

**Scope:** Add a docs index plus small runnable checkpoint/restore and recovery examples. Include side-effect verification/approval in a dedicated example or tutorial section.

**Acceptance criteria:**

- A reader can follow a documented sequence from workflow definition through checkpoint creation/restoration or recovery inspection/execution.
- Examples state which calls persist data and which only inspect it.
- Examples explain `RecoveryAuthorization` is caller-supplied audit data and identify host authorization responsibility.
- Uncertain and successful side effects remain blocked as required; no example suggests blind replay, automatic resume, or exactly-once execution.
- Example files execute in isolated temporary databases and leave no unsafe external operation assumptions.

**Regression protection:** Add example smoke tests; retain H1 tests for completed/verified side effects and tests for uncertain outcomes, approval, stale plans, checkpoint compatibility, and restoration.

### Batch DX-3 — Contributor workflow and CI parity

**Scope:** Add contribution and release instructions, a canonical check command sequence, and minimal CI matching it. Consider static type checking and documentation build validation as explicit decisions, not automatic dependencies.

**Acceptance criteria:**

- One documented command sequence covers pytest, Ruff lint, Ruff format, compileall, and package build/install verification.
- CI runs the same essential checks on supported Python versions and reports failures clearly.
- Contribution instructions explain editable installation and where tests/examples/docs belong.
- Version/release steps are documented; no dependency or packaging change is made without separate approval/review.

**Regression protection:** CI must include H1–M4-focused tests and the existing full suite; build a wheel and verify metadata/import from outside the repository.

## Regression risks for future DX work

- Documentation simplification could accidentally overstate automatic recovery or side-effect safety. Preserve explicit authorization, exclusive-access preconditions, uncertain-outcome blocks, and the lack of exactly-once guarantees.
- New recovery examples can accidentally repeat an operation whose outcome is uncertain. Use fake/local operations and assert blocked invocation counts.
- Exporting JSON aliases or other types would be a public API change; treat it as a versioned compatibility decision.
- CI additions can mask environment-only failures if they do not test both isolated package installation and source-tree tests. Keep wheel/import checks separate from pytest.
- Copy-paste snippets should not use a fixed run ID against a reused persistent database unless the expected `RunAlreadyExistsError` is explained.

## Audit conclusion

The frozen core is understandable and well-documented at the architecture level, but the new-user journey is incomplete for checkpoint/recovery use cases. Highest priority is to correct the signature discrepancy and make first-use output/installation behavior explicit, followed by guided safety-preserving tutorials. CI/contribution workflow is a maintainability improvement rather than a blocker or current correctness defect.

No implementation, public API, dependency, packaging, or safety change was made during this audit.
