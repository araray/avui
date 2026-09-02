"""Application-owned binding graph, addressing, and cycle diagnostics."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import gc
import threading
import time
from typing import Any
import weakref

import pytest

from avui import ArgumentError
from avui.data import (
    BindingContext,
    BindingDeclaration,
    BindingDirection,
    BindingEngine,
    BindingError,
    ErrorPolicy,
    ModelRegistry,
    ObjectModel,
    ProviderConfig,
    ProviderManager,
    PropertyAdapter,
    StaticProvider,
    TransformRegistry,
    TransformPlacement,
    TransformResult,
    UpdateMode,
    WidgetBindingRegistry,
    make_property_adapter,
)
from avui.runtime import AppState, Application, VirtualClock
from avui.widget import WidgetConfig
from avui.widgets import ProgressBar


class Fixture:
    def __init__(self, application_id: str = "graph") -> None:
        self.clock = VirtualClock()
        self.application = Application(application_id, self.clock)
        self.providers = ProviderManager(self.application)
        self.models = ModelRegistry(self.application)
        self.widgets = WidgetBindingRegistry()
        self.transforms = TransformRegistry.with_builtins()
        self.engine = BindingEngine(
            self.application,
            BindingContext(self.providers, self.models, self.widgets),
            self.transforms,
        )

    def object(self, identifier: str, value: object) -> ObjectModel:
        model = ObjectModel(identifier, value)
        self.models.add(model)
        return model

    def progress(self, identifier: str) -> ProgressBar:
        widget = ProgressBar(WidgetConfig(id=identifier))
        self.widgets.register_widget(identifier, widget)
        value = widget.properties.find("value")
        assert value is not None
        self.widgets.expose(identifier, "value", make_property_adapter(value))
        return widget

    def drain(self) -> int:
        return self.application.drain(4096)


def test_add_assigns_canonical_address_sorted_identity_and_owned_scope() -> None:
    fixture = Fixture("my app")
    fixture.object("source", {"value": 1})
    fixture.object("target", {"first": 0, "second": 0})
    second = fixture.engine.add(
        BindingDeclaration(
            "second binding",
            "model:source.value",
            "model:target.second",
            type="int",
        )
    )
    first = fixture.engine.add(
        BindingDeclaration(
            "first",
            "model:source.value",
            "model:target.first",
            type="int",
        )
    )

    assert fixture.engine.binding_ids == ("first", "second binding")
    assert len(fixture.engine) == fixture.engine.size == 2
    assert fixture.engine.lookup("first") is first
    assert fixture.engine.lookup("missing") is None
    assert first.address == "avui://app/my%20app/binding/first"
    assert second.address == "avui://app/my%20app/binding/second%20binding"
    assert fixture.engine.address_of("first") == first.address
    assert fixture.application.root_scope.child_count == 2
    with pytest.raises(BindingError, match="unknown binding"):
        fixture.engine.address_of("missing")


def test_validate_is_side_effect_free_and_duplicate_add_is_atomic() -> None:
    fixture = Fixture()
    source = fixture.object("source", {"value": 3})
    target = fixture.object("target", {"value": 0})
    declaration = BindingDeclaration(
        "copy", "model:source.value", "model:target.value", type="int"
    )

    fixture.engine.validate(declaration)
    source.set_field("value", 4)
    fixture.drain()
    assert target.value_at("value") == 0
    binding = fixture.engine.add(declaration)
    with pytest.raises(BindingError, match="duplicate binding id"):
        fixture.engine.add(declaration)

    assert fixture.engine.size == 1
    assert fixture.engine.lookup("copy") is binding
    assert fixture.application.root_scope.child_count == 1


def test_synchronize_runs_model_sources_in_stable_graph_order() -> None:
    fixture = Fixture()
    fixture.object("source", {"value": 8})
    target = fixture.object("target", {"a": 0, "b": 0})
    fixture.engine.add(
        BindingDeclaration("z", "model:source.value", "model:target.b", type="int")
    )
    fixture.engine.add(
        BindingDeclaration("a", "model:source.value", "model:target.a", type="int")
    )

    fixture.engine.synchronize()
    fixture.drain()

    assert target.to_json() == {"a": 8, "b": 8}
    selected = fixture.engine.lookup("a")
    assert selected is not None
    assert selected.counters.updates == 1


def test_managed_transform_runs_off_writer_and_returns_through_lane_two() -> None:
    fixture = Fixture()
    writer = threading.get_ident()
    worker: list[int] = []
    inline_before: list[int] = []
    inline_after: list[int] = []

    fixture.transforms.add(
        "inline-before",
        lambda value, _args: (
            inline_before.append(threading.get_ident())
            or TransformResult.success(value)
        ),
    )

    def heavy(value: Any, _args: Mapping[str, Any]) -> TransformResult:
        worker.append(threading.get_ident())
        if float(value) < 0:
            raise RuntimeError("heavy transform rejected value")
        return TransformResult.success(float(value) * 2)

    fixture.transforms.add(
        "heavy-double",
        heavy,
        placement=TransformPlacement.MANAGED_WORKER,
    )
    fixture.transforms.add(
        "inline-after",
        lambda value, _args: (
            inline_after.append(threading.get_ident()) or TransformResult.success(value)
        ),
    )
    source = fixture.object("source", {"value": 0.0})
    target = fixture.progress("target")
    binding = fixture.engine.add(
        BindingDeclaration(
            "heavy",
            "model:source.value",
            "widget:target.value",
            transform=("inline-before", "heavy-double", "inline-after"),
        )
    )
    assert fixture.engine.transform_executor is not None

    def drain_until(predicate: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            fixture.drain()
            time.sleep(0.001)
        fixture.drain()
        assert predicate()

    source.set_field("value", 21.0)
    drain_until(lambda: binding.counters.updates == 1)
    assert target.value == 42.0
    assert worker and worker[-1] != writer
    assert inline_before[-1] == writer
    assert inline_after[-1] == writer
    assert binding.counters.worker_submitted == 1
    assert binding.counters.worker_completed == 1
    assert binding.counters.worker_rejected == 0

    source.set_field("value", -1.0)
    drain_until(lambda: binding.counters.errors == 1)
    assert target.value == 42.0
    assert binding.errors[0].transform_name == "heavy-double"
    assert "transform.failure" in binding.errors[0].message
    assert binding.counters.worker_submitted == 2
    assert binding.counters.worker_completed == 2
    fixture.engine.close()


def test_failed_managed_binding_add_releases_subscription_scope_and_executor() -> None:
    fixture = Fixture()
    source = fixture.progress("source")
    fixture.progress("target")
    target_adapter = fixture.widgets.property("target", "value")
    assert target_adapter is not None
    fixture.transforms.add(
        "managed",
        lambda value, _args: TransformResult.success(value),
        placement=TransformPlacement.MANAGED_WORKER,
    )

    def fail_observe(_callback: Callable[[], None]) -> int:
        raise RuntimeError("target observer failed")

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

    with pytest.raises(RuntimeError, match="target observer failed"):
        fixture.engine.add(
            BindingDeclaration(
                "managed-failure",
                "widget:source.value",
                "widget:target.value",
                direction=BindingDirection.TWO_WAY,
                transform=("managed",),
            )
        )

    assert source.value_property.observer_count == observers_before
    assert fixture.engine.transform_executor is None
    assert fixture.engine.size == 0


def test_scope_rejection_rolls_back_new_managed_executor() -> None:
    fixture = Fixture()
    fixture.transforms.add(
        "managed",
        lambda value, _args: TransformResult.success(value),
        placement=TransformPlacement.MANAGED_WORKER,
    )
    fixture.object("source", {"value": 1})
    fixture.object("target", {"value": 0})
    fixture.application.root_scope.teardown()

    with pytest.raises(BindingError, match="application scope is torn down"):
        fixture.engine.add(
            BindingDeclaration(
                "scope-rejected",
                "model:source.value",
                "model:target.value",
                type="int",
                transform=("managed",),
            )
        )

    assert fixture.engine.transform_executor is None
    assert fixture.engine.size == 0


def test_binding_detach_attempts_every_model_unsubscribe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = Fixture()
    source = fixture.object("source", {"value": 1})
    target = fixture.object("target", {"value": 2})
    binding = fixture.engine.add(
        BindingDeclaration(
            "two-way",
            "model:source.value",
            "model:target.value",
            type="int",
            direction=BindingDirection.TWO_WAY,
        )
    )
    source_unsubscribe = source.unsubscribe
    target_unsubscribe = target.unsubscribe
    calls: list[str] = []

    def hostile_source(identifier: int) -> bool:
        calls.append("source")
        binding.detach()
        source_unsubscribe(identifier)
        raise RuntimeError("source unsubscribe failed")

    def record_target(identifier: int) -> bool:
        calls.append("target")
        return target_unsubscribe(identifier)

    monkeypatch.setattr(source, "unsubscribe", hostile_source)
    monkeypatch.setattr(target, "unsubscribe", record_target)

    with pytest.raises(RuntimeError, match="source unsubscribe failed"):
        binding.detach()

    assert calls == ["source", "target"]
    assert not binding.enabled
    assert binding._runtime_released
    assert binding._context == BindingContext()
    assert binding._services.scope is None
    assert binding.resolved.source_model is None
    assert binding.resolved.target_model is None
    binding.detach()
    assert calls == ["source", "target"]
    fixture.engine.close()


def test_engine_close_completes_bindings_scopes_and_executor_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = Fixture()
    fixture.transforms.add(
        "managed",
        lambda value, _args: TransformResult.success(value),
        placement=TransformPlacement.MANAGED_WORKER,
    )
    fixture.object("source", {"value": 1})
    target = fixture.object("target", {"alpha": 0, "beta": 0})
    alpha = fixture.engine.add(
        BindingDeclaration(
            "alpha",
            "model:source.value",
            "model:target.alpha",
            type="int",
            transform=("managed",),
        )
    )
    fixture.engine.add(
        BindingDeclaration(
            "beta",
            "model:source.value",
            "model:target.beta",
            type="int",
            transform=("managed",),
        )
    )
    alpha_detach = alpha.detach
    alpha_scope = fixture.engine._scopes["alpha"]
    beta_scope = fixture.engine._scopes["beta"]
    beta_teardown = beta_scope.teardown
    executor = fixture.engine.transform_executor
    assert executor is not None
    shutdown = executor.shutdown
    alpha_calls = 0
    calls: list[str] = []

    def hostile_alpha() -> None:
        nonlocal alpha_calls
        alpha_calls += 1
        alpha_detach()
        if alpha_calls == 1:
            calls.append("alpha")
            raise RuntimeError("alpha detach failed")

    def hostile_beta_scope(grace_deadline_ms: int = -1) -> None:
        calls.append("beta-scope")
        beta_teardown(grace_deadline_ms)
        raise ValueError("beta scope failed")

    def hostile_executor(*, cancel: bool = False) -> None:
        calls.append("executor")
        shutdown(cancel=cancel)
        raise OSError("executor shutdown failed")

    monkeypatch.setattr(alpha, "detach", hostile_alpha)
    monkeypatch.setattr(beta_scope, "teardown", hostile_beta_scope)
    monkeypatch.setattr(executor, "shutdown", hostile_executor)

    with pytest.raises(BaseExceptionGroup) as caught:
        fixture.engine.close()

    assert [str(error) for error in caught.value.exceptions] == [
        "alpha detach failed",
        "beta scope failed",
        "executor shutdown failed",
    ]
    assert calls == ["alpha", "beta-scope", "executor"]
    assert fixture.engine.closed
    assert fixture.engine.size == 0
    assert alpha_scope.torn_down
    assert beta_scope.torn_down
    assert not executor.submit(lambda: None)
    fixture.object("late", {"value": 4})
    fixture.drain()
    assert target.to_json() == {"alpha": 0, "beta": 0}

    fixture.engine.close()
    assert calls == ["alpha", "beta-scope", "executor"]


def test_engine_close_releases_application_context_transforms_and_callbacks() -> None:
    class CallbackOwner:
        def transform(self, value: Any, _args: Mapping[str, Any]) -> TransformResult:
            return TransformResult.success(value)

        def observe(self, _record: Any) -> None:
            return None

    application = Application("released-binding-engine", VirtualClock())
    models = ModelRegistry(application)
    widgets = WidgetBindingRegistry()
    transforms = TransformRegistry.with_builtins()
    owner = CallbackOwner()
    transforms.add("owned-transform", owner.transform)
    engine = BindingEngine(
        application,
        BindingContext(models=models, widgets=widgets),
        transforms,
    )
    engine.set_error_sink(owner.observe)
    engine.set_error_boundary(owner.observe)

    application_ref = weakref.ref(application)
    models_ref = weakref.ref(models)
    widgets_ref = weakref.ref(widgets)
    transforms_ref = weakref.ref(transforms)
    owner_ref = weakref.ref(owner)
    engine.close()

    assert engine.closed
    assert engine._application is None
    assert engine._context is None
    assert engine._transforms is None
    assert engine.transform_executor is None
    assert engine._error_sink is None
    assert engine._error_boundary is None
    with pytest.raises(BindingError, match="application after close"):
        _ = engine.application
    with pytest.raises(BindingError, match="validate after close"):
        engine.validate(
            BindingDeclaration("late", "model:source.value", "model:target.value")
        )
    with pytest.raises(BindingError, match="error sink after close"):
        engine.set_error_sink(owner.observe)
    with pytest.raises(BindingError, match="error boundary after close"):
        engine.set_error_boundary(owner.observe)
    engine.set_error_sink(None)
    engine.set_error_boundary(None)
    engine.close()

    del application
    del models
    del widgets
    del transforms
    del owner
    gc.collect()
    assert application_ref() is None
    assert models_ref() is None
    assert widgets_ref() is None
    assert transforms_ref() is None
    assert owner_ref() is None


def test_managed_transform_preserves_every_sample_order() -> None:
    fixture = Fixture()
    entered = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def ordered(value: Any, _args: Mapping[str, Any]) -> TransformResult:
        selected = int(value)
        calls.append(selected)
        if selected == 1:
            entered.set()
            release.wait(5)
        return TransformResult.success(selected)

    fixture.transforms.add(
        "ordered-heavy",
        ordered,
        placement=TransformPlacement.MANAGED_WORKER,
    )
    source = fixture.object("source", {"value": 0})
    target = fixture.object("target", {"value": 0})
    binding = fixture.engine.add(
        BindingDeclaration(
            "ordered",
            "model:source.value",
            "model:target.value",
            type="int",
            transform=("ordered-heavy",),
            update_mode=UpdateMode.EVERY_SAMPLE,
        )
    )
    try:
        source.set_field("value", 1)
        fixture.drain()
        assert entered.wait(5)
        source.set_field("value", 2)
        fixture.drain()
        source.set_field("value", 3)
        fixture.drain()
        assert binding.counters.worker_submitted == 1
        assert target.value_at("value") == 0
        release.set()

        deadline = time.monotonic() + 5
        while binding.counters.updates != 3 and time.monotonic() < deadline:
            fixture.drain()
            time.sleep(0.001)
        fixture.drain()
        assert binding.counters.updates == 3
        assert binding.counters.worker_completed == 3
        assert calls == [1, 2, 3]
        assert target.value_at("value") == 3
    finally:
        release.set()
        fixture.engine.close()


def test_removing_binding_discards_in_flight_worker_completion() -> None:
    fixture = Fixture()
    entered = threading.Event()
    release = threading.Event()

    def blocked(value: Any, _args: Mapping[str, Any]) -> TransformResult:
        entered.set()
        release.wait(5)
        return TransformResult.success(value)

    fixture.transforms.add(
        "blocked-heavy",
        blocked,
        placement=TransformPlacement.MANAGED_WORKER,
    )
    source = fixture.object("source", {"value": 0})
    target = fixture.object("target", {"value": 0})
    fixture.engine.add(
        BindingDeclaration(
            "blocked",
            "model:source.value",
            "model:target.value",
            type="int",
            transform=("blocked-heavy",),
        )
    )
    try:
        source.set_field("value", 9)
        fixture.drain()
        assert entered.wait(5)
        assert fixture.engine.remove("blocked")
        release.set()
        executor = fixture.engine.transform_executor
        assert executor is not None
        deadline = time.monotonic() + 5
        while executor.active and time.monotonic() < deadline:
            time.sleep(0.001)
        fixture.drain()
        assert executor.active == 0
        assert target.value_at("value") == 0
    finally:
        release.set()
        fixture.engine.close()


def test_cross_binding_cycle_rejects_candidate_with_dependency_path() -> None:
    fixture = Fixture()
    fixture.object("left", {"value": 1})
    fixture.object("right", {"value": 2})
    fixture.engine.add(
        BindingDeclaration(
            "left-right",
            "model:left.value",
            "model:right.value",
            type="int",
        )
    )

    closing = BindingDeclaration(
        "right-left",
        "model:right.value",
        "model:left.value",
        type="int",
    )
    with pytest.raises(BindingError, match="binding.cycle"):
        fixture.engine.validate(closing)
    with pytest.raises(BindingError) as failure:
        fixture.engine.add(closing)

    message = str(failure.value)
    assert "binding.cycle" in message
    assert "model:left.value" in message
    assert "model:right.value" in message
    assert fixture.engine.binding_ids == ("left-right",)
    assert fixture.application.root_scope.child_count == 1


def test_cycle_graph_uses_resolved_dotted_ids_not_raw_prefixes() -> None:
    fixture = Fixture()
    fixture.object("left.side", {"value": 1})
    fixture.object("right.side", {"value": 2})
    fixture.engine.add(
        BindingDeclaration(
            "forward",
            "model:left.side.value",
            "model:right.side.value",
            type="int",
        )
    )
    with pytest.raises(BindingError, match=r"model:left\.side\.value"):
        fixture.engine.add(
            BindingDeclaration(
                "back",
                "model:right.side.value",
                "model:left.side.value",
                type="int",
            )
        )


def test_reverse_only_edges_do_not_invent_a_forward_cycle() -> None:
    fixture = Fixture()
    fixture.object("left", {"value": 1})
    fixture.object("right", {"value": 2})
    fixture.engine.add(
        BindingDeclaration(
            "reverse",
            "model:left.value",
            "model:right.value",
            type="int",
            direction=BindingDirection.ONE_WAY_TO_SOURCE,
        )
    )
    fixture.engine.add(
        BindingDeclaration(
            "parallel",
            "model:right.value",
            "model:left.value",
            type="int",
        )
    )

    assert fixture.engine.binding_ids == ("parallel", "reverse")


def test_single_two_way_flow_is_legal_but_one_way_self_flow_is_not() -> None:
    fixture = Fixture()
    source = fixture.object("source", {"value": 1.0})
    gauge = fixture.progress("gauge")
    binding = fixture.engine.add(
        BindingDeclaration(
            "sync",
            "model:source.value",
            "widget:gauge.value",
            direction=BindingDirection.TWO_WAY,
        )
    )

    gauge.set_value(12.0)
    fixture.drain()
    assert source.value_at("value") == 12.0
    assert binding.counters.errors == 0

    with pytest.raises(BindingError, match="binding.cycle"):
        fixture.engine.add(
            BindingDeclaration(
                "self",
                "model:source.value",
                "model:source.value",
                type="float",
            )
        )


def test_cycle_detection_treats_parent_and_child_paths_as_dependencies() -> None:
    fixture = Fixture()
    fixture.object("state", {"value": 1})

    with pytest.raises(BindingError, match=r"model:state(?: | ->)"):
        fixture.engine.add(
            BindingDeclaration(
                "overlap",
                "model:state",
                "model:state.snapshot",
                type="object",
            )
        )
    assert fixture.engine.size == 0


def test_provider_reverse_lookup_is_transitive_sorted_and_ignores_disabled() -> None:
    fixture = Fixture()
    fixture.providers.add(StaticProvider(ProviderConfig("z-feed"), 1))
    fixture.providers.add(StaticProvider(ProviderConfig("a-feed"), 2))
    fixture.providers.add(StaticProvider(ProviderConfig("unused"), 3))
    fixture.object("state", {"value": 0, "other": 0})
    fixture.progress("gauge")
    first = fixture.engine.add(
        BindingDeclaration(
            "z-source", "provider:z-feed", "model:state.value", type="int"
        )
    )
    fixture.engine.add(
        BindingDeclaration(
            "a-source", "provider:a-feed", "model:state.value", type="int"
        )
    )
    fixture.engine.add(
        BindingDeclaration("target", "model:state.value", "widget:gauge.value")
    )
    fixture.engine.add(
        BindingDeclaration("other", "provider:unused", "model:state.other", type="int")
    )

    assert fixture.engine.provider_ids_bound_to_widget("gauge") == (
        "a-feed",
        "z-feed",
    )
    assert fixture.engine.provider_ids_bound_to_widget("missing") == ()
    first.detach()
    assert fixture.engine.provider_ids_bound_to_widget("gauge") == ("a-feed",)


def test_remove_and_close_teardown_bindings_idempotently() -> None:
    fixture = Fixture()
    source = fixture.object("source", {"value": 1})
    target = fixture.object("target", {"value": 0})
    binding = fixture.engine.add(
        BindingDeclaration(
            "copy", "model:source.value", "model:target.value", type="int"
        )
    )

    assert fixture.engine.remove("copy")
    assert not binding.enabled
    assert not fixture.engine.remove("copy")
    source.set_field("value", 5)
    fixture.drain()
    assert target.value_at("value") == 0
    assert fixture.application.root_scope.child_count == 1
    assert fixture.engine.size == 0

    fixture.engine.close()
    fixture.engine.close()
    with pytest.raises(BindingError, match="add after close"):
        fixture.engine.add(
            BindingDeclaration(
                "late", "model:source.value", "model:target.value", type="int"
            )
        )


def test_application_scope_teardown_detaches_graph_before_engine_close() -> None:
    fixture = Fixture()
    fixture.object("source", {"value": 1})
    fixture.object("target", {"value": 0})
    binding = fixture.engine.add(
        BindingDeclaration(
            "copy", "model:source.value", "model:target.value", type="int"
        )
    )

    fixture.application.root_scope.teardown()
    assert not binding.enabled
    fixture.engine.close()
    assert fixture.engine.binding_ids == ()


def test_default_and_custom_fail_application_boundaries_are_explicit() -> None:
    default = Fixture()
    source = default.object("source", {"value": 1.0})
    default.progress("gauge")
    default.engine.add(
        BindingDeclaration(
            "fatal",
            "model:source.value",
            "widget:gauge.value",
            on_error=ErrorPolicy.FAIL_APPLICATION,
        )
    )
    source.set_field("value", "invalid")
    default.drain()
    assert default.application.state is AppState.FAILED

    custom = Fixture()
    custom_source = custom.object("source", {"value": 1.0})
    custom.progress("gauge")
    records: list[object] = []
    custom.engine.set_error_boundary(records.append)
    custom.engine.add(
        BindingDeclaration(
            "fatal",
            "model:source.value",
            "widget:gauge.value",
            on_error=ErrorPolicy.FAIL_APPLICATION,
        )
    )
    custom_source.set_field("value", "invalid")
    custom.drain()
    assert custom.application.state is AppState.CREATED
    assert len(records) == 1


@pytest.mark.parametrize("invalid_id", [".", ".."])
def test_invalid_address_segments_fail_before_scope_or_subscription(
    invalid_id: str,
) -> None:
    fixture = Fixture()
    fixture.object("source", {"value": 1})
    fixture.object("target", {"value": 0})
    declaration = BindingDeclaration(
        invalid_id,
        "model:source.value",
        "model:target.value",
        type="int",
    )
    with pytest.raises(BindingError, match="address segment|valid Unicode"):
        fixture.engine.validate(declaration)
    with pytest.raises(BindingError, match="address segment|valid Unicode"):
        fixture.engine.add(declaration)
    assert fixture.application.root_scope.child_count == 0
    assert fixture.engine.size == 0


def test_invalid_unicode_binding_id_fails_at_value_construction() -> None:
    with pytest.raises(ArgumentError) as failure:
        BindingDeclaration(
            "\ud800",
            "model:source.value",
            "model:target.value",
            type="int",
        )
    assert failure.value.context == {
        "parameter": "id",
        "source": "avui.data.BindingDeclaration",
    }
