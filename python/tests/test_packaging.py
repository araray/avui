"""Distribution metadata must remain installable outside the source tree."""

from __future__ import annotations

from pathlib import Path
import tomllib


PYTHON_ROOT = Path(__file__).resolve().parents[1]


def test_runtime_dependencies_are_portable_pep_508_requirements() -> None:
    project = tomllib.loads(
        (PYTHON_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]
    dependencies = project["dependencies"]

    assert dependencies
    assert all(isinstance(requirement, str) for requirement in dependencies)
    assert all("file:" not in requirement for requirement in dependencies)
