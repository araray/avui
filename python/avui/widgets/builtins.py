"""Registration metadata for the implemented native Python widgets."""

from __future__ import annotations

from avui.widget import (
    RegistrationResult,
    WidgetRegistration,
    WidgetRegistry,
    default_widget_registry,
)
from avui.widget_schemas import builtin_widget_config_schemas

from .button import Button
from .containers import Dock, Overlay, ScrollView, Stack
from .label import Label
from .list_view import ListView
from .progress_bar import ProgressBar
from .table import Table
from .text_area import TextArea
from .text_input import TextInput
from .text_view import TextView

BASELINE_WIDGET_NAMES = (
    "button",
    "dock",
    "label",
    "list-view",
    "overlay",
    "progress-bar",
    "scroll-view",
    "stack",
    "table",
    "text-area",
    "text-input",
    "text-view",
)


def baseline_widget_registrations() -> tuple[WidgetRegistration, ...]:
    schemas = builtin_widget_config_schemas()
    definitions = (
        ("button", "Button", Button, False, True),
        ("dock", "Dock", Dock, True, False),
        ("label", "Label", Label, False, False),
        ("list-view", "ListView", ListView, False, True),
        ("overlay", "Overlay", Overlay, True, False),
        ("progress-bar", "ProgressBar", ProgressBar, False, False),
        ("scroll-view", "Scroll-view", ScrollView, True, False),
        ("stack", "Stack", Stack, True, False),
        ("table", "Table", Table, False, True),
        ("text-area", "TextArea", TextArea, False, True),
        ("text-input", "TextInput", TextInput, False, True),
        ("text-view", "TextView", TextView, False, True),
    )
    return tuple(
        WidgetRegistration(
            name=name,
            type_name=type_name,
            config_schema=f"avui.widget/{name}.config/v1",
            config_schema_document=schemas[name],
            state_version=1,
            origin="core",
            child_container=child_container,
            focusable=focusable,
            configured_factory=widget_type,
        )
        for name, type_name, widget_type, child_container, focusable in definitions
    )


def register_baseline_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    """Atomically preflight and register the currently implemented controls."""

    target = registry if registry is not None else default_widget_registry()
    for name in BASELINE_WIDGET_NAMES:
        existing = target.lookup(name)
        if existing is not None:
            return RegistrationResult(
                False,
                f"widget.registry.baseline: {name!r} already belongs to origin "
                f"{existing.origin!r}; no baseline widgets registered",
            )
    for registration in baseline_widget_registrations():
        result = target.add(registration)
        if not result.ok:
            return result
    return RegistrationResult(
        True, f"registered {len(BASELINE_WIDGET_NAMES)} baseline widget types"
    )


__all__ = [
    "BASELINE_WIDGET_NAMES",
    "baseline_widget_registrations",
    "register_baseline_widgets",
]
