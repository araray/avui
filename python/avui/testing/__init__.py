"""Stable test support for deterministic AVUI applications."""

from avui.backend.headless import (
    HeadlessBackend,
    HeadlessConfig,
    TrailingSpacePolicy,
)
from avui.data.providers import TestProvider, TestStep, TestStepKind
from avui.runtime.clock import VirtualClock
from avui.runtime.event import Event

from .golden import assert_display_list, assert_frame_sequence, assert_plain_text
from .harness import HeadlessHarness
from .vt_screen import VtScreen

__all__ = [
    "Event",
    "HeadlessBackend",
    "HeadlessConfig",
    "HeadlessHarness",
    "TestProvider",
    "TestStep",
    "TestStepKind",
    "TrailingSpacePolicy",
    "VirtualClock",
    "VtScreen",
    "assert_display_list",
    "assert_frame_sequence",
    "assert_plain_text",
]
