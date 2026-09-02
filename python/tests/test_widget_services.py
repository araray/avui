"""Runtime-only widget service boundaries."""

from __future__ import annotations

import pytest

from avui.errors import ArgumentError
from avui.runtime import RuntimeQueue
from avui.widget import (
    ClipboardService,
    ItemRendererRegistry,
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
    renderers = ItemRendererRegistry()
    clipboard = Clipboard()
    tree = WidgetTree(
        WidgetTreeConfig(
            RuntimeQueue(),
            text_validator_registry=validators,
            clipboard_service=clipboard,
            item_renderer_registry=renderers,
        )
    )
    assert tree.text_validator_registry is validators
    assert tree.clipboard_service is clipboard
    assert tree.item_renderer_registry is renderers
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
    with pytest.raises(TypeError, match="item renderers"):
        WidgetTreeConfig(
            RuntimeQueue(),
            item_renderer_registry=object(),  # type: ignore[arg-type]
        )


def test_item_renderer_registry_is_named_sorted_and_replaceable() -> None:
    registry = ItemRendererRegistry()

    def first(record: dict[str, object]) -> str:
        return str(record.get("name", ""))

    def second(_record: dict[str, object]) -> str:
        return "replacement"

    assert registry.add("app.row", first)
    assert registry.add("app.alpha", second)
    assert not registry.add("app.row", second)
    assert registry.lookup("app.row") is first
    assert registry.add("app.row", second, overwrite=True)
    assert registry.lookup("app.row") is second
    assert registry.names == ("app.alpha", "app.row")
    assert not registry.add("not_namespaced", first)
    assert not registry.add("app.invalid", None)  # type: ignore[arg-type]
    assert registry.size == 2
    assert registry.rejected == 3


def test_item_renderer_registry_capacity_and_names_are_bounded() -> None:
    registry = ItemRendererRegistry()

    def renderer(_record: dict[str, object]) -> str:
        return "row"

    for index in range(registry.MAX_RENDERERS):
        assert registry.add(f"app.r{index}", renderer)
    assert not registry.add("app.overflow", renderer)
    assert not registry.add("app." + "x" * registry.MAX_NAME_BYTES, renderer)
    assert registry.size == registry.MAX_RENDERERS
    assert registry.rejected == 2
    assert registry.lookup("app." + "x" * registry.MAX_NAME_BYTES) is None

    with pytest.raises(ArgumentError) as invalid_overwrite:
        registry.add("app.valid", renderer, overwrite=1)  # type: ignore[arg-type]
    assert invalid_overwrite.value.context["parameter"] == "overwrite"
    with pytest.raises(ArgumentError) as invalid_lookup:
        registry.lookup(1)  # type: ignore[arg-type]
    assert invalid_lookup.value.context["parameter"] == "name"
