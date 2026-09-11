"""Deterministic example result records for the framework contract.

The two examples (one passing run, one failing run with first-difference
evidence) are the committed reference for the closed
``avui.acceptance-result/v1`` shape. They are rebuilt by this module with
fixed inputs, so a self-test can compare the committed bytes against a fresh
run byte for byte; nothing here reads the wall clock or the local host.
"""

from __future__ import annotations

from typing import Any

from .environment import build_environment
from .registry import ScenarioDefinition, ScenarioRegistry, Step
from .runner import run_scenario

EXAMPLE_COMMIT = "367d75c"
EXAMPLE_MILESTONE = "M6"


def example_environment() -> dict[str, Any]:
    """The fixed, complete environment record used by both examples."""

    return build_environment(
        hardware_class="reference-workstation",
        cpu="x86_64",
        cores=8,
        memory_mib=32768,
        os_name="Linux",
        os_version="6.1.0",
        os_kernel="#1 SMP PREEMPT_DYNAMIC",
        terminal_profile="TP-HEADLESS-80x24",
        terminal_multiplexer=None,
        terminal_term=None,
        language="python",
        implementation_version="3.11.0",
        build_configuration="local",
        compiler=None,
        dependencies=[{"name": "avui", "version": "0.0.0"}],
        artifact_max_files=64,
        artifact_max_bytes=1_048_576,
        step_timeout_ms=10_000,
    )


def example_pass_record() -> dict[str, Any]:
    """Build the canonical passing example record."""

    def step(context: Any) -> None:
        context.assert_equal(
            "expected-observable",
            {"kind": "display-list", "cells": 42},
            {"kind": "display-list", "cells": 42},
        )

    registry = ScenarioRegistry()
    registry.register(
        ScenarioDefinition(
            id="AC-LOCAL-EXAMPLE-PASS",
            title="Canonical passing example for the framework contract",
            family="framework-demo",
            requirements=("AVUI-TEST-029", "AVUI-TEST-032", "AVUI-TEST-033"),
            profile="TP-HEADLESS-80x24",
            capabilities=("virtual-time",),
            steps=(Step(id="observe", run=step),),
        )
    )
    return run_scenario(
        registry,
        "AC-LOCAL-EXAMPLE-PASS",
        environment=example_environment(),
        current_milestone=EXAMPLE_MILESTONE,
        supported_capabilities=("headless", "virtual-time"),
        commit=EXAMPLE_COMMIT,
    )


def example_fail_record() -> dict[str, Any]:
    """Build the canonical failing example record with first difference."""

    def step(context: Any) -> None:
        context.assert_equal(
            "expected-observable",
            {"kind": "display-list", "cells": 42},
            {"kind": "display-list", "cells": 41},
        )

    registry = ScenarioRegistry()
    registry.register(
        ScenarioDefinition(
            id="AC-LOCAL-EXAMPLE-FAIL",
            title="Canonical failing example with first-difference evidence",
            family="framework-demo",
            requirements=("AVUI-TEST-032",),
            profile="TP-HEADLESS-80x24",
            capabilities=("virtual-time",),
            steps=(Step(id="observe", run=step),),
        )
    )
    return run_scenario(
        registry,
        "AC-LOCAL-EXAMPLE-FAIL",
        environment=example_environment(),
        current_milestone=EXAMPLE_MILESTONE,
        supported_capabilities=("headless", "virtual-time"),
        commit=EXAMPLE_COMMIT,
    )


__all__ = [
    "EXAMPLE_COMMIT",
    "EXAMPLE_MILESTONE",
    "example_environment",
    "example_fail_record",
    "example_pass_record",
]
