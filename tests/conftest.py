from pathlib import Path

import pytest

from agentreplay.storage import SQLiteStore


@pytest.fixture
def store(tmp_path: Path) -> SQLiteStore:
    instance = SQLiteStore(tmp_path / "test.db")
    yield instance
    instance.close()
