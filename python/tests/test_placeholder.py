"""Placeholder test so the pytest harness is green from day one."""

import avui


def test_version_is_exposed() -> None:
    assert avui.__version__ == "0.0.0"
