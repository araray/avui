"""Recovered chapter-12 public library contract."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import threading

import pytest

from avui import (
    Application,
    Container,
    LifecycleError,
    Widget,
    WidgetNotFoundError,
    command,
    reactive,
)
from avui._bootstrap import bootstrap_builtins
from avui._command import command_declarations
from avui.backend import HeadlessBackend
from avui.data import BindingError
from avui.data.providers import CallableProvider
from avui.layout import Vertical
from avui.runtime import AppState
from avui.widgets import Label, Stack, Table


def test_public_import_is_backend_and_terminal_inert() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; from avui import Application, Container, View, Widget; "
                "assert not any(name == 'avui.backend' or "
                "name.startswith('avui.backend.') for name in sys.modules)"
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_builtins_are_idempotent_and_isolated_per_application() -> None:
    first = bootstrap_builtins()
    second = bootstrap_builtins()
    assert bootstrap_builtins(first) is first
    assert first is not second
    assert first.widgets is not second.widgets
    assert first.providers is not second.providers
    assert first.transforms is not second.transforms

    left = Application(id="left")
    right = Application(id="right")
    assert left.registries is not right.registries


def test_public_construction_lookup_reactive_and_command_metadata() -> None:
    class Counter(Widget):
        value = reactive(0)

    counter = Counter(id="counter")
    label = Label("Count", id="label")
    table = Table(id="records")
    root = Vertical(label, counter, table, id="root")
    assert isinstance(root, Stack)
    assert isinstance(root, Container)
    assert label.text == "Count"
    assert counter.id == "counter"
    assert not counter.id_is_generated
    assert Widget().id_is_generated

    changes: list[tuple[int, int]] = []
    observer = Counter.value.observe(counter, lambda old, new: changes.append((old, new)))
    counter.value = 2
    assert changes == [(0, 2)]
    assert Counter.value.unobserve(counter, observer)

    @command("counter.increment", title="Increment")
    def increment() -> None:
        counter.value += 1

    assert command_declarations(increment)[0].id == "counter.increment"

    app = Application(id="lookup")
    app.set_root(root)
    assert app.get("counter") is counter
    assert app.get("records", Table) is table
    assert app.get("records", Label) is None
    assert app.require("label", Label) is label
    with pytest.raises(WidgetNotFoundError) as mismatch:
        app.require("records", Label)
    assert mismatch.value.context["expected_type"] == "Label"
    assert mismatch.value.context["actual_type"] == "Table"


@pytest.mark.asyncio
async def test_async_run_and_active_loop_failure_leave_application_reusable() -> None:
    backend = HeadlessBackend()
    app = Application(id="loop", title="Loop", backend=backend)
    app.set_root(Label("Hello AVUI", id="greeting"))

    with pytest.raises(LifecycleError) as failure:
        app.run()
    assert failure.value.code == "AVUI-E-LOOP-ACTIVE"
    assert failure.value.retryable
    assert "await app.run_until_stopped()" in failure.value.remediation
    assert app.state is AppState.CREATED

    backend.request_shutdown()
    assert await app.run_until_stopped() == 0
    assert app.state is AppState.TERMINATED
    assert backend.plain_text().splitlines()[0] == "Hello AVUI"


def test_sync_and_async_runs_are_observationally_equivalent() -> None:
    class StopAfterRowsBackend(HeadlessBackend):
        def __init__(self) -> None:
            super().__init__()
            self.first_frame = threading.Event()

        def commit(self) -> bool:
            committed = super().commit()
            if committed:
                if "12.5" in self.plain_text():
                    self.request_shutdown()
                else:
                    self.first_frame.set()
            return committed

    def build(identifier: str) -> tuple[Application, StopAfterRowsBackend]:
        backend = StopAfterRowsBackend()
        app = Application(id=identifier, title="Golden", backend=backend)
        table = Table(id="golden-table")
        app.set_root(Vertical(Label("Same data"), table))

        def rows() -> list[dict[str, object]]:
            if not backend.first_frame.wait(2):
                raise TimeoutError("first frame was not committed")
            return [
                {"core": 0, "percent": 12.5},
                {"core": 1, "percent": 3.0},
            ]

        app.providers.add(
            "golden",
            CallableProvider(rows),
        )
        app.bind(
            source="provider:golden.records",
            target="widget:golden-table.rows",
        )
        return app, backend

    sync_app, sync_backend = build("sync-golden")
    async_app, async_backend = build("async-golden")

    assert sync_app.run() == 0
    assert asyncio.run(async_app.run_until_stopped()) == 0
    assert sync_app.state is async_app.state is AppState.TERMINATED
    assert sync_backend.snapshot().to_json() == async_backend.snapshot().to_json()


@pytest.mark.asyncio
async def test_recovered_provider_to_table_example_runs_through_native_binding() -> None:
    backend = HeadlessBackend()
    app = Application(id="metrics", title="Metrics", backend=backend)
    table = Table(id="cpu-table")
    app.set_root(Vertical(Label("CPU per core"), table))

    async def sample_cores() -> list[dict[str, object]]:
        await asyncio.sleep(0)
        return [
            {"core": 0, "percent": 12.5},
            {"core": 1, "percent": 3.0},
        ]

    provider = CallableProvider(sample_cores, interval=1.0, stale_after=3.0)
    app.providers.add("cpu", provider)
    binding = app.bind(
        source="provider:cpu.records",
        target="widget:cpu-table.rows",
    )
    assert provider.id == "cpu"
    assert not provider.id_is_generated
    assert provider.address.endswith("/provider/cpu")
    assert binding.id == "binding-1"

    task = asyncio.create_task(app.run_until_stopped())
    try:
        for _ in range(500):
            if table.model.row_count == 2 and "12.5" in backend.plain_text():
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("provider rows did not reach the rendered Table")
    finally:
        app.stop(reason="example complete")
    assert await task == 0
    assert [column.key for column in table.columns] == ["core", "percent"]
    assert "CPU per core" in backend.plain_text()
    assert "12.5" in backend.plain_text()


def test_bind_rejects_unresolved_source_before_backend_startup() -> None:
    app = Application(id="binding-validation", backend=HeadlessBackend())
    app.set_root(Table(id="target"))
    with pytest.raises(BindingError, match="unknown provider"):
        app.bind(
            source="provider:missing.records",
            target="widget:target.rows",
        )
    assert app.state is AppState.CREATED
