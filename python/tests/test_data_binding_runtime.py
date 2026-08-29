"""Scoped live one-way binding delivery and failure policies."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from avui.data import (
    Binding,
    BindingContext,
    BindingDeclaration,
    BindingDirection,
    BindingError,
    BindingErrorRecord,
    BindingOverflow,
    BindingServices,
    ColumnMeta,
    ErrorPolicy,
    MergePolicy,
    ModelRegistry,
    NullPolicy,
    ObjectModel,
    ProviderConfig,
    ProviderManager,
    StaticProvider,
    TestProvider as ScriptedProvider,
    TestStep as ProviderStep,
    TestStepKind as ProviderStepKind,
    TableModel,
    TransformRegistry,
    UpdateMode,
    WidgetBindingRegistry,
    make_property_adapter,
)
from avui.runtime import Application, ScopeKind, VirtualClock
from avui.widget import PresentationState, WidgetConfig
from avui.widgets import ProgressBar


class Fixture:
    def __init__(self) -> None:
        self.clock = VirtualClock(50)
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

    fixture.providers.start("cpu")
    fixture.drain()

    assert gauge.value == 63.0
    assert binding.counters.updates == 1
    assert binding.queue_counters.pushed == 1
    assert binding.queue_counters.delivered == 1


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


def test_runtime_refuses_reverse_direction_until_echo_layer_is_atomic() -> None:
    fixture = Fixture()
    fixture.models.add(ObjectModel("source", {"value": 1.0}))
    fixture.progress("gauge")
    with pytest.raises(BindingError, match="reverse directions"):
        fixture.bind(
            BindingDeclaration(
                "reverse",
                "model:source.value",
                "widget:gauge.value",
                direction=BindingDirection.TWO_WAY,
            )
        )
