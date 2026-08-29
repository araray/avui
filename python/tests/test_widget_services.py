"""Runtime-only widget service boundaries."""

from __future__ import annotations

import pytest

from avui.runtime import RuntimeQueue
from avui.widget import (
    ClipboardService,
    TextValidatorRegistry,
    WidgetTree,
    WidgetTreeConfig,
)


class Clipboard:
    def __init__(self) -> None:
        self.value = ""

    def write(self, text: str) -> bool:
        self.value = text
        return True

    def read(self) -> str | None:
        return self.value


def test_validator_registry_is_named_deterministic_and_explicitly_replaceable() -> None:
    registry = TextValidatorRegistry()

    def first(_value: str) -> str | None:
        return None

    def second(_value: str) -> str | None:
        return "invalid"

    assert registry.add("app.required", first)
    assert registry.add("app.alpha", second)
    assert not registry.add("app.required", second)
    assert registry.lookup("app.required") is first
    assert registry.add("app.required", second, overwrite=True)
    assert registry.lookup("app.required") is second
    assert registry.lookup("app.missing") is None
    assert registry.names == ("app.alpha", "app.required")
    assert not registry.add("not_namespaced", first)
    assert not registry.add("app.invalid", None)  # type: ignore[arg-type]


def test_widget_tree_exposes_validated_text_services() -> None:
    validators = TextValidatorRegistry()
    clipboard = Clipboard()
    tree = WidgetTree(
        WidgetTreeConfig(
            RuntimeQueue(),
            text_validator_registry=validators,
            clipboard_service=clipboard,
        )
    )
    assert tree.text_validator_registry is validators
    assert tree.clipboard_service is clipboard
    assert isinstance(clipboard, ClipboardService)


def test_widget_tree_rejects_malformed_text_services() -> None:
    with pytest.raises(TypeError, match="text validators"):
        WidgetTreeConfig(
            RuntimeQueue(),
            text_validator_registry=object(),  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError, match="clipboard"):
        WidgetTreeConfig(
            RuntimeQueue(),
            clipboard_service=object(),  # type: ignore[arg-type]
        )
