"""Bounded theme loading and live-reload acceptance tests."""

from __future__ import annotations

import time
from pathlib import Path

from avui.config import (
    THEME_STRUCTURE_CODE,
    ThemeFileWatcher,
    ThemeFileWatcherConfig,
    ThemeLoadOptions,
    load_theme_file,
)
from avui.runtime import RuntimeQueue, Scheduler, ThreadExecutor, VirtualClock
from avui.style import CompiledTheme, GlyphSetKind
from avui.tags import TypeRegistry


def theme_source(name: str, color: int) -> str:
    return (
        "schema: avui.theme/v1\n"
        f"name: {name}\n"
        "version: 1.0.0\n"
        f"defaults: {{fg: {{n: {color}}}}}\n"
    )


def wait_for_completion(executor: ThreadExecutor, completed: int) -> None:
    deadline = time.monotonic() + 2
    while executor.counters.completed < completed and time.monotonic() < deadline:
        time.sleep(0.001)
    assert executor.counters.completed >= completed


def test_loads_bounded_yaml_and_honors_ascii_override(tmp_path: Path) -> None:
    path = tmp_path / "theme.yaml"
    path.write_text(
        "schema: avui.theme/v1\n"
        "name: yaml-night\n"
        "version: 1.2.3\n"
        "glyphs: {requested: light, sets: [ascii, light]}\n",
        encoding="utf-8",
    )
    result = load_theme_file(
        path,
        TypeRegistry(),
        ThemeLoadOptions(force_ascii=True),
    )
    assert result.ok and result.theme is not None
    assert result.theme.name == "yaml-night"
    assert result.theme.requested_glyph_set is GlyphSetKind.ASCII
    assert result.source_fingerprint != 0


def test_invalid_reload_preserves_theme_and_watcher_recovers(tmp_path: Path) -> None:
    path = tmp_path / "theme.yaml"
    path.write_text(theme_source("first", 1), encoding="utf-8")
    initial = load_theme_file(path, TypeRegistry())
    assert initial.ok

    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    executor = ThreadExecutor(1, 1)
    applied: list[CompiledTheme] = []
    diagnostics = []

    def diagnostic(item: object) -> None:
        diagnostics.append(item)
        if getattr(item, "code", "") == THEME_STRUCTURE_CODE:
            raise RuntimeError("hostile observer")

    watcher = ThemeFileWatcher(
        scheduler,
        queue,
        TypeRegistry(),
        ThemeFileWatcherConfig(
            path,
            executor=executor,
            apply=applied.append,
            diagnostic=diagnostic,
        ),
    )
    watcher.start(initial.source_fingerprint)

    path.write_text(theme_source("second", 2), encoding="utf-8")
    watcher.poll_now()
    wait_for_completion(executor, 1)
    assert applied == []
    assert queue.drain() == 1
    assert [theme.name for theme in applied] == ["second"]

    path.write_text("schema: wrong/v1\nname: broken\nversion: 1\n", encoding="utf-8")
    watcher.poll_now()
    wait_for_completion(executor, 2)
    assert queue.drain() == 1
    assert [theme.name for theme in applied] == ["second"]
    assert any(getattr(item, "code", "") == THEME_STRUCTURE_CODE for item in diagnostics)

    path.write_text(theme_source("recovered", 3), encoding="utf-8")
    watcher.poll_now()
    wait_for_completion(executor, 3)
    assert queue.drain() == 1
    assert [theme.name for theme in applied] == ["second", "recovered"]
    assert watcher.counters.reloads_applied == 2
    assert watcher.counters.reload_failures == 1
    watcher.stop()
    assert not watcher.running
    executor.shutdown()


def test_unchanged_content_does_not_reapply(tmp_path: Path) -> None:
    path = tmp_path / "theme.yaml"
    path.write_text(theme_source("stable", 4), encoding="utf-8")
    initial = load_theme_file(path, TypeRegistry())
    assert initial.ok
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    executor = ThreadExecutor(1, 1)
    applied: list[CompiledTheme] = []
    watcher = ThemeFileWatcher(
        scheduler,
        queue,
        TypeRegistry(),
        ThemeFileWatcherConfig(path, executor=executor, apply=applied.append),
    )
    watcher.start(initial.source_fingerprint)
    watcher.poll_now()
    wait_for_completion(executor, 1)
    assert queue.drain() == 1
    assert applied == []
    assert watcher.counters.unchanged == 1
    watcher.stop()
    executor.shutdown()


def test_stopped_watcher_makes_queued_completion_inert(tmp_path: Path) -> None:
    path = tmp_path / "theme.yaml"
    path.write_text(theme_source("first", 1), encoding="utf-8")
    initial = load_theme_file(path, TypeRegistry())
    assert initial.ok
    queue = RuntimeQueue()
    executor = ThreadExecutor(1, 1)
    applied: list[CompiledTheme] = []
    watcher = ThemeFileWatcher(
        Scheduler(VirtualClock(), queue),
        queue,
        TypeRegistry(),
        ThemeFileWatcherConfig(path, executor=executor, apply=applied.append),
    )
    watcher.start(initial.source_fingerprint)
    path.write_text(theme_source("changed", 2), encoding="utf-8")
    watcher.poll_now()
    wait_for_completion(executor, 1)
    watcher.stop()
    assert queue.drain() == 1
    assert applied == []
    executor.shutdown()
