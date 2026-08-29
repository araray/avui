"""Terminal-backend contracts and implementations for AVUI/Python."""

from .base import Backend, BackendError, BackendErrorKind, InputModes
from .capabilities import (
    AmbiguousWidth,
    AttributeCapabilities,
    BackendInfo,
    CapabilityProfile,
    CapabilityProfileError,
    ClipboardMode,
    ColorCapabilities,
    ColorLevel,
    DiscoveryInfo,
    InputCapabilities,
    KeyboardProtocol,
    MouseMode,
    OutputCapabilities,
    TerminalInfo,
    UnicodeCapabilities,
)
from .headless import (
    HeadlessBackend,
    HeadlessConfig,
    TrailingSpacePolicy,
)
from .curses import CursesBackend, CursesConfig

__all__ = [
    "AmbiguousWidth",
    "AttributeCapabilities",
    "Backend",
    "BackendError",
    "BackendErrorKind",
    "BackendInfo",
    "CapabilityProfile",
    "CapabilityProfileError",
    "ClipboardMode",
    "ColorCapabilities",
    "ColorLevel",
    "CursesBackend",
    "CursesConfig",
    "DiscoveryInfo",
    "HeadlessBackend",
    "HeadlessConfig",
    "InputCapabilities",
    "InputModes",
    "KeyboardProtocol",
    "MouseMode",
    "OutputCapabilities",
    "TerminalInfo",
    "TrailingSpacePolicy",
    "UnicodeCapabilities",
]
