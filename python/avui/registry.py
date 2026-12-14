"""Typed built-in registry metadata shared by runtime and declarative tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .widget_schemas import builtin_widget_config_schemas


@dataclass(frozen=True, slots=True)
class WidgetRegistration:
    """Non-executing metadata for one registered widget type."""

    name: str
    child_container: bool = False
    focusable: bool = False
    slots: frozenset[str] = frozenset()
    config_schema: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ProviderRegistration:
    """Non-executing metadata for one registered provider type."""

    name: str
    declarative: bool = True


@dataclass(frozen=True, slots=True)
class NamedRegistration:
    """Stable name metadata for a transform or semantic command."""

    name: str


_SCHEMAS = builtin_widget_config_schemas()
_WIDGETS = (
    WidgetRegistration(
        "agent-approval",
        config_schema=_SCHEMAS["agent-approval"],
    ),
    WidgetRegistration(
        "agent-composer",
        focusable=True,
        config_schema=_SCHEMAS["agent-composer"],
    ),
    WidgetRegistration(
        "agent-transcript",
        focusable=True,
        config_schema=_SCHEMAS["agent-transcript"],
    ),
    WidgetRegistration(
        "agent-diff-view",
        focusable=True,
        config_schema=_SCHEMAS["agent-diff-view"],
    ),
    WidgetRegistration(
        "agent-graph",
        focusable=True,
        config_schema=_SCHEMAS["agent-graph"],
    ),
    WidgetRegistration(
        "agent-tool-inspector",
        focusable=True,
        config_schema=_SCHEMAS["agent-tool-inspector"],
    ),
    WidgetRegistration("button", focusable=True, config_schema=_SCHEMAS["button"]),
    WidgetRegistration("canvas", config_schema=_SCHEMAS["canvas"]),
    WidgetRegistration("checkbox", focusable=True, config_schema=_SCHEMAS["checkbox"]),
    WidgetRegistration(
        "command-palette",
        focusable=True,
        config_schema=_SCHEMAS["command-palette"],
    ),
    WidgetRegistration("dialog", config_schema=_SCHEMAS["dialog"]),
    WidgetRegistration("dock", child_container=True, config_schema=_SCHEMAS["dock"]),
    WidgetRegistration("flex", child_container=True, config_schema=_SCHEMAS["flex"]),
    WidgetRegistration("frame", child_container=True, config_schema=_SCHEMAS["frame"]),
    WidgetRegistration("grid", child_container=True, config_schema=_SCHEMAS["grid"]),
    WidgetRegistration("label", config_schema=_SCHEMAS["label"]),
    WidgetRegistration(
        "list-view", focusable=True, config_schema=_SCHEMAS["list-view"]
    ),
    WidgetRegistration(
        "markdown-view", focusable=True, config_schema=_SCHEMAS["markdown-view"]
    ),
    WidgetRegistration("menu", focusable=True, config_schema=_SCHEMAS["menu"]),
    WidgetRegistration(
        "notification-center", config_schema=_SCHEMAS["notification-center"]
    ),
    WidgetRegistration(
        "overlay", child_container=True, config_schema=_SCHEMAS["overlay"]
    ),
    WidgetRegistration("progress-bar", config_schema=_SCHEMAS["progress-bar"]),
    WidgetRegistration(
        "radio-group", focusable=True, config_schema=_SCHEMAS["radio-group"]
    ),
    WidgetRegistration(
        "scroll-view", child_container=True, config_schema=_SCHEMAS["scroll-view"]
    ),
    WidgetRegistration("select", focusable=True, config_schema=_SCHEMAS["select"]),
    WidgetRegistration("split", child_container=True, config_schema=_SCHEMAS["split"]),
    WidgetRegistration("stack", child_container=True, config_schema=_SCHEMAS["stack"]),
    WidgetRegistration("status-bar", config_schema=_SCHEMAS["status-bar"]),
    WidgetRegistration("table", focusable=True, config_schema=_SCHEMAS["table"]),
    WidgetRegistration("tabs", child_container=True, config_schema=_SCHEMAS["tabs"]),
    WidgetRegistration(
        "text-area", focusable=True, config_schema=_SCHEMAS["text-area"]
    ),
    WidgetRegistration(
        "text-input", focusable=True, config_schema=_SCHEMAS["text-input"]
    ),
    WidgetRegistration(
        "text-view", focusable=True, config_schema=_SCHEMAS["text-view"]
    ),
    WidgetRegistration("toggle", focusable=True, config_schema=_SCHEMAS["toggle"]),
    WidgetRegistration(
        "tree-view", focusable=True, config_schema=_SCHEMAS["tree-view"]
    ),
)

_PROVIDERS = tuple(
    ProviderRegistration(name, declarative=name != "callable")
    for name in (
        "static",
        "callable",
        "timer",
        "file",
        "command",
        "command-stream",
        "system",
        "channel",
        "combined",
        "test",
    )
)

_TRANSFORMS = tuple(
    NamedRegistration(name)
    for name in (
        "to_number",
        "round",
        "scale",
        "clamp",
        "format_fixed",
        "percent",
        "format_bytes",
        "format_time",
        "path",
        "coalesce",
        "map",
        "filter",
        "project",
        "not",
        "progress.count",
        "progress.ratio",
        "progress.elapsed",
        "progress.eta",
        "progress.speed",
        "progress.size",
    )
)

_COMMANDS = tuple(
    NamedRegistration(name)
    for name in (
        "approval.allow",
        "approval.cycle_scope",
        "approval.deny",
        "approval.toggle_details",
        "composer.cancel",
        "composer.complete",
        "composer.completion.apply",
        "composer.external_editor",
        "composer.history.next",
        "composer.history.previous",
        "composer.redo",
        "composer.submit",
        "composer.template.expand",
        "composer.undo",
        "app.diagnostics_dump",
        "app.force_quit_confirmation",
        "app.interrupt",
        "app.print_above",
        "app.quit",
        "app.suspend",
        "dialog.accept",
        "dialog.cancel",
        "dialog.dismiss",
        "diff.apply",
        "diff.hunk.next",
        "diff.hunk.previous",
        "diff.mode.toggle",
        "diff.reject",
        "diff.scroll.line",
        "diff.scroll.page",
        "form.select_option",
        "form.toggle",
        "list.cursor_end",
        "list.cursor_edge",
        "list.cursor_home",
        "list.cursor_move",
        "list.cursor_next",
        "list.cursor_page",
        "list.cursor_prev",
        "list.filter",
        "list.filter_clear",
        "list.select_all",
        "list.select_clear",
        "list.select_toggle",
        "list.sort_cycle",
        "markdown.activate_link",
        "markdown.goto_anchor",
        "model.export",
        "menu.invoke",
        "notifications.dismiss",
        "notifications.dismiss_all",
        "notifications.open_history",
        "overlay.dismiss",
        "palette.open",
        "select.open",
        "session.new",
        "status.refresh",
        "table.autowidth",
        "table.cursor_edge",
        "table.cursor_move",
        "table.cursor_page",
        "table.filter",
        "table.resize_column",
        "table.select_all",
        "table.select_clear",
        "table.select_toggle",
        "table.sort",
        "tree.collapse",
        "tree.cursor_child",
        "tree.cursor_edge",
        "tree.cursor_move",
        "tree.cursor_page",
        "tree.cursor_parent",
        "tree.expand",
        "tree.select_clear",
        "tree.select_toggle",
        "tree.toggle",
        "text.copy",
        "text.cut",
        "text.delete",
        "text.insert",
        "text.move_boundary",
        "text.move_cursor",
        "text.move_line",
        "text.move_page",
        "text.paste",
        "text.select",
        "text.submit",
        "transcript.block.toggle",
        "transcript.timestamps.toggle",
        "tool.cancel",
        "tool.cursor.down",
        "tool.cursor.up",
        "tool.detail.toggle",
        "tool.retry",
        "task.approval.open",
        "task.branch.toggle",
        "task.cancel",
        "task.cursor.child",
        "task.cursor.move",
        "task.cursor.page",
        "task.cursor.parent",
        "task.detail.close",
        "task.detail.open",
        "task.log.open",
        "task.retry",
        "task.selection.clear",
        "task.selection.toggle",
        "view.follow_toggle",
        "view.scroll_document",
        "view.scroll_horizontal",
        "view.scroll_line",
        "view.scroll_page",
        "view.scroll_to",
        "view.search",
        "view.search_next",
        "view.search_prev",
        "view.toggle_wrap",
        "focus.next",
        "focus.previous",
        "view.next",
        "view.previous",
        "widget.activate",
    )
)


def core_widget_registrations() -> tuple[WidgetRegistration, ...]:
    return _WIDGETS


def core_provider_registrations() -> tuple[ProviderRegistration, ...]:
    return _PROVIDERS


def builtin_transform_registrations() -> tuple[NamedRegistration, ...]:
    return _TRANSFORMS


def builtin_command_registrations() -> tuple[NamedRegistration, ...]:
    return _COMMANDS
