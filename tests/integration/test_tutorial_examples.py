import subprocess
import sys
from pathlib import Path

import pytest

TUTORIALS = Path(__file__).parents[2] / "examples" / "tutorials"


@pytest.mark.parametrize(
    ("script_name", "expected_text"),
    [
        ("checkpoint_restore.py", "Restored state at step 1:"),
        ("interrupted_recovery.py", "Executed steps: ('finish',)"),
        ("side_effect_safety.py", "No publish step was invoked"),
    ],
)
def test_tutorial_runs_twice_in_isolated_working_directories(
    tmp_path: Path,
    script_name: str,
    expected_text: str,
) -> None:
    script = TUTORIALS / script_name
    for invocation in range(2):
        working_directory = tmp_path / f"{script.stem}-{invocation}"
        working_directory.mkdir()
        result = subprocess.run(
            [sys.executable, str(script)],
            cwd=working_directory,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert expected_text in result.stdout
        assert not (working_directory / "tutorial.db").exists()
