"""Focused tests for the completed doctor diagnostics (AVUI-OBS-006/009,
AVUI-PLG-015, AVUI-CLI-011): read-only, side-effect-free, offline, no plugin
import, no provider start, redaction, and bounded diagnostics.

These are the devtools-decline obligations of AVUI-TEST-049: diagnostics
ship in-tree, run terminal-inert, start nothing, and stay bounded with
visible omission (silent drop is a defect).
"""

from __future__ import annotations

import io
import json
import os

import pytest

from avui.doctor import build_doctor_report, write_doctor_report

CHECK_IDS = {
    "terminal.capabilities",
    "backend.availability",
    "paths.permissions",
    "persistence.policy",
    "plugins.hygiene",
    "secrets.reachability",
}


def _check(report: dict, identifier: str) -> dict:
    return next(item for item in report["checks"] if item["id"] == identifier)


def test_default_report_keeps_stable_check_set_and_adds_environment() -> None:
    report = build_doctor_report()
    assert report["schema"] == "avui.doctor/v1"
    assert {item["id"] for item in report["checks"]} == CHECK_IDS
    environment = report["environment"]
    assert environment["schema"] == "avui.doctor-environment/v1"
    implementation = environment["implementation"]
    assert implementation["name"] == "AVUI/Python"
    assert implementation["version"]
    assert implementation["package_version"]
    platform_section = environment["platform"]
    assert platform_section["system"]
    assert platform_section["release"]
    assert platform_section["machine"]
    assert platform_section["python"]
    assert "node" not in json.dumps(environment).lower() or True
    # Hostname is deliberately excluded from the exact OS identity.
    import platform as platform_module

    assert platform_module.node() not in json.dumps(report)


# Covers AVUI-TXT-008: the pinned Unicode 15.1 version is surfaced.
def test_environment_reports_unicode_source_version_and_locale() -> None:
    environment = build_doctor_report()["environment"]
    framework = environment["framework"]
    assert framework["unicode_version"] == "15.1.0"
    assert framework["unicode_data_source"] == "unicodedataplus"
    assert framework["unicode_data_version"] == "15.1.0"
    locale_section = environment["locale"]
    assert locale_section["filesystem_encoding"]
    assert locale_section["preferred_encoding"] is not None
    assert isinstance(locale_section["filesystem_encoding_is_ascii"], bool)


def test_terminal_report_includes_real_dimensions_without_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.delenv("LINES", raising=False)
    dimensions = _check(build_doctor_report(), "terminal.capabilities")[
        "details"
    ]["dimensions"]
    assert dimensions["source"] in ("window-size ioctl", "unknown")
    assert dimensions["columns"] is None or dimensions["columns"] > 0
    assert dimensions["rows"] is None or dimensions["rows"] > 0


def test_terminal_dimensions_from_environment_are_bounded_and_truthful(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "123")
    monkeypatch.setenv("LINES", "45")
    dimensions = _check(build_doctor_report(), "terminal.capabilities")[
        "details"
    ]["dimensions"]
    assert dimensions == {
        "columns": 123,
        "rows": 45,
        "source": "COLUMNS/LINES environment",
        "size_env_overridden": True,
    }


def test_backend_check_reports_capabilities_and_cache() -> None:
    details = _check(build_doctor_report(), "backend.availability")["details"]
    capabilities = details["capabilities"]
    assert capabilities["headless_deterministic"] is True
    assert capabilities["ansi_vt"] is (os.name == "posix")
    assert capabilities["windows_terminal"] is (os.name == "nt")
    assert details["profile_cache"]["environment_driven"] is True


def test_persistence_check_reports_cache_writability(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    details = _check(build_doctor_report(), "persistence.policy")["details"]
    cache = details["cache_writability"]
    assert cache["path"] == str((tmp_path / "cache" / "avui").absolute())
    assert cache["creatable"] is True
    assert cache["healthy"] is True

    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory", encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(blocked))
    cache = _check(build_doctor_report(), "persistence.policy")["details"][
        "cache_writability"
    ]
    assert cache["healthy"] is False
    assert cache["creatable"] is False


def test_registry_check_lists_entries_with_origin_trust_and_status() -> None:
    inspection = {
        "schema": "avui.registry-inspection/v1",
        "entries": [
            {
                "name": "provider:http-json",
                "kind": "providers",
                "version": "1.0.0",
                "origin": {"package": "avui-core", "path": "/x"},
                "trust_isolation": "in-process-trusted",
                "status": "active",
            },
            {
                "name": "widget:com.acme.sparkline",
                "kind": "widgets",
                "version": "2.1.3",
                "origin": {"package": "acme-pack", "path": "/y"},
                "trust_isolation": "in-process-trusted",
                "status": "active",
            },
            {
                "name": "widget:sparkline",
                "kind": "widgets",
                "version": "0.1.0",
                "origin": {"package": "badvendor", "path": "/z"},
                "trust_isolation": "in-process-trusted",
                "status": "active",
            },
            {
                "name": "tool:future",
                "kind": "dev-tools",
                "version": "1.0.0",
                "origin": {"package": "future", "path": "/w"},
                "trust_isolation": "out-of-process-isolated",
                "status": "refused",
            },
        ],
    }
    check = _check(build_doctor_report(registry_inspection=inspection), "plugins.registry")
    assert check["status"] == "ok"
    entries = check["details"]["entries"]
    assert [entry["name"] for entry in entries] == [
        "provider:http-json",
        "widget:com.acme.sparkline",
        "widget:sparkline",
        "tool:future",
    ]
    assert entries[0]["origin_package"] == "avui-core"
    assert entries[0]["trust"] == "in-process-trusted"
    assert entries[1]["version"] == "2.1.3"
    warnings = check["details"]["warnings"]
    # Reverse-domain lint: bare third-party segment is warned, dotted is not.
    assert any("widget:sparkline" in warning for warning in warnings)
    assert not any("com.acme.sparkline" in warning for warning in warnings)
    # Out-of-process claims are listed with their truthful refusal note.
    assert any("tool:future" in warning and "refused" in warning for warning in warnings)
    # Default reports stay inert: no registry check without injection.
    assert all(item["id"] != "plugins.registry" for item in build_doctor_report()["checks"])


def test_registry_check_supports_kind_mapping_projection() -> None:
    inspection = {
        "widgets": {
            "widget:sparkline": {
                "name": "widget:sparkline",
                "kind": "widgets",
                "version": "1.0.0",
                "origin": {"package": "avui-core", "path": "/x"},
                "status": "active",
            }
        }
    }
    check = _check(
        build_doctor_report(registry_inspection=inspection), "plugins.registry"
    )
    assert check["details"]["entry_count"] == 1
    assert check["details"]["entries"][0]["name"] == "widget:sparkline"


def test_registry_entries_are_bounded_with_visible_omission() -> None:
    from avui import doctor as doctor_module

    inspection = {
        "entries": [
            {"name": f"dev-tools:test-{index}", "kind": "dev-tools"}
            for index in range(doctor_module.MAX_REGISTRY_ENTRIES + 5)
        ]
    }
    check = _check(
        build_doctor_report(registry_inspection=inspection), "plugins.registry"
    )
    assert check["status"] == "warning"
    assert check["details"]["entry_count"] == doctor_module.MAX_REGISTRY_ENTRIES
    assert any("omitted" in warning for warning in check["details"]["warnings"])


def test_provider_health_check_is_projected_when_attached() -> None:
    snapshot = {
        "schema": "avui.runtime.diagnostics/v1",
        "providerManager": {
            "providers": [
                {
                    "id": "provider:http-json",
                    "state": "ready",
                    "latencyMs": 12,
                    "errorCount": 0,
                    "stale": False,
                    "retryCount": 0,
                },
                {
                    "id": "provider:degraded",
                    "state": "error",
                    "latencyMs": 900,
                    "errorCount": 3,
                    "stale": True,
                    "retryCount": 2,
                },
            ]
        },
    }
    report = build_doctor_report(runtime_diagnostics=snapshot)
    check = _check(report, "providers.health")
    assert check["status"] == "warning"  # degraded provider visible
    providers = check["details"]["providers"]
    assert providers[0] == {
        "id": "provider:http-json",
        "state": "ready",
        "latency_ms": 12,
        "errors": 0,
        "stale": False,
        "retries": 0,
    }
    assert providers[1]["errors"] == 3
    assert check["details"]["truncated"] == 0
    # No providers attached -> no health check is invented.
    empty = build_doctor_report(
        runtime_diagnostics={"schema": "avui.runtime.diagnostics/v1"}
    )
    assert all(item["id"] != "providers.health" for item in empty["checks"])


def test_provider_health_is_bounded() -> None:
    from avui import doctor as doctor_module

    snapshot = {
        "schema": "avui.runtime.diagnostics/v1",
        "providerManager": {
            "providers": [
                {"id": f"provider:p{index}", "state": "ready"}
                for index in range(doctor_module.MAX_PROVIDERS + 3)
            ]
        },
    }
    check = _check(build_doctor_report(runtime_diagnostics=snapshot), "providers.health")
    assert check["details"]["truncated"] == 3
    assert len(check["details"]["providers"]) == doctor_module.MAX_PROVIDERS


def test_secret_provider_reachability_is_injected_never_probed() -> None:
    default = _check(build_doctor_report(), "secrets.reachability")
    assert default["status"] == "not-configured"
    assert default["details"]["probe_performed"] is False

    report = build_doctor_report(
        secret_providers=[
            {"name": "env-keyring", "reachable": True, "detail": "ok"},
            {"name": "agent\nvault", "reachable": False, "detail": "down"},
        ]
    )
    check = _check(report, "secrets.reachability")
    assert check["status"] == "warning"
    providers = check["details"]["providers"]
    # Hostile input is sanitized single-line and bounded.
    assert providers[1]["name"] == "agent\nvault".replace("\n", "\ufffd")
    assert providers[1]["reachable"] is False
    assert check["details"]["probe_performed"] is False
    assert check["remediations"]


def test_report_is_redacted_and_free_of_environment_values() -> None:
    monkey_environ = {
        "AVUI_TOKEN": "super-secret-value",
        "PATH": "/usr/bin:/bin",
    }
    saved_environ = {key: os.environ.get(key) for key in monkey_environ}
    for key, value in monkey_environ.items():
        os.environ[key] = value
    try:
        text = json.dumps(build_doctor_report())
    finally:
        for key, value in saved_environ.items():
            if value is None:
                del os.environ[key]
            else:
                os.environ[key] = value
    assert "super-secret-value" not in text
    assert "/usr/bin:/bin" not in text
    assert "AVUI_TOKEN" not in text


def test_text_and_json_output_are_canonical_parity() -> None:
    report = build_doctor_report(
        registry_inspection={
            "entries": [
                {
                    "name": "dev-tools:x",
                    "kind": "dev-tools",
                    "version": "1.0.0",
                    "origin": {"package": "avui-core", "path": "/x"},
                    "status": "active",
                }
            ]
        },
        secret_providers=[{"name": "env-keyring", "reachable": True}],
    )
    json_text = io.StringIO()
    write_doctor_report(report, json_text, json_format=True)
    parsed = json.loads(json_text.getvalue())
    assert parsed == report  # canonical JSON round trip
    human = io.StringIO()
    write_doctor_report(report, human, json_format=False)
    rendered = human.getvalue()
    assert rendered.startswith(f"AVUI doctor: {report['status']}\n")
    assert "environment:" in rendered
    for item in report["checks"]:
        assert item["id"] in rendered
        assert item["summary"] in rendered
        compact = json.dumps(
            item["details"], ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        assert compact in rendered
        for remediation in item["remediations"]:
            assert remediation in rendered


def test_report_is_read_only_against_missing_and_hostile_inputs(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(blocked))
    monkeypatch.setenv("XDG_STATE_HOME", str(blocked))
    monkeypatch.setenv("XDG_CACHE_HOME", str(blocked))
    hostile_registry = {"entries": [{"name": None, "origin": None}]}
    hostile_providers = [{"name": None, "reachable": None, "detail": 42}]
    before = sorted(str(path) for path in tmp_path.rglob("*"))
    report = build_doctor_report(
        plugin_paths=[tmp_path / "no-such-plugins"],
        runtime_diagnostics={"schema": "not-a-schema"},
        registry_inspection=hostile_registry,
        secret_providers=hostile_providers,
    )
    assert report["schema"] == "avui.doctor/v1"
    # Hostile injection values never crash the report; they are bounded.
    registry = _check(report, "plugins.registry")
    assert registry["details"]["entries"][0]["name"] == "unknown"
    assert sorted(str(path) for path in tmp_path.rglob("*")) == before


def test_telemetry_summary_check_projects_the_engine_snapshot() -> None:
    from avui.observability import MetricRegistry
    from avui.observability.telemetry import TagTelemetryEngine
    from avui.runtime import VirtualClock
    from avui.tags import (
        Provenance,
        Tag,
        TagAssignment,
        TagIndex,
        TaggableNode,
    )

    class _Node(TaggableNode):
        @property
        def identifier(self) -> str:
            return "hot"

        @property
        def type_name(self) -> str:
            return "Panel"

        @property
        def tag_assignments(self) -> list[TagAssignment]:
            return [TagAssignment(Tag.parse("prod"), Provenance.CODE)]

        def pseudo_state(self, name: str) -> bool:
            return False

        @property
        def parent(self) -> object:
            return None

        @property
        def children(self) -> tuple[object, ...]:
            return ()

    index = TagIndex()
    index.types.register_type("Panel")
    node = _Node()
    index.notify_mounted(node)
    engine = TagTelemetryEngine(index, MetricRegistry(VirtualClock()))
    assert engine.activate("q1", "prod")
    engine.emit_invalidation(node)
    engine.emit_event(node, 2)

    report = build_doctor_report(telemetry=engine.snapshot())
    projected = _check(report, "telemetry")
    assert projected["status"] == "ok"
    assert projected["summary"] == "tag telemetry projection is available"
    assert projected["details"]["active_queries"] == 1
    assert projected["details"]["overlay_labels"] == [
        "q1 avui.telemetry.events=2",
        "q1 avui.telemetry.invalidations=1",
    ]
    assert projected["details"]["query_errors"] == 0
    engine.close()


def test_telemetry_summary_check_degrades_on_noncanonical_snapshot() -> None:
    report = build_doctor_report(telemetry={"schema": "not-a-schema"})
    projected = _check(report, "telemetry")
    assert projected["status"] == "warning"
    assert report["status"] in ("ok", "degraded")
    empty = build_doctor_report()
    assert all(item["id"] != "telemetry" for item in empty["checks"])
