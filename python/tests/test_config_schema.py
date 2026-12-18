"""Shared generated-schema drift and publication tests.

Covers AVUI-AGT-001 and AVUI-AGT-002: agent-repl extends dashboard
through this one shared generated matrix, admitting ordinary widgets
through the same schema gates with no parallel framework.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

from avui.config_schema import app_schema, lint_catalog, profile_matrix


ROOT = Path(__file__).resolve().parents[2]


def test_generated_schema_has_no_drift() -> None:
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/generate_config_schema.py"), "--check"],
        check=True,
    )


# Covers AVUI-PY-022: Python validates against the same published
# schema artifact the C++ loader consumes.
def test_python_publishes_the_same_valid_schema() -> None:
    published = json.loads(
        (ROOT / "schemas/avui.app.v1.schema.json").read_text(encoding="utf-8")
    )
    assert app_schema() == published
    assert published["x-avui-schema"] == "avui.app/v1"
    Draft202012Validator.check_schema(published)


def test_parser_schema_matches_the_complete_native_runtime_surface() -> None:
    parser = app_schema()["$defs"]["provider"]["properties"]["parser"]
    validator = Draft202012Validator(parser)
    valid = (
        {"kind": "columns", "header": ["a", "b"], "short_rows": "skip"},
        {"kind": "csv", "delimiter": ";", "quotechar": "'", "dialect": "excel"},
        {"kind": "proc", "format": "meminfo"},
    )
    assert all(not tuple(validator.iter_errors(value)) for value in valid)
    invalid = (
        {"kind": "columns", "header": ["a", "a"]},
        {"kind": "columns", "short_rows": "drop"},
        {"kind": "csv", "delimiter": "::"},
        {"kind": "csv", "dialect": "unix"},
        {"kind": "kv", "pair_sep": ""},
        {"kind": "proc", "format": "loadavg"},
    )
    assert all(tuple(validator.iter_errors(value)) for value in invalid)


def test_binding_update_schema_matches_the_runtime_contract() -> None:
    binding = app_schema()["$defs"]["binding"]
    validator = Draft202012Validator(binding)
    base = {
        "id": "binding",
        "source": "model:source.value",
        "target": "model:target.value",
    }
    for update in (
        {"mode": "latest-value"},
        {"mode": "sample-every-N", "n": 5},
        {"mode": "window", "window": 0.125},
    ):
        assert not tuple(validator.iter_errors({**base, "update": update}))
    for update in (
        {"mode": "sample-every-N", "sample_n": 5},
        {"mode": "sample-every-N", "n": 0},
        {"mode": "sample-every-N", "n": 2**32},
        {"mode": "window", "window": 0},
        {"mode": "window", "window": 9_223_372_036_854_775},
    ):
        assert tuple(validator.iter_errors({**base, "update": update}))
    assert tuple(validator.iter_errors({**base, "stale_after": 0}))
    assert tuple(validator.iter_errors({**base, "stale_after": 9_223_372_036_854_775}))
    assert tuple(validator.iter_errors({**base, "queue": {"depth": 1_000_001}}))
    assert tuple(validator.iter_errors({**base, "transform": ["identity"] * 4_097}))


def test_provider_scheduling_schema_matches_the_runtime_contract() -> None:
    provider = app_schema()["$defs"]["provider"]
    validator = Draft202012Validator(provider)
    retry: dict[str, object] = {
        "max": 1,
        "base": 0.001,
        "cap": 0.001,
    }
    valid = {
        "type": "command",
        "interval": 0.001,
        "initial_delay": 0,
        "timeout": 0.001,
        "stale_after": 0.001,
        "retry": retry,
    }
    assert not tuple(validator.iter_errors(valid))
    for path in ("interval", "timeout", "stale_after"):
        assert tuple(validator.iter_errors({**valid, path: 0}))
    for path in ("max", "base", "cap"):
        assert tuple(validator.iter_errors({**valid, "retry": {**retry, path: 0}}))


def test_test_provider_schema_exposes_and_bounds_every_fault_field() -> None:
    provider = app_schema()["$defs"]["provider"]
    validator = Draft202012Validator(provider)
    valid = {
        "type": "test",
        "steps": [
            {
                "kind": "degraded",
                "delay_ms": 25,
                "value": {"partial": True},
                "error": "two malformed records",
                "malformed": 2,
                "count": 3,
                "exit_code": 7,
            }
        ],
    }
    assert not tuple(validator.iter_errors(valid))
    assert (
        "spawn-failure"
        in provider["properties"]["steps"]["items"]["properties"]["kind"]["enum"]
    )
    for invalid in (
        {**valid, "steps": [{"kind": "degraded", "malformed": -1}]},
        {**valid, "steps": [{"kind": "flood", "count": 65_537}]},
        {**valid, "steps": [{"kind": "wait", "delay_ms": 2**63}]},
        {**valid, "steps": [{"kind": "error", "exit_code": 2**63}]},
    ):
        assert tuple(validator.iter_errors(invalid))
    assert provider["properties"]["steps"]["maxItems"] == 65_536


# Covers AVUI-CFG-032 (config leg): persistence is opt-in under
# persistence:, closed-typed, and never embeds snapshot values; the
# JSON-only avui.snapshot/v1 family is pinned in the snapshot tests.
def test_persistence_declarations_require_explicit_defaults_and_sensitivity() -> None:
    persistence = app_schema()["$defs"]["persistence"]
    validator = Draft202012Validator(persistence)
    field = {
        "key": "metrics-table.columns",
        "type": "column-widths",
        "default": "auto",
        "sensitivity": "public",
    }
    assert not tuple(validator.iter_errors({"fields": [field]}))
    for missing in ("default", "sensitivity"):
        assert tuple(
            validator.iter_errors(
                {
                    "fields": [
                        {key: value for key, value in field.items() if key != missing}
                    ]
                }
            )
        )

    assert not tuple(
        validator.iter_errors(
            {
                "fields": [field],
                "max_size_bytes": 16 * 1024 * 1024,
                "write_interval": 5.0,
                "multi_instance": "per-instance",
            }
        )
    )
    for invalid in (
        {"fields": [field], "max_size_bytes": 1023},
        {"fields": [field], "write_interval": 0.999},
        {"fields": [field], "multi_instance": "shared"},
    ):
        assert tuple(validator.iter_errors(invalid))


def test_interrupt_policy_schema_is_closed_typed_and_bounded() -> None:
    settings = app_schema()["$defs"]["settings"]
    validator = Draft202012Validator(settings)
    assert not tuple(
        validator.iter_errors(
            {
                "interrupt": {
                    "enabled": True,
                    "double_press_window_ms": 750,
                    "idle_hint": "Press again to quit",
                    "confirmation_prompt": "Really quit?",
                    "last_resort_shutdown_when_confirmation_unavailable": False,
                }
            }
        )
    )
    for invalid in (
        {"interrupt": {"enabled": "yes"}},
        {"interrupt": {"double_press_window_ms": 0}},
        {"interrupt": {"idle_hint": ""}},
        {"interrupt": {"extra": True}},
    ):
        assert tuple(validator.iter_errors(invalid))


def test_agent_model_settings_are_closed_typed_and_bounded() -> None:
    settings = app_schema()["$defs"]["settings"]
    validator = Draft202012Validator(settings)
    assert not tuple(
        validator.iter_errors(
            {
                "agent_model": {
                    "provider": "provider:agent-primary",
                    "parameters": {"temperature": 0.2, "max_tokens": 1024},
                }
            }
        )
    )
    for invalid in (
        {"agent_model": {"provider": "model:agent-primary"}},
        {"agent_model": {"parameters": {}}},
        {"agent_model": {"provider": "provider:agent", "extra": True}},
        {
            "agent_model": {
                "provider": "provider:agent",
                "parameters": {str(index): index for index in range(129)},
            }
        },
    ):
        assert tuple(validator.iter_errors(invalid))


def test_control_schema_owns_protocol_specific_transport_and_channel_keys() -> None:
    control = app_schema()["$defs"]["control"]
    validator = Draft202012Validator(control)
    assert not tuple(
        validator.iter_errors(
            {
                "mcp": {
                    "enabled": True,
                    "transport": "stdio",
                    "capabilities": ["state.read", "command.invoke"],
                },
                "ahp": {
                    "enabled": False,
                    "transport": "message-port",
                    "channels": ["agent-session"],
                },
            }
        )
    )
    for invalid in (
        {"mcp": {"transport": "ipc"}},
        {"ahp": {"transport": "streamable-http"}},
        {"ahp": {"channels": [""]}},
        {"mcp": {"channels": ["agent-session"]}},
    ):
        assert tuple(validator.iter_errors(invalid))


def test_approval_policy_schema_is_closed_typed_and_request_class_bounded() -> None:
    settings = app_schema()["$defs"]["settings"]
    validator = Draft202012Validator(settings)
    valid = {
        "approvals": {
            "remembered": True,
            "remembered_ttl_ms": 86_400_000,
            "timeouts": {
                "default": {"timeout_ms": 60_000, "on_timeout": "deny"},
                "model.export": {"timeout_ms": 12_000, "on_timeout": "allow"},
            },
        }
    }
    assert not tuple(validator.iter_errors(valid))
    for invalid in (
        {"approvals": {"remembered": "yes"}},
        {"approvals": {"remembered_ttl_ms": 59_999}},
        {
            "approvals": {
                "timeouts": {
                    "unknown.operation": {
                        "timeout_ms": 60_000,
                        "on_timeout": "deny",
                    }
                }
            }
        },
        {
            "approvals": {
                "timeouts": {"model.export": {"timeout_ms": 999, "on_timeout": "ask"}}
            }
        },
    ):
        assert tuple(validator.iter_errors(invalid))


# Covers AVUI-CFG-024: the six named profiles of Table 8.6 published
# as avui.profiles/v1 with single-inheritance extends and no
# wildcard grants; denials are pinned in test_config_validation.py.
def test_python_publishes_the_same_closed_profile_matrix() -> None:
    published = json.loads(
        (ROOT / "schemas/avui.profiles.v1.json").read_text(encoding="utf-8")
    )
    assert profile_matrix() == published
    assert published["schema"] == "avui.profiles/v1"
    assert set(published["profiles"]) == {
        "core",
        "dashboard",
        "agent-repl",
        "embedded-minimal",
        "restricted",
        "trusted",
    }
    profiles = published["profiles"]
    staged_forms = {"checkbox", "radio-group", "toggle"}
    staged_selection = {"command-palette", "menu", "select"}
    assert staged_forms.isdisjoint(profiles["core"]["widgets"]["allow"])
    assert staged_forms <= set(profiles["trusted"]["widgets"]["allow"])
    assert staged_selection.isdisjoint(profiles["dashboard"]["widgets"]["allow"])
    assert staged_selection <= set(profiles["agent-repl"]["widgets"]["allow"])
    assert staged_selection <= set(profiles["trusted"]["widgets"]["allow"])
    assert "agent-transcript" not in profiles["dashboard"]["widgets"]["allow"]
    assert "agent-composer" not in profiles["dashboard"]["widgets"]["allow"]
    assert "agent-tool-inspector" not in profiles["dashboard"]["widgets"]["allow"]
    assert "agent-diff-view" not in profiles["dashboard"]["widgets"]["allow"]
    assert "agent-graph" not in profiles["dashboard"]["widgets"]["allow"]
    assert "agent-transcript" in profiles["agent-repl"]["widgets"]["allow"]
    assert "agent-approval" in profiles["agent-repl"]["widgets"]["allow"]
    assert "agent-composer" in profiles["agent-repl"]["widgets"]["allow"]
    assert "agent-tool-inspector" in profiles["agent-repl"]["widgets"]["allow"]
    assert "agent-diff-view" in profiles["agent-repl"]["widgets"]["allow"]
    assert "agent-graph" in profiles["agent-repl"]["widgets"]["allow"]
    assert "agent-transcript" in profiles["trusted"]["widgets"]["allow"]
    assert "agent-composer" in profiles["trusted"]["widgets"]["allow"]
    assert "agent-tool-inspector" in profiles["trusted"]["widgets"]["allow"]
    assert "agent-diff-view" in profiles["trusted"]["widgets"]["allow"]
    assert "agent-graph" in profiles["trusted"]["widgets"]["allow"]
    assert "tree-view" not in profiles["core"]["widgets"]["allow"]
    assert "tree-view" in profiles["dashboard"]["widgets"]["allow"]
    assert "tree-view" in profiles["agent-repl"]["widgets"]["allow"]
    assert "tree-view" in profiles["trusted"]["widgets"]["allow"]
    assert "canvas" not in profiles["core"]["widgets"]["allow"]
    assert "canvas" in profiles["dashboard"]["widgets"]["allow"]
    assert "canvas" in profiles["agent-repl"]["widgets"]["allow"]
    assert "canvas" in profiles["trusted"]["widgets"]["allow"]
    for name, profile in profiles.items():
        assert "*" not in profile["widgets"]["allow"]
        assert "*" not in profile["providers"]["allow"]
        assert set(profile["capabilities"].values()) <= {
            "granted",
            "denied",
            "allowlisted",
        }
        seen = {name}
        parent = profile.get("extends")
        while parent is not None:
            assert parent in profiles
            assert parent not in seen
            seen.add(parent)
            parent = profiles[parent].get("extends")


def test_python_publishes_the_same_closed_lint_catalog() -> None:
    published = json.loads(
        (ROOT / "schemas/avui.lints.v1.json").read_text(encoding="utf-8")
    )
    assert lint_catalog() == published
    assert published["schema"] == "avui.lints/v1"
    ids = [entry["id"] for entry in published["lints"]]
    assert len(ids) == len(set(ids)) == 9
    assert set(ids) == {
        "AVL-PROVIDER-UNUSED",
        "AVL-WIDGET-UNREACHABLE",
        "AVL-HOTKEY-DUPLICATE",
        "AVL-FOCUS-NONE",
        "AVL-COMMAND-NO-HANDLER",
        "AVL-PROVIDER-NO-STALE-POLICY",
        "AVL-COMMAND-SHELL",
        "AVL-TABLE-NO-KEY",
        "AVL-SECRET-INLINE",
    }
    assert {entry["severity"] for entry in published["lints"]} <= {
        "info",
        "warning",
        "error-leaning",
    }
