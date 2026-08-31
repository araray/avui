"""End-to-end Python declarative runtime host tests."""

from __future__ import annotations

from pathlib import Path

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandContext, CommandStatus
from avui.config import (
    DeclarativeRuntimeHost,
    RuntimeHostConfig,
    load_fully_validated_app,
)
from avui.core import Size
from avui.runtime import AppState


EXAMPLES = Path(__file__).parents[2] / "examples"


def host_at(
    path: Path,
    *,
    activate_providers: bool,
) -> DeclarativeRuntimeHost:
    loaded = load_fully_validated_app(path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    return DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        path,
        RuntimeHostConfig(
            activate_providers=activate_providers,
            force_ascii=True,
        ),
        HeadlessBackend(HeadlessConfig(Size(100, 30))),
    )


def test_starts_and_paints_every_example_without_activating_commands() -> None:
    for path in sorted(EXAMPLES.glob("**/*.yaml")):
        host = host_at(path, activate_providers=False)
        host.start()
        assert host.running
        assert host.pipeline.frames_committed == 1
        assert host.backend.plain_text().strip()  # type: ignore[attr-defined]
        host.close()
        assert host.application.state is AppState.TERMINATED


def test_static_provider_reaches_first_frame_and_quit_terminates() -> None:
    host = host_at(EXAMPLES / "hello.yaml", activate_providers=True)
    host.start()

    frame = host.backend.plain_text()  # type: ignore[attr-defined]
    assert "Hello from a declarative AVUI application." in frame
    result = host.commands.invoke("quit", None, CommandContext())
    assert result.status is CommandStatus.COMPLETED
    host.session.run_cycle()
    assert host.application.state is AppState.TERMINATED

    host.close()
    assert host.backend.shutdown_called  # type: ignore[attr-defined]
