"""Pure migration of the documented legacy configuration dialects.

Two AVUI2 YAML dialects (serialized window layout, runnable system monitor)
and the original-AVUI (``avui1-legacy``) forms are recognized structurally and
transformed into ``avui.app/v1`` with an ``avui.migration-report/v1`` report.
Documents that declare a ``schema:`` identifier are versioned documents, never
legacy documents: they are rejected instead of heuristic-migrated.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePath
from typing import Any, Mapping

from avui.messages import translate

from ..errors import ConfigurationError

MIGRATION_REPORT_SCHEMA = "avui.migration-report/v1"
TARGET_SCHEMA = "avui.app/v1"

_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9._/-]{0,127}$")
_UNSAFE_SHELL = re.compile(r"(?:\n|\r|[|;&<>`]|\$\(|\$\{|\$[A-Za-z_]|&&|\|\|)")
_SHELL_EXECUTABLES = frozenset(
    {
        "bash",
        "cmd",
        "cmd.exe",
        "csh",
        "dash",
        "fish",
        "ksh",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "sh",
        "tcsh",
        "zsh",
    }
)
_SHELL_WRAPPERS = frozenset(
    {
        "busybox",
        "command",
        "doas",
        "env",
        "env.exe",
        "nice",
        "nohup",
        "setsid",
        "start",
        "sudo",
        "timeout",
    }
)
_CALLBACK_KEYS = frozenset(
    {"action", "callback", "callbacks", "function", "handler", "on_click"}
)


class LegacyDialect(StrEnum):
    """Recognized pre-v1 document shapes."""

    WINDOW_LAYOUT = "avui2-window-layout"
    SYSTEM_MONITOR = "avui2-system-monitor"
    AVUI1_LEGACY = "avui1-legacy"


class MigrationConfidence(StrEnum):
    """Confidence assigned to an applied mapping or required manual decision."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ConfigMigrationError(ConfigurationError):
    """A legacy document cannot be safely transformed into the requested target."""

    default_code = "config.migration_failed"
    default_remediation = (
        "Correct the legacy source or choose a supported migration target, then retry."
    )


@dataclass(frozen=True, slots=True)
class MigrationAction:
    """One explicit automatic mapping or manual follow-up."""

    code: str
    confidence: MigrationConfidence
    object_path: str
    message: str
    manual: bool = False

    def to_json(self) -> dict[str, object]:
        return {
            "code": self.code,
            "confidence": self.confidence.value,
            "object_path": self.object_path,
            "message": self.message,
            "manual": self.manual,
        }


@dataclass(frozen=True, slots=True)
class MigrationReport:
    """Machine-readable account of a legacy-to-v1 transformation."""

    source: str
    target: str
    dialect: LegacyDialect
    actions: tuple[MigrationAction, ...]

    @property
    def manual_actions(self) -> tuple[MigrationAction, ...]:
        return tuple(action for action in self.actions if action.manual)

    def to_json(self, *, output: str | None = None) -> dict[str, object]:
        result: dict[str, object] = {
            "schema": MIGRATION_REPORT_SCHEMA,
            "source": self.source,
            "target": self.target,
            "dialect": self.dialect.value,
            "applied_migrations": [f"{self.dialect.value}->{self.target}"],
            "summary": {
                "actions": len(self.actions),
                "automatic": len(self.actions) - len(self.manual_actions),
                "manual": len(self.manual_actions),
            },
            "actions": [action.to_json() for action in self.actions],
        }
        if output is not None:
            result["output"] = output
        return result


@dataclass(frozen=True, slots=True)
class MigrationResult:
    """A migrated document and its audit report."""

    document: dict[str, Any]
    report: MigrationReport


class _Names:
    def __init__(self) -> None:
        self._used: set[str] = set()

    def allocate(self, value: object, fallback: str) -> str:
        spelling = str(value).strip() if value is not None else ""
        candidate = re.sub(r"[^A-Za-z0-9._/-]+", "-", spelling).strip("-./_")
        if not candidate or not candidate[0].isalpha():
            candidate = fallback
        candidate = candidate[:128]
        if _IDENTIFIER.fullmatch(candidate) is None:
            candidate = re.sub(r"[^A-Za-z0-9._/-]", "-", fallback)[:128]
        base = candidate
        suffix = 2
        while candidate in self._used:
            trailer = f"-{suffix}"
            candidate = f"{base[: 128 - len(trailer)]}{trailer}"
            suffix += 1
        self._used.add(candidate)
        return candidate


def _mapping(value: object) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _sequence(value: object) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _canonical_target(value: str) -> str:
    if value in {"1", "v1", TARGET_SCHEMA}:
        return TARGET_SCHEMA
    raise ConfigMigrationError(
        translate("config.migration.target_unsupported", target=repr(value)),
        code="config.migration_target_unsupported",
        context={"target": value, "supported": [TARGET_SCHEMA]},
        remediation=f"Use --to {TARGET_SCHEMA}.",
    )


def detect_legacy_dialect(value: object) -> LegacyDialect:
    """Identify one of the documented legacy dialects.

    A document that declares a ``schema:`` identifier is a versioned document,
    never a legacy one (AVUI-CFG-004/012): any declared identifier other than
    the current ``avui.app/v1`` is a structured rejection naming the declared
    version, and the current identifier is not identity-migrated.
    """

    root = _mapping(value)
    if root is None:
        raise ConfigMigrationError(
            translate("config.migration.source_not_mapping"),
            code="config.migration_source_invalid",
            context={"actual_type": type(value).__name__},
        )
    declared_schema = root.get("schema")
    if declared_schema is not None and declared_schema != TARGET_SCHEMA:
        raise ConfigMigrationError(
            translate(
                "config.migration.declared_schema", schema=repr(declared_schema)
            ),
            code="config.migration_source_invalid",
            context={"declared_schema": str(declared_schema)},
            remediation=(
                "config migrate applies legacy-dialect and versioned migrations "
                "only; supply a legacy document without a schema identifier."
            ),
        )
    handlers = root.get("handlers")
    if isinstance(handlers, Mapping):
        return LegacyDialect.AVUI1_LEGACY
    windows = _sequence(root.get("windows"))
    if windows and any(
        isinstance(window, Mapping) and "class" in window for window in windows
    ):
        return LegacyDialect.AVUI1_LEGACY
    if windows and any(
        isinstance(component, Mapping) and "type" in component
        for window in windows
        for component in _sequence(
            window.get("components") if isinstance(window, Mapping) else None
        )
    ):
        return LegacyDialect.SYSTEM_MONITOR
    components = _sequence(root.get("components"))
    if components and any(
        isinstance(component, Mapping) and "class" in component
        for component in components
    ):
        return LegacyDialect.WINDOW_LAYOUT
    context: dict[str, object] = {
        "top_level_keys": sorted(str(key) for key in root)[:64]
    }
    if declared_schema is not None:
        context["declared_schema"] = str(declared_schema)
    raise ConfigMigrationError(
        "configuration does not match a documented legacy dialect",
        code="config.migration_dialect_unknown",
        context=context,
        remediation=(
            "Supply an AVUI2 serialized window layout, a runnable system-monitor "
            "YAML file, or an original-AVUI save_layout/handler-map document."
        ),
    )


def _text(value: object, fallback: str = "") -> str:
    return value if isinstance(value, str) else fallback


def _number(value: object, fallback: float) -> int | float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return fallback


def _legacy_item_text(value: object) -> str:
    if isinstance(value, str):
        return value
    if value is None or type(value) in {bool, int, float}:
        return str(value)
    return repr(value)


def _tags(value: object) -> list[str]:
    result: list[str] = []
    for item in _sequence(value):
        if isinstance(item, str) and item and item not in result:
            result.append(item)
    return result


def _legacy_extensions(source: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for source_name, target_name in (
        ("position", "x-avui2-position"),
        ("size", "x-avui2-size"),
        ("state", "x-avui2-state"),
        ("visible", "x-avui2-visible"),
        ("foreground_color", "x-avui2-foreground-color"),
        ("background_color", "x-avui2-background-color"),
        ("frame", "x-avui2-frame"),
    ):
        if source_name in source:
            result[target_name] = source[source_name]
    return result


def _preserve_unmapped(
    source: Mapping[str, Any],
    known: set[str],
    target: dict[str, Any],
    path: str,
    actions: list[MigrationAction],
) -> None:
    unmapped = {
        str(key): value
        for key, value in source.items()
        if key not in known
        and key not in _CALLBACK_KEYS
        and not str(key).startswith("on_")
    }
    if not unmapped:
        return
    target["x-avui2-unmapped"] = unmapped
    actions.append(
        MigrationAction(
            "legacy.field.manual",
            MigrationConfidence.LOW,
            path,
            "unmapped legacy fields were preserved as disabled extension data: "
            + ", ".join(sorted(unmapped)),
            True,
        )
    )


def _callback_actions(
    source: Mapping[str, Any], path: str, actions: list[MigrationAction]
) -> None:
    for key in sorted(source):
        if key in _CALLBACK_KEYS or key.startswith("on_"):
            actions.append(
                MigrationAction(
                    "legacy.behavior.manual",
                    MigrationConfidence.LOW,
                    f"{path}/{key}",
                    f"legacy behavior field {key!r} was not serialized into executable v1 behavior",
                    True,
                )
            )


def _shell_invocation_reason(argv: list[str]) -> str | None:
    if not argv:
        return None
    names = [
        PurePath(token.strip("\"'").replace("\\", "/")).name.lower() for token in argv
    ]
    if names[0] in _SHELL_EXECUTABLES:
        return "invokes a shell interpreter"
    if names[0] in _SHELL_WRAPPERS and any(
        name in _SHELL_EXECUTABLES for name in names[1:]
    ):
        return f"invokes a shell interpreter through {names[0]}"
    return None


def _command_argv(command: str) -> tuple[list[str] | None, str | None]:
    if not command.strip():
        return None, "empty command"
    if _UNSAFE_SHELL.search(command):
        return None, "contains shell syntax"
    try:
        detection_argv = shlex.split(command, posix=False)
    except ValueError:
        detection_argv = []
    detection_reason = _shell_invocation_reason(detection_argv)
    if detection_reason is not None:
        return None, detection_reason
    try:
        argv = shlex.split(command, posix=True)
    except ValueError:
        return None, "cannot be tokenized without a shell"
    if not argv:
        return None, "empty command"
    shell_reason = _shell_invocation_reason(argv)
    if shell_reason is not None:
        return None, shell_reason
    return argv, None


def _migrate_command(
    legacy: Mapping[str, Any],
    *,
    path: str,
    widget: dict[str, Any],
    widget_type: str,
    widget_id: str,
    names: _Names,
    providers: dict[str, Any],
    models: dict[str, Any],
    bindings: list[dict[str, Any]],
    actions: list[MigrationAction],
) -> None:
    command = _mapping(legacy.get("command"))
    if command is None:
        return
    raw = command.get("cmd")
    command_type = _text(command.get("type"), "unknown")
    if not isinstance(raw, str):
        actions.append(
            MigrationAction(
                "legacy.command.manual",
                MigrationConfidence.LOW,
                f"{path}/command",
                "legacy command has no textual cmd and requires manual reconstruction",
                True,
            )
        )
        return
    if widget_type == "button":
        widget["x-avui2-quarantined-command"] = {
            "enabled": False,
            "cmd": raw,
            "type": command_type,
        }
        actions.append(
            MigrationAction(
                "legacy.command.quarantined",
                MigrationConfidence.HIGH,
                f"{path}/command",
                "interactive legacy command was preserved as disabled extension data",
                True,
            )
        )
        return
    argv, unsafe_reason = _command_argv(raw)
    if argv is None:
        widget["x-avui2-quarantined-command"] = {
            "enabled": False,
            "cmd": raw,
            "type": command_type,
            "reason": unsafe_reason,
        }
        actions.append(
            MigrationAction(
                "legacy.command.quarantined",
                MigrationConfidence.HIGH,
                f"{path}/command",
                f"shell-requiring command was quarantined: {unsafe_reason}",
                True,
            )
        )
        return

    provider_name = names.allocate(f"{widget_id}-source", "legacy-source")
    provider: dict[str, Any] = {
        "type": "command",
        "argv": argv,
        "parser": {"kind": "raw"},
    }
    command_unmapped = {
        str(key): value
        for key, value in command.items()
        if key not in {"cmd", "type", "update_interval"}
    }
    if command_unmapped:
        provider["x-avui2-unmapped"] = command_unmapped
        actions.append(
            MigrationAction(
                "legacy.command.field.manual",
                MigrationConfidence.LOW,
                f"{path}/command",
                "unmapped command fields were preserved as provider extension data",
                True,
            )
        )
    interval = command.get("update_interval")
    if (
        isinstance(interval, (int, float))
        and not isinstance(interval, bool)
        and interval > 0
    ):
        provider["interval"] = interval
        provider["stale_after"] = max(float(interval) * 2.5, float(interval) + 0.1)
    providers[provider_name] = provider
    binding: dict[str, Any] = {
        "id": names.allocate(f"{widget_id}-feed", "legacy-feed"),
        "source": f"provider:{provider_name}",
        "target": f"widget:{widget_id}.text",
        "transform": ["value[0].line"],
    }
    if widget_type == "progress-bar" and command_type == "current_value":
        binding["target"] = f"widget:{widget_id}.value"
        binding["transform"].append("to_number")
        binding["type"] = "number"
    elif widget_type == "table" and command_type == "rows":
        model_reference = widget.get("model")
        model_name = (
            model_reference[6:]
            if isinstance(model_reference, str) and model_reference.startswith("model:")
            else ""
        )
        columns = models[model_name].get("columns", [])
        provider["parser"] = {
            "kind": "columns",
            "names": [column["key"] for column in columns],
        }
        binding["target"] = f"model:{model_name}"
        binding["merge"] = "replace"
        binding.pop("transform")
    elif widget_type != "label":
        del providers[provider_name]
        actions.append(
            MigrationAction(
                "legacy.command.manual",
                MigrationConfidence.LOW,
                f"{path}/command",
                f"legacy command type {command_type!r} has no safe automatic target",
                True,
            )
        )
        return
    bindings.append(binding)
    actions.append(
        MigrationAction(
            "legacy.command.argv",
            MigrationConfidence.MEDIUM,
            f"{path}/command",
            "command was converted to an argv-based provider with shell execution disabled",
        )
    )


# Archived component classes of the migration mapping table
# (tests/migration/avui.migration-mapping.v1.json, Table 16.16).
ARCHIVED_WIDGET_TYPES = {
    "ButtonComponent": "button",
    "LabelComponent": "label",
    "ListComponent": "list-view",
    "ProgressBarComponent": "progress-bar",
    "TableComponent": "table",
    "TextBoxComponent": "text-view",
}


def _migrate_component(
    source: Mapping[str, Any],
    *,
    path: str,
    names: _Names,
    providers: dict[str, Any],
    models: dict[str, Any],
    bindings: list[dict[str, Any]],
    actions: list[MigrationAction],
) -> tuple[dict[str, Any], bool]:
    legacy_type = _text(source.get("type")) or _text(source.get("class"))
    widget_id = names.allocate(source.get("id"), "legacy-widget")
    widget_type = ARCHIVED_WIDGET_TYPES.get(legacy_type)
    if widget_type is None:
        raise ConfigMigrationError(
            f"unsupported legacy widget class {legacy_type!r}",
            code="config.migration_widget_unsupported",
            context={"object_path": path, "legacy_type": legacy_type},
            remediation=(
                "Register and migrate the custom widget explicitly, or remove it from "
                "a copy of the legacy source before retrying."
            ),
        )
    widget: dict[str, Any] = {"type": widget_type, "id": widget_id}
    tags = _tags(source.get("tags"))
    if tags:
        widget["tags"] = tags
    widget.update(_legacy_extensions(source))

    if widget_type == "label":
        widget["text"] = _text(source.get("text"))
        alignment = _text(source.get("alignment")).lower()
        if alignment in {"left", "center", "right"}:
            widget["align"] = alignment
        max_length = source.get("max_length")
        if (
            isinstance(max_length, int)
            and not isinstance(max_length, bool)
            and max_length >= 0
        ):
            widget["max_length"] = max_length
        if isinstance(source.get("marquee"), bool):
            widget["marquee"] = source["marquee"]
    elif widget_type == "button":
        widget["text"] = _text(source.get("label"), _text(source.get("text")))
        widget["disabled"] = True
        if isinstance(source.get("enabled"), bool):
            widget["x-avui2-enabled"] = source["enabled"]
        if "action" not in source:
            widget["x-avui2-action-unresolved"] = True
            actions.append(
                MigrationAction(
                    "legacy.behavior.manual",
                    MigrationConfidence.HIGH,
                    f"{path}/action",
                    "AVUI2 omitted the Button action while saving; the migrated button was disabled until a registered command is assigned",
                    True,
                )
            )
    elif widget_type == "list-view":
        list_values: list[dict[str, Any]] = []
        for index, legacy_item in enumerate(_sequence(source.get("items"))):
            list_values.append(
                {
                    "legacy_item_id": f"{widget_id}-item-{index + 1}",
                    "label": _legacy_item_text(legacy_item),
                }
            )
        model_name = names.allocate(f"{widget_id}-model", "legacy-list-model")
        models[model_name] = {
            "type": "keyed-list",
            "key": "legacy_item_id",
            "values": list_values,
        }
        widget.update(
            {
                "model": f"model:{model_name}",
                "row_key": "legacy_item_id",
                "selection": "multi",
            }
        )
        for member in ("current_index", "selection"):
            if member in source:
                widget[f"x-avui2-{member.replace('_', '-')}"] = source[member]
        if "current_index" in source or "selection" in source:
            actions.append(
                MigrationAction(
                    "legacy.list-state.manual",
                    MigrationConfidence.MEDIUM,
                    path,
                    "legacy index-based cursor and selection were retained as extension data; restore them by stable item key after review",
                    True,
                )
            )
    elif widget_type == "progress-bar":
        widget["min"] = _number(source.get("min_value"), 0)
        widget["max"] = _number(source.get("max_value"), 100)
        widget["value"] = _number(source.get("current_value"), 0)
    elif widget_type == "table":
        columns: list[dict[str, Any]] = []
        column_names = _Names()
        for index, raw_column in enumerate(_sequence(source.get("columns"))):
            column = _mapping(raw_column)
            if column is None:
                continue
            title = _text(column.get("name"), f"Column {index + 1}")
            column_item: dict[str, Any] = {
                "key": column_names.allocate(title.lower(), f"column-{index + 1}"),
                "name": title,
            }
            width = column.get("width")
            if isinstance(width, (int, float, str)) and not isinstance(width, bool):
                column_item["width"] = width
            column_unmapped = {
                str(key): value
                for key, value in column.items()
                if key not in {"name", "width"}
            }
            if column_unmapped:
                column_item["x-avui2-unmapped"] = column_unmapped
                actions.append(
                    MigrationAction(
                        "legacy.table-column.manual",
                        MigrationConfidence.LOW,
                        f"{path}/columns/{index}",
                        "unmapped table-column fields were preserved as extension data",
                        True,
                    )
                )
            columns.append(column_item)
        if not columns:
            columns = [{"key": "value", "name": "Value"}]
        command = _mapping(source.get("command"))
        command_text = command.get("cmd") if command is not None else None
        safe_row_command = (
            command is not None
            and _text(command.get("type")) == "rows"
            and isinstance(command_text, str)
            and _command_argv(command_text)[0] is not None
        )
        if safe_row_command:
            row_key = columns[0]["key"]
        else:
            row_key = "legacy_row_id"
            if any(column["key"] == row_key for column in columns):
                row_key = "avui2_legacy_row_id"
            columns.insert(
                0,
                {
                    "key": row_key,
                    "name": "Legacy row",
                    "hidden": True,
                    "sortable": False,
                    "filterable": False,
                },
            )
        table_values: list[dict[str, Any]] = []
        data_columns = (
            columns
            if safe_row_command
            else [column for column in columns if column["key"] != row_key]
        )
        for row_index, raw_row in enumerate(_sequence(source.get("rows"))):
            row_values = _sequence(raw_row)
            record = {
                column["key"]: row_values[column_index]
                for column_index, column in enumerate(data_columns)
                if column_index < len(row_values)
            }
            if not safe_row_command:
                record[row_key] = f"{widget_id}-row-{row_index + 1}"
            if len(row_values) > len(data_columns):
                record["x-avui2-extra-cells"] = row_values[len(data_columns) :]
                actions.append(
                    MigrationAction(
                        "legacy.table-row.manual",
                        MigrationConfidence.LOW,
                        f"{path}/rows/{row_index}",
                        "cells without a declared legacy column were retained in the row as extension data",
                        True,
                    )
                )
            table_values.append(record)
        model_name = names.allocate(f"{widget_id}-model", "legacy-table-model")
        models[model_name] = {
            "type": "table",
            "key": row_key,
            "columns": columns,
            "values": table_values,
        }
        widget["model"] = f"model:{model_name}"
        show_headers = source.get("show_headers", source.get("show_header"))
        if isinstance(show_headers, bool):
            widget["header"] = show_headers
        if isinstance(source.get("grid_visible"), bool):
            widget["grid"] = source["grid_visible"]
        selection = _sequence(source.get("selection"))
        if selection:
            widget["selection"] = "multi_row" if len(selection) > 1 else "row"
        if "selection" in source:
            widget["x-avui2-selection"] = selection
        for member in ("current_row", "selected_row"):
            if member in source:
                widget[f"x-avui2-{member.replace('_', '-')}"] = source[member]
        if any(
            member in source for member in ("current_row", "selected_row", "selection")
        ):
            actions.append(
                MigrationAction(
                    "legacy.table-state.manual",
                    MigrationConfidence.MEDIUM,
                    path,
                    "legacy index-based table cursor and selection were retained as extension data; restore them by stable row key after review",
                    True,
                )
            )
    elif widget_type == "text-view":
        content = _text(source.get("content"))
        model_name = names.allocate(f"{widget_id}-model", "legacy-text-model")
        models[model_name] = {
            "type": "stream",
            "buffer": {
                "capacity": max(1, len(content.splitlines()) or 1),
                "eviction": "drop-oldest",
            },
            "values": [content] if content else [],
        }
        widget["model"] = f"model:{model_name}"
        widget["wrap"] = (
            "word" if source.get("wrap_text", True) is not False else "none"
        )
        if source.get("read_only", True) is False:
            widget["x-avui2-editable"] = True
            actions.append(
                MigrationAction(
                    "legacy.text-editing.manual",
                    MigrationConfidence.MEDIUM,
                    path,
                    "legacy editable TextBox content was preserved in a read-only TextView; choose an application-owned TextArea buffer before re-enabling edits",
                    True,
                )
            )

    for member in ("filters", "sort_key"):
        retained = source.get(member)
        if retained not in (None, "", [], {}):
            widget[f"x-avui2-{member.replace('_', '-')}"] = retained
            actions.append(
                MigrationAction(
                    "legacy.behavior.manual",
                    MigrationConfidence.LOW,
                    f"{path}/{member}",
                    f"legacy {member!r} behavior was retained as inert extension data and requires a registered v1 equivalent",
                    True,
                )
            )

    if legacy_type in ARCHIVED_WIDGET_TYPES:
        actions.append(
            MigrationAction(
                "legacy.widget.mapped",
                MigrationConfidence.HIGH,
                path,
                f"{legacy_type} was mapped to v1 widget type {widget_type}",
            )
        )

    known_fields = {
        "alignment",
        "background_color",
        "class",
        "columns",
        "command",
        "content",
        "current_index",
        "current_row",
        "current_value",
        "enabled",
        "filters",
        "foreground_color",
        "frame",
        "grid_visible",
        "id",
        "items",
        "label",
        "marquee",
        "max_length",
        "max_value",
        "min_value",
        "position",
        "read_only",
        "rows",
        "selection",
        "selected_row",
        "show_header",
        "show_headers",
        "size",
        "sort_key",
        "state",
        "tags",
        "text",
        "type",
        "visible",
        "wrap_text",
    }
    _preserve_unmapped(source, known_fields, widget, path, actions)

    if "position" in source or "size" in source:
        actions.append(
            MigrationAction(
                "legacy.geometry.responsive",
                MigrationConfidence.MEDIUM,
                path,
                "absolute geometry was retained as extension metadata; the widget now participates in responsive Stack layout",
                True,
            )
        )
    if "foreground_color" in source or "background_color" in source:
        actions.append(
            MigrationAction(
                "legacy.style.manual",
                MigrationConfidence.MEDIUM,
                path,
                "legacy enum/raw color values were retained as extension metadata and need semantic theme mapping",
                True,
            )
        )
    if "state" in source or "visible" in source:
        actions.append(
            MigrationAction(
                "legacy.state.manual",
                MigrationConfidence.MEDIUM,
                path,
                "monolithic legacy state/visibility was retained as extension metadata for orthogonal-state review",
                True,
            )
        )
    _callback_actions(source, path, actions)
    _migrate_command(
        source,
        path=path,
        widget=widget,
        widget_type=widget_type,
        widget_id=widget_id,
        names=names,
        providers=providers,
        models=models,
        bindings=bindings,
        actions=actions,
    )
    return widget, widget_type in {"list-view", "table", "text-view"} or (
        widget_type == "button" and widget.get("disabled") is not True
    )


def _bounded_text(value: object, limit: int = 160) -> str:
    text = value if isinstance(value, str) else repr(value)
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def _avui1_handler_actions(
    handlers: Mapping[str, Any], actions: list[MigrationAction]
) -> None:
    for name in sorted(handlers, key=str):
        reference = handlers[name]
        if isinstance(reference, str) and "pickle" in reference.lower():
            detail = (
                "serialized pickle/IPC handler reference "
                f"{_bounded_text(reference)!r} is forbidden in avui.app/v1"
            )
        elif isinstance(reference, str):
            detail = (
                "serialized handler reference "
                f"{_bounded_text(reference)!r} requires an arbitrary import"
            )
        else:
            detail = "non-textual serialized handler value cannot be migrated"
        actions.append(
            MigrationAction(
                "legacy.behavior.manual",
                MigrationConfidence.LOW,
                f"/handlers/{_bounded_text(name, 64)}",
                f"{detail}; it was retained as inert extension data, never "
                "imported or evaluated, and must be replaced by a registered "
                "allowlisted handler name (AVUI-MAINT-024)",
                True,
            )
        )


def _avui1_state_action(
    state: object, path: str, actions: list[MigrationAction]
) -> None:
    if not isinstance(state, Mapping) or not state:
        return
    fields = ", ".join(sorted(str(key) for key in state))[:200]
    actions.append(
        MigrationAction(
            "legacy.state.manual",
            MigrationConfidence.MEDIUM,
            path,
            f"monolithic ComponentState fields ({fields}) were retained as "
            "extension data; map them to orthogonal lifecycle/visibility/"
            "enablement/availability/focus dimensions after review",
            True,
        )
    )


def _migrate_avui1_window(
    raw_window: object,
    *,
    window_index: int,
    window_path: str,
    names: _Names,
    providers: dict[str, Any],
    models: dict[str, Any],
    bindings: list[dict[str, Any]],
    actions: list[MigrationAction],
) -> tuple[str, dict[str, Any]]:
    window = _mapping(raw_window)
    if window is None:
        raise ConfigMigrationError(
            "legacy window entry must be a mapping",
            code="config.migration_source_invalid",
            context={"window_index": window_index},
        )
    view_name = names.allocate(
        window.get("id") or window.get("title"), f"window-{window_index + 1}"
    )
    frame_id = names.allocate(f"{view_name}-frame", "legacy-frame")
    stack_id = names.allocate(f"{view_name}-content", "legacy-content")
    children: list[dict[str, Any]] = []
    child_tracks: list[str] = []
    focus: str | None = None
    unmapped: dict[str, Any] = {}
    if _text(window.get("class")) not in {"", "Window"}:
        unmapped["class"] = window["class"]
    for key, value in window.items():
        if str(key) not in {"class", "components", "dim", "id", "pos", "tags", "title"}:
            unmapped[str(key)] = value
    retained_components: list[Any] = []
    for component_index, raw_component in enumerate(
        _sequence(window.get("components"))
    ):
        component = _mapping(raw_component)
        component_path = f"{window_path}/components/{component_index}"
        if component is None:
            actions.append(
                MigrationAction(
                    "legacy.widget.manual",
                    MigrationConfidence.LOW,
                    component_path,
                    "non-mapping serialized component was omitted and requires manual reconstruction",
                    True,
                )
            )
            continue
        legacy_class = _text(component.get("class"))
        if legacy_class in ARCHIVED_WIDGET_TYPES:
            adapted = {
                key: value
                for key, value in component.items()
                if key not in {"pos", "dim"}
            }
            if "pos" in component:
                adapted["position"] = component["pos"]
            if "dim" in component:
                adapted["size"] = component["dim"]
            widget, focusable = _migrate_component(
                adapted,
                path=component_path,
                names=names,
                providers=providers,
                models=models,
                bindings=bindings,
                actions=actions,
            )
            children.append(widget)
            legacy_height = _sequence(component.get("dim"))
            child_tracks.append(
                f"cells({min(legacy_height[1], 4096)})"
                if len(legacy_height) > 1
                and type(legacy_height[1]) is int
                and legacy_height[1] > 0
                else "auto"
            )
            if focus is None and focusable:
                focus = widget["id"]
            continue
        detail = (
            f"unknown serialized class {legacy_class!r}"
            if legacy_class
            else "serialized component without a class"
        )
        actions.append(
            MigrationAction(
                "legacy.widget.manual",
                MigrationConfidence.LOW,
                component_path,
                f"{detail} was flagged for manual migration, retained as inert "
                "extension data, and never emitted as a placeholder "
                "(Table 16.16 save_layout row)",
                True,
            )
        )
        _avui1_state_action(component.get("state"), f"{component_path}/state", actions)
        if "pos" in component or "dim" in component:
            actions.append(
                MigrationAction(
                    "legacy.geometry.responsive",
                    MigrationConfidence.MEDIUM,
                    component_path,
                    "absolute component geometry was retained as extension data; "
                    "the component requires manual migration and responsive "
                    "layout review",
                    True,
                )
            )
        retained_components.append(component)
    if retained_components:
        unmapped["components"] = retained_components
    frame: dict[str, Any] = {
        "type": "frame",
        "id": frame_id,
        "title": _text(window.get("title"), view_name),
        "children": [
            {
                "type": "stack",
                "id": stack_id,
                "axis": "vertical",
                "gap": 1,
                "tracks": child_tracks,
                "children": children,
            }
        ],
    }
    window_tags = _tags(window.get("tags"))
    if window_tags:
        frame["tags"] = window_tags
    view: dict[str, Any] = {
        "id": view_name,
        "children": [frame],
    }
    if focus is not None:
        view["focus"] = focus
    if "pos" in window:
        view["x-avui2-position"] = window["pos"]
    if "dim" in window:
        view["x-avui2-size"] = window["dim"]
    if "pos" in window or "dim" in window:
        actions.append(
            MigrationAction(
                "legacy.window.responsive",
                MigrationConfidence.MEDIUM,
                window_path,
                "window geometry (pos, dim) was retained as extension metadata "
                "and mapped to a responsive view",
                True,
            )
        )
    actions.append(
        MigrationAction(
            "legacy.behavior.manual",
            MigrationConfidence.MEDIUM,
            window_path,
            "legacy Window was mapped to a View with a Frame by inferred role; "
            "review the role assignment (Table 16.16 Window row)",
            True,
        )
    )
    if unmapped:
        view["x-avui2-unmapped"] = unmapped
    return view_name, view


def _migrate_avui1_document(
    root: Mapping[str, Any],
    *,
    source: str,
    canonical_target: str,
) -> MigrationResult:
    """Transform an original-AVUI (``avui1-legacy``) document purely to v1."""

    names = _Names()
    providers: dict[str, Any] = {}
    models: dict[str, Any] = {}
    bindings: list[dict[str, Any]] = []
    actions: list[MigrationAction] = [
        MigrationAction(
            "legacy.dialect.detected",
            MigrationConfidence.HIGH,
            "",
            "recognized avui1-legacy",
        )
    ]
    unmapped: dict[str, Any] = {
        str(key): value
        for key, value in root.items()
        if key not in {"application", "handlers", "windows"}
    }
    handlers = root.get("handlers")
    if isinstance(handlers, Mapping):
        _avui1_handler_actions(handlers, actions)
        unmapped["handlers"] = handlers
    if "focus_order" in unmapped:
        order = ", ".join(
            _bounded_text(item, 64) for item in _sequence(unmapped["focus_order"])
        )[:200]
        actions.append(
            MigrationAction(
                "legacy.state.manual",
                MigrationConfidence.MEDIUM,
                "/focus_order",
                f"example-managed focus list ({order}) was removed; the "
                "centralized focus manager owns traversal and the order "
                "requires AC-05 review",
                True,
            )
        )
    views: dict[str, Any] = {}
    for window_index, raw_window in enumerate(_sequence(root.get("windows"))):
        view_name, view = _migrate_avui1_window(
            raw_window,
            window_index=window_index,
            window_path=f"/windows/{window_index}",
            names=names,
            providers=providers,
            models=models,
            bindings=bindings,
            actions=actions,
        )
        views[view_name] = view
    application: dict[str, Any] = {
        "name": _text(root.get("application"), "Migrated AVUI1 application"),
        "id": "local.avui1-migration",
        "profile": "dashboard",
        "metadata": {
            "legacy_dialect": LegacyDialect.AVUI1_LEGACY.value,
            "legacy_source": source,
        },
    }
    if unmapped:
        application["x-avui2-unmapped"] = unmapped
    document: dict[str, Any] = {
        "schema": canonical_target,
        "application": application,
        "views": views,
    }
    if providers:
        document["providers"] = providers
    if models:
        document["models"] = models
    if bindings:
        document["bindings"] = bindings
    report = MigrationReport(
        source, canonical_target, LegacyDialect.AVUI1_LEGACY, tuple(actions)
    )
    return MigrationResult(document, report)


def migrate_legacy_document(
    value: object,
    *,
    source: str = "<memory>",
    target: str = TARGET_SCHEMA,
) -> MigrationResult:
    """Purely transform a recognized legacy document without mutating it."""

    canonical_target = _canonical_target(target)
    dialect = detect_legacy_dialect(value)
    root = _mapping(value)
    assert root is not None
    if dialect is LegacyDialect.AVUI1_LEGACY:
        return _migrate_avui1_document(
            root, source=source, canonical_target=canonical_target
        )
    legacy_windows = (
        _sequence(root.get("windows"))
        if dialect is LegacyDialect.SYSTEM_MONITOR
        else [root]
    )
    names = _Names()
    providers: dict[str, Any] = {}
    models: dict[str, Any] = {}
    bindings: list[dict[str, Any]] = []
    views: dict[str, Any] = {}
    actions: list[MigrationAction] = [
        MigrationAction(
            "legacy.dialect.detected",
            MigrationConfidence.HIGH,
            "",
            f"recognized {dialect.value}",
        )
    ]
    app_name = "Migrated AVUI2 application"

    for window_index, raw_window in enumerate(legacy_windows):
        window = _mapping(raw_window)
        if window is None:
            raise ConfigMigrationError(
                "legacy window entry must be a mapping",
                code="config.migration_source_invalid",
                context={"window_index": window_index},
            )
        if window_index == 0:
            app_name = _text(window.get("name"), app_name)
        window_path = (
            f"/windows/{window_index}"
            if dialect is LegacyDialect.SYSTEM_MONITOR
            else ""
        )
        view_name = names.allocate(window.get("id"), f"window-{window_index + 1}")
        children: list[dict[str, Any]] = []
        child_tracks: list[str] = []
        focus: str | None = None
        components = _sequence(window.get("components"))
        indexed = list(enumerate(components))
        indexed.sort(
            key=lambda pair: (
                _sequence(pair[1].get("position"))[1]
                if isinstance(pair[1], Mapping)
                and len(_sequence(pair[1].get("position"))) > 1
                and isinstance(_sequence(pair[1].get("position"))[1], (int, float))
                else pair[0],
                pair[0],
            )
        )
        for component_index, raw_component in indexed:
            component = _mapping(raw_component)
            if component is None:
                actions.append(
                    MigrationAction(
                        "legacy.widget.manual",
                        MigrationConfidence.LOW,
                        f"{window_path}/components/{component_index}",
                        "non-mapping component was omitted",
                        True,
                    )
                )
                continue
            widget, focusable = _migrate_component(
                component,
                path=f"{window_path}/components/{component_index}",
                names=names,
                providers=providers,
                models=models,
                bindings=bindings,
                actions=actions,
            )
            children.append(widget)
            legacy_size = _sequence(component.get("size"))
            legacy_height = legacy_size[1] if len(legacy_size) > 1 else None
            child_tracks.append(
                f"cells({min(legacy_height, 4096)})"
                if type(legacy_height) is int and legacy_height > 0
                else "auto"
            )
            if focus is None and focusable:
                focus = widget["id"]
        stack_id = names.allocate(f"{view_name}-content", "legacy-content")
        frame_id = names.allocate(f"{view_name}-frame", "legacy-frame")
        frame: dict[str, Any] = {
            "type": "frame",
            "id": frame_id,
            "title": _text(window.get("name"), view_name),
            "children": [
                {
                    "type": "stack",
                    "id": stack_id,
                    "axis": "vertical",
                    "gap": 1,
                    "tracks": child_tracks,
                    "children": children,
                }
            ],
        }
        window_tags = _tags(window.get("tags"))
        if window_tags:
            frame["tags"] = window_tags
        view: dict[str, Any] = {
            "id": view_name,
            "children": [frame],
        }
        if focus is not None:
            view["focus"] = focus
        view.update(_legacy_extensions(window))
        _preserve_unmapped(
            window,
            {"components", "id", "name", "position", "size", "tags"},
            view,
            window_path,
            actions,
        )
        views[view_name] = view
        if "position" in window or "size" in window:
            actions.append(
                MigrationAction(
                    "legacy.window.responsive",
                    MigrationConfidence.MEDIUM,
                    window_path,
                    "window geometry was retained as extension metadata and mapped to a responsive view",
                    True,
                )
            )

    document: dict[str, Any] = {
        "schema": canonical_target,
        "application": {
            "name": app_name,
            "id": "local.avui2-migration",
            "profile": "dashboard",
            "metadata": {"legacy_dialect": dialect.value, "legacy_source": source},
        },
        "views": views,
    }
    if providers:
        document["providers"] = providers
    if models:
        document["models"] = models
    if bindings:
        document["bindings"] = bindings
    report = MigrationReport(source, canonical_target, dialect, tuple(actions))
    return MigrationResult(document, report)


__all__ = [
    "ConfigMigrationError",
    "LegacyDialect",
    "MIGRATION_REPORT_SCHEMA",
    "MigrationAction",
    "MigrationConfidence",
    "MigrationReport",
    "MigrationResult",
    "TARGET_SCHEMA",
    "detect_legacy_dialect",
    "migrate_legacy_document",
]
