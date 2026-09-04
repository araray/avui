"""P3 focused boundary tests: data queue/buffer structured errors.

Every explicit bare ``TypeError``/``ValueError`` previously raised at the
public queue/buffer/combined/channel boundaries is now a structured,
catch-compatible AVUI error (``avui.errors.ArgumentError``, which subclasses
``ValidationError`` -> ``ValueError`` and ``TypeError``). These tests pin the
structured fields, the built-in catch compatibility, and the preserved
capacity/eviction/rollback semantics of AVUI-DAT-010/025/027/028 and
AVUI-EVT-013.
"""

from __future__ import annotations

from dataclasses import replace

import math

import pytest

from avui.data import (
    BindingOverflow,
    BindingPush,
    BindingQueue,
    BindingQueueConfig,
    BufferedRecord,
    ChannelProvider,
    CombinedProvider,
    CombinedSyncPolicy,
    CoalesceMode,
    EvictionPolicy,
    IngestResult,
    MAX_RECORD_CAPACITY,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderError,
    ProviderManager,
    ProviderMode,
    ProviderState,
    RecordBuffer,
    RecordBufferView,
    Sample,
    SampleQuality,
    UpdateMode,
)
from avui.errors import ArgumentError
from avui.events import ChannelHub
from avui.runtime import Application, Event, VirtualClock


def envelope(sequence: int) -> Sample:
    return Sample(
        {"seq": sequence},
        timestamp_ms=sequence * 10,
        wall_timestamp_ms=1000 + sequence,
        sequence=sequence,
        source_id="avui://app/test/provider/feed",
        quality=SampleQuality.DEGRADED,
    )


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


def assert_argument(
    error: ArgumentError,
    *,
    parameter: str,
    source: str,
    code: str = "validation.failed",
) -> None:
    assert error.code == code
    assert error.context["parameter"] == parameter
    assert error.context["source"] == source


# ---------------------------------------------------------------------------
# backpressure.py — BindingQueueConfig / BindingQueue boundaries
# ---------------------------------------------------------------------------


def test_binding_queue_config_numeric_boundaries_are_structured() -> None:
    with pytest.raises(ValueError, match="depth") as excinfo:
        BindingQueueConfig(depth=0)
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(
        excinfo.value, parameter="depth", source="avui.data.BindingQueueConfig"
    )
    assert excinfo.value.context["value"] == 0

    with pytest.raises(ArgumentError, match="sample_n") as excinfo:
        BindingQueueConfig(sample_n=-1)
    assert_argument(
        excinfo.value, parameter="sample_n", source="avui.data.BindingQueueConfig"
    )

    # Integer extremes and non-int types are rejected before construction.
    with pytest.raises(ArgumentError, match="depth") as excinfo:
        BindingQueueConfig(depth=-(2**63))
    assert excinfo.value.context["value"] == -(2**63)
    with pytest.raises(ArgumentError, match="depth") as excinfo:
        BindingQueueConfig(depth=True)  # type: ignore[arg-type]
    assert_argument(
        excinfo.value, parameter="depth", source="avui.data.BindingQueueConfig"
    )


def test_binding_queue_config_typed_policies_are_structured() -> None:
    with pytest.raises(TypeError, match="overflow policy") as excinfo:
        BindingQueueConfig(overflow=BindingOverflow.DROP_OLDEST.value)  # type: ignore[arg-type]
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(
        excinfo.value, parameter="overflow", source="avui.data.BindingQueueConfig"
    )
    assert excinfo.value.context["actual_type"] == "str"

    with pytest.raises(TypeError, match="update mode") as excinfo:
        BindingQueueConfig(mode=UpdateMode.WINDOW.value)  # type: ignore[arg-type]
    assert_argument(excinfo.value, parameter="mode", source="avui.data.BindingQueueConfig")
    assert excinfo.value.context["actual_type"] == "str"


def test_binding_queue_requires_typed_config_and_samples() -> None:
    with pytest.raises(TypeError, match="BindingQueueConfig") as excinfo:
        BindingQueue(config=object())  # type: ignore[arg-type]
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(excinfo.value, parameter="config", source="avui.data.BindingQueue")
    assert excinfo.value.context["actual_type"] == "object"

    queue = BindingQueue()
    with pytest.raises(ValueError, match="Sample") as excinfo:
        queue.push("not-a-sample")  # type: ignore[arg-type]
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(
        excinfo.value, parameter="sample", source="avui.data.BindingQueue.push"
    )
    assert excinfo.value.context["actual_type"] == "str"
    # Atomic rejection: nothing was pushed or counted.
    assert queue.empty and queue.counters.pushed == 0


def test_binding_queue_all_overflow_policies_stay_bounded_and_distinct() -> None:
    for overflow, expected in (
        (BindingOverflow.COALESCE_LATEST, BindingPush.COALESCED),
        (BindingOverflow.DROP_OLDEST, BindingPush.DROPPED_OLDEST),
        (BindingOverflow.PAUSE_UPSTREAM, BindingPush.PAUSE_REQUESTED),
    ):
        queue = BindingQueue(
            BindingQueueConfig(
                depth=1, mode=UpdateMode.EVERY_SAMPLE, overflow=overflow
            )
        )
        assert queue.push(envelope(0)) is BindingPush.QUEUED
        assert queue.push(envelope(1)) is expected
        assert queue.size == 1


# ---------------------------------------------------------------------------
# buffers.py — RecordBuffer / BufferedRecord / RecordBufferView boundaries
# ---------------------------------------------------------------------------


def test_record_buffer_capacity_and_policy_boundaries_are_structured() -> None:
    with pytest.raises(ValueError, match="at least 1") as excinfo:
        RecordBuffer(0)
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(
        excinfo.value,
        parameter="record buffer capacity",
        source="avui.data.buffers._integer",
    )

    with pytest.raises(ArgumentError, match=str(MAX_RECORD_CAPACITY)) as excinfo:
        RecordBuffer(MAX_RECORD_CAPACITY + 1)
    assert excinfo.value.context["maximum"] == MAX_RECORD_CAPACITY

    with pytest.raises(TypeError, match="EvictionPolicy") as excinfo:
        RecordBuffer(1, "drop-oldest")  # type: ignore[arg-type]
    assert_argument(excinfo.value, parameter="policy", source="avui.data.RecordBuffer")
    assert excinfo.value.context["actual_type"] == "str"

    with pytest.raises(ArgumentError, match="capacity") as excinfo:
        RecordBuffer(2**64)
    assert_argument(excinfo.value, parameter="capacity", source="avui.data.RecordBuffer")


def test_record_buffer_view_requires_a_record_buffer() -> None:
    with pytest.raises(TypeError, match="RecordBuffer") as excinfo:
        RecordBufferView(2)  # type: ignore[arg-type]
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(
        excinfo.value, parameter="buffer", source="avui.data.RecordBufferView"
    )
    assert excinfo.value.context["actual_type"] == "int"

    view = RecordBufferView(RecordBuffer(2))
    assert view.capacity == 2 and view.empty


def test_record_json_domains_are_structured_and_atomic() -> None:
    buffer = RecordBuffer(4)
    with pytest.raises(ValueError, match="finite JSON") as excinfo:
        buffer.ingest(math.inf)
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(excinfo.value, parameter="record", source="avui.data.buffers._json")
    assert excinfo.value.context["reason"] == "non-finite-float"

    with pytest.raises(ValueError, match="finite JSON") as excinfo:
        buffer.ingest({"n": math.nan})
    assert isinstance(excinfo.value, ArgumentError)

    with pytest.raises(ArgumentError, match="string object keys") as excinfo:
        buffer.ingest({1: "x"})
    assert excinfo.value.context["reason"] == "non-string-object-key"

    with pytest.raises(ArgumentError, match="finite JSON") as excinfo:
        buffer.ingest(object())
    assert excinfo.value.context["actual_type"] == "object"

    # Atomic rejection before mutation or accounting.
    assert buffer.empty and buffer.ingested == 0 and buffer.next_seq == 0


def test_buffered_record_boundaries_are_structured() -> None:
    with pytest.raises(TypeError, match="integer") as excinfo:
        BufferedRecord(True, {"n": 1})
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(
        excinfo.value,
        parameter="buffer record sequence",
        source="avui.data.buffers._integer",
    )

    with pytest.raises(ValueError, match="at least 0") as excinfo:
        BufferedRecord(-1, {"n": 1})
    assert_argument(
        excinfo.value,
        parameter="buffer record sequence",
        source="avui.data.buffers._integer",
    )

    with pytest.raises(TypeError, match="synthetic-summary") as excinfo:
        BufferedRecord(0, {"n": 1}, synthetic_summary="yes")  # type: ignore[arg-type]
    assert_argument(
        excinfo.value, parameter="synthetic_summary", source="avui.data.BufferedRecord"
    )


def test_record_buffer_index_and_count_domains_are_structured() -> None:
    buffer = RecordBuffer(4)
    buffer.ingest({"n": 0})
    buffer.ingest({"n": 1})

    for call, message in (
        (lambda: buffer.at(-1), "record buffer index"),
        (lambda: buffer.consume_oldest(-1), "record consume count"),
        (lambda: buffer.replace_at(-1, {"n": 9}), "record buffer index"),
        (lambda: buffer.find_by_seq(-1), "record sequence"),
        (lambda: buffer.find_by_seq(True), "record sequence"),
    ):
        with pytest.raises(ArgumentError, match=message) as excinfo:
            call()
        assert excinfo.value.context["source"] == "avui.data.buffers._integer"

    # The malformed calls left the buffer untouched and monotonic.
    assert [item.seq for item in buffer.records] == [0, 1]
    assert buffer.next_seq == 2


def test_record_buffer_capacity_edges_keep_visible_overflow() -> None:
    single = RecordBuffer(1, EvictionPolicy.SUMMARIZE)
    assert single.ingest({"n": 0}) is IngestResult.APPENDED
    # Capacity-1 summarize cannot form a marker; it drops deterministically.
    assert single.ingest({"n": 1}) is IngestResult.APPENDED_WITH_EVICTION
    assert single.size == 1 and single.dropped == 1 and single.summarized == 0

    blocked = RecordBuffer(1, EvictionPolicy.BLOCK)
    blocked.ingest({"n": 0})
    assert blocked.ingest({"n": 1}) is IngestResult.WOULD_BLOCK
    assert blocked.size == 1 and blocked.dropped == 0

    largest = RecordBuffer(MAX_RECORD_CAPACITY, EvictionPolicy.DROP_NEWEST)
    assert largest.capacity == MAX_RECORD_CAPACITY
    assert largest.empty


# ---------------------------------------------------------------------------
# combined.py — CombinedProvider member/policy boundaries and start rollback
# ---------------------------------------------------------------------------


def test_combined_constructor_boundaries_are_structured() -> None:
    _application, manager, _left, _right = setup_members("boundary")
    config = ProviderConfig("combined")

    with pytest.raises(TypeError, match="ProviderManager") as excinfo:
        CombinedProvider(
            config,
            "not-a-manager",  # type: ignore[arg-type]
            ("left", "right"),
            CombinedSyncPolicy.LATEST_ALL,
        )
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(
        excinfo.value, parameter="manager", source="avui.data.CombinedProvider"
    )
    assert excinfo.value.context["actual_type"] == "str"

    with pytest.raises(ArgumentError, match="non-empty strings") as excinfo:
        CombinedProvider(
            config,
            manager,
            ["left", "right"],  # type: ignore[arg-type]
            CombinedSyncPolicy.LATEST_ALL,
        )
    assert_argument(
        excinfo.value, parameter="member_ids", source="avui.data.CombinedProvider"
    )

    with pytest.raises(TypeError, match="non-empty strings") as excinfo:
        CombinedProvider(config, manager, ("left", ""), CombinedSyncPolicy.LATEST_ALL)
    assert isinstance(excinfo.value, ArgumentError)

    with pytest.raises(ArgumentError, match="non-empty strings") as excinfo:
        CombinedProvider(
            config,
            manager,
            ("left", 7),  # type: ignore[arg-type]
            CombinedSyncPolicy.LATEST_ALL,
        )
    assert_argument(
        excinfo.value, parameter="member_ids", source="avui.data.CombinedProvider"
    )

    # Member-count policy remains the structured data ProviderError.
    with pytest.raises(ProviderError, match=">= 2") as excinfo:
        CombinedProvider(config, manager, ("left",), CombinedSyncPolicy.LATEST_ALL)
    assert isinstance(excinfo.value, ProviderError)

    with pytest.raises(TypeError, match="CombinedSyncPolicy") as excinfo:
        CombinedProvider(
            config,
            manager,
            ("left", "right"),
            "latest-all",  # type: ignore[arg-type]
        )
    assert_argument(
        excinfo.value, parameter="policy", source="avui.data.CombinedProvider"
    )

    with pytest.raises(TypeError, match="ProviderMode") as excinfo:
        CombinedProvider(
            config,
            manager,
            ("left", "right"),
            CombinedSyncPolicy.LATEST_ALL,
            mode="pull",  # type: ignore[arg-type]
        )
    assert_argument(excinfo.value, parameter="mode", source="avui.data.CombinedProvider")
    assert excinfo.value.context["actual_type"] == "str"


def test_combined_start_rolls_back_installed_subscriptions_on_failure() -> None:
    clock = VirtualClock()
    application = Application("rollback", clock)
    manager = ProviderManager(application)
    manager.add(ManualPush(ProviderConfig("left")))
    probe_seen: list[Sample] = []
    probe_identifier = manager.subscribe("left", probe_seen.append)

    combined = CombinedProvider(
        ProviderConfig("pair"),
        manager,
        ("left", "right"),
        CombinedSyncPolicy.LATEST_ALL,
    )
    manager.add(combined)
    # "right" is unknown, so the second subscribe raises mid on_start.
    manager.start("pair")
    assert combined.state is ProviderState.FAILED

    # The rolled-back "left" subscription identifier is already released.
    assert not manager.unsubscribe(probe_identifier + 1)
    assert manager.unsubscribe(probe_identifier)


# ---------------------------------------------------------------------------
# channel.py — ChannelProvider constructor boundaries and post-close work
# ---------------------------------------------------------------------------


def test_channel_constructor_boundaries_are_structured() -> None:
    hub = ChannelHub()

    with pytest.raises(TypeError, match="ChannelHub") as excinfo:
        ChannelProvider(
            ProviderConfig("feed"),
            "not-a-hub",  # type: ignore[arg-type]
            "user.metrics",
        )
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(excinfo.value, parameter="hub", source="avui.data.ChannelProvider")
    assert excinfo.value.context["actual_type"] == "str"

    with pytest.raises(ValueError, match="non-empty string") as excinfo:
        ChannelProvider(ProviderConfig("feed"), hub, "")
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(
        excinfo.value, parameter="selector_text", source="avui.data.ChannelProvider"
    )

    with pytest.raises(ArgumentError, match="non-empty string") as excinfo:
        ChannelProvider(ProviderConfig("feed"), hub, 7)  # type: ignore[arg-type]
    assert_argument(
        excinfo.value, parameter="selector_text", source="avui.data.ChannelProvider"
    )

    with pytest.raises(TypeError, match="TypeRegistry") as excinfo:
        ChannelProvider(
            ProviderConfig("feed"),
            hub,
            "user.metrics",
            types="registry",  # type: ignore[arg-type]
        )
    assert isinstance(excinfo.value, ArgumentError)
    assert_argument(excinfo.value, parameter="types", source="avui.data.ChannelProvider")
    assert excinfo.value.context["actual_type"] == "str"

    provider = ChannelProvider(ProviderConfig("feed"), hub, "user.metrics")
    assert provider.selector_text == "user.metrics"


def test_channel_provider_ignores_events_delivered_after_close() -> None:
    application = Application("post-close", VirtualClock())
    manager = ProviderManager(application)
    hub = ChannelHub()
    provider = ChannelProvider(ProviderConfig("feed"), hub, "user.tick")
    manager.add(provider)
    manager.start("feed")
    assert hub.publish(Event("user.tick", seq=1)) == 1
    application.drain(4096)
    assert provider.channel_counters.received == 1

    manager.stop("feed")
    assert hub.publish(Event("user.tick", seq=2)) == 0
    assert provider.channel_counters.received == 1
    assert provider.buffer.size == 0
