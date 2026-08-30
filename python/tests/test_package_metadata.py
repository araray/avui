"""Public package metadata contracts."""

from pathlib import Path
import tomllib

import avui


def test_runtime_version_matches_project_metadata() -> None:
    project = tomllib.loads(
        (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert avui.__version__ == project["project"]["version"]
