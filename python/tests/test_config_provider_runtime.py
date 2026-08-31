"""Declarative live provider-graph construction from stage-10 plans."""

from __future__ import annotations

from pathlib import Path

import pytest

from avui.config import (
    ConstructionPlan,
    ProviderConstructionError,
    build_app_construction_plan,
    instantiate_provider_graph,
    parse_app_source,
)
from avui.data import CombinedProvider, ProviderState, Sample
from avui.runtime import Application, VirtualClock


EXAMPLES = tuple(
    sorted((Path(__file__).parents[2] / "examples" / "declarative").glob("*.yaml"))
)


def plan_from(source: str, path: str = "provider-runtime-test.yaml") -> ConstructionPlan:
    parsed = parse_app_source(source, path)
    assert parsed.document is not None and not parsed.has_errors
    built = build_app_construction_plan(parsed.document)
    assert built.ok and built.plan is not None
    return built.plan


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda path: path.stem)
def test_constructs_every_checked_declarative_example_without_execution(
    path: Path,
) -> None:
    plan = plan_from(path.read_text(encoding="utf-8"), str(path))
    application = Application(plan.value["application"]["id"], VirtualClock())
    graph = instantiate_provider_graph(plan, application)

    assert graph.provider_order == tuple(plan.value["provider_order"])
    assert graph.manager.provider_ids == tuple(sorted(graph.provider_order))
    assert all(
        graph.manager.lookup(identifier).state is ProviderState.CREATED
        for identifier in graph.provider_order
        if graph.manager.lookup(identifier) is not None
    )

    graph.close()


def test_starts_combined_before_its_sources_and_fans_out_initial_samples() -> None:
    plan = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.providers, profile: core}
providers:
  first: {type: static, value: {value: 1}}
  second: {type: static, value: {value: 2}}
  joined:
    type: combined
    mode: push
    sync: latest-all
    sources: [provider:first, provider:second]
models: {}
views: {}
"""
    )
    application = Application("com.example.providers", VirtualClock())
    graph = instantiate_provider_graph(plan, application)
    received: list[Sample] = []
    graph.manager.subscribe("joined", received.append)

    graph.start()
    application.drain(4096)

    joined = graph.manager.lookup("joined")
    assert isinstance(joined, CombinedProvider)
    assert graph.started
    assert joined.state is ProviderState.READY
    assert [sample.value for sample in received] == [
        {"first": {"value": 1}, "second": {"value": 2}}
    ]

    graph.stop()
    assert not graph.started
    assert all(
        graph.manager.lookup(identifier).state is ProviderState.STOPPED
        for identifier in graph.provider_order
        if graph.manager.lookup(identifier) is not None
    )


def test_maps_common_runtime_policy_fields() -> None:
    plan = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.policy, profile: core}
providers:
  sample:
    type: static
    value: 1
    interval: 0.25
    interval_from: start
    initial_delay: 0.125
    timeout: 2.5
    jitter: 0
    retry: {max: 7, backoff: fixed, base: 0.2, cap: 1.5}
    stale_after: 3
    overlap: queue
    coalesce: none
models: {}
views: {}
"""
    )
    graph = instantiate_provider_graph(
        plan, Application("com.example.policy", VirtualClock())
    )
    provider = graph.manager.lookup("sample")
    assert provider is not None
    assert provider.config.interval_ms == 250
    assert provider.config.interval_from_start
    assert provider.config.initial_delay_ms == 125
    assert provider.config.timeout_ms == 2500
    assert provider.config.retry.max_failures == 7
    assert provider.config.retry.base_ms == 200
    assert provider.config.retry.cap_ms == 1500
    assert provider.config.stale_after_ms == 3000
    assert provider.config.coalesce.value == "none"


def test_rejects_unconsumed_fields_and_incomplete_provider_order() -> None:
    unexpected = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.invalid, profile: core}
providers: {sample: {type: static, value: 1}}
models: {}
views: {}
"""
    )
    unexpected.value["declarations"]["providers"]["sample"]["mystery"] = True
    with pytest.raises(ProviderConstructionError) as caught:
        instantiate_provider_graph(
            unexpected, Application("com.example.invalid", VirtualClock())
        )
    assert caught.value.provider_id == "sample"
    assert caught.value.object_path.endswith("/sample/mystery")

    incomplete = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.invalid, profile: core}
providers:
  first: {type: static, value: 1}
  second: {type: static, value: 2}
models: {}
views: {}
"""
    )
    incomplete.value["provider_order"] = ["first", "first"]
    with pytest.raises(ProviderConstructionError, match="duplicate provider order"):
        instantiate_provider_graph(
            incomplete, Application("com.example.invalid", VirtualClock())
        )
