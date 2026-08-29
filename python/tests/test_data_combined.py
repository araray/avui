"""Native derived-provider synchronization and registry tests."""

from __future__ import annotations

from dataclasses import replace

import pytest

from avui.data import (
    CoalesceMode,
    CombinedProvider,
    CombinedSyncPolicy,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderError,
    ProviderFactoryServices,
    ProviderManager,
    ProviderMode,
    ProviderRegistry,
    ProviderState,
    Sample,
    register_native_providers,
)
from avui.runtime import Application, VirtualClock


class ManualPush(Provider):
    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(
            replace(config, mode=ProviderMode.PUSH, coalesce=CoalesceMode.NONE)
        )

    def emit(self, value: object) -> None:
        self._deliver(PollResult.good(value))


def setup_members(
    application_id: str,
) -> tuple[Application, ProviderManager, ManualPush, ManualPush]:
    application = Application(application_id, VirtualClock())
    manager = ProviderManager(application)
    left = ManualPush(ProviderConfig("left"))
    right = ManualPush(ProviderConfig("right"))
    manager.add(left)
    manager.add(right)
    manager.start("left")
    manager.start("right")
    return application, manager, left, right


def test_latest_all_waits_for_every_member_then_emits_each_update() -> None:
    application, manager, left, right = setup_members("latest-all")
    combined = CombinedProvider(
        ProviderConfig("pair"),
        manager,
        ("left", "right"),
        CombinedSyncPolicy.LATEST_ALL,
    )
    samples: list[Sample] = []
    manager.add(combined)
    manager.subscribe("pair", samples.append)
    manager.start("pair")

    left.emit(None)
    application.drain(4096)
    assert samples == []
    right.emit(2)
    application.drain(4096)
    assert [sample.value for sample in samples] == [{"left": None, "right": 2}]
    assert samples[-1].metadata["trigger"] == "right"
    left.emit(3)
    application.drain(4096)
    assert samples[-1].value == {"left": 3, "right": 2}
    assert samples[-1].metadata["trigger"] == "left"
    assert combined.produced_count == 3


def test_latest_any_emits_partial_snapshot_on_first_member() -> None:
    application, manager, left, right = setup_members("latest-any")
    combined = CombinedProvider(
        ProviderConfig("pair"),
        manager,
        ("left", "right"),
        CombinedSyncPolicy.LATEST_ANY,
    )
    samples: list[Sample] = []
    manager.add(combined)
    manager.subscribe("pair", samples.append)
    manager.start("pair")

    left.emit(1)
    application.drain(4096)
    assert samples[-1].value == {"left": 1, "right": None}
    right.emit({"ready": True})
    application.drain(4096)
    assert samples[-1].value == {"left": 1, "right": {"ready": True}}


def test_pull_combined_polls_only_cached_member_snapshots() -> None:
    application, manager, left, right = setup_members("pull")
    combined = CombinedProvider(
        ProviderConfig("pair", interval_ms=100, jitter=0),
        manager,
        ("left", "right"),
        CombinedSyncPolicy.LATEST_ALL,
        ProviderMode.PULL,
    )
    samples: list[Sample] = []
    manager.add(combined)
    manager.subscribe("pair", samples.append)
    manager.start("pair")
    application.drain(4096)
    assert samples == []

    left.emit(1)
    right.emit(2)
    application.drain(4096)
    assert samples == []
    clock = application.clock
    assert isinstance(clock, VirtualClock)
    clock.set(100)
    application.drain(4096)
    assert [sample.value for sample in samples] == [{"left": 1, "right": 2}]
    assert "trigger" not in samples[0].metadata


def test_append_combined_never_coalesces_derived_samples() -> None:
    application, manager, left, right = setup_members("append")
    combined = CombinedProvider(
        ProviderConfig("pair", default_merge="append"),
        manager,
        ("left", "right"),
        CombinedSyncPolicy.LATEST_ALL,
    )
    samples: list[Sample] = []
    manager.add(combined)
    manager.subscribe("pair", samples.append)
    manager.start("pair")
    assert combined.config.coalesce is CoalesceMode.NONE

    left.emit(1)
    right.emit(2)
    left.emit(3)
    left.emit(4)
    application.drain(4096)
    assert [sample.value for sample in samples] == [
        {"left": 1, "right": 2},
        {"left": 3, "right": 2},
        {"left": 4, "right": 2},
    ]


def test_combined_stop_detaches_and_restart_has_one_subscription_per_member() -> None:
    application, manager, left, right = setup_members("restart")
    combined = CombinedProvider(
        ProviderConfig("pair"),
        manager,
        ("left", "right"),
        CombinedSyncPolicy.LATEST_ALL,
    )
    samples: list[Sample] = []
    manager.add(combined)
    manager.subscribe("pair", samples.append)
    manager.start("pair")
    left.emit(1)
    right.emit(2)
    application.drain(4096)
    assert len(samples) == 1

    manager.stop("pair")
    left.emit(3)
    application.drain(4096)
    assert len(samples) == 1
    manager.start("pair")
    left.emit(4)
    application.drain(4096)
    assert len(samples) == 2
    assert samples[-1].value == {"left": 4, "right": 2}


def test_combined_start_rolls_back_partial_member_subscriptions() -> None:
    application = Application("rollback", VirtualClock())
    manager = ProviderManager(application)
    left = ManualPush(ProviderConfig("left"))
    manager.add(left)
    manager.start("left")
    combined = CombinedProvider(
        ProviderConfig("pair"),
        manager,
        ("left", "missing"),
        CombinedSyncPolicy.LATEST_ALL,
    )
    manager.add(combined)
    manager.start("pair")
    assert combined.state is ProviderState.FAILED
    left.emit(1)
    application.drain(4096)
    assert combined.produced_count == 0


def test_combined_declaration_and_constructor_validation_are_closed() -> None:
    _application, manager, _left, _right = setup_members("validation")
    with pytest.raises(ProviderError, match=">= 2"):
        CombinedProvider(
            ProviderConfig("one"),
            manager,
            ("left",),
            CombinedSyncPolicy.LATEST_ALL,
        )
    with pytest.raises(TypeError, match="members"):
        CombinedProvider(
            ProviderConfig("bad"),
            manager,
            ("left", ""),
            CombinedSyncPolicy.LATEST_ALL,
        )


def test_combined_registry_factory_requires_live_whole_provider_references() -> None:
    _application, manager, _left, _right = setup_members("registry")
    registry = ProviderRegistry()
    assert register_native_providers(registry).ok
    services = ProviderFactoryServices(provider_manager=manager)
    combined = registry.create(
        "combined",
        ProviderConfig("pair"),
        {
            "sources": ["provider:left", "provider:right"],
            "sync": "latest-any",
            "mode": "pull",
        },
        services,
    )
    assert isinstance(combined, CombinedProvider)
    assert combined.member_ids == ("left", "right")
    assert combined.policy is CombinedSyncPolicy.LATEST_ANY
    assert combined.mode is ProviderMode.PULL

    with pytest.raises(ProviderError, match="ProviderManager"):
        registry.create(
            "combined",
            ProviderConfig("no-manager"),
            {"sources": ["provider:left", "provider:right"]},
        )
    with pytest.raises(ProviderError, match="bounded window"):
        registry.create(
            "combined",
            ProviderConfig("unbounded"),
            {
                "sources": ["provider:left", "provider:right"],
                "sync": "sequence-window",
            },
            services,
        )
    with pytest.raises(ProviderError, match="unknown provider"):
        registry.create(
            "combined",
            ProviderConfig("unknown"),
            {"sources": ["provider:left", "provider:missing"]},
            services,
        )
    with pytest.raises(ProviderError, match="whole provider"):
        registry.create(
            "combined",
            ProviderConfig("bad-reference"),
            {"sources": ["left", "provider:right"]},
            services,
        )
