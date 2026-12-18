"""Recovered chapter-12 public library contract (AVUI-ARCH-003)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from avui import (
    Application,
    ArgumentError,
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
from avui.backend.capabilities import CapabilityProfile, ColorCapabilities, ColorLevel
from avui.core import Point
from avui.data import (
    BindingError,
    CommandProvider,
    CommandSpec,
    CommandStreamProvider,
    EvictionPolicy,
    FileMode,
    FileProvider,
    FileSpec,
    ParserSpec,
    Provider,
    ProviderConfig,
    ProviderMode,
    ProviderState,
    Sample,
    TimerProvider,
)
from avui.data.providers import CallableProvider
from avui.layout import Vertical
from avui.render import Color
from avui.runtime import AppState, Scope, ScopeKind
from avui.secrets import SecretError, SecretProbeResult, SecretProvider, SecretResult
from avui.style import ColorRef, StylePatch, Theme, compile_theme
from avui.widgets import Label, Stack, Table


class _PathSecrets(SecretProvider):
    def __init__(self, path: Path, *, block: bool = False) -> None:
        self.path = path
        self.block = block
        self.entered = threading.Event()
        self.release = threading.Event()
        self.thread_id = 0

    def resolve(self, provider: str, path: str) -> SecretResult:
        self.thread_id = threading.get_ident()
        self.entered.set()
        if self.block:
            self.release.wait(3)
        if provider != "vault" or path != "file":
            return SecretResult.failure(SecretError.NOT_FOUND)
        return SecretResult.success(str(self.path))

    def configured_providers(self) -> tuple[str, ...]:
        return ("vault",)

    def probe(self, provider: str) -> SecretProbeResult:
        del provider
        return SecretProbeResult.reachable_result()


# Covers AVUI-PY-006: the public import stays terminal-inert and the
# explicit builtin bootstrap (next test) is idempotent per application.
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


@pytest.mark.asyncio
async def test_public_theme_changes_repaint_idle_application_without_replacing_view() -> None:
    backend = HeadlessBackend(profile=CapabilityProfile(color=ColorCapabilities(level=ColorLevel.TRUECOLOR)))
    app = Application(id="themed", backend=backend)
    text = Label("Keep this label", id="retained")
    app.set_root(text)
    original_view = app.view

    def compiled(name: str, color: Color):
        result = compile_theme(Theme(name=name, version="1", defaults=StylePatch(fg=ColorRef(color=color))))
        assert result.theme is not None
        return result.theme

    before = Color.rgb(20, 35, 51)
    after = Color.rgb(245, 229, 214)
    initial = compiled("initial", before)
    replacement = compiled("replacement", after)
    with pytest.raises(ArgumentError):
        app.set_theme(Theme(name="uncompiled", version="1"))  # type: ignore[arg-type]
    app.set_theme(initial)
    assert app.theme is initial
    task = asyncio.create_task(app.run_until_stopped())

    async def wait_for(color: Color) -> None:
        async with asyncio.timeout(3):
            while backend.committed_canvas.cell(Point()).style.fg != color:
                assert not task.done()
                await asyncio.sleep(0.01)

    try:
        await wait_for(before)
        with pytest.raises(LifecycleError):
            await asyncio.to_thread(app.set_theme, replacement)
        assert app.theme is initial
        app.set_theme(replacement)
        await wait_for(after)
        assert app.theme is replacement and app.view is original_view and app.require("retained") is text
        assert "Keep this label" in backend.plain_text()
    finally:
        app.stop()
        assert await task == 0
    with pytest.raises(LifecycleError):
        app.set_theme(initial)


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
    observer = Counter.value.observe(
        counter, lambda old, new: changes.append((old, new))
    )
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
    assert mismatch.value.context["address"] == (
        "avui://app/lookup/view/main/widget/records"
    )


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


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["return", "error", "cancel", "stop"])
async def test_public_terminal_suspension_restores_or_stops(ending: str) -> None:
    class Backend(HeadlessBackend):
        starts = 0

        def initialize(self) -> CapabilityProfile:
            self.starts += 1
            return super().initialize()

    backend = Backend()
    app = Application(id="borrow-terminal", backend=backend)
    label = Label("Before suspension")
    app.set_root(label)
    active, release, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def external() -> int:
        assert app.state is AppState.SUSPENDED and not backend.initialized
        active.set()
        try:
            await release.wait()
            label.set_text("After suspension")
            if ending == "error":
                raise ValueError("external activity failed")
            return 42
        finally:
            await asyncio.sleep(0)
            cleaned.set()

    with pytest.raises(LifecycleError, match="must be running"):
        await app.suspend_for(external)

    runner = asyncio.create_task(app.run_until_stopped())
    try:
        async with asyncio.timeout(3):
            while app.state is not AppState.RUNNING:
                await asyncio.sleep(0.01)
            request = asyncio.create_task(app.suspend_for(external))
            await active.wait()
            with pytest.raises(LifecycleError, match="already active"):
                await app.suspend_for(external)
            if ending == "stop":
                app.stop(reason="test stop while released")
                assert await runner == 0
            elif ending == "cancel":
                request.cancel()
            else:
                release.set()
            if ending in ("stop", "cancel"):
                with pytest.raises(asyncio.CancelledError):
                    await request
            elif ending == "error":
                with pytest.raises(ValueError, match="external activity failed"):
                    await request
            else:
                assert await request == 42
            assert cleaned.is_set()
            if ending == "stop":
                assert app.state is AppState.TERMINATED and backend.starts == 1
            else:
                assert app.state is AppState.RUNNING and backend.starts == 2
                if ending != "cancel":
                    assert backend.plain_text().startswith("After suspension")
    finally:
        app.stop(reason="test complete")
        await asyncio.wait_for(runner, timeout=3)


# Covers AVUI-PY-015: the sync run() wrapper matches run_until_stopped()
# snapshot-for-snapshot; its active-loop retryable failure is covered above.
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
async def test_recovered_provider_to_table_example_runs_through_native_binding() -> (
    None
):
    backend = HeadlessBackend()
    app = Application(id="metrics", title="Metrics", backend=backend)
    table = Table(id="cpu-table")
    app.set_root(Vertical(Label("CPU per core"), table))

    callback_task: asyncio.Task[object] | None = None
    callback_scope: Scope | None = None
    callback_thread = 0
    loop_thread = threading.get_ident()

    async def sample_cores() -> list[dict[str, object]]:
        nonlocal callback_task, callback_scope, callback_thread
        callback_task = asyncio.current_task()
        callback_scope = app.providers.application.async_runtime.current_scope
        callback_thread = threading.get_ident()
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
    assert callback_task is not None
    assert callback_scope is not None
    assert callback_scope.kind is ScopeKind.PROVIDER
    assert callback_thread == loop_thread


@pytest.mark.asyncio
async def test_public_timer_provider_uses_one_provider_owned_loop_timer() -> None:
    app = Application(id="loop-timer", backend=HeadlessBackend())
    app.set_root(Label("Loop timer"))
    provider = TimerProvider(ProviderConfig("ticks", interval_ms=10))
    samples: list[Sample] = []
    app.providers.add(provider)
    app.providers.subscribe("ticks", samples.append)

    running = asyncio.create_task(app.run_until_stopped())
    provider_scope: Scope | None = None
    try:
        for _ in range(300):
            if len(samples) >= 2:
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("loop timer provider did not emit two ticks")
        provider_scope = provider.provider_scope
        counters = app.providers.application.async_runtime.counters(provider_scope)
        assert counters.active_timers == 1
        assert [sample.value["tick"] for sample in samples[:2]] == [0, 1]
    finally:
        app.stop(reason="loop timer verified")

    assert await asyncio.wait_for(running, timeout=2) == 0
    assert provider.state.value == ProviderState.STOPPED.value
    assert provider_scope is not None and provider_scope.torn_down


@pytest.mark.asyncio
async def test_public_async_callable_is_cancelled_with_its_provider_scope() -> None:
    app = Application(id="async-callable-cancel", backend=HeadlessBackend())
    app.set_root(Label("Async callable"))
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def wait_forever() -> list[dict[str, object]]:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return []

    provider = CallableProvider(wait_forever)
    app.providers.add("waiting", provider)
    running = asyncio.create_task(app.run_until_stopped())
    await asyncio.wait_for(entered.wait(), timeout=1)
    provider_scope = provider.provider_scope
    assert app.providers.application.async_runtime.counters(provider_scope).active == 2

    app.stop(reason="cancel async callable")
    assert await asyncio.wait_for(running, timeout=2) == 0
    assert cancelled.is_set()
    assert provider.state.value == ProviderState.STOPPED.value
    assert provider_scope.torn_down


@pytest.mark.asyncio
async def test_public_file_provider_uses_application_scoped_blocking_workers(
    tmp_path: Path,
) -> None:
    path = tmp_path / "records.jsonl"
    path.write_text('{"kind":"file","value":9}\n', encoding="utf-8")
    secrets = _PathSecrets(path)
    backend = HeadlessBackend()
    app = Application(
        id="async-file",
        backend=backend,
        blocking_workers=1,
        blocking_queue_capacity=1,
    )
    table = Table(id="file-output")
    app.set_root(Vertical(Label("Async file"), table))
    provider = FileProvider(
        ProviderConfig("file", jitter=0.0),
        FileSpec("${secret:vault/file}", parser=ParserSpec("jsonl")),
        secret_provider=secrets,
    )
    app.providers.add(provider)
    app.bind(
        source="provider:file.records",
        target="widget:file-output.rows",
    )
    loop_thread = threading.get_ident()

    running = asyncio.create_task(app.run_until_stopped())
    try:
        for _ in range(300):
            if table.model.row_count == 1 and "file" in backend.plain_text():
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("scoped file output did not reach the rendered Table")
        scope = provider.provider_scope
        counters = app.providers.application.async_runtime.counters(scope)
        assert secrets.thread_id not in {0, loop_thread}
        assert app.workers.counters.submitted == 1
        assert app.workers.counters.completed == 1
        assert counters.active == 1
        assert counters.active_timers == 0
    finally:
        app.stop(reason="async file verified")

    assert await asyncio.wait_for(running, timeout=2) == 0
    assert provider.state.value == ProviderState.STOPPED.value


@pytest.mark.asyncio
async def test_public_file_tail_uses_scope_timer_and_blocking_worker(
    tmp_path: Path,
) -> None:
    path = tmp_path / "tail.log"
    path.write_text("first\n", encoding="utf-8")
    app = Application(id="async-file-tail", backend=HeadlessBackend())
    app.set_root(Label("Async tail"))
    provider = FileProvider(
        ProviderConfig("tail", interval_ms=100, jitter=0.0),
        FileSpec(str(path), FileMode.TAIL, parser=ParserSpec("lines")),
    )
    samples: list[Sample] = []
    app.providers.add(provider)
    app.providers.subscribe("tail", samples.append)

    running = asyncio.create_task(app.run_until_stopped())
    try:
        for _ in range(300):
            if samples:
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("scoped file tail did not emit its first record")
        scope = provider.provider_scope
        counters = app.providers.application.async_runtime.counters(scope)
        assert samples[0].value == [{"line": "first"}]
        assert app.workers.counters.submitted == 1
        assert app.workers.counters.completed == 1
        assert counters.active == 1
        assert counters.active_timers == 1
    finally:
        app.stop(reason="async file tail verified")

    assert await asyncio.wait_for(running, timeout=2) == 0
    assert provider.state.value == ProviderState.STOPPED.value


@pytest.mark.asyncio
async def test_public_file_worker_is_cancelled_with_provider_scope(
    tmp_path: Path,
) -> None:
    path = tmp_path / "blocked.log"
    path.write_text("blocked\n", encoding="utf-8")
    secrets = _PathSecrets(path, block=True)
    app = Application(
        id="async-file-cancel",
        backend=HeadlessBackend(),
        blocking_workers=1,
        blocking_queue_capacity=1,
        blocking_cancel_grace_ms=0,
    )
    app.set_root(Label("Cancelling file"))
    provider = FileProvider(
        ProviderConfig("file", timeout_ms=60_000, jitter=0.0),
        FileSpec("${secret:vault/file}"),
        secret_provider=secrets,
    )
    app.providers.add(provider)

    running = asyncio.create_task(app.run_until_stopped())
    try:
        for _ in range(200):
            if secrets.entered.is_set():
                break
            await asyncio.sleep(0.005)
        else:
            pytest.fail("blocking file acquisition did not start")
        scope = provider.provider_scope
        assert app.providers.application.async_runtime.counters(scope).active == 2
        assert app.workers.counters.active == 1
        app.stop(reason="cancel file worker")
        assert await asyncio.wait_for(running, timeout=2) == 0
        assert provider.state.value == ProviderState.STOPPED.value
        assert scope.torn_down
        assert app.workers.counters.cancelled == 1
        assert app.workers.counters.abandoned == 1
    finally:
        secrets.release.set()


@pytest.mark.asyncio
async def test_public_provider_lifecycle_is_owned_by_its_asyncio_scope_task() -> None:
    app = Application(id="provider-scope", backend=HeadlessBackend())
    app.set_root(Label("Scoped provider"))
    started = asyncio.Event()

    class ScopedLifecycleProvider(Provider):
        def __init__(self) -> None:
            super().__init__(ProviderConfig("scoped", mode=ProviderMode.PUSH))
            self.start_task: asyncio.Task[object] | None = None
            self.stop_task: asyncio.Task[object] | None = None
            self.start_scope: Scope | None = None
            self.stop_scope: Scope | None = None

        def on_start(self) -> None:
            self.start_task = asyncio.current_task()
            self.start_scope = app.providers.application.async_runtime.current_scope
            started.set()

        def on_stop(self) -> None:
            self.stop_task = asyncio.current_task()
            self.stop_scope = app.providers.application.async_runtime.current_scope

    provider = ScopedLifecycleProvider()
    app.providers.add(provider)
    running = asyncio.create_task(app.run_until_stopped())
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        provider_scope = provider.provider_scope
        assert provider.state is ProviderState.READY
        assert provider.start_task is not None
        assert provider.start_scope is provider_scope
        assert provider_scope.kind is ScopeKind.PROVIDER
        assert (
            app.providers.application.async_runtime.counters(provider_scope).active == 1
        )
    finally:
        app.stop(reason="provider scope verified")

    assert await asyncio.wait_for(running, timeout=1) == 0
    assert provider.state.value == ProviderState.STOPPED.value
    assert provider.stop_task is provider.start_task
    assert provider.stop_scope is provider.start_scope
    assert provider.start_scope is not None and provider.start_scope.torn_down


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX asyncio process contract")
async def test_public_command_provider_uses_scoped_asyncio_subprocess_exec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[tuple[tuple[object, ...], asyncio.Task[object] | None]] = []
    original_spawn = asyncio.create_subprocess_exec

    async def observe_spawn(
        *argv: object,
        **options: object,
    ) -> asyncio.subprocess.Process:
        spawned.append((argv, asyncio.current_task()))
        return await original_spawn(*argv, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", observe_spawn)
    backend = HeadlessBackend()
    app = Application(id="async-command", backend=backend)
    table = Table(id="command-output")
    app.set_root(Vertical(Label("Async command"), table))
    provider = CommandProvider(
        ProviderConfig("command", jitter=0.0),
        CommandSpec(
            (
                sys.executable,
                "-c",
                'print(\'{"kind":"asyncio","value":7}\')',
            ),
            parser=ParserSpec("jsonl"),
        ),
    )
    app.providers.add(provider)
    app.bind(
        source="provider:command.records",
        target="widget:command-output.rows",
    )

    running = asyncio.create_task(app.run_until_stopped())
    try:
        for _ in range(300):
            if table.model.row_count == 1 and "asyncio" in backend.plain_text():
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("async command output did not reach the rendered Table")
        assert len(spawned) == 1
        assert spawned[0][0] == provider.command_spec.argv
        assert spawned[0][1] is not None
        provider_scope = provider.provider_scope
        assert provider_scope.kind is ScopeKind.PROVIDER
        assert (
            app.providers.application.async_runtime.counters(provider_scope).active == 1
        )
    finally:
        app.stop(reason="async command verified")

    assert await asyncio.wait_for(running, timeout=2) == 0
    assert provider.state.value == ProviderState.STOPPED.value


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX asyncio process contract")
async def test_public_provider_shutdown_reaps_async_command_process_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned = asyncio.Event()
    original_spawn = asyncio.create_subprocess_exec

    async def observe_spawn(
        *argv: object,
        **options: object,
    ) -> asyncio.subprocess.Process:
        process = await original_spawn(*argv, **options)  # type: ignore[arg-type]
        spawned.set()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", observe_spawn)
    sentinel = tmp_path / "provider-child-escaped"
    child = (
        "import pathlib,sys,time;time.sleep(.5);"
        "pathlib.Path(sys.argv[1]).write_text('escaped')"
    )
    parent = (
        "import subprocess,sys,time;"
        "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]]);"
        "time.sleep(30)"
    )
    app = Application(id="async-command-cancel", backend=HeadlessBackend())
    app.set_root(Label("Cancelling command"))
    provider = CommandProvider(
        ProviderConfig("command", timeout_ms=60_000, jitter=0.0),
        CommandSpec(
            (sys.executable, "-c", parent, child, str(sentinel)),
            kill_grace_ms=50,
        ),
    )
    app.providers.add(provider)

    running = asyncio.create_task(app.run_until_stopped())
    await asyncio.wait_for(spawned.wait(), timeout=2)
    provider_scope = provider.provider_scope
    assert app.providers.application.async_runtime.counters(provider_scope).active == 2
    app.stop(reason="cancel command tree")
    assert await asyncio.wait_for(running, timeout=2) == 0
    await asyncio.sleep(0.7)
    assert not sentinel.exists()
    assert provider.state.value == ProviderState.STOPPED.value


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX asyncio process contract")
async def test_public_command_stream_uses_scoped_asyncio_and_time_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    processes: list[asyncio.subprocess.Process] = []
    original_spawn = asyncio.create_subprocess_exec

    async def observe_spawn(
        *argv: object,
        **options: object,
    ) -> asyncio.subprocess.Process:
        process = await original_spawn(*argv, **options)  # type: ignore[arg-type]
        processes.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", observe_spawn)
    backend = HeadlessBackend()
    app = Application(id="async-command-stream", backend=backend)
    table = Table(id="stream-output")
    app.set_root(Vertical(Label("Async command stream"), table))
    script = (
        "import time;"
        'print(\'{"step":1,"state":"starting"}\',flush=True);'
        "time.sleep(.2);"
        'print(\'{"step":2,"state":"ready"}\',flush=True);'
        "time.sleep(.2)"
    )
    provider = CommandStreamProvider(
        ProviderConfig("stream", timeout_ms=2_000, jitter=0.0),
        CommandSpec(
            (sys.executable, "-c", script),
            parser=ParserSpec("jsonl"),
        ),
    )
    samples: list[Sample] = []
    app.providers.add(provider)
    app.providers.subscribe("stream", samples.append)
    app.bind(
        source="provider:stream.records",
        target="widget:stream-output.rows",
    )

    running = asyncio.create_task(app.run_until_stopped())
    try:
        for _ in range(200):
            if table.model.row_count >= 1:
                break
            await asyncio.sleep(0.005)
        else:
            pytest.fail("time-batched stream record did not reach the Table")
        assert len(processes) == 1
        assert processes[0].returncode is None
        provider_scope = provider.provider_scope
        counters = app.providers.application.async_runtime.counters(provider_scope)
        assert counters.active == 2
        assert counters.active_timers == 1

        for _ in range(300):
            if len(samples) >= 2 and "ready" in backend.plain_text():
                break
            await asyncio.sleep(0.005)
        else:
            pytest.fail("complete command stream did not reach the rendered Table")
        records = [record for sample in samples for record in sample.value]
        assert [record["step"] for record in records] == [1, 2]
        assert provider.stream_counters.records == 2
        assert provider.stream_counters.time_flushes >= 1
    finally:
        app.stop(reason="async command stream verified")

    assert await asyncio.wait_for(running, timeout=2) == 0
    assert provider.state.value == ProviderState.STOPPED.value


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX asyncio process contract")
async def test_public_async_command_stream_block_buffer_is_lossless() -> None:
    app = Application(id="async-command-stream-block", backend=HeadlessBackend())
    table = Table(id="blocked-stream-output")
    app.set_root(table)
    script = (
        "import json;"
        "[print(json.dumps({'index':index}),flush=True) for index in range(37)]"
    )
    provider = CommandStreamProvider(
        ProviderConfig("stream", timeout_ms=2_000, jitter=0.0),
        CommandSpec(
            (sys.executable, "-c", script),
            parser=ParserSpec("jsonl"),
        ),
        buffer_capacity=3,
        eviction=EvictionPolicy.BLOCK,
    )
    samples: list[Sample] = []
    app.providers.add(provider)
    app.providers.subscribe("stream", samples.append)
    app.bind(
        source="provider:stream.records",
        target="widget:blocked-stream-output.rows",
    )

    running = asyncio.create_task(app.run_until_stopped())
    try:
        for _ in range(400):
            delivered = sum(len(sample.value) for sample in samples)
            if delivered == 37:
                break
            await asyncio.sleep(0.005)
        else:
            pytest.fail("bounded BLOCK stream did not deliver every record")
        records = [record for sample in samples for record in sample.value]
        assert [record["index"] for record in records] == list(range(37))
        assert provider.buffer.dropped == 0
        assert provider.stream_counters.records == 37
    finally:
        app.stop(reason="lossless block stream verified")

    assert await asyncio.wait_for(running, timeout=2) == 0


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "posix", reason="POSIX asyncio process contract")
async def test_public_provider_shutdown_reaps_async_command_stream_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned = asyncio.Event()
    original_spawn = asyncio.create_subprocess_exec

    async def observe_spawn(
        *argv: object,
        **options: object,
    ) -> asyncio.subprocess.Process:
        process = await original_spawn(*argv, **options)  # type: ignore[arg-type]
        spawned.set()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", observe_spawn)
    sentinel = tmp_path / "stream-child-escaped"
    child = (
        "import pathlib,sys,time;time.sleep(.5);"
        "pathlib.Path(sys.argv[1]).write_text('escaped')"
    )
    parent = (
        "import subprocess,sys,time;"
        'print(\'{"state":"started"}\',flush=True);'
        "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]]);"
        "time.sleep(30)"
    )
    app = Application(id="async-command-stream-cancel", backend=HeadlessBackend())
    app.set_root(Label("Cancelling command stream"))
    provider = CommandStreamProvider(
        ProviderConfig("stream", timeout_ms=60_000, jitter=0.0),
        CommandSpec(
            (sys.executable, "-c", parent, child, str(sentinel)),
            parser=ParserSpec("jsonl"),
            kill_grace_ms=50,
        ),
    )
    app.providers.add(provider)

    running = asyncio.create_task(app.run_until_stopped())
    await asyncio.wait_for(spawned.wait(), timeout=2)
    provider_scope = provider.provider_scope
    assert app.providers.application.async_runtime.counters(provider_scope).active == 2
    app.stop(reason="cancel command stream tree")
    assert await asyncio.wait_for(running, timeout=2) == 0
    await asyncio.sleep(0.7)
    assert not sentinel.exists()
    assert provider.state.value == ProviderState.STOPPED.value


def test_bind_rejects_unresolved_source_before_backend_startup() -> None:
    app = Application(id="binding-validation", backend=HeadlessBackend())
    app.set_root(Table(id="target"))
    with pytest.raises(BindingError, match="unknown provider"):
        app.bind(
            source="provider:missing.records",
            target="widget:target.rows",
        )
    assert app.state is AppState.CREATED
