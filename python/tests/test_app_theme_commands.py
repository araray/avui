"""Reversible installed-theme commands (AVUI-CMD-012)."""

from __future__ import annotations

import pytest

from avui import Application
from avui.commands import CommandExposureKind, CommandStatus
from avui.style.theme import CompiledTheme, builtin_theme_names, load_builtin_theme
from avui.widgets.operations_palette import OperationsPaletteCatalog


def test_theme_commands_are_provider_exposed_and_palette_discoverable() -> None:
    app = Application(id="theme-commands")
    for name in ("app.theme_next", "app.theme_previous"):
        metadata = app.commands.lookup(name)
        assert metadata is not None
        assert metadata.exposure.kind is CommandExposureKind.PROVIDER
        assert metadata.exposure.provider_id == "app"

    catalog = OperationsPaletteCatalog(app.commands)
    try:
        projection = catalog.project("operation:command")
        commands = {record["command"] for record in projection.records}
        assert {"app.theme_next", "app.theme_previous"} <= commands
    finally:
        catalog.close()


def test_theme_commands_cycle_catalog_order_with_wraparound() -> None:
    names = builtin_theme_names()
    app = Application(id="theme-cycle")
    assert app.theme.name not in names  # facade default is not a catalog theme

    result = app.commands.invoke("app.theme_next")
    assert result.status is CommandStatus.COMPLETED
    assert result.value == {"theme": names[0]}
    assert app.theme.name == names[0]

    result = app.commands.invoke("app.theme_next")
    assert result.value == {"theme": names[1]}

    result = app.commands.invoke("app.theme_previous")
    assert result.value == {"theme": names[0]}

    result = app.commands.invoke("app.theme_previous")
    assert result.value == {"theme": names[-1]}  # wraps before the first entry

    result = app.commands.invoke("app.theme_next")
    assert result.value == {"theme": names[0]}  # wraps after the last entry
    assert app.theme is load_builtin_theme(names[0])


def test_theme_commands_route_through_set_theme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = Application(id="theme-route")
    applied: list[str] = []
    original = Application.set_theme

    def spy(application: Application, theme: CompiledTheme) -> None:
        applied.append(theme.name)
        original(application, theme)

    monkeypatch.setattr(Application, "set_theme", spy)
    result = app.commands.invoke("app.theme_next")
    assert result.status is CommandStatus.COMPLETED
    assert applied == [builtin_theme_names()[0]]
    assert app.theme.name == builtin_theme_names()[0]
