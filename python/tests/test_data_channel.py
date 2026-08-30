"""Typed channels and their bounded native provider adapter."""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Thread

import pytest

from avui.data import (
    CHANNEL_FLUSH_RECOVERY_MS,
    ChannelProvider,
    ProviderConfig,
    ProviderError,
    ProviderFactoryServices,
    ProviderManager,
    ProviderRegistry,
    ProviderState,
    Sample,
    register_native_providers,
)
from avui.events import ChannelHub
from avui.runtime import (
    Application,
    Event,
    Lane,
    Message,
    PostResult,
    Scope,
    ScopeKind,
    VirtualClock,
    lane_capacity,
)
from avui.tags import Provenance, Tag, TagAssignment, TypeRegistry


@dataclass(slots=True)
class Node:
    identifier: str
    type_name: str = "Widget"
    tag_assignments: list[TagAssignment] = field(default_factory=list)
    parent: Node | None = None
    children: list[Node] = field(default_factory=list)
    states: set[str] = field(default_factory=set)

    def assign(self, text: str) -> None:
        self.tag_assignments.append(TagAssignment(Tag.parse(text), Provenance.CODE))

    def pseudo_state(self, name: str) -> bool:
        return name in self.states


def test_channel_hub_combines_event_and_live_tag_selectors() -> None:
    hub = ChannelHub()
    scope = Scope(ScopeKind.VIEW, "dashboard")
    types = TypeRegistry()
    assert types.register_type("Table")
    metrics = Node("metrics", "Table")
    metrics.assign("prod")
    footer = Node("footer", "Table")
    delivered: list[str] = []

    result = hub.subscribe(
        scope,
        "user.metrics@prod",
        types,
        lambda event, origin: delivered.append(
            f"{event.type}@{origin.identifier if origin is not None else 'null'}"
        ),
    )
    assert result.ok and result.diagnostics == ()
    assert hub.publish(Event("user.metrics"), metrics) == 1
    assert hub.publish(Event("user.metrics"), footer) == 0
    assert hub.publish(Event("user.metrics"), None) == 0
    assert hub.publish(Event("user.other"), metrics) == 0
    assert delivered == ["user.metrics@metrics"]


def test_channel_hub_rejects_keyboard_and_compile_errors() -> None:
    hub = ChannelHub()
    scope = Scope(ScopeKind.APPLICATION, "app")
    for selector in ("input.key.pressed", "input.key.*", "input.*", "*"):
        result = hub.subscribe(scope, selector, None, lambda _event, _origin: None)
        assert not result.ok
        assert result.diagnostics[-1].code == "channel.keyboard"
    invalid = hub.subscribe(
        scope, "user.x@:bogus-state", None, lambda _event, _origin: None
    )
    assert not invalid.ok and invalid.diagnostics

    accepted = hub.subscribe(
        scope, "user.*", None, lambda _event, _origin: pytest.fail("notified")
    )
    assert accepted.ok
    assert hub.publish(Event("input.key.pressed")) == 0
    assert hub.publish(Event("input.key.unhandled")) == 0


def test_channel_subscriptions_follow_scope_and_snapshot_lifetimes() -> None:
    hub = ChannelHub()
    scope = Scope(ScopeKind.VIEW, "view")
    seen: list[str] = []
    second_identifier = 0

    def first(_event: Event, _origin: object) -> None:
        seen.append("first")
        assert hub.unsubscribe(second_identifier)

    assert hub.subscribe(scope, "user.tick", None, first).ok
    second = hub.subscribe(
        scope, "user.tick", None, lambda _event, _origin: seen.append("second")
    )
    assert second.identifier is not None
    second_identifier = second.identifier
    assert hub.subscriber_count == 2
    assert hub.publish(Event("user.tick")) == 1
    assert seen == ["first"]
    scope.teardown()
    assert hub.subscriber_count == 0
    assert hub.publish(Event("user.tick")) == 0


def test_channel_provider_normalizes_filters_and_appends() -> None:
    clock = VirtualClock()
    application = Application("channels", clock)
    manager = ProviderManager(application)
    hub = ChannelHub()
    provider = ChannelProvider(ProviderConfig("feed"), hub, "user.metrics")
    samples: list[Sample] = []
    manager.add(provider)
    manager.subscribe("feed", samples.append)
    manager.start("feed")
    assert provider.state is ProviderState.READY
    assert provider.mode.value == "push"
    assert provider.config.default_merge == "append"
    assert provider.config.coalesce.value == "none"

    assert (
        hub.publish(
            Event(
                "user.metrics",
                seq=7,
                ts_ms=12,
                source="test:channel",
                payload={"cpu": 12},
            )
        )
        == 1
    )
    assert hub.publish(Event("user.other")) == 0
    assert samples == []
    application.drain(4096)
    assert len(samples) == 1
    assert samples[0].value == {
        "type": "user.metrics",
        "payload": {"cpu": 12},
        "seq": 7,
        "ts_ms": 12,
        "source": "test:channel",
    }
    assert samples[0].metadata["channel_seq"] == 7


def test_channel_provider_stop_discards_late_records_and_restart_is_fresh() -> None:
    application = Application("rebind", VirtualClock())
    manager = ProviderManager(application)
    hub = ChannelHub()
    provider = ChannelProvider(ProviderConfig("feed"), hub, "user.tick")
    samples: list[Sample] = []
    manager.add(provider)
    manager.subscribe("feed", samples.append)
    manager.start("feed")
    assert hub.subscriber_count == 1
    hub.publish(Event("user.tick", seq=1))
    manager.stop("feed")
    assert hub.subscriber_count == 0
    application.drain(4096)
    assert samples == []

    manager.start("feed")
    assert hub.subscriber_count == 1
    hub.publish(Event("user.tick", seq=2))
    application.drain(4096)
    assert [sample.metadata["channel_seq"] for sample in samples] == [2]


def test_channel_provider_bounds_burst_and_accounts_source_loss() -> None:
    application = Application("burst", VirtualClock())
    manager = ProviderManager(application)
    hub = ChannelHub()
    provider = ChannelProvider(ProviderConfig("feed"), hub, "user.tick")
    samples: list[Sample] = []
    manager.add(provider)
    manager.subscribe("feed", samples.append)
    manager.start("feed")

    capacity = provider.buffer.capacity
    for sequence in range(1, capacity + 4):
        assert hub.publish(Event("user.tick", seq=sequence)) == 1
    assert provider.buffer.size == capacity
    assert provider.channel_counters.received == capacity + 3
    assert provider.channel_counters.source_dropped == 3
    application.drain(10_000)
    assert len(samples) == capacity
    assert samples[0].metadata["channel_seq"] == 4
    assert samples[-1].metadata["channel_seq"] == capacity + 3
    assert provider.counters.dropped == 3


def test_channel_provider_recovers_an_evicted_off_writer_flush() -> None:
    clock = VirtualClock()
    application = Application("recovery", clock)
    manager = ProviderManager(application)
    hub = ChannelHub()
    provider = ChannelProvider(ProviderConfig("feed"), hub, "user.tick")
    samples: list[Sample] = []
    manager.add(provider)
    manager.subscribe("feed", samples.append)
    manager.start("feed")

    event = Event("user.tick", seq=1, payload={"value": 42})
    publisher = Thread(target=lambda: hub.publish(event), daemon=False)
    publisher.start()
    publisher.join()
    assert samples == [] and provider.buffer.size == 1

    for index in range(lane_capacity(Lane.PROVIDER)):
        assert application.queue.post(
            Message(
                Lane.PROVIDER,
                lambda: None,
                coalesce_key=f"evict-channel-flush:{index}",
            )
        ) is not PostResult.REJECTED

    clock.advance_ms(CHANNEL_FLUSH_RECOVERY_MS)
    application.drain(10_000)

    assert len(samples) == 1
    assert samples[0].value["payload"]["value"] == 42
    assert provider.buffer.size == 0
    assert provider.channel_counters.received == 1
    assert provider.channel_counters.queue_rejected == 0
    assert provider.channel_counters.flush_recovered == 1


def test_channel_registry_factory_requires_typed_services_and_selector() -> None:
    registry = ProviderRegistry()
    assert register_native_providers(registry).ok
    hub = ChannelHub()
    types = TypeRegistry()
    provider = registry.create(
        "channel",
        ProviderConfig("feed"),
        {"channel": "user.metrics"},
        ProviderFactoryServices(channel_hub=hub, tag_types=types),
    )
    assert isinstance(provider, ChannelProvider)
    assert provider.selector_text == "user.metrics"
    with pytest.raises(ProviderError, match="ChannelHub"):
        registry.create(
            "channel", ProviderConfig("missing-service"), {"channel": "user.x"}
        )
    with pytest.raises(ProviderError, match="non-empty"):
        registry.create(
            "channel",
            ProviderConfig("missing-selector"),
            {},
            ProviderFactoryServices(channel_hub=hub),
        )


def test_channel_selector_errors_fail_provider_start() -> None:
    application = Application("keyboard", VirtualClock())
    manager = ProviderManager(application)
    hub = ChannelHub()
    provider = ChannelProvider(ProviderConfig("keyboard"), hub, "input.key.pressed")
    manager.add(provider)
    manager.start("keyboard")
    assert provider.state is ProviderState.FAILED
    assert hub.subscriber_count == 0


def test_channel_publish_revalidates_mutated_payloads() -> None:
    hub = ChannelHub()
    event = Event("timer.fired", payload=[])
    event.payload.append(object())
    with pytest.raises(ValueError):
        hub.publish(event)
