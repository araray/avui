#!/usr/bin/env python3
"""Generate the shared AVUI declarative schema, profiles, and lint catalog.

The Python data model in this file is the single source for the published
artifact consumed by AVUI/C++ and AVUI/Python (AVUI-CFG-003/006).  Keep model
changes here; generated JSON files are checked for drift in tests/CI.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
APP_OUTPUTS = (
    ROOT / "schemas" / "avui.app.v1.schema.json",
    ROOT / "python" / "avui" / "schemas" / "avui.app.v1.schema.json",
)
PROFILE_OUTPUTS = (
    ROOT / "schemas" / "avui.profiles.v1.json",
    ROOT / "python" / "avui" / "schemas" / "avui.profiles.v1.json",
)
LINT_OUTPUTS = (
    ROOT / "schemas" / "avui.lints.v1.json",
    ROOT / "python" / "avui" / "schemas" / "avui.lints.v1.json",
)

Json = dict[str, Any]


def string(
    *,
    pattern: str | None = None,
    minimum: int | None = None,
    maximum: int | None = None,
) -> Json:
    value: Json = {"type": "string"}
    if pattern is not None:
        value["pattern"] = pattern
    if minimum is not None:
        value["minLength"] = minimum
    if maximum is not None:
        value["maxLength"] = maximum
    return value


def array(
    items: Json,
    *,
    unique: bool = False,
    maximum_items: int | None = None,
) -> Json:
    value: Json = {"type": "array", "items": items}
    if unique:
        value["uniqueItems"] = True
    if maximum_items is not None:
        value["maxItems"] = maximum_items
    return value


def strict_object(
    properties: dict[str, Json],
    *,
    required: tuple[str, ...] = (),
    extensions: bool = True,
) -> Json:
    value: Json = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        value["required"] = list(required)
    if extensions:
        value["patternProperties"] = {r"^x-[A-Za-z0-9][A-Za-z0-9._-]*$": True}
    return value


def ref(name: str) -> Json:
    return {"$ref": f"#/$defs/{name}"}


def generated_schema() -> Json:
    max_binding_seconds = 9_223_372_036_854_774
    max_binding_transforms = 4_096
    max_binding_queue_depth = 1_000_000
    max_uint32 = 2**32 - 1
    identifier = string(pattern=r"^[A-Za-z][A-Za-z0-9._/-]{0,127}$")
    alias = string(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    registered_type = string(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
    reference = string(
        pattern=(
            r"^(provider|model|widget|command|theme|transform):"
            r"[A-Za-z][A-Za-z0-9._/-]{0,255}$"
        )
    )
    nonnegative_number: Json = {"type": "number", "minimum": 0}
    positive_number: Json = {"type": "number", "exclusiveMinimum": 0}
    positive_integer: Json = {"type": "integer", "minimum": 1}

    retry = strict_object(
        {
            "max": positive_integer,
            "backoff": {"enum": ["exponential", "fixed"]},
            "base": positive_number,
            "cap": positive_number,
        }
    )
    buffer = strict_object(
        {
            "capacity": positive_integer,
            "eviction": {"enum": ["drop-oldest", "drop-newest", "block", "summarize"]},
        }
    )
    parser = strict_object(
        {
            "kind": {
                "enum": [
                    "raw",
                    "lines",
                    "columns",
                    "csv",
                    "tsv",
                    "json",
                    "jsonl",
                    "regex",
                    "kv",
                    "proc",
                    "passthrough",
                ]
            },
            "keep_raw": {"type": "boolean"},
            "strip": {"type": "boolean"},
            "skip_empty": {"type": "boolean"},
            "skip_pattern": string(),
            "header": {
                "oneOf": [
                    {"type": "boolean"},
                    array(string(minimum=1), unique=True),
                ]
            },
            "sep": string(minimum=1),
            "maxsplit": {"type": "integer", "minimum": 0},
            "skip_rows": {"type": "integer", "minimum": 0},
            "short_rows": {"enum": ["pad", "skip"]},
            "names": array(string(minimum=1), unique=True),
            "delimiter": string(minimum=1, maximum=1),
            "quotechar": string(minimum=1, maximum=1),
            "dialect": {"enum": ["excel"]},
            "path": string(),
            "array": {"type": "boolean"},
            "strict": {"type": "boolean"},
            "pattern": string(minimum=1),
            "multiline": {"type": "boolean"},
            "on_nomatch": {"enum": ["skip", "raw", "error"]},
            "pair_sep": string(minimum=1),
            "unquote": {"type": "boolean"},
            "format": {"enum": ["stat", "meminfo"]},
        }
    )
    test_step = strict_object(
        {
            "delay_ms": {"type": "integer", "minimum": 0, "maximum": 2**63 - 1},
            "kind": {
                "enum": [
                    "value",
                    "degraded",
                    "error",
                    "spawn-failure",
                    "timeout",
                    "mid-stream-kill",
                    "overflow",
                    "flood",
                    "gap",
                    "wait",
                ]
            },
            "value": True,
            "error": string(),
            "count": {"type": "integer", "minimum": 0, "maximum": 65_536},
            "exit_code": {
                "type": "integer",
                "minimum": -(2**31),
                "maximum": 2**31 - 1,
            },
            "malformed": {
                "type": "integer",
                "minimum": 0,
                "maximum": 2**64 - 1,
            },
        }
    )
    provider = strict_object(
        {
            "type": registered_type,
            "value": True,
            "path": string(minimum=1),
            "mode": {"enum": ["read", "tail", "pull", "push"]},
            "max_bytes": positive_integer,
            "metric": string(minimum=1),
            "argv": array(string()),
            "cmd": string(minimum=1),
            "command": string(minimum=1),
            "shell": {"type": "boolean"},
            "cwd": string(minimum=1),
            "env": {"type": "object", "additionalProperties": string()},
            "env_clear": {"type": "boolean"},
            "max_output": positive_integer,
            "stderr": {"enum": ["capture", "log", "merge", "ignore"]},
            "ok_exit_codes": array({"type": "integer"}, unique=True),
            "encoding": string(minimum=1),
            "errors": {"enum": ["strict", "replace", "ignore"]},
            "kill_grace_ms": {"type": "integer", "minimum": 0},
            "interval": positive_number,
            "interval_from": {"enum": ["completion", "start"]},
            "initial_delay": nonnegative_number,
            "run_on_start": {"type": "boolean"},
            "timeout": positive_number,
            "jitter": {"type": "number", "minimum": 0, "maximum": 1},
            "retry": retry,
            "stale_after": positive_number,
            "overlap": {"enum": ["skip", "queue", "parallel", "kill"]},
            "max_parallel": positive_integer,
            "coalesce": {"enum": ["latest-value", "append-concat", "none"]},
            "parser": parser,
            "merge": {"enum": ["replace", "append", "upsert"]},
            "buffer": buffer,
            "sandbox_hook": string(minimum=1),
            "steps": array(test_step, maximum_items=65_536),
            "repeat": {"type": "boolean"},
            "channel": string(minimum=1),
            "sources": array(reference),
            "sync": {"enum": ["latest-all", "latest-any", "sequence-window"]},
            "url": string(minimum=1),
            "socket": string(minimum=1),
        },
        required=("type",),
    )
    column = strict_object(
        {
            "key": identifier,
            "name": string(minimum=1),
            "type": string(minimum=1),
            "width": {"type": ["string", "integer", "number"]},
            "sortable": {"type": "boolean"},
            "filterable": {"type": "boolean"},
            "hidden": {"type": "boolean"},
        },
        required=("key",),
    )
    model = strict_object(
        {
            "type": {
                "enum": [
                    "scalar",
                    "object",
                    "keyed-list",
                    "selection",
                    "tree",
                    "table",
                    "validation",
                    "stream",
                ]
            },
            "value": True,
            "values": {"type": ["array", "object"]},
            "value_type": string(minimum=1),
            "key": identifier,
            "node_key": identifier,
            "parent_key": identifier,
            "host": reference,
            "keys": array(string()),
            "columns": array(column),
            "buffer": buffer,
        },
        required=("type",),
    )
    binding_update = strict_object(
        {
            "mode": {
                "enum": ["latest-value", "every-sample", "sample-every-N", "window"]
            },
            "n": {"type": "integer", "minimum": 1, "maximum": max_uint32},
            "window": {
                "type": "number",
                "exclusiveMinimum": 0,
                "maximum": max_binding_seconds,
            },
        },
        required=("mode",),
    )
    binding_queue = strict_object(
        {
            "depth": {
                "type": "integer",
                "minimum": 1,
                "maximum": max_binding_queue_depth,
            },
            "overflow": {"enum": ["coalesce-latest", "drop-oldest", "pause-upstream"]},
        }
    )
    binding = strict_object(
        {
            "id": identifier,
            "source": reference,
            "target": reference,
            "type": string(minimum=1),
            "direction": {"enum": ["one-way", "one-way-to-source", "two-way"]},
            "transform": array(
                string(maximum=4_096), maximum_items=max_binding_transforms
            ),
            "on_null": {"enum": ["skip", "fallback", "error"]},
            "fallback": True,
            "on_error": {
                "enum": [
                    "keep-last-good",
                    "assign-fallback",
                    "mark-target-error",
                    "disable-binding",
                    "fail-application",
                ]
            },
            "merge": {"enum": ["replace", "append", "upsert"]},
            "stale_after": {
                "type": "number",
                "exclusiveMinimum": 0,
                "maximum": max_binding_seconds,
            },
            "update": binding_update,
            "queue": binding_queue,
            "validate": {"type": "object"},
        },
        required=("id", "source", "target"),
    )
    widget: Json = strict_object(
        {
            "type": registered_type,
            "id": identifier,
            "tags": array(string(minimum=1), unique=True),
            "classes": array(string(minimum=1), unique=True),
            "style": {"type": "object"},
            "constraints": {"type": "object"},
            "children": array(ref("widget")),
            "body": {"anyOf": [string(), ref("widget")]},
            "slots": {
                "type": "object",
                "propertyNames": identifier,
                "additionalProperties": ref("widget"),
            },
        },
        required=("type", "id"),
    )
    # Widget-specific properties belong to the registered per-type schema at
    # stage 6. Stage 5 owns the common recursive tree shape.
    widget["additionalProperties"] = True
    view = strict_object(
        {
            "id": identifier,
            "children": array(ref("widget")),
            "slots": {
                "type": "object",
                "propertyNames": identifier,
                "additionalProperties": ref("widget"),
            },
            "focus": string(minimum=1),
        }
    )
    command_agent = {
        "oneOf": [
            strict_object(
                {"exposure": {"enum": ["local", "safe"]}},
                required=("exposure",),
            ),
            strict_object(
                {
                    "exposure": {"const": "provider"},
                    "provider": {
                        "type": "string",
                        "pattern": r"^provider:[A-Za-z0-9._/-]+$",
                    },
                },
                required=("exposure", "provider"),
            ),
        ]
    }
    command = strict_object(
        {
            "command": reference,
            "args": {"type": "object"},
            "title": string(minimum=1),
            "description": string(),
            "agent": command_agent,
            "capabilities": {
                **array(
                    string(
                        pattern=r"^[a-z0-9_-]+(?:\.[a-z0-9_-]+)*$",
                        maximum=32,
                    ),
                    unique=True,
                ),
                "maxItems": 64,
            },
        },
        required=("command",),
    )
    keymap = strict_object(
        {"key": string(minimum=1), "command": reference, "when": string()},
        required=("key", "command"),
    )
    theme = strict_object(
        {
            "name": string(minimum=1),
            "path": string(minimum=1),
            "styles": {"type": "object"},
            "tokens": {"type": "object"},
            "version": string(minimum=1),
        }
    )
    persistence_field = strict_object(
        {
            "key": string(minimum=1),
            "type": string(minimum=1),
            "default": True,
            "sensitivity": {"enum": ["public", "internal", "sensitive", "secret"]},
        },
        required=("key", "type", "default", "sensitivity"),
    )
    plugin = strict_object(
        {
            "name": identifier,
            "version": string(minimum=1),
            "path": string(minimum=1),
            "capabilities": array(string(minimum=1), unique=True),
        },
        required=("name",),
    )
    control_common: Json = {
        "enabled": {"type": "boolean"},
        "capabilities": array(string(minimum=1), unique=True),
        "listen": string(minimum=1),
    }
    mcp_control_endpoint = strict_object(
        {
            **control_common,
            "transport": {"enum": ["stdio", "streamable-http", "websocket"]},
        }
    )
    ahp_control_endpoint = strict_object(
        {
            **control_common,
            "transport": {"enum": ["ipc", "message-port", "websocket"]},
            "channels": array(string(minimum=1), unique=True),
        }
    )
    approval_timeout_rule = strict_object(
        {
            "timeout_ms": {
                "type": "integer",
                "minimum": 1_000,
                "maximum": 300_000,
            },
            "on_timeout": {"enum": ["deny", "allow"]},
        },
        required=("timeout_ms", "on_timeout"),
    )
    approval_request_classes = (
        "inspect",
        "list",
        "get",
        "watch",
        "command.invoke",
        "property.set",
        "focus.set",
        "selection.apply",
        "scroll.to",
        "input.inject",
        "provider.refresh",
        "binding.update",
        "model.export",
        "snapshot.capture",
        "snapshot.restore",
        "approval.decide",
        "lifecycle.control",
    )
    approval_settings = strict_object(
        {
            "remembered": {"type": "boolean", "default": False},
            "remembered_ttl_ms": {
                "type": "integer",
                "minimum": 60_000,
                "maximum": 31_536_000_000,
                "default": 86_400_000,
            },
            "timeouts": strict_object(
                {
                    "default": approval_timeout_rule,
                    **{
                        request_class: approval_timeout_rule
                        for request_class in approval_request_classes
                    },
                }
            ),
        }
    )

    definitions: dict[str, Json] = {
        "application": strict_object(
            {
                "name": string(minimum=1),
                "id": string(
                    pattern=(
                        r"^[A-Za-z][A-Za-z0-9-]*(?:\."
                        r"[A-Za-z][A-Za-z0-9-]*)+$"
                    )
                ),
                "profile": {
                    "enum": [
                        "core",
                        "dashboard",
                        "agent-repl",
                        "embedded-minimal",
                        "restricted",
                        "trusted",
                    ]
                },
                "version": string(
                    pattern=r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$"
                ),
                "description": string(),
                "metadata": {"type": "object"},
            },
            required=("name", "id", "profile"),
        ),
        "import": strict_object(
            {"from": string(minimum=1), "as": alias}, required=("from",)
        ),
        "settings": strict_object(
            {
                "target_fps": {"type": "integer", "minimum": 1, "maximum": 120},
                "interrupt": strict_object(
                    {
                        "enabled": {"type": "boolean"},
                        "double_press_window_ms": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 60_000,
                        },
                        "idle_hint": string(minimum=1, maximum=4096),
                        "confirmation_prompt": string(minimum=1, maximum=4096),
                        "last_resort_shutdown_when_confirmation_unavailable": {
                            "type": "boolean"
                        },
                    }
                ),
                "persist": {"type": "boolean"},
                "agent_model": strict_object(
                    {
                        "provider": string(
                            pattern=(
                                r"^provider:"
                                r"[A-Za-z][A-Za-z0-9._/-]{0,255}$"
                            )
                        ),
                        "parameters": {
                            "type": "object",
                            "maxProperties": 128,
                        },
                    },
                    required=("provider",),
                ),
                "approvals": approval_settings,
                "log": string(minimum=1),
                "colors": {"enum": ["auto", "mono", "8", "16", "256", "truecolor"]},
                "clipboard_write": {"enum": ["off", "bounded"], "default": "off"},
                "unknown_keys": {"enum": ["error", "warn"]},
                "capabilities": array(string(minimum=1), unique=True),
                "lint": strict_object(
                    {"disable": array(string(pattern=r"^AVL-[A-Z0-9-]+$"), unique=True)}
                ),
            }
        ),
        "provider": provider,
        "model": model,
        "binding": binding,
        "widget": widget,
        "view": view,
        "command": command,
        "keymap": keymap,
        "theme": theme,
        "persistence": strict_object(
            {
                "fields": array(persistence_field),
                "path": string(minimum=1),
                "max_size_bytes": {
                    "type": "integer",
                    "minimum": 1024,
                    "default": 16 * 1024 * 1024,
                },
                "write_interval": {
                    "type": "number",
                    "minimum": 1.0,
                    "default": 5.0,
                },
                "multi_instance": {
                    "enum": ["disable", "per-instance"],
                    "default": "disable",
                },
            },
            required=("fields",),
        ),
        "plugin": plugin,
        "control": strict_object(
            {"mcp": mcp_control_endpoint, "ahp": ahp_control_endpoint}
        ),
    }

    top = strict_object(
        {
            "schema": {"const": "avui.app/v1"},
            "application": ref("application"),
            "imports": array(ref("import")),
            "settings": ref("settings"),
            "providers": {
                "type": "object",
                "propertyNames": identifier,
                "additionalProperties": ref("provider"),
            },
            "models": {
                "type": "object",
                "propertyNames": identifier,
                "additionalProperties": ref("model"),
            },
            "transforms": {
                "type": "object",
                "propertyNames": identifier,
                "additionalProperties": string(minimum=1),
            },
            "bindings": array(ref("binding")),
            "commands": {
                "type": "object",
                "propertyNames": identifier,
                "additionalProperties": ref("command"),
            },
            "keymaps": array(ref("keymap")),
            "themes": array(ref("theme")),
            "views": {
                "type": "object",
                "propertyNames": identifier,
                "additionalProperties": ref("view"),
            },
            "persistence": ref("persistence"),
            "plugins": array(ref("plugin")),
            "control": ref("control"),
        },
        required=("schema", "application"),
    )
    top.update(
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "https://avui.dev/schemas/avui.app.v1.schema.json",
            "title": "AVUI declarative application",
            "description": "Generated shared structural model for avui.app/v1",
            "x-avui-schema": "avui.app/v1",
            "$defs": definitions,
        }
    )
    return top


def generated_profiles() -> Json:
    """Return the closed profile matrix owned by AVUI-CFG-024.

    Type allowlists are effective (not inheritance deltas), which keeps a
    denial visible to editors without making them reimplement inheritance.
    ``extends`` remains normative for defaults and capability policy. The
    matrix is conservative until the file-14 permission surface is ratified:
    trusted capabilities are allowlisted, never ambient grants.
    """

    baseline_widgets = [
        "button",
        "dock",
        "flex",
        "frame",
        "grid",
        "label",
        "list-view",
        "overlay",
        "progress-bar",
        "scroll-view",
        "split",
        "stack",
        "table",
        "tabs",
        "text-area",
        "text-input",
        "text-view",
    ]
    staged_form_widgets = ["checkbox", "radio-group", "toggle"]
    staged_dashboard_widgets = [
        "canvas",
        "markdown-view",
        "notification-center",
        "status-bar",
        "tree-view",
    ]
    staged_selection_widgets = ["command-palette", "menu", "select"]
    staged_dialog_widgets = ["dialog"]
    agent_profile_widgets = [
        "agent-approval",
        "agent-composer",
        "agent-diff-view",
        "agent-graph",
        "agent-tool-inspector",
        "agent-transcript",
    ]
    dashboard_widgets = sorted(baseline_widgets + staged_dashboard_widgets)
    agent_widgets = sorted(
        dashboard_widgets
        + staged_selection_widgets
        + staged_dialog_widgets
        + agent_profile_widgets
    )
    all_widgets = sorted(agent_widgets + staged_form_widgets)
    inert_providers = [
        "channel",
        "combined",
        "file",
        "static",
        "system",
        "test",
        "timer",
    ]
    process_providers = ["command", "command-stream"]
    optional_providers = ["http", "stream-socket"]

    def capabilities(
        *,
        process: str = "denied",
        shell: str = "denied",
        network: str = "denied",
        plugins: str = "denied",
        packages: str = "denied",
        control: str = "denied",
        secrets: str = "denied",
    ) -> dict[str, str]:
        return {
            "control.ahp": control,
            "control.mcp": control,
            "network.http": network,
            "packages.load": packages,
            "plugins.load": plugins,
            "process.execute": process,
            "process.shell": shell,
            "secrets.read": secrets,
        }

    def profile(
        *,
        extends: str | None,
        providers: list[str],
        caps: dict[str, str],
        widgets: list[str] = baseline_widgets,
        target_fps: int = 30,
    ) -> Json:
        value: Json = {
            "widgets": {"allow": widgets},
            "providers": {"allow": sorted(providers)},
            "capabilities": caps,
            "defaults": {"target_fps": target_fps, "unknown_keys": "error"},
        }
        if extends is not None:
            value["extends"] = extends
        return value

    profiles: dict[str, Json] = {
        "embedded-minimal": profile(
            extends=None,
            providers=inert_providers,
            caps=capabilities(),
        ),
        "core": profile(
            extends="embedded-minimal",
            providers=inert_providers + process_providers,
            caps=capabilities(process="allowlisted", secrets="granted"),
        ),
        "dashboard": profile(
            extends="core",
            providers=inert_providers + process_providers,
            widgets=dashboard_widgets,
            caps=capabilities(process="allowlisted", secrets="granted"),
        ),
        "agent-repl": profile(
            extends="dashboard",
            providers=inert_providers + process_providers,
            widgets=agent_widgets,
            caps=capabilities(
                process="allowlisted", control="allowlisted", secrets="granted"
            ),
        ),
        "restricted": profile(
            extends="embedded-minimal",
            providers=inert_providers,
            caps=capabilities(),
        ),
        "trusted": profile(
            extends="dashboard",
            providers=inert_providers + process_providers + optional_providers,
            widgets=all_widgets,
            caps=capabilities(
                process="allowlisted",
                shell="allowlisted",
                network="allowlisted",
                plugins="allowlisted",
                packages="allowlisted",
                control="allowlisted",
                secrets="allowlisted",
            ),
        ),
    }
    return {
        "schema": "avui.profiles/v1",
        "profiles": profiles,
    }


def generated_lints() -> Json:
    """Return the closed normative AVUI-CFG-031 lint catalog."""

    return {
        "schema": "avui.lints/v1",
        "lints": [
            {
                "id": "AVL-PROVIDER-UNUSED",
                "severity": "warning",
                "message": "provider '{name}' is declared but no binding references it",
                "remediation": "bind it, or remove the declaration",
            },
            {
                "id": "AVL-WIDGET-UNREACHABLE",
                "severity": "warning",
                "message": "widget '{id}' is not reachable from any view root",
                "remediation": "attach it to a container/slot or remove it",
            },
            {
                "id": "AVL-HOTKEY-DUPLICATE",
                "severity": "error-leaning",
                "message": (
                    "key '{chord}' is bound by both '{a}' and '{b}' in overlapping scope"
                ),
                "remediation": "rebind one, or narrow its 'when' selector",
            },
            {
                "id": "AVL-FOCUS-NONE",
                "severity": "error-leaning",
                "message": "view '{view}' contains no focusable widget",
                "remediation": "add a focusable widget or set an explicit focus target",
            },
            {
                "id": "AVL-COMMAND-NO-HANDLER",
                "severity": "warning",
                "message": "command '{name}' is declared but no registered handler exists",
                "remediation": "register a handler or reference a registered command:",
            },
            {
                "id": "AVL-PROVIDER-NO-STALE-POLICY",
                "severity": "info",
                "message": (
                    "provider '{name}' has no stale_after policy; bound widgets cannot "
                    "show staleness"
                ),
                "remediation": "set stale_after per [file 06]",
            },
            {
                "id": "AVL-COMMAND-SHELL",
                "severity": "warning",
                "message": (
                    "command source '{name}' declares shell: true; document is an "
                    "executable artifact"
                ),
                "remediation": "prefer argv form; see AVUI-CFG-001/002",
            },
            {
                "id": "AVL-TABLE-NO-KEY",
                "severity": "warning",
                "message": "table '{id}' binds a model without a stable row key",
                "remediation": (
                    "declare key: on the model to preserve selection across updates"
                ),
            },
            {
                "id": "AVL-SECRET-INLINE",
                "severity": "warning",
                "message": "'{path}' looks like an inline credential",
                "remediation": ("replace with a ${secret:provider/path} reference"),
            },
        ],
    }


def encoded(document: Json) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check", action="store_true", help="fail when generated files drift"
    )
    parser.add_argument(
        "--stdout", action="store_true", help="write artifact to stdout"
    )
    parser.add_argument(
        "--kind",
        choices=("app", "profiles", "lints"),
        default="app",
        help="artifact selected by --stdout (all artifacts are generated/checked)",
    )
    args = parser.parse_args()
    artifacts = (
        (APP_OUTPUTS, encoded(generated_schema())),
        (PROFILE_OUTPUTS, encoded(generated_profiles())),
        (LINT_OUTPUTS, encoded(generated_lints())),
    )
    if args.stdout:
        selected = {"app": 0, "profiles": 1, "lints": 2}[args.kind]
        print(artifacts[selected][1], end="")
        return 0
    stale: list[Path] = []
    for outputs, artifact in artifacts:
        for output in outputs:
            if args.check:
                if (
                    not output.exists()
                    or output.read_text(encoding="utf-8") != artifact
                ):
                    stale.append(output)
                continue
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(artifact, encoding="utf-8", newline="\n")
    if stale:
        for output in stale:
            print(f"stale generated schema: {output.relative_to(ROOT)}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
