"""Focused tests for application-scoped plugin lifecycle hooks (AVUI-PLG-011).

The hooks and failure semantics are those of spec file 13 Table 14.12; the
coordinator consumes the unified plugin registry (P2) for plugin metadata.
"""

from __future__ import annotations


import pytest

from avui.errors import PluginError, is_process_fatal
from avui.plugins import (
    ApiStability,
    EntryOrigin,
    EntryStatus,
    FactoryStatus,
    PluginStatus,
    RegistryEntry,
    TrustIsolation,
    UnifiedPluginRegistry,
)
from avui.plugins.lifecycle import (
    HOOK_NAMES,
    HookTarget,
    LifecycleCoordinator,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _entry(
    name: str,
    *,
    kind: str = "dev-tools",
    priority: int = 0,
) -> RegistryEntry:
    return RegistryEntry(
        kind=kind,
        name=name,
        version="1.0.0",
        framework=">=0.0.0",
        capabilities=(),
        origin=EntryOrigin(package="avui-core", publisher="AVUI core team", path="/x"),
        config_schema="avui:empty",
        factory_status=FactoryStatus.INERT,
        api_stability=ApiStability.STABLE,
        trust_isolation=TrustIsolation.IN_PROCESS_TRUSTED,
        priority=priority,
        summary="test entry",
        status=EntryStatus.ACTIVE,
        factory=None,
    )


def _registry(*names: str) -> UnifiedPluginRegistry:
    registry = UnifiedPluginRegistry()
    for index, name in enumerate(names):
        registry.register(_entry(name, priority=index * 10))
    return registry


def test_hook_name_set_is_the_six_table_14_12_hooks() -> None:
    assert HOOK_NAMES == (
        "on_register",
        "on_validate",
        "on_compat_check",
        "on_app_start",
        "on_reload",
        "on_app_stop",
    )


def test_hooks_run_in_priority_name_order() -> None:
    calls: list[str] = []
    targets = [
        HookTarget("b", {"on_app_start": lambda: calls.append("b")}, priority=5),
        HookTarget("a", {"on_app_start": lambda: calls.append("a")}, priority=5),
        HookTarget("c", {"on_app_start": lambda: calls.append("c")}, priority=1),
    ]
    report = LifecycleCoordinator().run("on_app_start", targets)
    assert calls == ["c", "a", "b"]
    assert report.ok
    assert [item.plugin for item in report.outcomes if item.status == "invoked"] == [
        "c",
        "a",
        "b",
    ]


def test_on_register_failure_rejects_registration() -> None:
    def broken() -> None:
        raise ValueError("hostile plugin text")

    targets = [HookTarget("plugin", {"on_register": broken})]
    with pytest.raises(PluginError) as excinfo:
        LifecycleCoordinator().run("on_register", targets)
    assert excinfo.value.code == "capability.plugin_hook_failed"
    assert excinfo.value.context["plugin"] == "plugin"
    assert excinfo.value.context["hook"] == "on_register"
    # The original is wrapped, never replaced (PLG-024).
    assert isinstance(excinfo.value.__cause__, ValueError)
    # Arbitrary exception text is not retained.
    assert "hostile plugin text" not in str(excinfo.value)


def test_on_validate_failure_accumulates_without_aborting() -> None:
    def bad() -> None:
        raise ValueError("nope")

    targets = [
        HookTarget("a", {"on_validate": bad}),
        HookTarget("b", {"on_validate": lambda: None}),
    ]
    report = LifecycleCoordinator().run("on_validate", targets)
    assert not report.ok
    assert report.failed == 1
    statuses = {item.plugin: item.status for item in report.outcomes}
    assert statuses == {"a": "failed", "b": "invoked"}


def test_on_compat_check_failure_refuses_that_plugin_only() -> None:
    targets = [
        HookTarget("bad", {"on_compat_check": lambda: (_ for _ in ()).throw(ValueError())}),
        HookTarget("good", {"on_compat_check": lambda: None}),
    ]
    report = LifecycleCoordinator().run("on_compat_check", targets)
    assert report.failed == 1
    assert {item.plugin for item in report.outcomes if item.status == "invoked"} == {
        "good"
    }


def test_on_app_start_failure_disables_the_plugin_and_continues() -> None:
    calls: list[str] = []

    def broken() -> None:
        raise RuntimeError("start failed")

    targets = [
        HookTarget("bad", {"on_app_start": broken}, priority=0),
        HookTarget(
            "good", {"on_app_start": lambda: calls.append("good")}, priority=1
        ),
    ]
    coordinator = LifecycleCoordinator()
    report = coordinator.run("on_app_start", targets)
    assert report.failed == 1
    assert calls == ["good"]  # the application continues without the plugin
    assert coordinator.started_plugins == ("good",)
    # A second start pass re-runs the failed plugin's start (retry) but does
    # not re-start the already-started plugin.
    coordinator.run("on_app_start", targets)
    assert calls == ["good"]
    assert coordinator.started_plugins == ("good",)


def test_required_plugin_start_failure_rolls_back_in_reverse_order() -> None:
    events: list[str] = []
    targets = [
        HookTarget(
            "first",
            {
                "on_app_start": lambda: events.append("start:first"),
                "on_app_stop": lambda: events.append("stop:first"),
            },
            priority=0,
        ),
        HookTarget(
            "second",
            {
                "on_app_start": lambda: events.append("start:second"),
                "on_app_stop": lambda: events.append("stop:second"),
            },
            priority=1,
        ),
        HookTarget(
            "required",
            {"on_app_start": lambda: (_ for _ in ()).throw(RuntimeError("x"))},
            priority=2,
            required=True,
        ),
    ]
    with pytest.raises(PluginError) as excinfo:
        LifecycleCoordinator().run("on_app_start", targets)
    assert excinfo.value.code == "capability.plugin_start_rolled_back"
    assert events == [
        "start:first",
        "start:second",
        "stop:second",
        "stop:first",
    ]
    rollback = excinfo.value.context["rollback"]
    assert [item["plugin"] for item in rollback] == ["second", "first"]


def test_on_reload_failure_retains_prior_state_and_continues() -> None:
    targets = [
        HookTarget("bad", {"on_reload": lambda: (_ for _ in ()).throw(ValueError())}),
        HookTarget("good", {"on_reload": lambda: None}),
    ]
    report = LifecycleCoordinator().run("on_reload", targets)
    assert report.failed == 1
    assert {item.plugin for item in report.outcomes if item.status == "invoked"} == {
        "good"
    }


def test_on_app_stop_runs_in_reverse_start_order_and_contains_failures() -> None:
    events: list[str] = []

    def broken() -> None:
        raise RuntimeError("stop failed")

    coordinator = LifecycleCoordinator()
    targets = [
        HookTarget(
            "a",
            {"on_app_start": lambda: None, "on_app_stop": lambda: events.append("a")},
            priority=0,
        ),
        HookTarget(
            "b",
            {"on_app_start": lambda: None, "on_app_stop": broken},
            priority=1,
        ),
    ]
    coordinator.run("on_app_start", targets)
    report = coordinator.run("on_app_stop", targets)
    assert events == ["a"]  # newest-first: b (broken) ran first, then a
    assert report.failed == 1  # logged; shutdown continues
    assert coordinator.started_plugins == ()


def test_cancellation_skips_remaining_hooks_with_accounting() -> None:
    state = {"cancelled": False}
    calls: list[str] = []
    targets = [
        HookTarget("a", {"on_app_start": lambda: calls.append("a")}, priority=0),
        HookTarget("b", {"on_app_start": lambda: calls.append("b")}, priority=1),
        HookTarget("c", {"on_app_start": lambda: calls.append("c")}, priority=2),
    ]

    def cancel_probe() -> bool:
        return state["cancelled"]

    def mark_cancelled() -> None:
        state["cancelled"] = True

    targets[1].hooks["on_app_start"] = mark_cancelled
    report = LifecycleCoordinator().run(
        "on_app_start", targets, cancel_requested=cancel_probe
    )
    assert calls == ["a"]
    assert report.skipped == 1
    assert {item.plugin: item.status for item in report.outcomes} == {
        "a": "invoked",
        "b": "invoked",
        "c": "skipped",
    }


def test_hook_timeout_is_isolated_and_accounted() -> None:
    clock = FakeClock()

    def slow() -> None:
        clock.advance(100.0)

    targets = [HookTarget("slow", {"on_app_start": slow})]
    report = LifecycleCoordinator(clock=clock, hook_timeout_s=1.0).run(
        "on_app_start", targets
    )
    assert report.failed == 1
    outcome = report.outcomes[0]
    assert outcome.status == "timeout"
    assert outcome.error_code == "capability.plugin_hook_timeout"


def test_process_fatal_exceptions_propagate_untouched() -> None:
    class Catastrophe(BaseException):
        pass

    assert is_process_fatal(Catastrophe())

    def fatal() -> None:
        raise Catastrophe("process fatal")

    targets = [HookTarget("doomed", {"on_app_start": fatal})]
    with pytest.raises(Catastrophe):
        LifecycleCoordinator().run("on_app_start", targets)


def test_targets_from_registry_skips_disabled_and_quarantined() -> None:
    registry = _registry("dev-tool:alpha", "dev-tool:beta", "dev-tool:gamma")
    registry.set_status("dev-tool:beta", PluginStatus.DISABLED)
    registry.set_status("dev-tool:gamma", PluginStatus.QUARANTINED)
    hooks = {
        "dev-tool:alpha": {"on_app_start": lambda: None},
        "dev-tool:beta": {"on_app_start": lambda: None},
        "dev-tool:gamma": {"on_app_start": lambda: None},
    }
    coordinator = LifecycleCoordinator()
    targets = coordinator.targets_from_registry(registry, hooks)
    assert [target.name for target in targets] == ["dev-tool:alpha"]


def test_targets_from_registry_priorities_come_from_entries() -> None:
    registry = _registry("dev-tool:low", "dev-tool:high")
    # _registry assigns ascending priorities: low=0, high=10.
    hooks = {
        "dev-tool:low": {"on_app_start": lambda: None},
        "dev-tool:high": {"on_app_start": lambda: None},
    }
    targets = LifecycleCoordinator().targets_from_registry(registry, hooks)
    assert [target.priority for target in targets] == [0, 10]


def test_hook_target_validation() -> None:
    with pytest.raises(PluginError):
        HookTarget("", {})
    with pytest.raises(PluginError):
        HookTarget("p", {"unknown_hook": lambda: None})
    with pytest.raises(PluginError):
        HookTarget("p", {"on_app_start": "not-callable"})


def test_coordinator_is_application_scoped_not_ambient() -> None:
    import avui.plugins.lifecycle as module

    ambient = [
        name
        for name in dir(module)
        if isinstance(getattr(module, name), LifecycleCoordinator)
    ]
    assert ambient == []
