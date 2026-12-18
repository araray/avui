"""Scoped live one-way binding delivery and failure policies (AVUI-STA-002)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import gc
import math
import threading
import time
from typing import Any
import weakref

import pytest

from avui.data import (
    BINDING_PUMP_RECOVERY_MS,
    Binding,
    BindingContext,
    BindingDeclaration,
    BindingDirection,
    BindingError,
    BindingErrorRecord,
    BindingOverflow,
    BindingPush,
    BindingServices,
    CallableProvider,
    CoalesceMode,
    ColumnMeta,
    ErrorPolicy,
    MergePolicy,
    ModelRegistry,
    NullPolicy,
    ObjectModel,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderManager,
    ProviderMode,
    PropertyAdapter,
    RetryConfig,
    Sample,
    ScalarModel,
    StaticProvider,
    TestProvider as ScriptedProvider,
    TestStep as ProviderStep,
    TestStepKind as ProviderStepKind,
    TableModel,
    TransformRegistry,
    TransformExecutor,
    TransformPlacement,
    TransformResult,
    UpdateMode,
    WidgetBindingRegistry,
    make_property_adapter,
)
from avui.data.binding import MAX_BINDING_ERROR_TEXT_BYTES
from avui.core import Availability
from avui.runtime import (
    Application,
    Lane,
    Message,
    PostResult,
    ScopeKind,
    VirtualClock,
    lane_capacity,
)
from avui.widget import PresentationState, WidgetConfig
from avui.widgets import ProgressBar


class Fixture:
    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application("bindings", self.clock)
        self.providers = ProviderManager(self.application)
        self.models = ModelRegistry(self.application)
        self.widgets = WidgetBindingRegistry()
        self.transforms = TransformRegistry.with_builtins()

    @property
    def context(self) -> BindingContext:
        return BindingContext(self.providers, self.models, self.widgets)

    def progress(self, identifier: str) -> ProgressBar:
        progress = ProgressBar(WidgetConfig(id=identifier))
        self.widgets.register_widget(identifier, progress)
        value = progress.properties.find("value")
        assert value is not None
        self.widgets.expose(identifier, "value", make_property_adapter(value))
        return progress

    def services(
        self,
        identifier: str,
        *,
        error_sink: Callable[[BindingErrorRecord], None] | None = None,
        error_boundary: Callable[[BindingErrorRecord], None] | None = None,
    ) -> BindingServices:
        scope = self.application.root_scope.create_child(
            ScopeKind.BINDING, f"binding:{identifier}"
        )
        return BindingServices(
            self.application.queue,
            self.clock,
            scope,
            scheduler=self.application.scheduler,
            error_sink=error_sink,
            error_boundary=error_boundary,
        )

    def bind(
        self,
        declaration: BindingDeclaration,
        *,
        error_sink: Callable[[BindingErrorRecord], None] | None = None,
        error_boundary: Callable[[BindingErrorRecord], None] | None = None,
    ) -> Binding:
        return Binding(
            declaration,
            self.context,
            self.services(
                declaration.id,
                error_sink=error_sink,
                error_boundary=error_boundary,
            ),
            self.transforms,
        )

    def drain(self) -> int:
        return self.application.drain(4096)

    def wait_until(self, predicate: Callable[[], bool], timeout: float = 2.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.drain()
            if predicate():
                return True
            time.sleep(0.001)
        self.drain()
        return predicate()


class CooperativePushProvider(Provider):
    def __init__(self, identifier: str) -> None:
        super().__init__(
            ProviderConfig(
                identifier,
                mode=ProviderMode.PUSH,
                coalesce=CoalesceMode.NONE,
            )
        )
        self.pauses = 0
        self.resumes = 0

    def supports_flow_control(self) -> bool:
        return True

    def emit(self, value: object) -> bool:
        if self.flow_paused:
            return False
        self._deliver(PollResult.good(value))
        return True

    def on_flow_paused(self) -> None:
        self.pauses += 1

    def on_flow_resumed(self) -> None:
        self.resumes += 1


def assert_presentation(widget: ProgressBar, expected: PresentationState) -> None:
    assert widget.presentation_state is expected


def test_provider_path_flows_through_lane_two_to_widget_property() -> None:
    fixture = Fixture()
    provider = StaticProvider(ProviderConfig("cpu"), {"load": {"percent": 63}})
    fixture.providers.add(provider)
    gauge = fixture.progress("gauge")
    binding = fixture.bind(
        BindingDeclaration(
            "cpu-gauge",
            "provider:cpu.load.percent",
            "widget:gauge.value",
        )
    )
    assert_presentation(gauge, PresentationState.LOADING)
    assert gauge.availability is Availability.LOADING

    fixture.providers.start("cpu")
    fixture.drain()

    assert gauge.value == 63.0
    assert binding.counters.updates == 1
    assert binding.queue_counters.pushed == 1
    assert binding.queue_counters.delivered == 1
    assert_presentation(gauge, PresentationState.NORMAL)


def test_pause_upstream_defers_and_resumes_without_loss() -> None:
    fixture = Fixture()
    provider = CooperativePushProvider("flow")
    fixture.providers.add(provider)
    target = fixture.models.add(ObjectModel("target", {"v": 0}))
    binding = fixture.bind(
        BindingDeclaration(
            "flow-binding",
            "provider:flow",
            "model:target.v",
            update_mode=UpdateMode.EVERY_SAMPLE,
            queue_depth=1,
            queue_overflow=BindingOverflow.PAUSE_UPSTREAM,
        )
    )

    fixture.providers.start("flow")
    for value in range(1, 6):
        assert provider.emit(value)
    fixture.drain()

    assert target.value_at("v") == 5
    assert binding.queue_counters.pause_requests == 2
    assert binding.queue_counters.delivered == 5
    assert provider.pauses == 2
    assert provider.resumes == 2
    assert not provider.flow_paused
    assert fixture.providers.counters.flow_deferred == 2
    assert fixture.providers.counters.flow_pauses == 2
    assert fixture.providers.counters.flow_resumes == 2
    assert provider.counters.dropped == 0


def test_pause_upstream_rejects_non_provider_source() -> None:
    fixture = Fixture()
    fixture.models.add(ObjectModel("source", {"v": 1}))
    fixture.models.add(ObjectModel("target", {"v": 0}))
    with pytest.raises(BindingError, match="requires a provider source"):
        fixture.bind(
            BindingDeclaration(
                "bad-flow",
                "model:source.v",
                "model:target.v",
                update_mode=UpdateMode.EVERY_SAMPLE,
                queue_depth=1,
                queue_overflow=BindingOverflow.PAUSE_UPSTREAM,
            )
        )


def test_provider_json_pointer_path_uses_rfc6901_tokens() -> None:
    fixture = Fixture()
    provider = StaticProvider(
        ProviderConfig("feed"), {"items": [{"percent/value": 42}]}
    )
    fixture.providers.add(provider)
    gauge = fixture.progress("gauge")
    binding = fixture.bind(
        BindingDeclaration(
            "pointer-gauge",
            "provider:feed./items/0/percent~1value",
            "widget:gauge.value",
        )
    )

    fixture.providers.start("feed")
    fixture.drain()

    assert gauge.value == 42.0
    assert binding.counters.updates == 1
    assert binding.counters.errors == 0


def test_binding_stale_window_overrides_provider_window_at_exact_crossing() -> None:
    fixture = Fixture()
    provider = StaticProvider(
        ProviderConfig("metrics", stale_after_ms=10_000),
        1,
    )
    fixture.providers.add(provider)
    gauge = fixture.progress("gauge")
    binding = fixture.bind(
        BindingDeclaration(
            "freshness",
            "provider:metrics",
            "widget:gauge.value",
            stale_after=2.0,
        )
    )

    fixture.providers.start("metrics")
    fixture.drain()
    assert_presentation(gauge, PresentationState.NORMAL)
    assert binding.counters.updates == 1

    fixture.clock.set(2_000)
    fixture.drain()
    assert_presentation(gauge, PresentationState.NORMAL)
    fixture.clock.set(2_001)
    fixture.drain()

    assert provider.state.value == "READY"
    assert_presentation(gauge, PresentationState.STALE)
    assert gauge.stale


def test_provider_stale_window_is_used_when_binding_has_no_override() -> None:
    fixture = Fixture()
    provider = StaticProvider(ProviderConfig("metrics", stale_after_ms=10), 1)
    fixture.providers.add(provider)
    gauge = fixture.progress("gauge")
    fixture.bind(
        BindingDeclaration("freshness", "provider:metrics", "widget:gauge.value")
    )
    fixture.providers.start("metrics")
    fixture.drain()

    fixture.clock.set(10)
    fixture.drain()
    assert_presentation(gauge, PresentationState.NORMAL)
    fixture.clock.set(11)
    fixture.drain()

    assert_presentation(gauge, PresentationState.STALE)


def test_binding_stale_override_requires_scheduler_before_subscription() -> None:
    fixture = Fixture()
    provider = StaticProvider(ProviderConfig("metrics"), 1)
    fixture.providers.add(provider)
    fixture.progress("gauge")
    scope = fixture.application.root_scope.create_child(
        ScopeKind.BINDING, "binding:freshness"
    )

    with pytest.raises(BindingError, match="requires a runtime scheduler"):
        Binding(
            BindingDeclaration(
                "freshness",
                "provider:metrics",
                "widget:gauge.value",
                stale_after=1.0,
            ),
            fixture.context,
            BindingServices(fixture.application.queue, fixture.clock, scope),
            fixture.transforms,
        )

    fixture.providers.start("metrics")
    fixture.drain()
    assert fixture.providers.lookup("metrics") is provider


def test_new_good_sample_recovers_and_rearms_binding_freshness() -> None:
    fixture = Fixture()
    provider = StaticProvider(ProviderConfig("metrics", stale_after_ms=10_000), 5)
    fixture.providers.add(provider)
    gauge = fixture.progress("gauge")
    fixture.bind(
        BindingDeclaration(
            "freshness",
            "provider:metrics",
            "widget:gauge.value",
            stale_after=1.0,
        )
    )
    fixture.providers.start("metrics")
    fixture.drain()

    fixture.clock.set(1_001)
    fixture.drain()
    assert_presentation(gauge, PresentationState.STALE)
    fixture.providers.request_refresh("metrics")
    fixture.drain()

    assert_presentation(gauge, PresentationState.NORMAL)
    assert gauge.value == 5.0
    fixture.clock.set(2_001)
    fixture.drain()
    assert_presentation(gauge, PresentationState.NORMAL)
    fixture.clock.set(2_002)
    fixture.drain()
    assert_presentation(gauge, PresentationState.STALE)


def test_degraded_provider_retains_last_good_and_good_recovery_clears_marker() -> None:
    fixture = Fixture()
    outcomes = iter(
        (
            PollResult.good(5),
            PollResult(ok=True, value=9, degraded=True, error="partial data"),
            PollResult.good(7),
        )
    )
    provider = CallableProvider(ProviderConfig("metrics"), lambda: next(outcomes))
    fixture.providers.add(provider)
    gauge = fixture.progress("gauge")
    binding = fixture.bind(
        BindingDeclaration("freshness", "provider:metrics", "widget:gauge.value")
    )
    fixture.providers.start("metrics")
    assert fixture.wait_until(lambda: gauge.value == 5.0)
    assert gauge.value == 5.0

    fixture.providers.request_refresh("metrics")
    assert fixture.wait_until(
        lambda: gauge.presentation_state is PresentationState.DEGRADED
    )
    assert gauge.value == 5.0
    assert_presentation(gauge, PresentationState.DEGRADED)
    assert gauge.presentation.message == "partial data"
    assert binding.counters.error_samples == 1

    fixture.providers.request_refresh("metrics")
    assert fixture.wait_until(lambda: gauge.value == 7.0)
    assert gauge.value == 7.0
    assert_presentation(gauge, PresentationState.NORMAL)
    assert gauge.presentation.message == ""


def test_failed_provider_projects_error_message_without_assigning_sample() -> None:
    fixture = Fixture()
    provider = CallableProvider(
        ProviderConfig(
            "bad",
            retry=RetryConfig(max_failures=1, base_ms=1_000, cap_ms=60_000),
        ),
        lambda: PollResult.failure("connection refused"),
    )
    fixture.providers.add(provider)
    gauge = fixture.progress("gauge")
    binding = fixture.bind(
        BindingDeclaration("failure", "provider:bad", "widget:gauge.value")
    )

    fixture.providers.start("bad")
    assert fixture.wait_until(
        lambda: gauge.presentation_state is PresentationState.ERROR
    )

    assert gauge.value == 0.0
    assert_presentation(gauge, PresentationState.ERROR)
    assert gauge.availability is Availability.ERROR
    assert gauge.presentation.message == "connection refused"
    assert binding.counters.updates == 0
    assert binding.counters.error_samples == 1


def test_detach_cancels_binding_stale_timer_and_future_projection() -> None:
    fixture = Fixture()
    provider = StaticProvider(ProviderConfig("metrics"), 1)
    fixture.providers.add(provider)
    gauge = fixture.progress("gauge")
    binding = fixture.bind(
        BindingDeclaration(
            "freshness",
            "provider:metrics",
            "widget:gauge.value",
            stale_after=0.01,
        )
    )
    fixture.providers.start("metrics")
    fixture.drain()
    assert fixture.application.scheduler.pending_count == 1

    binding.detach()
    assert fixture.application.scheduler.pending_count == 0
    fixture.clock.set(100)
    fixture.drain()

    assert_presentation(gauge, PresentationState.NORMAL)


def test_detach_releases_complete_runtime_graph_and_retained_samples() -> None:
    class CallbackOwner:
        def transform(self, value: Any, _args: Mapping[str, Any]) -> TransformResult:
            return TransformResult.success(value)

        def observe(self, _record: BindingErrorRecord) -> None:
            return None

    fixture = Fixture()
    provider = StaticProvider(ProviderConfig("source"), 1.0)
    fixture.providers.add(provider)
    gauge = fixture.progress("target")
    owner = CallbackOwner()
    fixture.transforms.add("owned-transform", owner.transform)
    binding = fixture.bind(
        BindingDeclaration(
            "owned",
            "provider:source",
            "widget:target.value",
            transform=("owned-transform",),
        ),
        error_sink=owner.observe,
        error_boundary=owner.observe,
    )
    assert (
        binding._queue.push(
            Sample(7.0, 0, sequence=1, source_id="avui://app/test/provider/source")
        )
        is BindingPush.QUEUED
    )
    queue_counters = binding.queue_counters

    application_ref = weakref.ref(fixture.application)
    providers_ref = weakref.ref(fixture.providers)
    models_ref = weakref.ref(fixture.models)
    widgets_ref = weakref.ref(fixture.widgets)
    transforms_ref = weakref.ref(fixture.transforms)
    provider_ref = weakref.ref(provider)
    gauge_ref = weakref.ref(gauge)
    owner_ref = weakref.ref(owner)
    binding.detach()

    assert not binding.enabled
    assert binding._runtime_released
    assert binding._callback_lease.binding is None
    assert binding._context == BindingContext()
    assert binding._services.scope is None
    assert binding._services.scheduler is None
    assert binding._services.transform_executor is None
    assert binding._services.error_sink is None
    assert binding._services.error_boundary is None
    assert binding.resolved.provider is None
    assert binding.resolved.source_model is None
    assert binding.resolved.target_model is None
    assert binding.resolved.source_adapter is None
    assert binding.resolved.target_adapter is None
    assert binding.resolved.target_data_widget is None
    assert binding.resolved.chain == ()
    assert binding._queue.empty
    assert binding.queue_counters == queue_counters
    binding.synchronize()
    binding.refresh_freshness()
    binding.detach()

    del provider
    del gauge
    del owner
    del fixture
    gc.collect()
    assert application_ref() is None
    assert providers_ref() is None
    assert models_ref() is None
    assert widgets_ref() is None
    assert transforms_ref() is None
    assert provider_ref() is None
    assert gauge_ref() is None
    assert owner_ref() is None


def test_error_sink_may_detach_binding_during_active_delivery() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    gauge = fixture.progress("target")
    calls: list[BindingErrorRecord] = []
    holder: dict[str, Binding] = {}

    def detach_on_error(record: BindingErrorRecord) -> None:
        calls.append(record)
        holder["binding"].detach()
        assert not holder["binding"]._runtime_released

    binding = fixture.bind(
        BindingDeclaration(
            "self-detach",
            "model:source.value",
            "widget:target.value",
            type="float",
            on_error=ErrorPolicy.MARK_TARGET_ERROR,
        ),
        error_sink=detach_on_error,
    )
    holder["binding"] = binding
    assert source.set_field("value", "invalid")
    fixture.drain()

    assert len(calls) == 1
    assert not binding.enabled
    assert binding._runtime_released
    assert binding._delivery_depth == 0
    assert binding._services.error_sink is None
    assert gauge.presentation_state is PresentationState.ERROR
    assert source.set_field("value", 2.0)
    fixture.drain()
    assert len(calls) == 1


def test_model_synchronize_and_equal_target_write_are_successful_updates() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 4})
    target = ObjectModel("target", {"value": 4})
    fixture.models.add(source)
    fixture.models.add(target)
    binding = fixture.bind(
        BindingDeclaration(
            "copy", "model:source.value", "model:target.value", type="int"
        )
    )

    binding.synchronize()
    fixture.drain()

    assert source.value_at("value") == target.value_at("value") == 4
    assert binding.counters.updates == 1
    assert binding.counters.errors == 0


def test_null_skip_fallback_and_error_are_distinct_and_observable() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 2.0})
    fixture.models.add(source)
    skipped = fixture.progress("skipped")
    fallback = fixture.progress("fallback")
    failed = fixture.progress("failed")
    records: list[BindingErrorRecord] = []
    skip_binding = fixture.bind(
        BindingDeclaration("skip", "model:source.value", "widget:skipped.value")
    )
    fallback_binding = fixture.bind(
        BindingDeclaration(
            "fallback",
            "model:source.value",
            "widget:fallback.value",
            on_null=NullPolicy.FALLBACK,
            fallback=1.0,
        )
    )
    error_binding = fixture.bind(
        BindingDeclaration(
            "error",
            "model:source.value",
            "widget:failed.value",
            on_null=NullPolicy.ERROR,
        ),
        error_sink=records.append,
    )

    source.set_field("value", None)
    fixture.drain()

    assert skipped.value == 0.0
    assert skip_binding.counters.null_skips == 1
    assert fallback.value == 1.0
    assert fallback_binding.counters.updates == 1
    assert failed.value == 0.0
    assert failed.presentation_state is PresentationState.STALE
    assert error_binding.counters.errors == 1
    assert len(records) == 1


def test_transform_and_validation_failures_capture_exact_context() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    fixture.progress("transform")
    fixture.progress("validate")
    transform = fixture.bind(
        BindingDeclaration(
            "transform",
            "model:source.value",
            "widget:transform.value",
            transform=("clamp",),
        )
    )
    validation = fixture.bind(
        BindingDeclaration(
            "validate",
            "model:source.value",
            "widget:validate.value",
            validate={"min": 0.0, "max": 10.0, "enum": [2.0, 3.0]},
        )
    )

    source.set_field("value", "loud")
    fixture.drain()
    source.set_field("value", 4.0)
    fixture.drain()

    assert transform.counters.errors == 1
    assert transform.errors[0].transform_name == "clamp"
    assert transform.errors[0].transform_index == 0
    assert transform.errors[0].sample_sequence == 1
    assert validation.counters.errors == 2
    assert validation.errors[-1].message.endswith("not in validate.enum")


def test_hostile_transform_diagnostic_is_sanitized_and_bounded() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    fixture.progress("target")
    fixture.transforms.add(
        "hostile",
        lambda _value, _args: TransformResult.failure(
            "\x1b]0;hidden title\x07\ud800" + "x" * 100_000
        ),
    )
    binding = fixture.bind(
        BindingDeclaration(
            "hostile",
            "model:source.value",
            "widget:target.value",
            transform=("hostile",),
        )
    )

    source.set_field("value", 2.0)
    fixture.drain()

    assert binding.counters.errors == 1
    message = binding.errors[0].message
    assert len(message.encode("utf-8")) <= MAX_BINDING_ERROR_TEXT_BYTES
    assert message.endswith("…")
    assert "hidden title" not in message
    assert "\x1b" not in message
    assert "\ud800" not in message


def test_nonfinite_transform_output_routes_to_error_policy() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    target = fixture.progress("target")
    fixture.transforms.add(
        "nonfinite",
        lambda _value, _args: TransformResult.success(math.inf),
    )
    binding = fixture.bind(
        BindingDeclaration(
            "nonfinite",
            "model:source.value",
            "widget:target.value",
            transform=("nonfinite",),
        )
    )

    source.set_field("value", 2.0)
    fixture.drain()

    assert target.value == 0.0
    assert binding.counters.errors == 1
    assert binding.errors[0].transform_name == "nonfinite"
    assert binding.errors[0].transform_index == 0
    assert "transform.value" in binding.errors[0].message


def test_saturated_managed_transform_executor_routes_to_error_policy() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    fixture.progress("target")
    entered = threading.Event()
    release = threading.Event()
    executor = TransformExecutor(max_workers=1, max_pending=1)

    def occupy() -> None:
        entered.set()
        release.wait(5)

    assert executor.submit(occupy)
    assert entered.wait(5)

    def heavy(value: Any, _args: Mapping[str, Any]) -> TransformResult:
        return TransformResult.success(value)

    fixture.transforms.add(
        "heavy",
        heavy,
        placement=TransformPlacement.MANAGED_WORKER,
    )
    services = fixture.services("busy")
    services = BindingServices(
        services.queue,
        services.clock,
        services.scope,
        scheduler=services.scheduler,
        transform_executor=executor,
    )
    binding = Binding(
        BindingDeclaration(
            "busy",
            "model:source.value",
            "widget:target.value",
            transform=("heavy",),
        ),
        fixture.context,
        services,
        fixture.transforms,
    )
    try:
        source.set_field("value", 2.0)
        fixture.drain()
        assert binding.counters.errors == 1
        assert binding.counters.worker_rejected == 1
        assert binding.counters.worker_submitted == 0
        assert "transform.worker_busy" in binding.errors[0].message
        assert binding.errors[0].transform_name == "heavy"
    finally:
        binding.detach()
        release.set()
        executor.shutdown()


def test_managed_transform_timeout_recovers_queued_samples() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 0.0})
    fixture.models.add(source)
    target = fixture.progress("target")
    entered = threading.Event()
    release = threading.Event()
    executor = TransformExecutor(max_workers=2, max_pending=4)

    def heavy(value: Any, _args: Mapping[str, Any]) -> TransformResult:
        if value == 1.0:
            entered.set()
            release.wait(5)
        return TransformResult.success(value)

    fixture.transforms.add(
        "deadline-heavy",
        heavy,
        placement=TransformPlacement.MANAGED_WORKER,
    )
    base = fixture.services("deadline")
    binding = Binding(
        BindingDeclaration(
            "deadline",
            "model:source.value",
            "widget:target.value",
            transform=("deadline-heavy",),
            update_mode=UpdateMode.EVERY_SAMPLE,
        ),
        fixture.context,
        BindingServices(
            base.queue,
            base.clock,
            base.scope,
            scheduler=base.scheduler,
            transform_executor=executor,
            transform_timeout_ms=25,
        ),
        fixture.transforms,
    )
    try:
        source.set_field("value", 1.0)
        fixture.drain()
        assert entered.wait(5)
        source.set_field("value", 2.0)
        fixture.drain()

        fixture.clock.advance_ms(25)
        fixture.drain()
        assert fixture.wait_until(lambda: target.value == 2.0)
        assert binding.counters.worker_timed_out == 1
        assert binding.counters.worker_late_discarded == 1
        assert binding.counters.worker_submitted == 2
        assert binding.counters.worker_completed == 1
        assert binding.counters.errors == 1
        assert "transform.worker_timeout" in binding.errors[0].message

        release.set()
        assert fixture.wait_until(lambda: executor.counters.completed == 2)
        fixture.drain()
        assert target.value == 2.0
        assert binding.counters.worker_completed == 1
    finally:
        release.set()
        binding.detach()
        executor.shutdown()


def test_rejected_managed_transform_completion_times_out_and_recovers() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 0.0})
    fixture.models.add(source)
    target = fixture.progress("target")
    entered = threading.Event()
    release = threading.Event()
    executor = TransformExecutor(max_workers=1, max_pending=2)

    def heavy(value: Any, _args: Mapping[str, Any]) -> TransformResult:
        if value == 1.0:
            entered.set()
            release.wait(5)
        return TransformResult.success(value)

    fixture.transforms.add(
        "queue-heavy",
        heavy,
        placement=TransformPlacement.MANAGED_WORKER,
    )
    base = fixture.services("queue-rejection")
    binding = Binding(
        BindingDeclaration(
            "queue-rejection",
            "model:source.value",
            "widget:target.value",
            transform=("queue-heavy",),
        ),
        fixture.context,
        BindingServices(
            base.queue,
            base.clock,
            base.scope,
            scheduler=base.scheduler,
            transform_executor=executor,
            transform_timeout_ms=25,
        ),
        fixture.transforms,
    )
    try:
        source.set_field("value", 1.0)
        fixture.drain()
        assert entered.wait(5)
        for _ in range(lane_capacity(Lane.PROVIDER)):
            assert (
                fixture.application.queue.post(Message(Lane.PROVIDER, lambda: None))
                is PostResult.ACCEPTED
            )

        release.set()
        deadline = time.monotonic() + 5
        while (
            binding.counters.worker_queue_rejected != 1 and time.monotonic() < deadline
        ):
            time.sleep(0.001)
        assert binding.counters.worker_queue_rejected == 1

        fixture.clock.advance_ms(25)
        fixture.drain()
        assert binding.counters.worker_timed_out == 1
        assert "transform.worker_timeout" in binding.errors[0].message

        source.set_field("value", 2.0)
        fixture.drain()
        assert fixture.wait_until(lambda: target.value == 2.0)
        assert binding.counters.worker_submitted == 2
        assert binding.counters.worker_completed == 1
    finally:
        release.set()
        binding.detach()
        executor.shutdown()


def test_error_history_retains_only_the_newest_thirty_two_records() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    fixture.progress("gauge")
    binding = fixture.bind(
        BindingDeclaration("bounded", "model:source.value", "widget:gauge.value")
    )

    for index in range(40):
        source.set_field("value", f"invalid-{index}")
        fixture.drain()

    assert binding.counters.errors == 40
    assert len(binding.errors) == 32
    assert binding.errors[0].sample_sequence == 9
    assert binding.errors[-1].sample_sequence == 40


@pytest.mark.parametrize(
    ("policy", "expected_value", "expected_state"),
    [
        (ErrorPolicy.KEEP_LAST_GOOD, 0.0, PresentationState.STALE),
        (ErrorPolicy.ASSIGN_FALLBACK, 7.0, PresentationState.NORMAL),
        (ErrorPolicy.MARK_TARGET_ERROR, 0.0, PresentationState.ERROR),
    ],
)
def test_widget_failure_policies_are_applied(
    policy: ErrorPolicy,
    expected_value: float,
    expected_state: PresentationState,
) -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    gauge = fixture.progress("gauge")
    declaration = BindingDeclaration(
        "policy",
        "model:source.value",
        "widget:gauge.value",
        on_error=policy,
        fallback=7.0 if policy is ErrorPolicy.ASSIGN_FALLBACK else 1.0,
    )
    binding = fixture.bind(declaration)

    source.set_field("value", "invalid")
    fixture.drain()

    assert gauge.value == expected_value
    assert gauge.presentation_state is expected_state
    assert binding.counters.errors == 1


def test_disable_and_fail_application_policies_use_declared_boundaries() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    disabled_target = fixture.progress("disabled")
    fixture.progress("failed")
    boundary: list[BindingErrorRecord] = []
    disabled = fixture.bind(
        BindingDeclaration(
            "disabled",
            "model:source.value",
            "widget:disabled.value",
            on_error=ErrorPolicy.DISABLE_BINDING,
            disable_after=2,
        )
    )
    failed = fixture.bind(
        BindingDeclaration(
            "failed",
            "model:source.value",
            "widget:failed.value",
            on_error=ErrorPolicy.FAIL_APPLICATION,
        ),
        error_boundary=boundary.append,
    )

    source.set_field("value", "first")
    fixture.drain()
    assert disabled.enabled
    source.set_field("value", "second")
    fixture.drain()
    assert not disabled.enabled
    source.set_field("value", 9.0)
    fixture.drain()

    assert disabled_target.value == 0.0
    assert disabled.counters.errors == 2
    assert failed.counters.errors == 2
    assert failed.counters.consecutive_failures == 0
    assert len(boundary) == 2


def test_scope_teardown_detaches_and_invalidates_an_already_posted_pump() -> None:
    clock = VirtualClock()
    application = Application("scoped", clock)
    models = ModelRegistry("scoped")
    source = ObjectModel("source", {"value": 0})
    target = ObjectModel("target", {"value": 0})
    models.add(source)
    models.add(target)
    scope = application.root_scope.create_child(ScopeKind.BINDING, "binding:scoped")
    services = BindingServices(application.queue, clock, scope)
    binding = Binding(
        BindingDeclaration(
            "scoped", "model:source.value", "model:target.value", type="int"
        ),
        BindingContext(models=models),
        services,
        TransformRegistry.with_builtins(),
    )

    source.set_field("value", 8)
    assert binding.queue_counters.pushed == 1
    scope.teardown()
    application.drain(4096)
    source.set_field("value", 13)
    application.drain(4096)

    assert not binding.enabled
    assert target.value_at("value") == 0
    assert binding.queue_counters.delivered == 0
    binding.detach()


def test_rejected_binding_pump_recovers_pending_update() -> None:
    clock = VirtualClock()
    application = Application("rejected-pump", clock)
    models = ModelRegistry("rejected-pump")
    source = ObjectModel("source", {"value": 0})
    target = ObjectModel("target", {"value": 0})
    models.add(source)
    models.add(target)
    binding = Binding(
        BindingDeclaration(
            "rejected", "model:source.value", "model:target.value", type="int"
        ),
        BindingContext(models=models),
        BindingServices(
            application.queue,
            clock,
            scheduler=application.scheduler,
        ),
        TransformRegistry.with_builtins(),
    )

    application.queue.set_shutdown_admission(True)
    source.set_field("value", 17)
    assert binding.counters.pump_queue_rejected == 1
    assert binding.queue_counters.delivered == 0
    assert target.value_at("value") == 0

    application.queue.set_shutdown_admission(False)
    clock.advance_ms(BINDING_PUMP_RECOVERY_MS)
    application.drain(4096)

    assert target.value_at("value") == 17
    assert binding.queue_counters.delivered == 1
    assert binding.counters.pump_recovered == 1
    binding.detach()


def test_evicted_binding_pump_recovers_pending_update() -> None:
    clock = VirtualClock()
    application = Application("evicted-pump", clock)
    models = ModelRegistry("evicted-pump")
    source = ObjectModel("source", {"value": 0})
    target = ObjectModel("target", {"value": 0})
    models.add(source)
    models.add(target)
    binding = Binding(
        BindingDeclaration(
            "evicted", "model:source.value", "model:target.value", type="int"
        ),
        BindingContext(models=models),
        BindingServices(
            application.queue,
            clock,
            scheduler=application.scheduler,
        ),
        TransformRegistry.with_builtins(),
    )

    source.set_field("value", 23)
    for index in range(lane_capacity(Lane.PROVIDER)):
        assert (
            application.queue.post(
                Message(
                    Lane.PROVIDER,
                    lambda: None,
                    coalesce_key=f"binding-filler:{index}",
                )
            )
            is PostResult.ACCEPTED
        )
    assert binding.queue_counters.delivered == 0

    clock.advance_ms(BINDING_PUMP_RECOVERY_MS)
    application.drain(4096)

    assert target.value_at("value") == 23
    assert binding.queue_counters.delivered == 1
    assert binding.counters.pump_queue_rejected == 0
    assert binding.counters.pump_recovered == 1
    binding.detach()


def test_bounded_queue_modes_and_append_batches_preserve_required_updates() -> None:
    clock = VirtualClock()
    application = Application("queue", clock)
    models = ModelRegistry("queue")
    source = ObjectModel("source", {"rows": []})
    table = TableModel("table", "id", (ColumnMeta("id", "int"),))
    models.add(source)
    models.add(table)
    binding = Binding(
        BindingDeclaration(
            "append",
            "model:source.rows",
            "model:table",
            merge=MergePolicy.APPEND,
            update_mode=UpdateMode.LATEST_VALUE,
            queue_depth=2,
            queue_overflow=BindingOverflow.DROP_OLDEST,
        ),
        BindingContext(models=models),
        BindingServices(application.queue, clock),
        TransformRegistry.with_builtins(),
    )

    source.set_field("rows", [{"id": 1}])
    source.set_field("rows", [{"id": 2}])
    source.set_field("rows", [{"id": 3}])
    assert binding.queue_counters.pushed == 3
    assert binding.queue_counters.dropped_oldest == 1
    application.drain(4096)

    assert table.row_count == 2
    assert table.row_at(0).record == {"id": 2}
    assert table.row_at(1).record == {"id": 3}
    assert binding.queue_counters.delivered == 2


def test_window_mode_collects_until_its_monotonic_deadline() -> None:
    clock = VirtualClock()
    application = Application("window", clock)
    models = ModelRegistry("window")
    source = ObjectModel("source", {"value": 0})
    target = ObjectModel("target", {"value": None})
    models.add(source)
    models.add(target)
    binding = Binding(
        BindingDeclaration(
            "window",
            "model:source.value",
            "model:target.value",
            type="array",
            update_mode=UpdateMode.WINDOW,
            update_window_seconds=0.05,
        ),
        BindingContext(models=models),
        BindingServices(
            application.queue,
            clock,
            scheduler=application.scheduler,
        ),
        TransformRegistry.with_builtins(),
    )

    for value in (1, 2, 3):
        source.set_field("value", value)
    application.drain(4096)
    assert target.value_at("value") is None
    clock.advance_ms(49)
    assert application.scheduler.run_due() == 0
    clock.advance_ms(1)
    assert application.scheduler.run_due() == 1
    application.drain(4096)

    assert target.value_at("value") == [1, 2, 3]
    assert binding.queue_counters.delivered == 1
    assert binding.counters.updates == 1

    source.set_field("value", 4)
    assert application.scheduler.pending_count == 1
    binding.detach()
    assert application.scheduler.pending_count == 0


def test_window_mode_selects_provider_path_for_each_sample() -> None:
    fixture = Fixture()
    provider = ScriptedProvider(
        ProviderConfig("feed", default_merge="append"),
        (
            ProviderStep(
                kind=ProviderStepKind.FLOOD,
                value={"metric": {"value": 7}},
                count=3,
            ),
        ),
    )
    fixture.providers.add(provider)
    target = ObjectModel("target", {"values": None})
    fixture.models.add(target)
    binding = fixture.bind(
        BindingDeclaration(
            "window-path",
            "provider:feed.metric.value",
            "model:target.values",
            type="array",
            update_mode=UpdateMode.WINDOW,
            update_window_seconds=0.05,
        )
    )

    fixture.providers.start("feed")
    fixture.drain()
    assert target.value_at("values") is None
    fixture.clock.advance_ms(50)
    assert fixture.application.scheduler.run_due() == 1
    fixture.drain()

    assert target.value_at("values") == [7, 7, 7]
    assert binding.counters.updates == 1


def test_non_good_samples_count_without_overwriting_last_good() -> None:
    fixture = Fixture()
    provider = ScriptedProvider(
        ProviderConfig("cpu"),
        (ProviderStep(kind=ProviderStepKind.EMIT_DEGRADED, value=9),),
    )
    fixture.providers.add(provider)
    target = ObjectModel("target", {"value": 3})
    fixture.models.add(target)
    binding = fixture.bind(
        BindingDeclaration("quality", "provider:cpu", "model:target.value", type="int")
    )
    fixture.providers.start("cpu")
    fixture.drain()

    assert target.value_at("value") == 3
    assert binding.counters.error_samples == 1
    assert binding.counters.errors == 0


def test_two_way_widget_edit_writes_model_and_model_edit_flows_without_echo() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    gauge = fixture.progress("gauge")
    binding = fixture.bind(
        BindingDeclaration(
            "two-way",
            "model:source.value",
            "widget:gauge.value",
            direction=BindingDirection.TWO_WAY,
        )
    )

    assert gauge.value == 0.0
    gauge.set_value(42.0)
    fixture.drain()
    assert source.value_at("value") == 42.0
    assert gauge.value == 42.0
    assert binding.counters.updates == 0
    assert binding.queue_counters.pushed == 0

    source.set_field("value", 7.0)
    fixture.drain()
    assert gauge.value == 7.0
    assert binding.counters.updates == 1
    assert binding.queue_counters.delivered == 1
    assert fixture.drain() == 0


def test_one_way_to_source_observes_only_the_target() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    gauge = fixture.progress("gauge")
    binding = fixture.bind(
        BindingDeclaration(
            "reverse",
            "model:source.value",
            "widget:gauge.value",
            direction=BindingDirection.ONE_WAY_TO_SOURCE,
        )
    )

    binding.synchronize()
    fixture.drain()
    assert gauge.value == 0.0

    gauge.set_value(9.0)
    fixture.drain()
    assert source.value_at("value") == 9.0
    assert binding.counters.updates == 0

    source.set_field("value", 3.0)
    fixture.drain()
    assert gauge.value == 9.0
    assert binding.queue_counters.pushed == 0


def test_two_way_model_targets_suppress_asynchronous_self_notifications() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1})
    target = ObjectModel("target", {"value": 2})
    fixture.models.add(source)
    fixture.models.add(target)
    binding = fixture.bind(
        BindingDeclaration(
            "model-sync",
            "model:source.value",
            "model:target.value",
            type="int",
            direction=BindingDirection.TWO_WAY,
        )
    )

    source.set_field("value", 4)
    fixture.drain()
    assert target.value_at("value") == 4
    assert source.value_at("value") == 4
    assert binding.counters.updates == 1
    assert binding.queue_counters.pushed == 1

    target.set_field("value", 8)
    fixture.drain()
    assert source.value_at("value") == 8
    assert target.value_at("value") == 8
    assert binding.counters.updates == 1
    assert binding.queue_counters.pushed == 1
    assert fixture.drain() == 0


def test_two_way_paths_on_one_model_react_only_to_the_changed_endpoint() -> None:
    fixture = Fixture()
    state = ObjectModel("state", {"left": 1, "right": 2, "other": 0})
    fixture.models.add(state)
    binding = fixture.bind(
        BindingDeclaration(
            "same-model",
            "model:state.left",
            "model:state.right",
            type="int",
            direction=BindingDirection.TWO_WAY,
        )
    )

    state.set_field("other", 1)
    fixture.drain()
    assert binding.queue_counters.pushed == 0

    state.set_field("left", 11)
    fixture.drain()
    assert state.to_json() == {"left": 11, "right": 11, "other": 1}
    assert binding.counters.updates == 1

    state.set_field("right", 22)
    fixture.drain()
    assert state.to_json() == {"left": 22, "right": 22, "other": 1}
    assert binding.counters.updates == 1
    assert binding.queue_counters.pushed == 1
    assert fixture.drain() == 0


def test_two_way_widget_sources_use_the_same_echo_guard() -> None:
    fixture = Fixture()
    source = fixture.progress("source")
    target = fixture.progress("target")
    binding = fixture.bind(
        BindingDeclaration(
            "widget-sync",
            "widget:source.value",
            "widget:target.value",
            direction=BindingDirection.TWO_WAY,
        )
    )

    source.set_value(31.0)
    fixture.drain()
    assert target.value == 31.0
    assert binding.counters.updates == 1

    target.set_value(64.0)
    fixture.drain()
    assert source.value == 64.0
    assert target.value == 64.0
    assert binding.counters.updates == 1
    assert binding.queue_counters.delivered == 1


def test_widget_binding_retains_resolved_adapters_across_registry_mutation() -> None:
    fixture = Fixture()
    source = fixture.progress("source")
    target = fixture.progress("target")
    replacement = fixture.progress("replacement")
    binding = fixture.bind(
        BindingDeclaration(
            "widget-snapshot",
            "widget:source.value",
            "widget:target.value",
            direction=BindingDirection.TWO_WAY,
        )
    )
    replacement_value = replacement.properties.find("value")
    assert replacement_value is not None
    fixture.widgets.expose("source", "value", make_property_adapter(replacement_value))
    assert fixture.widgets.unregister_widget("source")
    assert fixture.widgets.widget("source") is None

    source.set_value(31.0)
    fixture.drain()
    assert target.value == 31.0
    assert replacement.value == 0.0

    target.set_value(64.0)
    fixture.drain()
    assert source.value == 64.0
    assert replacement.value == 0.0
    assert binding.counters.errors == 0


def test_binding_constructor_failure_unwinds_partial_widget_subscription() -> None:
    fixture = Fixture()
    source = fixture.progress("source")
    fixture.progress("target")
    target_adapter = fixture.widgets.property("target", "value")
    assert target_adapter is not None

    def fail_observe(_callback: Callable[[], None]) -> int:
        raise RuntimeError("target observe failed")

    fixture.widgets.expose(
        "target",
        "value",
        PropertyAdapter(
            target_adapter.type,
            target_adapter.assign,
            target_adapter.current,
            fail_observe,
            target_adapter.unobserve,
        ),
    )
    observers_before = source.value_property.observer_count
    with pytest.raises(RuntimeError, match="target observe failed"):
        fixture.bind(
            BindingDeclaration(
                "partial",
                "widget:source.value",
                "widget:target.value",
                direction=BindingDirection.TWO_WAY,
            )
        )
    assert source.value_property.observer_count == observers_before


def test_binding_constructor_preserves_subscription_and_cleanup_failures() -> None:
    fixture = Fixture()
    source = fixture.progress("source")
    fixture.progress("target")
    source_adapter = fixture.widgets.property("source", "value")
    target_adapter = fixture.widgets.property("target", "value")
    assert source_adapter is not None and source_adapter.unobserve is not None
    assert target_adapter is not None
    source_unobserve = source_adapter.unobserve

    def hostile_unobserve(identifier: int) -> bool:
        source_unobserve(identifier)
        raise ValueError("source cleanup failed")

    def fail_observe(_callback: Callable[[], None]) -> int:
        raise RuntimeError("target subscribe failed")

    fixture.widgets.expose(
        "source",
        "value",
        PropertyAdapter(
            source_adapter.type,
            source_adapter.assign,
            source_adapter.current,
            source_adapter.observe,
            hostile_unobserve,
        ),
    )
    fixture.widgets.expose(
        "target",
        "value",
        PropertyAdapter(
            target_adapter.type,
            target_adapter.assign,
            target_adapter.current,
            fail_observe,
            target_adapter.unobserve,
        ),
    )
    observers_before = source.value_property.observer_count

    with pytest.raises(BaseExceptionGroup) as caught:
        fixture.bind(
            BindingDeclaration(
                "partial-hostile",
                "widget:source.value",
                "widget:target.value",
                direction=BindingDirection.TWO_WAY,
            )
        )

    assert isinstance(caught.value.exceptions[0], RuntimeError)
    assert "target subscribe failed" in str(caught.value.exceptions[0])
    assert isinstance(caught.value.exceptions[1], ValueError)
    assert "source cleanup failed" in str(caught.value.exceptions[1])
    assert source.value_property.observer_count == observers_before


def test_reverse_write_failure_is_diagnosed_without_mutating_the_source() -> None:
    fixture = Fixture()
    source = ScalarModel("source", "float", 1.0)
    target = ObjectModel("target", {"value": 2.0})
    fixture.models.add(source)
    fixture.models.add(target)
    records: list[BindingErrorRecord] = []
    binding = fixture.bind(
        BindingDeclaration(
            "invalid-reverse",
            "model:source",
            "model:target.value",
            type="float",
            direction=BindingDirection.ONE_WAY_TO_SOURCE,
        ),
        error_sink=records.append,
    )

    target.set_field("value", "not-a-number")
    fixture.drain()

    assert source.value == 1.0
    assert binding.counters.errors == 1
    assert binding.counters.consecutive_failures == 1
    assert len(records) == 1
    assert records[0].sample_sequence is None
    assert records[0].received_type == "string"
    assert records[0].expected_type == "float"
    assert "write-back failed" in records[0].message


def test_detach_removes_reverse_widget_observation() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    gauge = fixture.progress("gauge")
    observers_before = gauge.value_property.observer_count
    binding = fixture.bind(
        BindingDeclaration(
            "reverse",
            "model:source.value",
            "widget:gauge.value",
            direction=BindingDirection.ONE_WAY_TO_SOURCE,
        )
    )
    assert gauge.value_property.observer_count == observers_before + 1

    binding.detach()
    assert gauge.value_property.observer_count == observers_before
    gauge.set_value(77.0)
    fixture.drain()
    assert source.value_at("value") == 1.0


def test_binding_scope_teardown_detaches_both_two_way_observers() -> None:
    fixture = Fixture()
    source = ObjectModel("source", {"value": 1.0})
    fixture.models.add(source)
    gauge = fixture.progress("gauge")
    binding = fixture.bind(
        BindingDeclaration(
            "two-way",
            "model:source.value",
            "widget:gauge.value",
            direction=BindingDirection.TWO_WAY,
        )
    )

    fixture.application.root_scope.teardown()
    assert not binding.enabled
    gauge.set_value(77.0)
    fixture.drain()
    assert source.value_at("value") == 1.0
    source.set_field("value", 3.0)
    fixture.drain()
    assert gauge.value == 77.0
