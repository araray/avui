"""Provider lifecycle, scheduling, fan-out, registry, and freshness tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace
import gc
import threading
import time
import weakref

import pytest

from avui import ArgumentError
from avui.data import (
    BackoffKind,
    CallableCancellation,
    CallableExecutor,
    CallableProvider,
    CoalesceMode,
    FreshnessEvaluation,
    PollResult,
    OverlapPolicy,
    Provider,
    ProviderConfig,
    ProviderCounters,
    ProviderError,
    ProviderFactoryServices,
    ProviderManager,
    ProviderManagerCounters,
    ProviderMode,
    ProviderRefreshStatus,
    ProviderRegistration,
    ProviderRegistry,
    ProviderState,
    RetryConfig,
    Sample,
    SampleDisposition,
    SampleQuality,
    StaticProvider,
    TestProvider,
    TestStep as ProviderTestStep,
    TestStepKind as ProviderTestStepKind,
    TimerProvider,
    evaluate_freshness,
    legal_provider_transition,
    presentation_for_evaluation,
    register_native_providers,
    valid_provider_type_name,
)
from avui.runtime import (
    Application,
    Event,
    Lane,
    Message,
    PostResult,
    VirtualClock,
    lane_capacity,
)
from avui.widget import PresentationState


class ManualPush(Provider):
    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(replace(config, mode=ProviderMode.PUSH))

    def emit(self, result: PollResult) -> None:
        self._deliver(result)


class FlowPush(ManualPush):
    def supports_flow_control(self) -> bool:
        return True


class ScriptedPoll(Provider):
    def __init__(self, config: ProviderConfig, script: Sequence[PollResult]) -> None:
        super().__init__(config)
        self._script = list(script)
        self._next = 0

    def poll(self) -> PollResult:
        if self._next < len(self._script):
            selected = self._script[self._next]
            self._next += 1
            return selected
        return PollResult.good("steady")


class HostilePoll(Provider):
    def poll(self) -> PollResult:
        class HostileMessageError(RuntimeError):
            def __str__(self) -> str:
                return "invalid\x00\ud800diagnostic"

        raise HostileMessageError()


class StopProbe(Provider):
    def __init__(
        self,
        config: ProviderConfig,
        events: list[str],
        *,
        fail_stop: bool = False,
    ) -> None:
        super().__init__(config)
        self._events = events
        self._fail_stop = fail_stop

    def on_start(self) -> None:
        self.provider_scope.on_cleanup(lambda: self._events.append(f"scope:{self.id}"))

    def on_stop(self) -> None:
        self._events.append(f"stop:{self.id}")
        if self._fail_stop:
            raise RuntimeError(f"hostile stop: {self.id}")


def settle(application: Application) -> int:
    return application.drain(4096)


def wait_until(
    application: Application,
    predicate: Callable[[], bool],
    timeout: float = 2.0,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        settle(application)
        if predicate():
            return True
        time.sleep(0.001)
    settle(application)
    return bool(predicate())


def assert_state(provider: Provider, expected: ProviderState) -> None:
    assert provider.state is expected


# Covers AVUI-PY-021: providers run in asyncio provider scopes off the
# writer thread, with native async callables supported.
def test_callable_runs_off_writer_and_supports_async_functions() -> None:
    application = Application("callable-async", VirtualClock())
    manager = ProviderManager(application)
    writer = threading.get_ident()
    callback_thread = 0

    async def acquire() -> PollResult:
        nonlocal callback_thread
        callback_thread = threading.get_ident()
        await asyncio.sleep(0.01)
        return PollResult.good({"ready": True})

    provider = CallableProvider(ProviderConfig("async"), acquire)
    received: list[Sample] = []
    manager.add(provider)
    manager.subscribe("async", received.append)
    manager.start("async")

    assert wait_until(application, lambda: len(received) == 1)
    assert callback_thread != writer
    assert received[0].value == {"ready": True}
    assert provider.callable_counters.completed == 1
    assert provider.callable_counters.active == 0


def test_callable_stop_requests_cooperative_cancellation_and_discards_result() -> None:
    application = Application("callable-cancel", VirtualClock())
    manager = ProviderManager(application)
    entered = threading.Event()
    observed = threading.Event()

    def acquire(cancellation: CallableCancellation) -> PollResult:
        entered.set()
        while not cancellation.requested:
            time.sleep(0.001)
        observed.set()
        return PollResult.good("too late")

    provider = CallableProvider(ProviderConfig("cancelled"), acquire)
    received: list[Sample] = []
    manager.add(provider)
    manager.subscribe("cancelled", received.append)
    manager.start("cancelled")
    assert wait_until(application, entered.is_set)

    manager.stop("cancelled")
    assert observed.wait(2.0)
    settle(application)
    assert received == []
    assert provider.state is ProviderState.STOPPED
    assert provider.callable_counters.late_discarded == 1


def test_callable_queue_overlap_collapses_to_one_successor() -> None:
    clock = VirtualClock()
    application = Application("callable-queue", clock)
    manager = ProviderManager(application)
    release_first = threading.Event()
    calls = 0

    def acquire() -> PollResult:
        nonlocal calls
        calls += 1
        selected = calls
        if selected == 1:
            release_first.wait(2.0)
        return PollResult.good(selected)

    provider = CallableProvider(
        ProviderConfig(
            "queued",
            interval_ms=10,
            interval_from_start=True,
            jitter=0.0,
            overlap=OverlapPolicy.QUEUE,
        ),
        acquire,
    )
    received: list[Sample] = []
    manager.add(provider)
    manager.subscribe("queued", received.append)
    manager.start("queued")
    assert wait_until(application, lambda: calls == 1)

    clock.set(10)
    settle(application)
    clock.set(20)
    settle(application)
    assert provider.callable_counters.queued == 1
    assert provider.callable_counters.collapsed == 1

    release_first.set()
    assert wait_until(application, lambda: calls == 2 and len(received) == 2)
    assert [sample.value for sample in received] == [1, 2]


def test_callable_kill_overlap_cancels_old_run_and_parallel_requires_cap() -> None:
    invalid = ProviderConfig("parallel-invalid", overlap=OverlapPolicy.PARALLEL)
    with pytest.raises(ProviderError, match="max_parallel"):
        CallableProvider(invalid, lambda: PollResult.good(1))

    application = Application("callable-kill", VirtualClock())
    manager = ProviderManager(application)
    first_entered = threading.Event()
    calls = 0

    def acquire(cancellation: CallableCancellation) -> PollResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            first_entered.set()
            while not cancellation.requested:
                time.sleep(0.001)
            return PollResult.good("cancelled-old")
        return PollResult.good("replacement")

    provider = CallableProvider(
        ProviderConfig("kill", overlap=OverlapPolicy.KILL), acquire
    )
    received: list[Sample] = []
    manager.add(provider)
    manager.subscribe("kill", received.append)
    manager.start("kill")
    assert wait_until(application, first_entered.is_set)

    assert provider.request_refresh().status is ProviderRefreshStatus.ACCEPTED
    assert wait_until(application, lambda: len(received) == 1)
    assert received[0].value == "replacement"
    assert provider.callable_counters.killed_overlap == 1
    assert provider.callable_counters.late_discarded >= 1


def test_callable_parallel_overlap_honors_cap() -> None:
    application = Application("callable-parallel", VirtualClock())
    manager = ProviderManager(application)
    release = threading.Event()
    calls = 0

    def acquire() -> PollResult:
        nonlocal calls
        calls += 1
        release.wait(2.0)
        return PollResult.good(calls)

    provider = CallableProvider(
        ProviderConfig("parallel", overlap=OverlapPolicy.PARALLEL),
        acquire,
        max_parallel=2,
    )
    received: list[Sample] = []
    manager.add(provider)
    manager.subscribe("parallel", received.append)
    manager.start("parallel")
    assert wait_until(application, lambda: calls == 1)
    assert provider.request_refresh().status is ProviderRefreshStatus.ACCEPTED
    assert wait_until(application, lambda: calls == 2)
    assert provider.request_refresh().status is ProviderRefreshStatus.SKIPPED
    assert provider.callable_counters.skipped == 1

    release.set()
    assert wait_until(application, lambda: provider.callable_counters.completed == 2)
    assert received


def test_callable_executor_saturation_is_typed_and_counted() -> None:
    application = Application("callable-saturated", VirtualClock())
    manager = ProviderManager(application)
    executor = CallableExecutor(max_workers=1, max_pending=1)
    entered = threading.Event()
    release = threading.Event()

    def occupy() -> PollResult:
        entered.set()
        release.wait(2.0)
        return PollResult.good(None)

    assert executor.submit(occupy) is not None
    assert entered.wait(2.0)
    provider = CallableProvider(
        ProviderConfig("saturated"),
        lambda: PollResult.good(1),
        executor=executor,
    )
    received: list[Sample] = []
    manager.add(provider)
    manager.subscribe("saturated", received.append)
    manager.start("saturated")
    assert wait_until(
        application,
        lambda: provider.callable_counters.executor_rejected == 1,
    )
    assert len(received) == 1
    assert received[0].quality is SampleQuality.ERROR
    assert provider.state is ProviderState.DEGRADED

    manager.stop("saturated")
    release.set()
    executor.shutdown()


def test_callable_executor_shutdown_without_cancel_drains_queued_work() -> None:
    executor = CallableExecutor(max_workers=1, max_pending=2)
    entered = threading.Event()
    release = threading.Event()

    def occupy() -> PollResult:
        entered.set()
        release.wait(2.0)
        return PollResult.good("first")

    first = executor.submit(occupy)
    second = executor.submit(lambda: PollResult.good("second"))
    assert first is not None
    assert second is not None
    assert entered.wait(2.0)

    executor.shutdown(wait=False, cancel=False)
    release.set()
    assert first.future.result(timeout=2.0).value == "first"
    assert second.future.result(timeout=2.0).value == "second"


def test_callable_timeout_cancels_run_and_enters_retry_lifecycle() -> None:
    clock = VirtualClock()
    application = Application("callable-timeout", clock)
    manager = ProviderManager(application)
    entered = threading.Event()
    observed = threading.Event()

    def acquire(cancellation: CallableCancellation) -> PollResult:
        entered.set()
        while not cancellation.requested:
            time.sleep(0.001)
        observed.set()
        return PollResult.good("too late")

    provider = CallableProvider(
        ProviderConfig(
            "timeout",
            timeout_ms=50,
            retry=RetryConfig(base_ms=1_000, cap_ms=1_000),
        ),
        acquire,
    )
    received: list[Sample] = []
    manager.add(provider)
    manager.subscribe("timeout", received.append)
    manager.start("timeout")
    assert wait_until(application, entered.is_set)

    clock.set(50)
    settle(application)
    assert len(received) == 1
    assert received[0].quality is SampleQuality.ERROR
    assert received[0].metadata["timeout"] is True
    assert provider.state is ProviderState.DEGRADED
    assert provider.callable_counters.timed_out == 1
    assert provider.callable_counters.late_discarded == 1
    assert provider.callable_counters.active == 0
    assert observed.wait(2.0)
    settle(application)
    assert len(received) == 1


def test_legal_transition_matrix_is_exactly_table_73() -> None:
    legal = {
        (ProviderState.CREATED, ProviderState.STARTING),
        (ProviderState.STARTING, ProviderState.READY),
        (ProviderState.STARTING, ProviderState.FAILED),
        (ProviderState.READY, ProviderState.STALE),
        (ProviderState.READY, ProviderState.DEGRADED),
        (ProviderState.STALE, ProviderState.READY),
        (ProviderState.STALE, ProviderState.DEGRADED),
        (ProviderState.DEGRADED, ProviderState.READY),
        (ProviderState.DEGRADED, ProviderState.FAILED),
        (ProviderState.FAILED, ProviderState.DEGRADED),
        (ProviderState.FAILED, ProviderState.READY),
        (ProviderState.STOPPING, ProviderState.STOPPED),
        (ProviderState.STOPPED, ProviderState.STARTING),
        (ProviderState.CREATED, ProviderState.STOPPING),
        (ProviderState.STARTING, ProviderState.STOPPING),
        (ProviderState.READY, ProviderState.STOPPING),
        (ProviderState.STALE, ProviderState.STOPPING),
        (ProviderState.DEGRADED, ProviderState.STOPPING),
        (ProviderState.FAILED, ProviderState.STOPPING),
    }
    for source in ProviderState:
        for target in ProviderState:
            assert legal_provider_transition(source, target) is (
                (source, target) in legal
            )


def test_illegal_transition_reports_state_operation_and_identity() -> None:
    provider = ManualPush(ProviderConfig("push"))
    with pytest.raises(ProviderError) as caught:
        provider.mark_ready()
    assert caught.value.current_state == "CREATED"
    assert caught.value.provider_id == "push"
    assert "READY" in caught.value.operation


def test_jitter_callback_failure_is_structured_and_addressed() -> None:
    application = Application("jitter", VirtualClock())
    manager = ProviderManager(application)
    provider = ScriptedPoll(
        ProviderConfig(
            "metrics",
            interval_ms=1_000,
            run_on_start=False,
        ),
        [],
    )
    manager.add(provider)
    manager.start("metrics")
    context = provider._context
    assert context is not None

    def broken_uniform() -> float:
        raise RuntimeError("must not escape")

    provider._context = replace(context, uniform=broken_uniform)
    with pytest.raises(ProviderError) as caught:
        provider._jittered_interval_ms()
    assert caught.value.context == {
        "address": "avui://app/jitter/provider/metrics",
        "current_state": "READY",
        "operation": "sample jitter source that failed",
        "provider_id": "metrics",
        "source": "avui.data.Provider._jittered_interval_ms",
    }
    manager.close()


def test_hostile_poll_diagnostic_is_contained_as_a_safe_failure() -> None:
    application = Application("hostile-poll", VirtualClock())
    manager = ProviderManager(application)
    provider = HostilePoll(ProviderConfig("source", jitter=0.0))
    received: list[Sample] = []
    manager.add(provider)
    manager.subscribe("source", received.append)
    manager.start("source")
    settle(application)

    assert provider.state is ProviderState.DEGRADED
    assert len(received) == 1
    assert received[0].quality is SampleQuality.ERROR
    assert received[0].metadata["error"] == "provider callback failed: internal"
    manager.close()


def test_state_events_are_synchronous_sequenced_and_lane_bindable() -> None:
    clock = VirtualClock()
    application = Application("fsm", clock)
    manager = ProviderManager(application)
    observed: list[Event] = []
    subscribed: list[Event] = []
    manager.set_state_observer(observed.append)
    manager.add(StaticProvider(ProviderConfig("fixed"), 7))
    manager.subscribe_state("fixed", subscribed.append)

    manager.start("fixed")
    assert [event.payload["to"] for event in observed] == ["starting", "ready"]
    assert subscribed == []
    settle(application)
    assert [event.payload["to"] for event in subscribed] == ["starting", "ready"]
    assert all(event.type == "provider.state.changed" for event in observed)
    assert all(event.target == manager.address_of("fixed") for event in observed)
    assert observed[0].seq < observed[1].seq
    assert observed[0].ts_ms == 0
    assert observed[0].payload == {
        "provider": "avui://app/fsm/provider/fixed",
        "provider_id": "fixed",
        "from": "created",
        "to": "starting",
        "reason": "start",
        "error": None,
        "restarts": 0,
    }

    clock.advance(1234)
    manager.stop("fixed")
    assert observed[-2].payload["reason"] == "stop-request"
    assert observed[-1].payload["to"] == "stopped"
    assert observed[-2].ts_ms == 1234


def test_state_observer_may_remove_itself_during_delivery() -> None:
    application = Application("observer", VirtualClock())
    manager = ProviderManager(application)
    calls = 0

    def observe(_event: Event) -> None:
        nonlocal calls
        calls += 1
        manager.set_state_observer(None)

    manager.set_state_observer(observe)
    manager.add(StaticProvider(ProviderConfig("fixed"), 7))
    manager.start("fixed")
    assert calls == 1


def test_manager_contains_callback_failures_and_keeps_fanout_live() -> None:
    application = Application("callback-failures", VirtualClock())
    manager = ProviderManager(application)
    provider = ManualPush(ProviderConfig("source"))
    samples: list[Sample] = []
    states: list[Event] = []

    def fail(_value: object) -> None:
        raise RuntimeError("hostile callback detail must not escape")

    manager.add(provider)
    manager.set_state_observer(fail)
    manager.subscribe_state("source", fail)
    manager.subscribe_state("source", states.append)
    manager.subscribe("source", fail)
    manager.subscribe("source", samples.append)
    manager.start("source")
    provider.emit(PollResult.good(7))
    settle(application)

    assert [event.payload["to"] for event in states] == ["starting", "ready"]
    assert [sample.value for sample in samples] == [7]
    assert manager.counters.state_observer_failures == 2
    assert manager.counters.state_callback_failures == 2
    assert manager.counters.sample_callback_failures == 1


def test_manager_does_not_contain_process_fatal_callback_exceptions() -> None:
    application = Application("fatal-callback", VirtualClock())
    manager = ProviderManager(application)
    provider = ManualPush(ProviderConfig("source"))

    def interrupt(_sample: Sample) -> None:
        raise KeyboardInterrupt

    manager.add(provider)
    manager.subscribe("source", interrupt)
    manager.start("source")
    provider.emit(PollResult.good(7))

    with pytest.raises(KeyboardInterrupt):
        settle(application)
    assert manager.counters.sample_callback_failures == 0


def test_stop_discards_a_flow_deferred_sample_and_flushes_final_counters() -> None:
    application = Application("deferred-stop", VirtualClock())
    manager = ProviderManager(application)
    provider = FlowPush(ProviderConfig("source"))
    events: list[Event] = []
    manager.add(provider)
    manager.set_state_observer(events.append)
    subscription = manager.subscribe_flow(
        "source", lambda _sample: SampleDisposition.PAUSE
    )
    manager.start("source")
    provider.emit(PollResult.good("deferred"))
    settle(application)
    assert provider.flow_paused

    manager.stop("source")

    assert not provider.flow_paused
    assert not manager.resume(subscription)
    assert provider.counters.dropped == 1
    assert events[-1].payload["to"] == "stopped"
    assert events[-1].payload["counters"] == provider.counters.to_json()


def test_regular_subscription_cannot_pause_provider_flow() -> None:
    application = Application("regular-subscription", VirtualClock())
    manager = ProviderManager(application)
    provider = FlowPush(ProviderConfig("source"))
    samples: list[int] = []

    def request_pause(sample: Sample) -> SampleDisposition:
        samples.append(sample.value)
        return SampleDisposition.PAUSE

    manager.add(provider)
    manager.subscribe("source", request_pause)
    manager.start("source")
    provider.emit(PollResult.good(1))
    settle(application)
    provider.emit(PollResult.good(2))
    settle(application)

    assert samples == [1, 2]
    assert not provider.flow_paused
    assert manager.counters.flow_deferred == 0


def test_sample_callback_shutdown_aborts_remaining_fanout() -> None:
    application = Application("callback-shutdown", VirtualClock())
    manager = ProviderManager(application)
    provider = FlowPush(ProviderConfig("source"))
    later_samples: list[Sample] = []

    def shutdown(_sample: Sample) -> SampleDisposition:
        manager.shutdown()
        return SampleDisposition.PAUSE

    manager.add(provider)
    subscription = manager.subscribe_flow("source", shutdown)
    manager.subscribe("source", later_samples.append)
    manager.start("source")
    provider.emit(PollResult.good("stop-now"))
    settle(application)

    assert provider.state is ProviderState.STOPPED
    assert not provider.flow_paused
    assert not manager.resume(subscription)
    assert later_samples == []


def test_flow_callback_self_unsubscribe_cannot_leave_phantom_pause() -> None:
    application = Application("callback-unsubscribe", VirtualClock())
    manager = ProviderManager(application)
    provider = FlowPush(ProviderConfig("source"))
    later_samples: list[Sample] = []
    subscription = 0

    def unsubscribe(_sample: Sample) -> SampleDisposition:
        assert manager.unsubscribe(subscription)
        return SampleDisposition.PAUSE

    manager.add(provider)
    subscription = manager.subscribe_flow("source", unsubscribe)
    manager.subscribe("source", later_samples.append)
    manager.start("source")
    provider.emit(PollResult.good("still-live"))
    settle(application)

    assert [sample.value for sample in later_samples] == ["still-live"]
    assert not provider.flow_paused
    assert manager.counters.flow_deferred == 0


def test_manager_counter_values_are_uint64_and_saturate() -> None:
    with pytest.raises(ArgumentError) as invalid:
        ProviderManagerCounters(sample_queue_rejected=-1)
    assert invalid.value.context == {
        "maximum": 2**64 - 1,
        "minimum": 0,
        "parameter": "sample_queue_rejected",
        "source": "avui.data.ProviderManagerCounters",
    }

    manager = ProviderManager(Application("counter-saturation", VirtualClock()))
    manager._counters = ProviderManagerCounters(sample_queue_rejected=2**64 - 1)
    manager._bump("sample_queue_rejected")
    assert manager.counters.sample_queue_rejected == 2**64 - 1


def test_provider_counter_and_sequence_domains_never_wrap() -> None:
    with pytest.raises(ArgumentError) as invalid:
        ProviderCounters(samples=2**64)
    assert invalid.value.context == {
        "maximum": 2**64 - 1,
        "minimum": 0,
        "parameter": "samples",
        "source": "avui.data.ProviderCounters",
    }

    provider = ManualPush(ProviderConfig("bounded-domain"))
    provider._counters = ProviderCounters(dropped=2**64 - 1)
    provider._note_dropped_post()
    assert provider.counters.dropped == 2**64 - 1
    provider._sequence = 2**64 - 1
    with pytest.raises(ProviderError, match="uint64 exhaustion"):
        provider._next_sequence()


def test_manager_argument_failures_are_structured_and_addressed() -> None:
    with pytest.raises(ArgumentError) as constructor:
        ProviderManager(object())  # type: ignore[arg-type]
    assert constructor.value.context == {
        "parameter": "application",
        "source": "avui.data.ProviderManager",
    }

    application = Application("manager-errors", VirtualClock())
    manager = ProviderManager(application)
    manager.add(StaticProvider(ProviderConfig("source"), 1))
    with pytest.raises(ArgumentError) as subscriber:
        manager.subscribe("source", object())  # type: ignore[arg-type]
    assert subscriber.value.context == {
        "address": "avui://app/manager-errors/provider/source",
        "parameter": "callback",
        "source": "avui.data.ProviderManager.subscribe",
    }


def test_manager_fans_one_acquisition_to_isolated_identical_envelopes() -> None:
    clock = VirtualClock(777)
    application = Application("ops team", clock)
    manager = ProviderManager(application, wall_now=lambda: 1787702400123)
    provider = StaticProvider(ProviderConfig("container stats"), {"k": "v"})
    manager.add(provider)
    received: list[list[Sample]] = [[], [], []]

    def mutating_subscriber(sample: Sample) -> None:
        projected = sample.value
        projected["k"] = "mutated"
        received[0].append(sample)

    manager.subscribe("container stats", mutating_subscriber)
    manager.subscribe("container stats", received[1].append)
    manager.subscribe("container stats", received[2].append)
    manager.start("container stats")
    settle(application)

    assert provider.counters.polls == 1
    assert [len(items) for items in received] == [1, 1, 1]
    assert received[1][0].value == {"k": "v"}
    assert received[0][0].serialize() == received[2][0].serialize()
    assert received[1][0].timestamp_ms == 777
    assert received[1][0].wall_timestamp_ms == 1787702400123
    assert received[1][0].sequence == 1
    assert received[1][0].source_id == (
        "avui://app/ops%20team/provider/container%20stats"
    )
    assert received[1][0].quality is SampleQuality.GOOD


def test_manager_contains_wall_clock_and_config_rejects_invalid_unicode_id() -> None:
    application = Application("wall", VirtualClock())

    def broken_wall_clock() -> int:
        raise RuntimeError("display clock unavailable")

    manager = ProviderManager(application, wall_now=broken_wall_clock)
    provider = StaticProvider(ProviderConfig("valid"), 1)
    manager.add(provider)
    received: list[Sample] = []
    manager.subscribe("valid", received.append)
    manager.start("valid")
    settle(application)
    assert received[0].wall_timestamp_ms is None

    with pytest.raises(ArgumentError) as invalid:
        ProviderConfig("bad\ud800id")
    assert invalid.value.context == {
        "parameter": "id",
        "source": "avui.data.ProviderConfig",
    }


def test_latest_value_coalesces_and_append_stream_delivers_every_sample() -> None:
    application = Application("fanout", VirtualClock())
    manager = ProviderManager(application)
    latest = ManualPush(ProviderConfig("latest"))
    stream = ManualPush(
        ProviderConfig(
            "stream",
            coalesce=CoalesceMode.NONE,
            default_merge="append",
        )
    )
    manager.add(latest)
    manager.add(stream)
    latest_samples: list[Sample] = []
    stream_samples: list[Sample] = []
    manager.subscribe("latest", latest_samples.append)
    manager.subscribe("stream", stream_samples.append)
    manager.start_all()

    latest.emit(PollResult.good("old"))
    latest.emit(PollResult.good("new"))
    stream.emit(PollResult.good("r1", replace=False))
    stream.emit(PollResult.good("r2", replace=False))
    settle(application)

    assert [(sample.value, sample.sequence) for sample in latest_samples] == [
        ("new", 2)
    ]
    assert [(sample.value, sample.sequence) for sample in stream_samples] == [
        ("r1", 1),
        ("r2", 2),
    ]
    assert application.queue.counters(Lane.PROVIDER).coalesced == 1


def test_append_concat_coalesces_record_batches_in_order() -> None:
    application = Application("batch-fanout", VirtualClock())
    manager = ProviderManager(application)
    provider = ManualPush(
        ProviderConfig(
            "batches",
            coalesce=CoalesceMode.APPEND_CONCAT,
            default_merge="append",
        )
    )
    manager.add(provider)
    received: list[Sample] = []
    manager.subscribe("batches", received.append)
    manager.start("batches")

    provider.emit(
        PollResult(
            value=[{"id": 1}, {"id": 2}],
            replace=False,
            degraded=True,
            malformed=1,
            metadata={"skipped": 2},
        )
    )
    provider.emit(
        PollResult.good(
            [{"id": 3}],
            replace=False,
        )
    )
    settle(application)

    assert len(received) == 1
    sample = received[0]
    assert sample.value == [{"id": 1}, {"id": 2}, {"id": 3}]
    assert sample.sequence == 2
    assert sample.quality is SampleQuality.DEGRADED
    assert sample.metadata == {
        "coalesced_batches": 2,
        "malformed": 1,
        "records": 3,
        "sequence_first": 1,
        "sequence_last": 2,
        "skipped": 2,
    }
    assert application.queue.counters(Lane.PROVIDER).coalesced == 1


def test_append_concat_seals_at_the_record_buffer_bound() -> None:
    application = Application("bounded-batches", VirtualClock())
    manager = ProviderManager(application)
    provider = ManualPush(
        ProviderConfig(
            "batches",
            coalesce=CoalesceMode.APPEND_CONCAT,
            default_merge="append",
        )
    )
    manager.add(provider)
    received: list[Sample] = []
    manager.subscribe("batches", received.append)
    manager.start("batches")

    provider.emit(PollResult.good([0] * 10_000, replace=False))
    provider.emit(PollResult.good([1], replace=False))
    settle(application)

    assert [len(sample.value) for sample in received] == [10_000, 1]
    assert application.queue.counters(Lane.PROVIDER).coalesced == 0


def test_append_concat_preserves_non_batch_envelopes() -> None:
    application = Application("mixed-stream", VirtualClock())
    manager = ProviderManager(application)
    provider = ManualPush(
        ProviderConfig(
            "stream",
            coalesce=CoalesceMode.APPEND_CONCAT,
            default_merge="append",
        )
    )
    manager.add(provider)
    received: list[Sample] = []
    manager.subscribe("stream", received.append)
    manager.start("stream")
    provider.emit(PollResult.good("notice-1", replace=False))
    provider.emit(PollResult.good("notice-2", replace=False))
    settle(application)

    assert [sample.value for sample in received] == ["notice-1", "notice-2"]


def _evict_oldest_provider_message(application: Application) -> None:
    for index in range(lane_capacity(Lane.PROVIDER)):
        assert (
            application.queue.post(
                Message(
                    Lane.PROVIDER,
                    lambda: None,
                    coalesce_key=f"fanout-filler:{index}",
                )
            )
            is PostResult.ACCEPTED
        )


def test_latest_fanout_recovers_after_admitted_callback_is_evicted() -> None:
    clock = VirtualClock()
    application = Application("latest-recovery", clock)
    manager = ProviderManager(application)
    provider = ManualPush(ProviderConfig("latest"))
    manager.add(provider)
    received: list[Sample] = []
    manager.subscribe("latest", received.append)
    manager.start("latest")
    settle(application)

    provider.emit(PollResult.good("kept"))
    _evict_oldest_provider_message(application)
    clock.advance(50)
    settle(application)

    assert [sample.value for sample in received] == ["kept"]
    assert manager.counters.sample_recovered == 1


def test_latest_fanout_recovers_after_queue_rejection() -> None:
    clock = VirtualClock()
    application = Application("latest-rejection", clock)
    manager = ProviderManager(application)
    provider = ManualPush(ProviderConfig("latest"))
    manager.add(provider)
    received: list[Sample] = []
    manager.subscribe("latest", received.append)
    manager.start("latest")
    settle(application)

    application.queue.set_shutdown_admission(True)
    provider.emit(PollResult.good("retained"))
    assert manager.counters.sample_queue_rejected == 1
    application.queue.set_shutdown_admission(False)
    clock.advance(50)
    settle(application)

    assert [sample.value for sample in received] == ["retained"]
    assert manager.counters.sample_recovered == 1


def test_state_fanout_recovers_evicted_transitions_in_order() -> None:
    clock = VirtualClock()
    application = Application("state-recovery", clock)
    manager = ProviderManager(application)
    provider = StaticProvider(ProviderConfig("fixed"), 1)
    manager.add(provider)
    received: list[Event] = []
    manager.subscribe_state("fixed", received.append)

    manager.start("fixed")
    _evict_oldest_provider_message(application)
    clock.advance(50)
    settle(application)

    assert [event.payload["to"] for event in received] == ["starting", "ready"]
    assert manager.counters.state_recovered == 1


def test_append_fanout_recovers_pending_before_ordered_overflow() -> None:
    clock = VirtualClock()
    application = Application("append-recovery", clock)
    manager = ProviderManager(application)
    provider = ManualPush(
        ProviderConfig(
            "batches",
            coalesce=CoalesceMode.APPEND_CONCAT,
            default_merge="append",
        )
    )
    manager.add(provider)
    received: list[Sample] = []
    manager.subscribe("batches", received.append)
    manager.start("batches")
    settle(application)

    provider.emit(PollResult.good([0] * 10_000, replace=False))
    provider.emit(PollResult.good([1], replace=False))
    _evict_oldest_provider_message(application)
    clock.advance(50)
    settle(application)

    assert [len(sample.value) for sample in received] == [10_000, 1]
    assert received[1].value == [1]
    assert manager.counters.sample_recovered >= 1


def test_stop_discards_pending_and_late_samples_with_accounting() -> None:
    application = Application("stop", VirtualClock())
    manager = ProviderManager(application)
    provider = ManualPush(ProviderConfig("stream", coalesce=CoalesceMode.NONE))
    manager.add(provider)
    received: list[Sample] = []
    manager.subscribe("stream", received.append)
    manager.start("stream")
    provider.emit(PollResult.good("queued"))
    manager.stop("stream")
    provider.emit(PollResult.good("late"))
    settle(application)
    assert received == []
    assert provider.counters.dropped == 2


def test_invalid_mutated_result_is_contained_before_last_good_changes() -> None:
    application = Application("contain", VirtualClock())
    manager = ProviderManager(application)
    provider = ManualPush(ProviderConfig("source"))
    manager.add(provider)
    received: list[Sample] = []
    manager.subscribe("source", received.append)
    manager.start("source")
    provider.emit(PollResult.good({"safe": True}))
    settle(application)
    assert provider.last_good_value == {"safe": True}

    invalid = PollResult.good({"later": True})
    invalid.value = {"bad": float("nan")}
    provider.emit(invalid)
    settle(application)

    assert_state(provider, ProviderState.DEGRADED)
    assert provider.last_good_value == {"safe": True}
    assert received[-1].quality is SampleQuality.ERROR
    assert "non-finite" in received[-1].metadata["error"]


def test_stale_after_crossing_and_good_sample_recovery_use_virtual_time() -> None:
    clock = VirtualClock()
    application = Application("stale", clock)
    manager = ProviderManager(application)
    provider = ScriptedPoll(
        ProviderConfig(
            "metrics",
            interval_ms=10_000,
            jitter=0.0,
            stale_after_ms=5_000,
        ),
        [PollResult.good(1), PollResult.good(2)],
    )
    manager.add(provider)
    manager.start("metrics")
    settle(application)
    assert_state(provider, ProviderState.READY)
    clock.set(4_999)
    settle(application)
    assert_state(provider, ProviderState.READY)
    clock.set(5_000)
    settle(application)
    assert_state(provider, ProviderState.READY)
    clock.set(5_001)
    settle(application)
    assert_state(provider, ProviderState.STALE)
    clock.set(10_000)
    settle(application)
    assert_state(provider, ProviderState.READY)
    assert provider.last_good_value == 2


def test_exponential_retry_failed_slow_probe_and_recovery() -> None:
    clock = VirtualClock()
    application = Application("retry", clock)
    manager = ProviderManager(application)
    events: list[Event] = []
    manager.set_state_observer(events.append)
    provider = ScriptedPoll(
        ProviderConfig(
            "flaky",
            jitter=0.0,
            retry=RetryConfig(
                max_failures=3,
                backoff=BackoffKind.EXPONENTIAL,
                base_ms=1_000,
                cap_ms=30_000,
            ),
        ),
        [
            PollResult.failure("boom-1"),
            PollResult.failure("boom-2"),
            PollResult.failure("boom-3"),
            PollResult.good("recovered"),
        ],
    )
    manager.add(provider)
    manager.start("flaky")
    settle(application)
    assert_state(provider, ProviderState.DEGRADED)
    clock.set(1_000)
    settle(application)
    assert_state(provider, ProviderState.DEGRADED)
    clock.set(3_000)
    settle(application)
    assert_state(provider, ProviderState.FAILED)
    assert provider.counters.failures == 3
    clock.set(32_999)
    settle(application)
    assert_state(provider, ProviderState.FAILED)
    clock.set(33_000)
    settle(application)
    assert_state(provider, ProviderState.READY)
    assert provider.counters.probes == 1
    assert provider.counters.consecutive_failures == 0
    transitions = [
        f"{event.payload['from']}->{event.payload['to']}:{event.payload['reason']}"
        for event in events
    ]
    assert transitions[-4:] == [
        "ready->degraded:recoverable-failure",
        "degraded->failed:max-failures",
        "failed->degraded:probe",
        "degraded->ready:recovery",
    ]


def test_failed_provider_never_gives_up_before_explicit_stop() -> None:
    clock = VirtualClock()
    application = Application("probe", clock)
    manager = ProviderManager(application)
    provider = ScriptedPoll(
        ProviderConfig(
            "down",
            jitter=0.0,
            retry=RetryConfig(max_failures=1, base_ms=100, cap_ms=5_000),
        ),
        [
            PollResult.failure("down"),
            PollResult.failure("down"),
            PollResult.failure("down"),
            PollResult.good("back"),
        ],
    )
    manager.add(provider)
    manager.start("down")
    settle(application)
    assert_state(provider, ProviderState.FAILED)
    for timestamp in (5_000, 10_000):
        clock.set(timestamp)
        settle(application)
        assert_state(provider, ProviderState.FAILED)
    clock.set(15_000)
    settle(application)
    assert_state(provider, ProviderState.READY)
    assert provider.counters.probes == 3


def test_manual_refresh_starts_and_restarts_one_shot_provider() -> None:
    application = Application("manual", VirtualClock())
    manager = ProviderManager(application)
    provider = ScriptedPoll(
        ProviderConfig(
            "manual",
            run_on_start=False,
            initial_delay_ms=60_000,
            jitter=0.0,
        ),
        [PollResult.good(1), PollResult.failure("manual failure")],
    )
    manager.add(provider)
    first = manager.request_refresh("manual")
    assert first.status is ProviderRefreshStatus.ACCEPTED
    assert provider.counters.polls == 1
    manager.stop("manual")
    second = manager.request_refresh("manual")
    assert second.status is ProviderRefreshStatus.FAILED
    assert second.message == "manual failure"
    assert_state(provider, ProviderState.DEGRADED)
    assert provider.counters.restarts == 1

    push = ManualPush(ProviderConfig("push"))
    manager.add(push)
    unsupported = manager.request_refresh("push")
    assert unsupported.status is ProviderRefreshStatus.FAILED
    assert_state(push, ProviderState.CREATED)


def test_scope_teardown_stops_provider_as_cancellation_not_failure() -> None:
    application = Application("scope", VirtualClock())
    manager = ProviderManager(application)
    events: list[Event] = []
    manager.set_state_observer(events.append)
    provider = StaticProvider(ProviderConfig("scoped"), 1)
    manager.add(provider)
    manager.start("scoped")
    settle(application)
    application.root_scope.teardown()
    assert_state(provider, ProviderState.STOPPED)
    assert [event.payload["reason"] for event in events[-2:]] == [
        "scope-cancelled",
        "teardown-complete",
    ]
    assert events[-2].payload["error"] is None
    refresh = manager.request_refresh("scoped")
    assert refresh.status is ProviderRefreshStatus.FAILED
    with pytest.raises(ProviderError, match="scope teardown"):
        manager.start("scoped")


@pytest.mark.asyncio
async def test_async_manager_restarts_provider_in_a_new_scope_task() -> None:
    application = Application("async-provider-restart", VirtualClock())
    manager = ProviderManager(application)
    provider = ManualPush(ProviderConfig("scoped"))
    manager.add(provider)
    loop = asyncio.get_running_loop()
    application.writer_context.bind(loop)
    await application.async_runtime.start(loop)

    await manager.start_async("scoped")
    first_scope = provider.provider_scope
    assert first_scope.kind.value == "provider"
    assert application.async_runtime.counters(first_scope).active == 1

    await manager.stop_async("scoped")
    assert_state(provider, ProviderState.STOPPED)
    assert first_scope.torn_down
    assert application.async_runtime.counters(first_scope).cancelled == 1

    await manager.start_async("scoped")
    second_scope = provider.provider_scope
    assert second_scope is not first_scope
    assert application.async_runtime.counters(second_scope).active == 1
    assert provider.counters.restarts == 1

    await manager.shutdown_async()
    assert_state(provider, ProviderState.STOPPED)
    assert second_scope.torn_down
    manager.close()
    await application.async_runtime.shutdown(1000)
    application.writer_context.unbind()


@pytest.mark.asyncio
async def test_async_provider_stop_failure_is_reported_after_scope_cleanup() -> None:
    application = Application("async-provider-stop-failure", VirtualClock())
    manager = ProviderManager(application)
    events: list[str] = []
    provider = StopProbe(ProviderConfig("hostile"), events, fail_stop=True)
    manager.add(provider)
    loop = asyncio.get_running_loop()
    application.writer_context.bind(loop)
    await application.async_runtime.start(loop)

    await manager.start_async("hostile")
    provider_scope = provider.provider_scope
    with pytest.raises(RuntimeError, match="hostile stop: hostile"):
        await manager.stop_async("hostile")

    assert_state(provider, ProviderState.STOPPED)
    assert provider_scope.torn_down
    assert events == ["stop:hostile", "scope:hostile"]
    failures = application.async_runtime.failures
    assert len(failures) == 1
    assert failures[0].scope_kind == "provider"
    assert failures[0].task_name == "avui-provider:hostile"

    manager.close()
    await application.async_runtime.shutdown(1000)
    application.writer_context.unbind()


def test_manager_shutdown_rejects_new_or_restarted_providers() -> None:
    application = Application("closed-manager", VirtualClock())
    manager = ProviderManager(application)
    manager.add(StaticProvider(ProviderConfig("existing"), 1))
    manager.shutdown()

    with pytest.raises(ProviderError, match="manager shutdown"):
        manager.start("existing")
    with pytest.raises(ProviderError, match="manager shutdown"):
        manager.add(StaticProvider(ProviderConfig("late"), 2))
    assert manager.size == 1
    assert manager.request_refresh("existing").status is ProviderRefreshStatus.FAILED
    assert manager.request_refresh("missing").status is ProviderRefreshStatus.FAILED


def test_manager_close_releases_every_provider_after_hostile_stop() -> None:
    application = Application("hostile-close", VirtualClock())
    manager = ProviderManager(application)
    events: list[str] = []
    hostile = StopProbe(ProviderConfig("alpha"), events, fail_stop=True)
    healthy = StopProbe(ProviderConfig("beta"), events)
    manager.add(hostile)
    manager.add(healthy)
    manager.start_all()
    hostile_scope = hostile.provider_scope
    healthy_scope = healthy.provider_scope
    subscription = manager.subscribe("beta", lambda _sample: None)

    with pytest.raises(RuntimeError, match="hostile stop: alpha"):
        manager.close()

    assert events == [
        "stop:alpha",
        "scope:alpha",
        "stop:beta",
        "scope:beta",
    ]
    assert hostile.state is ProviderState.STOPPED
    assert healthy.state is ProviderState.STOPPED
    assert hostile_scope.torn_down
    assert healthy_scope.torn_down
    assert manager.closed
    assert not manager.unsubscribe(subscription)

    manager.close()


def test_manager_close_releases_application_provider_and_callback_owners() -> None:
    class CallbackOwner:
        def wall_now(self) -> int:
            return 1787702400123

        def observe_state(self, _event: Event) -> None:
            return None

        def observe_sample(self, _sample: Sample) -> None:
            return None

    application = Application("released-manager", VirtualClock())
    owner = CallbackOwner()
    manager = ProviderManager(application, wall_now=owner.wall_now)
    provider = StaticProvider(ProviderConfig("owned"), 7)
    manager.set_state_observer(owner.observe_state)
    manager.add(provider)
    manager.subscribe("owned", owner.observe_sample)
    manager.subscribe_state("owned", owner.observe_state)
    manager.start("owned")
    settle(application)

    application_ref = weakref.ref(application)
    owner_ref = weakref.ref(owner)
    provider_ref = weakref.ref(provider)
    manager.close()

    assert manager.closed
    assert manager.provider_ids == ("owned",)
    assert manager.size == 1
    assert manager.lookup("owned") is None
    assert manager._application is None
    assert manager._emitter is None
    assert manager._wall_now is None
    assert manager._entries == {}
    with pytest.raises(ProviderError, match="closed manager application"):
        _ = manager.application
    with pytest.raises(ProviderError, match="observer after manager close"):
        manager.set_state_observer(owner.observe_state)
    manager.set_state_observer(None)
    manager.close()

    del application
    del owner
    del provider
    gc.collect()
    assert application_ref() is None
    assert owner_ref() is None
    assert provider_ref() is None


def test_state_observer_may_close_manager_reentrantly() -> None:
    application = Application("reentrant-manager", VirtualClock())
    manager = ProviderManager(application)
    events: list[str] = []
    alpha = StopProbe(
        ProviderConfig("alpha", run_on_start=False, initial_delay_ms=60_000),
        events,
    )
    beta = StopProbe(
        ProviderConfig("beta", run_on_start=False, initial_delay_ms=60_000),
        events,
    )
    manager.add(alpha)
    manager.add(beta)
    manager.start_all()
    settle(application)

    def close_on_every_state(_event: Event) -> None:
        manager.close()

    manager.set_state_observer(close_on_every_state)
    alpha.note_failure("trigger close")

    assert manager.closed
    assert manager.provider_ids == ("alpha", "beta")
    assert alpha.state is ProviderState.STOPPED
    assert beta.state is ProviderState.STOPPED
    assert events == [
        "stop:alpha",
        "scope:alpha",
        "stop:beta",
        "scope:beta",
    ]


def test_sample_subscriber_close_stops_the_current_fanout() -> None:
    application = Application("sample-close", VirtualClock())
    manager = ProviderManager(application)
    provider = ManualPush(ProviderConfig("push"))
    manager.add(provider)
    manager.start("push")
    received: list[int] = []

    def close_manager(sample: Sample) -> SampleDisposition:
        received.append(sample.value)
        manager.close()
        return SampleDisposition.PAUSE

    manager.subscribe("push", close_manager)
    manager.subscribe("push", lambda sample: received.append(sample.value))
    provider.emit(PollResult.good(42))
    settle(application)

    assert received == [42]
    assert manager.closed
    assert provider.state is ProviderState.STOPPED


def test_application_teardown_rejects_new_or_started_providers() -> None:
    application = Application("closed-scope", VirtualClock())
    manager = ProviderManager(application)
    manager.add(StaticProvider(ProviderConfig("existing"), 1))
    application.root_scope.teardown()

    with pytest.raises(ProviderError, match="scope teardown"):
        manager.start("existing")
    with pytest.raises(ProviderError, match="scope teardown"):
        manager.add(StaticProvider(ProviderConfig("late"), 2))
    assert manager.size == 1
    assert manager.request_refresh("existing").status is ProviderRefreshStatus.FAILED
    assert manager.request_refresh("missing").status is ProviderRefreshStatus.FAILED


def test_timer_and_scripted_test_provider_share_production_delivery_path() -> None:
    clock = VirtualClock()
    application = Application("native", clock)
    manager = ProviderManager(application)
    timer = TimerProvider(ProviderConfig("ticks", interval_ms=100))
    script = TestProvider(
        ProviderConfig("script", default_merge="append"),
        [
            ProviderTestStep(kind=ProviderTestStepKind.EMIT_VALUE, value="first"),
            ProviderTestStep(
                delay_ms=10,
                kind=ProviderTestStepKind.SEQUENCE_GAP,
                count=2,
            ),
            ProviderTestStep(
                kind=ProviderTestStepKind.EMIT_DEGRADED,
                value="partial",
                malformed=3,
            ),
            ProviderTestStep(
                kind=ProviderTestStepKind.EMIT_ERROR,
                error="exit 7",
                exit_code=7,
            ),
            ProviderTestStep(kind=ProviderTestStepKind.EMIT_VALUE, value="recovered"),
            ProviderTestStep(kind=ProviderTestStepKind.FLOOD, count=3),
        ],
    )
    manager.add(timer)
    manager.add(script)
    ticks: list[Sample] = []
    scripted: list[Sample] = []
    manager.subscribe("ticks", ticks.append)
    manager.subscribe("script", scripted.append)
    manager.start_all()
    settle(application)
    assert [sample.value for sample in scripted] == ["first"]
    clock.set(10)
    settle(application)
    assert [sample.sequence for sample in scripted[:4]] == [1, 4, 5, 6]
    assert scripted[1].quality is SampleQuality.DEGRADED
    assert scripted[1].metadata["malformed"] == 3
    assert scripted[2].quality is SampleQuality.ERROR
    assert scripted[2].metadata["exit_code"] == 7
    assert_state(script, ProviderState.READY)
    assert len(scripted) == 7
    clock.set(100)
    settle(application)
    assert ticks[0].value == {"tick": 0, "timestamp_ms": 100}
    assert ticks[0].metadata["tick"] == 0


def test_scripted_test_provider_covers_the_declared_fault_set() -> None:
    clock = VirtualClock()
    application = Application("test-provider-faults", clock)
    manager = ProviderManager(application)
    script = TestProvider(
        ProviderConfig("faults", default_merge="append"),
        [
            ProviderTestStep(delay_ms=25, kind=ProviderTestStepKind.WAIT),
            ProviderTestStep(
                kind=ProviderTestStepKind.SPAWN_FAILURE,
                error="executable not found",
            ),
            ProviderTestStep(
                kind=ProviderTestStepKind.EMIT_ERROR,
                error="exit 7",
                exit_code=7,
            ),
            ProviderTestStep(kind=ProviderTestStepKind.TIMEOUT),
            ProviderTestStep(
                kind=ProviderTestStepKind.MID_STREAM_KILL,
                value={"partial": 1},
            ),
            ProviderTestStep(kind=ProviderTestStepKind.OVERFLOW),
            ProviderTestStep(
                kind=ProviderTestStepKind.EMIT_DEGRADED,
                value={"malformed": True},
                malformed=4,
            ),
            ProviderTestStep(kind=ProviderTestStepKind.SEQUENCE_GAP, count=2),
            ProviderTestStep(kind=ProviderTestStepKind.FLOOD, count=50),
        ],
    )
    received: list[Sample] = []
    manager.add(script)
    manager.subscribe("faults", received.append)
    manager.start("faults")

    clock.set(24)
    settle(application)
    assert received == []
    clock.set(25)
    settle(application)

    assert len(received) == 57
    assert received[0].metadata["spawn_failed"] is True
    assert received[0].quality is SampleQuality.ERROR
    assert received[1].metadata["exit_code"] == 7
    assert received[1].quality is SampleQuality.ERROR
    assert received[2].metadata["timeout"] is True
    assert received[3].metadata["partial"] is True
    assert received[3].value == {"partial": 1}
    assert received[4].metadata["killed"] is True
    assert received[5].metadata["truncated"] is True
    assert received[6].quality is SampleQuality.DEGRADED
    assert received[6].metadata["malformed"] == 4
    assert received[7].sequence == received[6].sequence + 3
    assert [sample.value for sample in received[7:]] == [
        {"flood": index} for index in range(50)
    ]
    assert script.state is ProviderState.READY


def test_test_provider_owns_its_script_and_contains_hostile_sequences() -> None:
    original_value = {"rows": [1]}
    original_step = ProviderTestStep(value=original_value)
    provider = TestProvider(ProviderConfig("owned-script"), [original_step])

    original_value["rows"].append(2)
    original_step.value["rows"].append(3)
    exposed = provider.steps
    exposed[0].value["rows"].append(4)
    assert provider.steps[0].value == {"rows": [1]}

    class HostileSteps(Sequence[ProviderTestStep]):
        def __len__(self) -> int:
            return 1

        def __getitem__(self, index: int) -> ProviderTestStep:
            raise RuntimeError(f"hostile step {index}")

    with pytest.raises(ArgumentError) as failure:
        TestProvider(ProviderConfig("hostile-script"), HostileSteps())
    assert failure.value.context == {
        "parameter": "steps",
        "source": "avui.data.TestProvider",
    }


def test_callable_and_test_provider_resource_declarations_are_bounded() -> None:
    with pytest.raises(ArgumentError) as workers:
        CallableExecutor(max_workers=257)
    assert workers.value.context == {
        "maximum": 256,
        "minimum": 1,
        "parameter": "max_workers",
        "source": "avui.data.CallableExecutor",
    }

    with pytest.raises(ArgumentError) as pending:
        CallableExecutor(max_workers=1, max_pending=65_537)
    assert pending.value.context == {
        "maximum": 65_536,
        "minimum": 1,
        "parameter": "max_pending",
        "source": "avui.data.CallableExecutor",
    }

    with pytest.raises(ArgumentError) as parallel:
        CallableProvider(lambda: 1, max_parallel=2**32)
    assert parallel.value.context == {
        "maximum": 2**32 - 1,
        "minimum": 1,
        "parameter": "max_parallel",
        "source": "avui.data.CallableProvider",
    }

    with pytest.raises(ArgumentError) as duration:
        CallableProvider(lambda: 1, interval=1e308)
    assert duration.value.context == {
        "maximum_ms": 2**63 - 1,
        "minimum_seconds": 0.001,
        "parameter": "interval",
        "source": "avui.data.CallableProvider",
    }

    with pytest.raises(ArgumentError) as flood:
        ProviderTestStep(kind=ProviderTestStepKind.FLOOD, count=65_537)
    assert flood.value.context == {
        "maximum": 65_536,
        "minimum": 0,
        "parameter": "count",
        "source": "avui.data.TestStep",
    }


def test_registry_is_deterministic_atomic_and_constructs_only_real_types() -> None:
    registry = ProviderRegistry()
    result = register_native_providers(registry)
    assert result.ok
    assert registry.names == (
        "callable",
        "channel",
        "combined",
        "command",
        "command-stream",
        "file",
        "static",
        "system",
        "test",
        "timer",
    )

    static = registry.create("static", ProviderConfig("s"), {"value": 4})
    timer = registry.create("timer", ProviderConfig("t", interval_ms=10))
    scripted = registry.create(
        "test",
        ProviderConfig("x"),
        {"steps": [{"kind": "degraded", "value": 1, "malformed": 2}]},
    )
    assert isinstance(static, StaticProvider)
    assert isinstance(timer, TimerProvider)
    assert isinstance(scripted, TestProvider)
    assert scripted.steps[0].malformed == 2
    with pytest.raises(ProviderError, match="code-only"):
        registry.create("callable", ProviderConfig("c"))
    with pytest.raises(ProviderError, match="unregistered"):
        registry.create("missing", ProviderConfig("m"))
    with pytest.raises(ProviderError, match="unregistered"):
        registry.create("http", ProviderConfig("net"))

    occupied = ProviderRegistry()
    assert occupied.add(ProviderRegistration("timer", ProviderMode.PUSH, "replace")).ok
    rejected = register_native_providers(occupied)
    assert not rejected.ok
    assert occupied.names == ("timer",)


def test_optional_extension_exists_only_with_real_factory() -> None:
    registry = ProviderRegistry()
    assert register_native_providers(registry).ok

    def create_http(
        config: ProviderConfig,
        type_config: dict[str, object],
        _services: ProviderFactoryServices,
    ) -> Provider:
        return StaticProvider(config, type_config)

    assert registry.add(
        ProviderRegistration("http", ProviderMode.PULL, "replace", create_http)
    ).ok
    provider = registry.create("http", ProviderConfig("http-real"), {"body": "ok"})
    assert provider.poll().value == {"body": "ok"}


def test_provider_factory_replacement_affects_only_the_next_create() -> None:
    registry = ProviderRegistry()

    def replacement(
        config: ProviderConfig,
        type_config: dict[str, object],
        _services: ProviderFactoryServices,
    ) -> Provider:
        return StaticProvider(config, {"factory": "replacement", **type_config})

    def first(
        config: ProviderConfig,
        type_config: dict[str, object],
        _services: ProviderFactoryServices,
    ) -> Provider:
        assert registry.add(
            ProviderRegistration(
                "extension",
                ProviderMode.PULL,
                "replace",
                replacement,
                origin="app:replacement",
                override_existing=True,
            )
        ).ok
        return StaticProvider(config, {"factory": "first", **type_config})

    assert registry.add(
        ProviderRegistration(
            "extension", ProviderMode.PULL, "replace", first, origin="app:first"
        )
    ).ok
    assert registry.create("extension", ProviderConfig("first"), {}).poll().value == {
        "factory": "first"
    }
    assert registry.create("extension", ProviderConfig("next"), {}).poll().value == {
        "factory": "replacement"
    }


def test_provider_registry_boundary_is_bounded_atomic_and_owns_factory_input() -> None:
    assert valid_provider_type_name("extension-2")
    for invalid in ("", "-extension", "extension-", "extension--two", "X"):
        assert not valid_provider_type_name(invalid)
    assert not valid_provider_type_name("x" * 257)

    registry = ProviderRegistry()

    def mutating_factory(
        config: ProviderConfig,
        type_config: dict[str, object],
        _services: ProviderFactoryServices,
    ) -> Provider:
        nested = type_config["nested"]
        assert isinstance(nested, dict)
        nested["value"] = "factory-owned"
        type_config["added"] = True
        return StaticProvider(config, type_config)

    assert registry.add(
        ProviderRegistration(
            "extension", ProviderMode.PULL, "replace", mutating_factory
        )
    ).ok
    caller_config: dict[str, object] = {"nested": {"value": "caller-owned"}}
    created = registry.create("extension", ProviderConfig("owned-input"), caller_config)
    assert caller_config == {"nested": {"value": "caller-owned"}}
    assert created.poll().value == {
        "nested": {"value": "factory-owned"},
        "added": True,
    }

    cyclic: dict[str, object] = {}
    cyclic["self"] = cyclic
    with pytest.raises(ArgumentError) as cycle_failure:
        registry.create("extension", ProviderConfig("cycle"), cyclic)
    assert cycle_failure.value.context["parameter"] == "type_config"
    assert cycle_failure.value.context["maximum_depth"] == 64
    assert cycle_failure.value.context["maximum_nodes"] == 100_000

    class HostileFactoryError(RuntimeError):
        def __str__(self) -> str:
            return "\x1b]52;clipboard\x07" + "x" * 5_000

    def failing_factory(
        _config: ProviderConfig,
        _type_config: dict[str, object],
        _services: ProviderFactoryServices,
    ) -> Provider:
        raise HostileFactoryError()

    assert registry.add(
        ProviderRegistration("failing", ProviderMode.PULL, "replace", failing_factory)
    ).ok
    with pytest.raises(ProviderError) as factory_failure:
        registry.create("failing", ProviderConfig("failed"), {})
    assert "\x1b" not in str(factory_failure.value)
    assert len(str(factory_failure.value).encode("utf-8")) < 1_300

    def wrong_factory(
        _config: ProviderConfig,
        _type_config: dict[str, object],
        _services: ProviderFactoryServices,
    ) -> Provider:
        return object()  # type: ignore[return-value]

    assert registry.add(
        ProviderRegistration("wrong", ProviderMode.PULL, "replace", wrong_factory)
    ).ok
    with pytest.raises(ProviderError, match="not Provider"):
        registry.create("wrong", ProviderConfig("wrong"), {})

    bounded = ProviderRegistry()
    for index in range(256):
        assert bounded.add(
            ProviderRegistration(f"extension-{index}", ProviderMode.PULL, "replace")
        ).ok
    before = bounded.names
    overflow = bounded.add(
        ProviderRegistration("overflow", ProviderMode.PULL, "replace")
    )
    assert not overflow.ok
    assert bounded.names == before
    native = register_native_providers(bounded)
    assert not native.ok
    assert bounded.names == before
    assert bounded.add(
        ProviderRegistration(
            "extension-0",
            ProviderMode.PULL,
            "replace",
            origin="replacement",
            override_existing=True,
        )
    ).ok
    assert len(bounded) == 256


def test_freshness_table_and_binding_override_projection() -> None:
    for state in (ProviderState.CREATED, ProviderState.STARTING):
        assert evaluate_freshness(state, False, 0, 10_000).no_sample
    assert evaluate_freshness(
        ProviderState.READY, False, 0, 10_000, provider_stale_after_ms=5_000
    ).no_sample
    assert (
        evaluate_freshness(
            ProviderState.READY, True, 8_000, 10_000, provider_stale_after_ms=5_000
        ).freshness
        is SampleQuality.GOOD
    )
    assert (
        evaluate_freshness(
            ProviderState.READY, True, 8_000, 13_001, provider_stale_after_ms=5_000
        ).freshness
        is SampleQuality.STALE
    )
    assert (
        evaluate_freshness(ProviderState.STALE, True, 8_000, 10_000).freshness
        is SampleQuality.STALE
    )
    assert (
        evaluate_freshness(ProviderState.DEGRADED, True, 8_000, 10_000).freshness
        is SampleQuality.DEGRADED
    )
    assert (
        evaluate_freshness(ProviderState.FAILED, False, 0, 10_000).freshness
        is SampleQuality.ERROR
    )

    binding_wins = evaluate_freshness(
        ProviderState.READY,
        True,
        0,
        5_000,
        binding_stale_after_ms=1_000,
        provider_stale_after_ms=10_000,
    )
    assert binding_wins.effective_stale_after_ms == 1_000
    assert binding_wins.freshness is SampleQuality.STALE
    assert presentation_for_evaluation(FreshnessEvaluation()) is (
        PresentationState.LOADING
    )
    for quality, presentation in (
        (SampleQuality.GOOD, PresentationState.NORMAL),
        (SampleQuality.STALE, PresentationState.STALE),
        (SampleQuality.DEGRADED, PresentationState.DEGRADED),
        (SampleQuality.ERROR, PresentationState.ERROR),
    ):
        assert (
            presentation_for_evaluation(
                FreshnessEvaluation(no_sample=False, freshness=quality)
            )
            is presentation
        )
