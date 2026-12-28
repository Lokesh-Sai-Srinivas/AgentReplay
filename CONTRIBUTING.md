# Contributing to AgentReplay

Thanks for helping improve AgentReplay. Keep changes focused and preserve the synchronous, framework-independent design and the recovery safety contracts described in [recovery safety](docs/architecture/recovery-safety.md).

## Prerequisites and environment

AgentReplay supports Python 3.11 and newer. The project CI currently checks Python 3.11, 3.12, and 3.13. A Git checkout and pip are required. The build backend is `hatchling>=1.26`, declared in `pyproject.toml`; isolated wheel builds resolve it through pip.

Create a virtual environment from the repository root.

### Windows PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

Use `py -3.11` or `py -3.13` to create an environment for another supported version.

### Unix-like shells

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
```

Use the corresponding `python3.11` or `python3.13` executable when checking those versions. Editable installation is for development; the isolated wheel check below verifies the built distribution separately.

## Repository layout

- `src/agentreplay/` — library implementation. Runtime and public API changes require explicit compatibility and safety review.
- `tests/unit/` — focused model, policy, JSON, and safety tests.
- `tests/integration/` — runtime, SQLite, checkpoint, recovery, and tutorial tests.
- `examples/` — runnable user examples; `examples/tutorials/` contains guided checkpoint and recovery examples.
- `docs/architecture/` — API and architecture contracts.
- `docs/reviews/` — audit and implementation reports.

Add a focused unit test for isolated behavior, and an integration test when behavior crosses runtime, storage, or recovery boundaries. Keep tests deterministic, local, and independent of network services. Tutorial subprocess tests should use temporary directories/databases and assert safety outcomes where relevant.

## Tests and style

Run one focused test while iterating, for example:

```powershell
python -m pytest -q tests/integration/test_recovery_execution.py
```

Then run the canonical full verification sequence below. Ruff is configured in `pyproject.toml`; use `ruff check .` and `ruff format --check .`. Do not commit generated databases, build output, caches, or virtual environments.

When adding or updating an example:

- Make it runnable from the repository root using only declared dependencies.
- Use temporary SQLite storage where persistence is demonstrated; avoid colliding fixed run IDs.
- State expected output and any working-directory assumptions.
- Keep operations fake/local unless an integration is explicitly part of the task.
- Never suggest that recovery is automatic, that uncertain side effects can be blindly repeated, or that caller-supplied approval/verification is authenticated by AgentReplay.
- Preserve the exclusive application-level access requirement during recovery and do not imply exactly-once behavior.

## Canonical local verification

The commands below mirror CI. Run them from the repository root after installing `.[dev]`.

### PowerShell: tests, lint, format, compile, isolated wheel, and import

```powershell
python -m pytest -q
ruff check .
ruff format --check .
python -m compileall -q src tests examples

$wheelDir = Join-Path $env:TEMP ("agentreplay-wheel-" + [guid]::NewGuid().ToString("N"))
$checkDir = Join-Path $env:TEMP ("agentreplay-import-" + [guid]::NewGuid().ToString("N"))
$wheelEnv = Join-Path $env:TEMP ("agentreplay-wheel-env-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $wheelDir, $checkDir | Out-Null
python -m pip wheel . --no-deps --no-cache-dir --wheel-dir $wheelDir
$wheel = Get-ChildItem $wheelDir -Filter "agentreplaykit-*.whl" | Select-Object -First 1
if (-not $wheel) { throw "No AgentReplay wheel was built" }
python -m venv $wheelEnv
$wheelPython = Join-Path $wheelEnv "Scripts\python.exe"
& $wheelPython -m pip install $wheel.FullName
Push-Location $checkDir
try {
    & $wheelPython -c "import agentreplay, importlib.metadata as m, pathlib, sys; root=pathlib.Path(sys.argv[1]).resolve(); origin=pathlib.Path(agentreplay.__file__).resolve(); assert not origin.is_relative_to(root), origin; assert m.version('agentreplaykit') == agentreplay.__version__; missing=[name for name in agentreplay.__all__ if not hasattr(agentreplay, name)]; assert not missing, missing; print('version:', agentreplay.__version__); print('import:', origin); print('public exports:', len(agentreplay.__all__)); print('dependencies:', m.requires('agentreplaykit'))" (Get-Location).Path
} finally {
    Pop-Location
}
```

The wheel install uses a new virtual environment and an external working directory. It therefore does not rely on the editable project install used for tests.

### Unix-like shells: tests, lint, format, compile, isolated wheel, and import

```sh
python -m pytest -q
ruff check .
ruff format --check .
python -m compileall -q src tests examples

wheel_dir="$(mktemp -d)"
check_dir="$(mktemp -d)"
wheel_env="$(mktemp -d)"
python -m pip wheel . --no-deps --no-cache-dir --wheel-dir "$wheel_dir"
wheel="$(find "$wheel_dir" -maxdepth 1 -name 'agentreplaykit-*.whl' -print -quit)"
test -n "$wheel"
python -m venv "$wheel_env"
"$wheel_env/bin/python" -m pip install "$wheel"
(
  cd "$check_dir"
  "$wheel_env/bin/python" -c 'import agentreplay, importlib.metadata as m, pathlib, sys; root=pathlib.Path(sys.argv[1]).resolve(); origin=pathlib.Path(agentreplay.__file__).resolve(); assert not origin.is_relative_to(root), origin; assert m.version("agentreplaykit") == agentreplay.__version__; missing=[name for name in agentreplay.__all__ if not hasattr(agentreplay, name)]; assert not missing, missing; print("version:", agentreplay.__version__); print("import:", origin); print("public exports:", len(agentreplay.__all__)); print("dependencies:", m.requires("agentreplaykit"))' "$PWD"
)
```

The wheel build uses pip's declared isolated build configuration. The separate environment installs the wheel non-editably; the import check rejects a module path under the checkout and checks distribution version and declared exports.

## Tooling decisions

No static type checker is added now. The project already uses typed public/runtime contracts and runtime validation; adopting mypy or Pyright would require a deliberate policy for strictness, Pydantic/plugin handling, test/example scope, and gradual handling of existing annotations. Revisit when a concrete typing defect or maintenance need justifies choosing and configuring one.

No documentation builder is added now. Documentation is concise Markdown with relative links and no generated API reference. A builder would add configuration without a current publishing target. If the docs grow, first choose a navigation/link-check workflow and decide whether generated API pages provide enough value.

## Pull requests

Include:

- The user-visible problem and the change made.
- Tests and commands run, with actual results.
- Public API, storage/schema, packaging, and compatibility impact (state explicitly when there is none).
- Recovery/side-effect safety implications, including uncertain outcomes and any authorization assumptions.
- Documentation/examples updated and any known limitations.

Do not claim hosted CI passed until the workflow has actually completed successfully.

## Release checklist

There is no changelog yet. For the first release-note entry, create `CHANGELOG.md` with a `## Unreleased` section; add concise user-visible changes under headings such as Added, Changed, Fixed, and Security. On release, move the completed notes to a dated/versioned section and start a fresh Unreleased section. Do not backfill release history that was not recorded.

For a release:

1. Review the complete diff, tests, docs, and compatibility implications.
2. Update the version in `pyproject.toml` deliberately; keep `src/agentreplay.__version__` aligned.
3. Run the canonical local verification sequence, including isolated wheel build and external-directory import.
4. Inspect wheel contents and metadata; verify non-editable installation in a clean environment.
5. Update the changelog/release notes with verified user-visible changes.
6. Tag and publish only after all required checks pass. This guide does not publish or create releases.
