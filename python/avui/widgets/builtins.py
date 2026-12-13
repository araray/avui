"""Registration metadata for the implemented native Python widgets."""

from __future__ import annotations

from avui.widget import (
    RegistrationResult,
    Widget,
    WidgetRegistration,
    WidgetRegistry,
    default_widget_registry,
)
from avui.widget_schemas import builtin_widget_config_schemas

from .agent_transcript import AgentTranscript
from .agent_approval import AgentApproval
from .agent_composer import AgentComposer
from .agent_tool_inspector import AgentToolInspector
from .agent_diff_view import AgentDiffView
from .agent_graph import AgentGraph
from .button import Button
from .canvas_widget import CanvasWidget
from .choice_surfaces import CommandPalette, Menu, Select
from .containers import (
    Dock,
    Flex,
    Frame,
    Grid,
    Overlay,
    ScrollView,
    SplitPane,
    Stack,
    Tabs,
)
from .dialog import Dialog
from .form_controls import Checkbox, RadioGroup, Toggle
from .label import Label
from .list_view import ListView
from .markdown_view import MarkdownView
from .progress_bar import ProgressBar
from .status_surfaces import NotificationCenter, StatusBar
from .table import Table
from .text_area import TextArea
from .text_input import TextInput
from .text_view import TextView
from .tree_view import TreeView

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

FORM_CONTROL_WIDGET_NAMES = (
    "checkbox",
    "radio-group",
    "toggle",
)

TREE_WIDGET_NAMES = ("tree-view",)

MARKDOWN_WIDGET_NAMES = ("markdown-view",)

CHOICE_SURFACE_WIDGET_NAMES = (
    "command-palette",
    "menu",
    "select",
)

DIALOG_WIDGET_NAMES = ("dialog",)

STATUS_SURFACE_WIDGET_NAMES = (
    "notification-center",
    "status-bar",
)

CANVAS_WIDGET_NAMES = ("canvas",)

FLEX_GRID_WIDGET_NAMES = (
    "flex",
    "grid",
)

FRAME_WIDGET_NAMES = ("frame",)

TABS_WIDGET_NAMES = ("tabs",)

SPLIT_WIDGET_NAMES = ("split",)

AGENT_PROFILE_WIDGET_NAMES = (
    "agent-approval",
    "agent-composer",
    "agent-diff-view",
    "agent-graph",
    "agent-tool-inspector",
    "agent-transcript",
)


def baseline_widget_registrations() -> tuple[WidgetRegistration, ...]:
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
    return _registrations(definitions)


def form_control_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (
        ("checkbox", "Checkbox", Checkbox, False, True),
        ("radio-group", "RadioGroup", RadioGroup, False, True),
        ("toggle", "Toggle", Toggle, False, True),
    )
    return _registrations(definitions)


def tree_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (("tree-view", "TreeView", TreeView, False, True),)
    return _registrations(definitions)


def markdown_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (("markdown-view", "MarkdownView", MarkdownView, False, True),)
    return _registrations(definitions)


def choice_surface_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (
        ("command-palette", "CommandPalette", CommandPalette, False, True),
        ("menu", "Menu", Menu, False, True),
        ("select", "Select", Select, False, True),
    )
    return _registrations(definitions)


def dialog_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (("dialog", "Dialog", Dialog, False, False),)
    return _registrations(definitions)


def status_surface_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (
        ("notification-center", "NotificationCenter", NotificationCenter, False, False),
        ("status-bar", "StatusBar", StatusBar, False, False),
    )
    return _registrations(definitions)


def canvas_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (("canvas", "Canvas", CanvasWidget, False, False),)
    return _registrations(definitions)


def flex_grid_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (
        ("flex", "Flex", Flex, True, False),
        ("grid", "Grid", Grid, True, False),
    )
    return _registrations(definitions)


def frame_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (("frame", "Frame", Frame, True, False),)
    return _registrations(definitions)


def tabs_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (("tabs", "Tabs", Tabs, True, False),)
    return _registrations(definitions)


def split_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (("split", "SplitPane", SplitPane, True, False),)
    return _registrations(definitions)


def agent_profile_widget_registrations() -> tuple[WidgetRegistration, ...]:
    definitions = (
        ("agent-approval", "AgentApproval", AgentApproval, False, False),
        ("agent-composer", "AgentComposer", AgentComposer, False, True),
        ("agent-diff-view", "AgentDiffView", AgentDiffView, False, True),
        ("agent-graph", "AgentGraph", AgentGraph, False, True),
        ("agent-tool-inspector", "AgentToolInspector", AgentToolInspector, False, True),
        ("agent-transcript", "AgentTranscript", AgentTranscript, False, True),
    )
    return _registrations(definitions)


def _registrations(
    definitions: tuple[tuple[str, str, type[Widget], bool, bool], ...],
) -> tuple[WidgetRegistration, ...]:
    schemas = builtin_widget_config_schemas()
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


def _register_atomically(
    target: WidgetRegistry,
    names: tuple[str, ...],
    registrations: tuple[WidgetRegistration, ...],
    group_name: str,
) -> RegistrationResult:
    for name in names:
        existing = target.lookup(name)
        if existing is not None:
            return RegistrationResult(
                False,
                f"widget.registry.{group_name}: {name!r} already belongs to "
                f"origin {existing.origin!r}; no {group_name} widgets registered",
            )
    for registration in registrations:
        result = target.add(registration)
        if not result.ok:
            return result
    return RegistrationResult(
        True, f"registered {len(names)} {group_name} widget types"
    )


def register_baseline_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    """Atomically preflight and register the currently implemented controls."""

    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        BASELINE_WIDGET_NAMES,
        baseline_widget_registrations(),
        "baseline",
    )


def register_form_control_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        FORM_CONTROL_WIDGET_NAMES,
        form_control_widget_registrations(),
        "form-control",
    )


def register_tree_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        TREE_WIDGET_NAMES,
        tree_widget_registrations(),
        "tree",
    )


def register_markdown_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        MARKDOWN_WIDGET_NAMES,
        markdown_widget_registrations(),
        "markdown",
    )


def register_choice_surface_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        CHOICE_SURFACE_WIDGET_NAMES,
        choice_surface_widget_registrations(),
        "choice-surface",
    )


def register_dialog_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        DIALOG_WIDGET_NAMES,
        dialog_widget_registrations(),
        "dialog",
    )


def register_status_surface_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        STATUS_SURFACE_WIDGET_NAMES,
        status_surface_widget_registrations(),
        "status-surface",
    )


def register_canvas_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        CANVAS_WIDGET_NAMES,
        canvas_widget_registrations(),
        "canvas",
    )


def register_flex_grid_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        FLEX_GRID_WIDGET_NAMES,
        flex_grid_widget_registrations(),
        "flex-grid",
    )


def register_frame_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        FRAME_WIDGET_NAMES,
        frame_widget_registrations(),
        "frame",
    )


def register_tabs_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        TABS_WIDGET_NAMES,
        tabs_widget_registrations(),
        "tabs",
    )


def register_split_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        SPLIT_WIDGET_NAMES,
        split_widget_registrations(),
        "split",
    )


def register_agent_profile_widgets(
    registry: WidgetRegistry | None = None,
) -> RegistrationResult:
    target = registry if registry is not None else default_widget_registry()
    return _register_atomically(
        target,
        AGENT_PROFILE_WIDGET_NAMES,
        agent_profile_widget_registrations(),
        "agent-profile",
    )


__all__ = [
    "AGENT_PROFILE_WIDGET_NAMES",
    "BASELINE_WIDGET_NAMES",
    "CANVAS_WIDGET_NAMES",
    "CHOICE_SURFACE_WIDGET_NAMES",
    "DIALOG_WIDGET_NAMES",
    "FORM_CONTROL_WIDGET_NAMES",
    "FLEX_GRID_WIDGET_NAMES",
    "FRAME_WIDGET_NAMES",
    "MARKDOWN_WIDGET_NAMES",
    "STATUS_SURFACE_WIDGET_NAMES",
    "SPLIT_WIDGET_NAMES",
    "TABS_WIDGET_NAMES",
    "TREE_WIDGET_NAMES",
    "baseline_widget_registrations",
    "agent_profile_widget_registrations",
    "canvas_widget_registrations",
    "choice_surface_widget_registrations",
    "dialog_widget_registrations",
    "form_control_widget_registrations",
    "flex_grid_widget_registrations",
    "frame_widget_registrations",
    "markdown_widget_registrations",
    "split_widget_registrations",
    "tabs_widget_registrations",
    "register_baseline_widgets",
    "register_agent_profile_widgets",
    "register_canvas_widgets",
    "register_choice_surface_widgets",
    "register_dialog_widgets",
    "register_form_control_widgets",
    "register_flex_grid_widgets",
    "register_frame_widgets",
    "register_markdown_widgets",
    "register_split_widgets",
    "register_tabs_widgets",
    "register_status_surface_widgets",
    "register_tree_widgets",
    "tree_widget_registrations",
    "status_surface_widget_registrations",
]
