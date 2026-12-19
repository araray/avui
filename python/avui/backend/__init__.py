"""Terminal-backend contracts and implementations for AVUI/Python."""

import os as _os

from .base import Backend, BackendError, BackendErrorKind, InputModes
from .ansi_vt import (
    INPUT_CHUNK_BYTES,
    INPUT_EVENT_CAPACITY,
    MAX_CLIPBOARD_BYTES,
    MAX_HYPERLINK_BYTES,
    MAX_RECOVERABLE_COMMITS,
    MAX_TITLE_BYTES,
    RESIZE_SETTLE_MS,
    TRANSACTION_CAPACITY_BYTES,
    AnsiVtBackend,
    AnsiVtConfig,
    KeyboardEnhancementPolicy,
    ReadResult,
    ReadStatus,
    TerminalControl,
    TerminalSuspension,
    TerminalTransport,
)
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
    PixelSize,
    SizeCapabilities,
    TerminalInfo,
    UnicodeCapabilities,
)
from .discovery import (
    ActiveProbeResults,
    DiscoveryOptions,
    TerminfoHints,
    apply_bundled_profile,
    discover_profile,
)
from .headless import (
    HeadlessBackend,
    HeadlessConfig,
    TrailingSpacePolicy,
)
from .memory import (
    MEMORY_CAPACITY_BYTES,
    MEMORY_TERMINFO_HINTS,
    MemoryTransport,
    MemoryTransportConfig,
    make_memory_transport,
)
from .curses_backend import CursesBackend, CursesConfig
from .windows_legacy import (
    LegacyConsoleCell,
    LegacyConsoleTransport,
    LegacyWindowsConsoleBackend,
    LegacyWindowsConsoleConfig,
)
from .windows_conpty import (
    DEFAULT_MAX_PENDING_INPUT_BYTES,
    DEFAULT_MAX_PENDING_OUTPUT_BYTES,
    MAX_CONSOLE_COORDINATE,
    MAX_HOSTED_TERMINAL_BYTES,
    MAX_HOSTED_TERMINAL_WAIT_MS,
    HostedTerminalError,
    HostedTerminalErrorKind,
    HostedTerminalRead,
    HostedTerminalReadStatus,
    HostedTerminalSession,
    HostedTerminalSpec,
)
from .windows_tiered import (
    TieredWindowsBackend,
    WindowsTerminalTier,
    WindowsVtUnavailableError,
)

if _os.name == "posix":
    from .posix_terminal import (
        PosixTerminalConfig as PosixTerminalConfig,
        make_posix_terminal_backend as make_posix_terminal_backend,
        make_posix_terminal_transport as make_posix_terminal_transport,
    )
elif _os.name == "nt":
    from .windows_conpty import (
        make_conpty_hosted_terminal as make_conpty_hosted_terminal,
    )
    from .windows_legacy import (
        make_windows_legacy_backend as make_windows_legacy_backend,
        make_windows_legacy_transport as make_windows_legacy_transport,
    )
    from .windows_terminal import (
        make_windows_terminal_backend as make_windows_terminal_backend,
        make_windows_vt_backend as make_windows_vt_backend,
        make_windows_vt_transport as make_windows_vt_transport,
    )

__all__ = [
    "ActiveProbeResults",
    "AmbiguousWidth",
    "AnsiVtBackend",
    "AnsiVtConfig",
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
    "DEFAULT_MAX_PENDING_INPUT_BYTES",
    "DEFAULT_MAX_PENDING_OUTPUT_BYTES",
    "DiscoveryInfo",
    "DiscoveryOptions",
    "HeadlessBackend",
    "HeadlessConfig",
    "HostedTerminalError",
    "HostedTerminalErrorKind",
    "HostedTerminalRead",
    "HostedTerminalReadStatus",
    "HostedTerminalSession",
    "HostedTerminalSpec",
    "InputCapabilities",
    "INPUT_CHUNK_BYTES",
    "INPUT_EVENT_CAPACITY",
    "InputModes",
    "KeyboardEnhancementPolicy",
    "KeyboardProtocol",
    "LegacyConsoleCell",
    "LegacyConsoleTransport",
    "LegacyWindowsConsoleBackend",
    "LegacyWindowsConsoleConfig",
    "make_memory_transport",
    "MEMORY_CAPACITY_BYTES",
    "MEMORY_TERMINFO_HINTS",
    "MemoryTransport",
    "MemoryTransportConfig",
    "MouseMode",
    "MAX_CLIPBOARD_BYTES",
    "MAX_HYPERLINK_BYTES",
    "MAX_CONSOLE_COORDINATE",
    "MAX_HOSTED_TERMINAL_BYTES",
    "MAX_HOSTED_TERMINAL_WAIT_MS",
    "MAX_RECOVERABLE_COMMITS",
    "MAX_TITLE_BYTES",
    "OutputCapabilities",
    "PixelSize",
    "ReadResult",
    "ReadStatus",
    "TerminalControl",
    "RESIZE_SETTLE_MS",
    "SizeCapabilities",
    "TerminalSuspension",
    "TerminalTransport",
    "TerminalInfo",
    "TerminfoHints",
    "TieredWindowsBackend",
    "TrailingSpacePolicy",
    "TRANSACTION_CAPACITY_BYTES",
    "UnicodeCapabilities",
    "WindowsTerminalTier",
    "WindowsVtUnavailableError",
    "apply_bundled_profile",
    "discover_profile",
]

if _os.name == "posix":
    __all__.extend(
        (
            "PosixTerminalConfig",
            "make_posix_terminal_backend",
            "make_posix_terminal_transport",
        )
    )
elif _os.name == "nt":
    __all__.extend(
        (
            "make_conpty_hosted_terminal",
            "make_windows_legacy_backend",
            "make_windows_legacy_transport",
            "make_windows_terminal_backend",
            "make_windows_vt_backend",
            "make_windows_vt_transport",
        )
    )
