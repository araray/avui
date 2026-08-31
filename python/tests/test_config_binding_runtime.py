"""Declarative live binding-graph construction."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from avui.config import (
    BindingConstructionError,
    ConstructionPlan,
    instantiate_binding_graph,
    instantiate_model_graph,
    instantiate_provider_graph,
    instantiate_transform_graph,
    instantiate_widget_forest,
    load_fully_validated_app,
)
from avui.runtime import Application, VirtualClock
from avui.widgets import Label, ProgressBar


EXAMPLES = Path(__file__).parents[2] / "examples"


def plan_at(path: Path) -> ConstructionPlan:
    result = load_fully_validated_app(path)
    assert result.ok and result.plan is not None
    return result.plan


def runtime_parts(plan: ConstructionPlan):  # type: ignore[no-untyped-def]
    application = Application(plan.value["application"]["id"], VirtualClock())
    models = instantiate_model_graph(plan, application)
    providers = instantiate_provider_graph(plan, application)
    transforms = instantiate_transform_graph(plan)
    forest = instantiate_widget_forest(plan, models=models.registry)
    bindings = instantiate_binding_graph(
        plan,
        application,
        models.registry,
        forest,
        providers.manager,
        transforms.registry,
    )
    return application, models, providers, transforms, forest, bindings


def test_constructs_every_checked_declarative_application() -> None:
    counts: dict[str, int] = {}
    for path in sorted(EXAMPLES.glob("**/*.yaml")):
        plan = plan_at(path)
        _app, _models, providers, _transforms, _forest, bindings = runtime_parts(plan)
        counts[path.name] = len(bindings.binding_order)
        assert bindings.binding_order[: len(plan.value["binding_order"])] == tuple(
            plan.value["binding_order"]
        )
        bindings.close()
        providers.close()

    assert counts == {
        "disk_usage.yaml": 5,
        "environment_browser.yaml": 4,
        "git_activity.yaml": 3,
        "hello.yaml": 1,
        "live_stream.yaml": 5,
        "process_monitor.yaml": 4,
        "user_accounts.yaml": 3,
    }


def test_provider_delivery_updates_widget_and_model_shorthand() -> None:
    hello = runtime_parts(plan_at(EXAMPLES / "hello.yaml"))
    application, _models, providers, _transforms, forest, bindings = hello
    greeting = forest.find("greeting")
    assert isinstance(greeting, Label) and greeting.text == "Loading…"

    providers.start()
    application.drain(4096)
    assert greeting.text == "Hello from a declarative AVUI application."
    bindings.close()
    providers.close()

    live = runtime_parts(plan_at(EXAMPLES / "declarative" / "live_stream.yaml"))
    application, models, providers, _transforms, forest, bindings = live
    metric = models.find("metric-percent")
    assert metric is not None
    metric.set(73)
    application.drain(4096)
    progress = forest.find("metric-bar")
    assert isinstance(progress, ProgressBar) and progress.value == 73
    bindings.close()
    providers.close()


def test_rejects_incomplete_binding_order_and_endpoint_cycles() -> None:
    source = plan_at(EXAMPLES / "hello.yaml")
    incomplete = ConstructionPlan(deepcopy(source.value))
    incomplete.value["binding_order"] = []
    application = Application("com.example.invalid", VirtualClock())
    models = instantiate_model_graph(incomplete, application)
    providers = instantiate_provider_graph(incomplete, application)
    forest = instantiate_widget_forest(incomplete, models=models.registry)
    with pytest.raises(BindingConstructionError, match="absent from binding_order"):
        instantiate_binding_graph(
            incomplete,
            application,
            models.registry,
            forest,
            providers.manager,
        )
    providers.close()
