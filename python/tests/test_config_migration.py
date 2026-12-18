"""Legacy AVUI2 migration and fixture-validation tests."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import shlex
import sys

import pytest
import yaml  # type: ignore[import-untyped]

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandRegistry
from avui.cli import main
from avui.config import (
    ConfigMigrationError,
    DeclarativeRuntimeHost,
    LegacyDialect,
    RuntimeHostConfig,
    instantiate_model_graph,
    instantiate_widget_forest,
    load_fully_validated_app,
    migrate_legacy_document,
    normalize_app_document,
    render_plain_frame,
)
from avui.core import Size
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.runtime import Application, EventEmitter
from avui.widget import WidgetTree, WidgetTreeConfig
from avui.widgets import Button, ListView, ProgressBar, Table, TextView


FIXTURES = Path(__file__).parent / "fixtures" / "migration"


def _fixture(name: str) -> object:
    return yaml.safe_load((FIXTURES / name).read_text(encoding="utf-8"))


def _write_migrated_fixture(tmp_path: Path, name: str):  # type: ignore[no-untyped-def]
    migrated = migrate_legacy_document(_fixture(name), source=name)
    output = tmp_path / f"{Path(name).stem}.avui.yaml"
    output.write_text(
        yaml.safe_dump(migrated.document, sort_keys=False), encoding="utf-8"
    )
    loaded = load_fully_validated_app(output)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    return migrated, output, loaded


# Covers AVUI-DOM-009: legacy Window/Component names delegate to the
# canonical frame/stack/label model — pure mapping, never forked
# semantics (the legacy fixture is left untouched).
def test_serialized_window_layout_is_purely_mapped_to_responsive_v1(
    tmp_path: Path,
) -> None:
    legacy = _fixture("avui2_window_layout.yaml")
    before = deepcopy(legacy)

    migrated = migrate_legacy_document(legacy, source="legacy-layout.yaml", target="v1")

    assert legacy == before
    assert migrated.report.dialect is LegacyDialect.WINDOW_LAYOUT
    assert migrated.document["schema"] == "avui.app/v1"
    view = migrated.document["views"]["main_window"]
    stack = view["children"][0]["children"][0]
    label = stack["children"][0]
    assert [view["children"][0]["type"], stack["type"], label["type"]] == [
        "frame",
        "stack",
        "label",
    ]
    assert label["text"] == "Welcome to AVUI2!"
    assert label["align"] == "center"
    assert label["tags"] == ["welcome"]
    assert label["x-avui2-position"] == [1, 1]
    assert {action.code for action in migrated.report.manual_actions} >= {
        "legacy.geometry.responsive",
        "legacy.style.manual",
    }

    output = tmp_path / "migrated.yaml"
    output.write_text(yaml.safe_dump(migrated.document), encoding="utf-8")
    assert load_fully_validated_app(output).ok


def test_system_monitor_shell_commands_are_quarantined_and_reported(
    tmp_path: Path,
) -> None:
    migrated = migrate_legacy_document(
        _fixture("avui2_system_monitor.yaml"), source="system-monitor.yaml"
    )

    assert migrated.report.dialect is LegacyDialect.SYSTEM_MONITOR
    assert "providers" not in migrated.document
    assert "bindings" not in migrated.document
    view = migrated.document["views"]["main_window"]
    widgets = view["children"][0]["children"][0]["children"]
    progress = next(widget for widget in widgets if widget["id"] == "cpu_progress")
    table = next(widget for widget in widgets if widget["id"] == "process_table")
    for widget in (progress, table):
        quarantine = widget["x-avui2-quarantined-command"]
        assert quarantine["enabled"] is False
        assert "cmd" in quarantine
    quarantine_actions = [
        action
        for action in migrated.report.manual_actions
        if action.code == "legacy.command.quarantined"
    ]
    assert len(quarantine_actions) == 2
    assert all(action.confidence.value == "high" for action in quarantine_actions)

    output = tmp_path / "system-monitor.yaml"
    output.write_text(yaml.safe_dump(migrated.document), encoding="utf-8")
    assert load_fully_validated_app(output).ok


def test_safe_command_unmapped_fields_and_callbacks_are_never_silent(
    tmp_path: Path,
) -> None:
    legacy = {
        "windows": [
            {
                "id": "main",
                "name": "Safe monitor",
                "components": [
                    {
                        "id": "load",
                        "type": "ProgressBarComponent",
                        "max_value": 100,
                        "future_field": {"retained": True},
                        "on_change": "legacy.callback",
                        "command": {
                            "type": "current_value",
                            "cmd": "printf 42",
                            "update_interval": 1,
                            "future_option": "retained",
                        },
                    },
                    {
                        "id": "jobs",
                        "type": "TableComponent",
                        "columns": [
                            {"name": "PID", "width": 8},
                            {"name": "Command", "width": 40},
                        ],
                        "command": {
                            "type": "rows",
                            "cmd": "printf '1 worker'",
                            "update_interval": 2,
                        },
                    },
                ],
            }
        ]
    }

    migrated = migrate_legacy_document(legacy)
    provider = next(iter(migrated.document["providers"].values()))
    assert provider["argv"] == ["printf", "42"]
    assert "shell" not in provider
    assert provider["x-avui2-unmapped"] == {"future_option": "retained"}
    widget = migrated.document["views"]["main"]["children"][0]["children"][0][
        "children"
    ][0]
    assert widget["x-avui2-unmapped"] == {"future_field": {"retained": True}}
    codes = {action.code for action in migrated.report.manual_actions}
    assert {"legacy.behavior.manual", "legacy.field.manual"} <= codes
    table = next(
        widget
        for widget in migrated.document["views"]["main"]["children"][0]["children"][0][
            "children"
        ]
        if widget["id"] == "jobs"
    )
    table_model = table["model"].removeprefix("model:")
    assert migrated.document["models"][table_model]["key"] == "pid"
    assert any(
        binding["target"] == f"model:{table_model}"
        for binding in migrated.document["bindings"]
    )

    output = tmp_path / "safe-commands.yaml"
    output.write_text(yaml.safe_dump(migrated.document), encoding="utf-8")
    assert load_fully_validated_app(output).ok


def test_all_archived_component_classes_map_without_placeholders(
    tmp_path: Path,
) -> None:
    migrated, _output, loaded = _write_migrated_fixture(
        tmp_path, "avui2_all_components.yaml"
    )
    widgets = migrated.document["views"]["full_window"]["children"][0]["children"][0][
        "children"
    ]
    by_id = {widget["id"]: widget for widget in widgets}

    assert [widget["type"] for widget in widgets] == [
        "label",
        "button",
        "list-view",
        "progress-bar",
        "table",
        "text-view",
    ]
    assert by_id["refresh"]["text"] == "Refresh data"
    assert by_id["refresh"]["disabled"] is True
    assert by_id["refresh"]["x-avui2-enabled"] is True
    assert by_id["refresh"]["x-avui2-action-unresolved"] is True
    assert "command" not in by_id["refresh"]

    list_model = migrated.document["models"][
        by_id["services"]["model"].removeprefix("model:")
    ]
    assert list_model == {
        "type": "keyed-list",
        "key": "legacy_item_id",
        "values": [
            {"legacy_item_id": "services-item-1", "label": "api"},
            {"legacy_item_id": "services-item-2", "label": "scheduler"},
            {"legacy_item_id": "services-item-3", "label": "worker"},
        ],
    }

    table_model = migrated.document["models"][
        by_id["jobs"]["model"].removeprefix("model:")
    ]
    assert table_model["key"] == "legacy_row_id"
    assert table_model["columns"][0]["hidden"] is True
    assert table_model["values"] == [
        {"name": "backup", "state": "running", "legacy_row_id": "jobs-row-1"},
        {"name": "index", "state": "waiting", "legacy_row_id": "jobs-row-2"},
    ]
    assert by_id["jobs"]["x-avui2-current-row"] == 1

    text_model = migrated.document["models"][
        by_id["notes"]["model"].removeprefix("model:")
    ]
    assert text_model["values"] == [
        "Migration keeps this text.\nEditing requires an application-owned buffer."
    ]
    assert by_id["notes"]["x-avui2-editable"] is True
    assert {action.code for action in migrated.report.manual_actions} >= {
        "legacy.behavior.manual",
        "legacy.list-state.manual",
        "legacy.table-state.manual",
        "legacy.text-editing.manual",
    }

    normalized = normalize_app_document(loaded)
    actual_tree = normalized["views"]["full_window"]["children"]
    expected_tree = json.loads(
        (FIXTURES / "avui2_all_components.tree.json").read_text(encoding="utf-8")
    )
    assert actual_tree == expected_tree


def test_unknown_custom_widget_fails_instead_of_emitting_a_placeholder() -> None:
    with pytest.raises(ConfigMigrationError) as captured:
        migrate_legacy_document(
            {
                "id": "custom",
                "components": [
                    {"class": "WeatherMapComponent", "id": "map", "payload": {}}
                ],
            }
        )
    assert captured.value.code == "config.migration_widget_unsupported"
    assert captured.value.context == {
        "object_path": "/components/0",
        "legacy_type": "WeatherMapComponent",
    }


@pytest.mark.parametrize(
    ("width", "height"),
    [(40, 12), (80, 24), (96, 32), (120, 40)],
)
def test_migrated_component_gallery_headless_terminal_size_matrix(
    tmp_path: Path, width: int, height: int
) -> None:
    _migrated, output, loaded = _write_migrated_fixture(
        tmp_path, "avui2_all_components.yaml"
    )
    assert loaded.plan is not None and loaded.source.document is not None
    frame = render_plain_frame(
        loaded.plan,
        loaded.source.document,
        output,
        force_ascii=True,
        viewport=Size(width, height),
    )
    lines = frame.splitlines()
    assert len(lines) == height
    assert all(len(line) == width for line in lines)
    assert "AVUI2 component gallery" in frame
    assert "api" in frame
    assert "backup" in frame
    assert "Migration keeps this text." in frame
    if (width, height) == (80, 24):
        expected = (FIXTURES / "avui2_all_components.80x24.txt").read_text(
            encoding="utf-8"
        )
        assert frame == expected.removesuffix("\n")


def test_migrated_focus_and_list_navigation_use_stable_keys(tmp_path: Path) -> None:
    _migrated, _output, loaded = _write_migrated_fixture(
        tmp_path, "avui2_all_components.yaml"
    )
    assert loaded.plan is not None
    application = Application("local.avui2-migration-focus")
    models = instantiate_model_graph(loaded.plan, application)
    forest = instantiate_widget_forest(loaded.plan, models=models.registry)
    emitter = EventEmitter(
        application.next_sequence, application.clock, "migration-focus-test"
    )
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            scheduler=application.scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
        )
    )
    root = forest.views[0].roots[0]
    services = forest.find("services")
    jobs = forest.find("jobs")
    notes = forest.find("notes")
    refresh = forest.find("refresh")
    assert isinstance(services, ListView)
    assert isinstance(jobs, Table)
    assert isinstance(notes, TextView)
    assert isinstance(refresh, Button) and refresh.disabled
    try:
        tree.mount_root(root)
        application.queue.drain(4096)
        focus.push_scope(ScopeConfig("migration", root, services))
        assert focus.focused is services
        assert services.cursor_key == "services-item-1"

        event = emitter.emit("input.key.pressed", {"key": "Down", "repeat": False})
        assert router.dispatch_input(event).handled
        assert services.cursor_key == "services-item-2"

        assert focus.focus_next() and focus.focused is jobs
        assert focus.focus_next() and focus.focused is notes
        assert focus.focus_next() and focus.focused is services
    finally:
        tree.shutdown_unmount_all()
        tree.close()
        forest.close()
        models.close()


def test_safe_migrated_provider_output_reaches_progress_widget(
    tmp_path: Path,
) -> None:
    command = shlex.join([sys.executable, "-c", "print(73)"])
    legacy = {
        "windows": [
            {
                "id": "main",
                "components": [
                    {
                        "id": "load",
                        "type": "ProgressBarComponent",
                        "max_value": 100,
                        "command": {"type": "current_value", "cmd": command},
                    }
                ],
            }
        ]
    }
    migrated = migrate_legacy_document(legacy, source="provider-output.yaml")
    output = tmp_path / "provider-output.avui.yaml"
    output.write_text(
        yaml.safe_dump(migrated.document, sort_keys=False), encoding="utf-8"
    )
    loaded = load_fully_validated_app(output)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    provider_id = next(iter(migrated.document["providers"]))
    provider = migrated.document["providers"][provider_id]
    assert provider["argv"] == [sys.executable, "-c", "print(73)"]
    assert "shell" not in provider

    backend = HeadlessBackend(HeadlessConfig(Size(40, 8)))
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        output,
        RuntimeHostConfig(
            activate_providers=True,
            force_ascii=True,
            persistence_enabled=False,
        ),
        backend,
    )
    samples: list[object] = []

    def received(sample: object) -> None:
        samples.append(sample)
        host.application.scheduler.call_later(10, backend.request_shutdown)

    host.providers.manager.subscribe(provider_id, received)
    try:
        host.run()
        progress = host.forest.find("load")
        assert samples
        assert isinstance(progress, ProgressBar)
        assert progress.value == 73
    finally:
        host.close()


def test_cli_migrate_writes_new_valid_file_and_preserves_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "layout.yaml"
    original = (FIXTURES / "avui2_window_layout.yaml").read_bytes()
    source.write_bytes(original)

    assert (
        main(
            [
                "config",
                "migrate",
                str(source),
                "--to",
                "avui.app/v1",
                "--format",
                "json",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    output = tmp_path / "layout.avui.yaml"
    assert report["schema"] == "avui.migration-report/v1"
    assert report["ok"] is True
    assert report["validation"] == {"ok": True, "schema": "avui.app/v1"}
    assert report["output"] == str(output)
    assert source.read_bytes() == original
    assert output.is_file()
    assert load_fully_validated_app(output).ok
    assert not list(tmp_path.glob(f".{output.name}.*.tmp"))
    assert not list(tmp_path.glob(f".{output.name}.validation.*"))

    assert main(["config", "migrate", str(source), "--to", "v1"]) == 2
    assert "refuses to overwrite existing output" in capsys.readouterr().err
    assert source.read_bytes() == original


def test_cli_migrate_rejects_unknown_dialect_target_and_input_overwrite(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    unknown = tmp_path / "unknown.yaml"
    unknown.write_text("something: else\n", encoding="utf-8")
    assert main(["config", "migrate", str(unknown), "--to", "v1"]) == 1
    assert "does not match a documented" in capsys.readouterr().err
    assert not (tmp_path / "unknown.avui.yaml").exists()

    source = tmp_path / "legacy.yaml"
    source.write_text(
        (FIXTURES / "avui2_window_layout.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    original = source.read_bytes()
    assert (
        main(
            [
                "config",
                "migrate",
                str(source),
                "--to",
                "v2",
                "--out",
                str(source),
            ]
        )
        == 2
    )
    assert "refuses to overwrite its input" in capsys.readouterr().err
    assert source.read_bytes() == original

    output = tmp_path / "must-not-exist.yaml"
    assert (
        main(
            [
                "config",
                "migrate",
                str(source),
                "--to",
                "v2",
                "--out",
                str(output),
            ]
        )
        == 1
    )
    assert "unsupported migration target" in capsys.readouterr().err.lower()
    assert not output.exists()


def test_migration_rejects_non_mapping_and_current_v1_documents() -> None:
    with pytest.raises(ConfigMigrationError) as non_mapping:
        migrate_legacy_document([])
    assert non_mapping.value.code == "config.migration_source_invalid"

    with pytest.raises(ConfigMigrationError) as current:
        migrate_legacy_document(
            {
                "schema": "avui.app/v1",
                "application": {
                    "name": "Already current",
                    "id": "com.example.current",
                    "profile": "core",
                },
            }
        )
    assert current.value.code == "config.migration_dialect_unknown"


@pytest.mark.parametrize(
    "command",
    [
        "cmd /c echo hello",
        "C:\\Windows\\System32\\cmd.exe /c echo hello",
        "powershell -Command Get-Process",
        "/usr/bin/env sh -c uptime",
        "sudo /bin/sh -c uptime",
        "printf $HOME",
    ],
)
def test_shell_interpreters_and_expansion_are_quarantined(command: str) -> None:
    migrated = migrate_legacy_document(
        {
            "windows": [
                {
                    "id": "main",
                    "components": [
                        {
                            "id": "value",
                            "type": "LabelComponent",
                            "command": {"type": "text", "cmd": command},
                        }
                    ],
                }
            ]
        }
    )
    widget = migrated.document["views"]["main"]["children"][0]["children"][0][
        "children"
    ][0]
    assert widget["x-avui2-quarantined-command"]["enabled"] is False
    assert "providers" not in migrated.document
    assert any(
        action.code == "legacy.command.quarantined"
        for action in migrated.report.manual_actions
    )
