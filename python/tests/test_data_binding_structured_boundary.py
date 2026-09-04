"""Structured-error boundary tests for the P1 binding/model modules.

Every bare ``TypeError``/``ValueError`` at the binding/model public boundary
was converted to :class:`avui.ArgumentError`, which subclasses both built-ins
so existing ``except TypeError``/``except ValueError`` compatibility is
preserved (AVUI-PY-007). These tests pin the structured context, the
catch compatibility, and the unchanged lifecycle/atomicity behavior.
"""

from __future__ import annotations

import pytest

from avui import ArgumentError
from avui.data import (
    Binding,
    BindingContext,
    BindingDeclaration,
    BindingEngine,
    BindingError,
    BindingServices,
    CompiledTransform,
    ModelRegistry,
    ProviderManager,
    ProviderState,
    Sample,
    TransformRegistry,
    WidgetBindingRegistry,
    evaluate_freshness,
    evaluate_provider_freshness,
    presentation_for_evaluation,
    resolve_binding,
)
from avui.runtime import Application, RuntimeQueue, ScopeKind, VirtualClock


class EngineFixture:
    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application("boundary", self.clock)
        self.providers = ProviderManager(self.application)
        self.models = ModelRegistry(self.application)
        self.widgets = WidgetBindingRegistry()
        self.context = BindingContext(self.providers, self.models, self.widgets)


def _assert_argument(
    expectation: pytest.ExceptionInfo[ArgumentError],
    parameter: str,
    source: str,
    *,
    builtins: tuple[type[BaseException], ...] = (TypeError,),
) -> None:
    failure = expectation.value
    assert failure.code == "validation.failed"
    assert failure.context["parameter"] == parameter
    assert failure.context["source"] == source
    assert failure.retry_safe is True
    assert isinstance(failure, builtins)


def test_binding_engine_constructor_rejects_untyped_services() -> None:
    fixture = EngineFixture()
    with pytest.raises(ArgumentError) as failure:
        BindingEngine(object(), fixture.context)  # type: ignore[arg-type]
    _assert_argument(failure, "application", "avui.data.BindingEngine")

    with pytest.raises(ArgumentError) as failure:
        BindingEngine(fixture.application, object())  # type: ignore[arg-type]
    _assert_argument(failure, "context", "avui.data.BindingEngine")

    with pytest.raises(ArgumentError) as failure:
        BindingEngine(fixture.application, fixture.context, transforms=object())  # type: ignore[arg-type]
    _assert_argument(failure, "transforms", "avui.data.BindingEngine")

    with pytest.raises(ArgumentError) as failure:
        BindingEngine(
            fixture.application,
            fixture.context,
            transform_executor=object(),
        )  # type: ignore[arg-type]
    _assert_argument(failure, "transform_executor", "avui.data.BindingEngine")


def test_binding_engine_identifiers_and_sinks_reject_wrong_types() -> None:
    fixture = EngineFixture()
    engine = BindingEngine(fixture.application, fixture.context)

    with pytest.raises(ArgumentError) as failure:
        engine.lookup(7)  # type: ignore[arg-type]
    _assert_argument(failure, "identifier", "avui.data.BindingEngine")

    with pytest.raises(ArgumentError) as failure:
        engine.remove(7)  # type: ignore[arg-type]
    _assert_argument(failure, "identifier", "avui.data.BindingEngine")

    with pytest.raises(ArgumentError) as failure:
        engine.provider_ids_bound_to_widget(7)  # type: ignore[arg-type]
    _assert_argument(failure, "widget_id", "avui.data.BindingEngine")

    with pytest.raises(ArgumentError) as failure:
        engine.set_error_sink(object())  # type: ignore[arg-type]
    _assert_argument(failure, "sink", "avui.data.BindingEngine")

    with pytest.raises(ArgumentError) as failure:
        engine.set_error_boundary(object())  # type: ignore[arg-type]
    _assert_argument(failure, "boundary", "avui.data.BindingEngine")


def test_binding_engine_rejects_untyped_declarations_atomically() -> None:
    fixture = EngineFixture()
    engine = BindingEngine(fixture.application, fixture.context)

    with pytest.raises(ArgumentError) as failure:
        engine.validate(object())  # type: ignore[arg-type]
    _assert_argument(failure, "declaration", "avui.data.BindingEngine")

    with pytest.raises(ArgumentError) as failure:
        engine.add(object())  # type: ignore[arg-type]
    _assert_argument(failure, "declaration", "avui.data.BindingEngine")

    assert engine.size == 0
    assert fixture.application.root_scope.child_count == 0


def test_binding_context_rejects_untyped_members() -> None:
    with pytest.raises(ArgumentError) as failure:
        BindingContext(providers=object())  # type: ignore[arg-type]
    _assert_argument(failure, "providers", "avui.data.BindingContext")

    with pytest.raises(ArgumentError) as failure:
        BindingContext(models=object())  # type: ignore[arg-type]
    _assert_argument(failure, "models", "avui.data.BindingContext")

    with pytest.raises(ArgumentError) as failure:
        BindingContext(widgets=object())  # type: ignore[arg-type]
    _assert_argument(failure, "widgets", "avui.data.BindingContext")


def test_compiled_transform_rejects_untyped_members() -> None:
    with pytest.raises(ArgumentError) as failure:
        CompiledTransform("x", registry=object())  # type: ignore[arg-type]
    _assert_argument(failure, "registry", "avui.data.CompiledTransform")

    with pytest.raises(ArgumentError) as failure:
        CompiledTransform("x", expression=object())  # type: ignore[arg-type]
    _assert_argument(failure, "expression", "avui.data.CompiledTransform")

    with pytest.raises(ArgumentError) as failure:
        CompiledTransform(
            "x",
            registry=TransformRegistry.with_builtins(),
            placement="inline",  # type: ignore[arg-type]
        )
    _assert_argument(failure, "placement", "avui.data.CompiledTransform")


def test_resolve_binding_rejects_untyped_arguments() -> None:
    declaration = BindingDeclaration("b", "model:x.value", "model:y.value")

    with pytest.raises(ArgumentError) as failure:
        resolve_binding(object(), BindingContext(), None)  # type: ignore[arg-type]
    _assert_argument(failure, "declaration", "avui.data.resolve_binding")

    with pytest.raises(ArgumentError) as failure:
        resolve_binding(declaration, object(), None)  # type: ignore[arg-type]
    _assert_argument(failure, "context", "avui.data.resolve_binding")

    with pytest.raises(ArgumentError) as failure:
        resolve_binding(
            declaration,
            BindingContext(),
            object(),  # type: ignore[arg-type]
        )
    _assert_argument(failure, "transforms", "avui.data.resolve_binding")


def test_binding_services_reject_untyped_members() -> None:
    clock = VirtualClock()
    with pytest.raises(ArgumentError) as failure:
        BindingServices(object(), clock)  # type: ignore[arg-type]
    _assert_argument(failure, "queue", "avui.data.BindingServices")

    class NegativeClock:
        now_ms = -1

    with pytest.raises(ArgumentError) as failure:
        BindingServices(RuntimeQueue(), NegativeClock())  # type: ignore[arg-type]
    _assert_argument(failure, "clock", "avui.data.BindingServices")

    with pytest.raises(ArgumentError) as failure:
        BindingServices(RuntimeQueue(), clock, scope=object())  # type: ignore[arg-type]
    _assert_argument(failure, "scope", "avui.data.BindingServices")

    with pytest.raises(ArgumentError) as failure:
        BindingServices(RuntimeQueue(), clock, scheduler=object())  # type: ignore[arg-type]
    _assert_argument(failure, "scheduler", "avui.data.BindingServices")

    with pytest.raises(ArgumentError) as failure:
        BindingServices(RuntimeQueue(), clock, transform_executor=object())  # type: ignore[arg-type]
    _assert_argument(failure, "transform_executor", "avui.data.BindingServices")


@pytest.mark.parametrize("timeout", [0, -30, 1.5, "30"])
def test_binding_services_transform_timeout_keeps_positive_integer_domain(
    timeout: object,
) -> None:
    with pytest.raises(ArgumentError) as failure:
        BindingServices(
            RuntimeQueue(),
            VirtualClock(),
            transform_timeout_ms=timeout,  # type: ignore[arg-type]
        )
    _assert_argument(
        failure,
        "transform_timeout_ms",
        "avui.data.BindingServices",
        builtins=(ValueError,),
    )


@pytest.mark.parametrize("name", ["error_sink", "error_boundary"])
def test_binding_services_reject_non_callable_callbacks(name: str) -> None:
    services = dict[str, object](
        queue=RuntimeQueue(),
        clock=VirtualClock(),
        transform_timeout_ms=30_000,
    )
    services[name] = object()
    with pytest.raises(ArgumentError) as failure:
        BindingServices(**services)  # type: ignore[arg-type]
    _assert_argument(failure, name, "avui.data.BindingServices")


def test_binding_runtime_rejects_untyped_services() -> None:
    with pytest.raises(ArgumentError) as failure:
        BindingServices(object(), VirtualClock())  # type: ignore[arg-type]
    _assert_argument(failure, "queue", "avui.data.BindingServices")

    declaration = BindingDeclaration("b", "model:x.value", "model:y.value")
    with pytest.raises(ArgumentError) as failure:
        Binding(declaration, BindingContext(), object(), None)  # type: ignore[arg-type]  # noqa: E501
    _assert_argument(failure, "services", "avui.data.Binding")


def test_freshness_rejects_untyped_state_sample_and_times() -> None:
    with pytest.raises(ArgumentError) as failure:
        evaluate_freshness(object(), False, 0, 0)  # type: ignore[arg-type]
    _assert_argument(failure, "state", "avui.data.evaluate_freshness")

    with pytest.raises(ArgumentError) as failure:
        evaluate_freshness(ProviderState.READY, 1, 0, 0)  # type: ignore[arg-type]
    _assert_argument(failure, "has_good_sample", "avui.data.evaluate_freshness")

    with pytest.raises(ArgumentError) as failure:
        evaluate_freshness(ProviderState.READY, False, -1, 0)
    _assert_argument(failure, "last_good", "avui.data.evaluate_freshness")

    with pytest.raises(ArgumentError) as failure:
        evaluate_freshness(ProviderState.READY, False, 0, -5)
    _assert_argument(failure, "now", "avui.data.evaluate_freshness")


def test_freshness_stale_windows_keep_positive_integer_domain() -> None:
    with pytest.raises(ArgumentError) as failure:
        evaluate_freshness(ProviderState.READY, False, 0, 0, binding_stale_after_ms=0)
    _assert_argument(
        failure,
        "binding stale_after",
        "avui.data.evaluate_freshness",
        builtins=(ValueError,),
    )

    with pytest.raises(ArgumentError) as failure:
        evaluate_freshness(
            ProviderState.READY,
            False,
            0,
            0,
            provider_stale_after_ms=1.5,  # type: ignore[arg-type]
        )
    _assert_argument(
        failure,
        "provider stale_after",
        "avui.data.evaluate_freshness",
        builtins=(ValueError,),
    )


def test_freshness_provider_and_presentation_expect_typed_inputs() -> None:
    with pytest.raises(ArgumentError) as failure:
        evaluate_provider_freshness(object(), 0)  # type: ignore[arg-type]
    _assert_argument(failure, "provider", "avui.data.evaluate_provider_freshness")

    with pytest.raises(ArgumentError) as failure:
        presentation_for_evaluation(object())  # type: ignore[arg-type]
    _assert_argument(failure, "evaluation", "avui.data.presentation_for_evaluation")


@pytest.mark.parametrize("payload", [None, 123, 1.5, ["{}"], {"a": 1}])
def test_sample_deserialize_rejects_non_text_payload(payload: object) -> None:
    with pytest.raises(ArgumentError) as failure:
        Sample.deserialize(payload)  # type: ignore[arg-type]
    _assert_argument(failure, "payload", "avui.data.Sample")


def test_sample_deserialize_still_accepts_bytes() -> None:
    sample = Sample(1, timestamp_ms=0, sequence=0, source_id="avui://app/a/provider/b")
    assert Sample.deserialize(sample.serialize()) == sample


def test_binding_engine_lifecycle_errors_stay_structured() -> None:
    fixture = EngineFixture()
    engine = BindingEngine(fixture.application, fixture.context)
    engine.close()

    with pytest.raises(BindingError, match="add after close"):
        engine.add(BindingDeclaration("late", "model:x.value", "model:y.value"))

    engine.set_error_sink(None)
    engine.set_error_boundary(None)
    with pytest.raises(BindingError, match="set error sink after close"):
        engine.set_error_sink(lambda record: None)
    with pytest.raises(BindingError, match="set error boundary after close"):
        engine.set_error_boundary(lambda record: None)


def test_binding_services_reject_torn_down_scope() -> None:
    fixture = EngineFixture()
    scope = fixture.application.root_scope.create_child(ScopeKind.BINDING, "late")
    scope.teardown()
    with pytest.raises(BindingError, match="already torn down") as failure:
        BindingServices(RuntimeQueue(), fixture.clock, scope)
    assert isinstance(failure.value, BindingError)
    assert failure.value.code == "runtime.binding_error"
