"""The sole stdlib-curses boundary and its bounded normalized Backend."""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
import locale
import os
import select
import signal
import sys
import threading
import time
from types import FrameType, ModuleType
from typing import TYPE_CHECKING, Any, Protocol, cast

from avui.core import Point, Rect, Size
from avui.render import Attr, Cell, Color, ColorKind, Cursor, Style
from avui.text import graphemes

from .base import Backend, BackendError, BackendErrorKind, InputModes
from .capabilities import (
    AttributeCapabilities,
    BackendInfo,
    CapabilityProfile,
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
from .discovery import TerminfoHints

if TYPE_CHECKING:
    from avui.runtime.clock import Clock
    from avui.runtime.event import Event

_stdlib_curses: ModuleType | None
try:
    import curses as _loaded_curses
except ImportError:  # pragma: no cover - exercised on Windows CI
    _stdlib_curses = None
else:
    _stdlib_curses = _loaded_curses


RESIZE_SETTLE_MS = 120
PASTE_CAP_BYTES = 1024 * 1024
INPUT_EVENT_CAPACITY = 256
TRANSACTION_CELL_CAPACITY = 1_000_000
MAX_RECOVERABLE_COMMITS = 3
DEFAULT_PAIR_CACHE = 256
_terminfo_lock = threading.Lock()


class _Clock(Protocol):
    @property
    def now_ms(self) -> int: ...


class _MonotonicClock:
    @property
    def now_ms(self) -> int:
        return time.monotonic_ns() // 1_000_000


class _CursesWindow(Protocol):
    def getmaxyx(self) -> tuple[int, int]: ...

    def keypad(self, flag: bool) -> None: ...

    def nodelay(self, flag: bool) -> None: ...

    def get_wch(self) -> str | int: ...

    def addstr(self, y: int, x: int, text: str, attr: int = 0) -> None: ...

    def move(self, y: int, x: int) -> None: ...

    def noutrefresh(self) -> None: ...

    def clearok(self, flag: bool) -> None: ...


class _CursesApi(Protocol):
    error: type[BaseException]

    def initscr(self) -> _CursesWindow: ...

    def endwin(self) -> None: ...

    def noecho(self) -> None: ...

    def echo(self) -> None: ...

    def cbreak(self) -> None: ...

    def nocbreak(self) -> None: ...

    def curs_set(self, visibility: int) -> int: ...

    def has_colors(self) -> bool: ...

    def start_color(self) -> None: ...

    def use_default_colors(self) -> None: ...

    def init_pair(self, pair_number: int, fg: int, bg: int) -> None: ...

    def color_pair(self, pair_number: int) -> int: ...

    def doupdate(self) -> None: ...

    def mousemask(self, mousemask: int) -> tuple[int, int]: ...

    def getmouse(self) -> tuple[int, int, int, int, int]: ...

    def putp(self, string: bytes) -> None: ...

    def tigetstr(self, capname: str) -> bytes | None: ...

    def tigetflag(self, capname: str) -> int: ...

    def tigetnum(self, capname: str) -> int: ...

    def setupterm(self, term: str | None, fd: int) -> None: ...

    def update_lines_cols(self) -> None: ...


def read_terminfo_hints(output_fd: int, term: str) -> TerminfoHints:
    """Read terminfo through the one module allowed to import ``curses``."""

    if type(output_fd) is not int or output_fd < 0:
        raise ValueError("output_fd must be a non-negative descriptor")
    if not isinstance(term, str):
        raise TypeError("term must be a string")
    loaded = _stdlib_curses
    if loaded is None:
        return TerminfoHints()
    api = cast(_CursesApi, loaded)
    with _terminfo_lock:
        try:
            api.setupterm(term or None, output_fd)

            def has_string(name: str) -> bool:
                selected = api.tigetstr(name)
                return isinstance(selected, bytes) and bool(selected)

            def flag(name: str) -> bool | None:
                selected = api.tigetflag(name)
                return None if selected < 0 else selected == 1

            colors_value = api.tigetnum("colors")
            colors = colors_value if colors_value >= 0 else None
            rgb = flag("RGB")
            tc = flag("Tc")
            truecolor = None if rgb is None and tc is None else bool(rgb) or bool(tc)
            return TerminfoHints(
                available=True,
                colors=colors,
                truecolor=truecolor,
                cursor_control=has_string("cup"),
                bold=has_string("bold"),
                dim=has_string("dim"),
                italic=has_string("sitm"),
                underline=has_string("smul"),
                reverse=has_string("rev"),
                blink=has_string("blink"),
                strike=has_string("smxx"),
                title=has_string("tsl") and has_string("fsl"),
                mouse=has_string("kmous"),
            )
        except (OSError, api.error):
            return TerminfoHints()


@dataclass(frozen=True, slots=True)
class CursesConfig:
    initial_size: Size = Size(80, 24)
    paste_cap_bytes: int = PASTE_CAP_BYTES
    max_input_events: int = INPUT_EVENT_CAPACITY
    max_transaction_cells: int = TRANSACTION_CELL_CAPACITY
    max_recoverable_commits: int = MAX_RECOVERABLE_COMMITS
    max_color_pairs: int = DEFAULT_PAIR_CACHE
    resize_settle_ms: int = RESIZE_SETTLE_MS
    esc_delay_ms: int = 25
    environment: Mapping[str, str] | None = None
    input_fd: int | None = None
    enable_signal_resize: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.initial_size, Size):
            raise TypeError("initial_size must be a Size")
        for name, value in (
            ("paste_cap_bytes", self.paste_cap_bytes),
            ("max_input_events", self.max_input_events),
            ("max_transaction_cells", self.max_transaction_cells),
            ("max_recoverable_commits", self.max_recoverable_commits),
            ("max_color_pairs", self.max_color_pairs),
            ("resize_settle_ms", self.resize_settle_ms),
        ):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be positive")
        if type(self.esc_delay_ms) is not int or self.esc_delay_ms < 0:
            raise ValueError("esc_delay_ms must be non-negative")
        if self.input_fd is not None and (
            type(self.input_fd) is not int or self.input_fd < 0
        ):
            raise ValueError("input_fd must be a non-negative descriptor or None")
        if self.environment is not None and (
            not isinstance(self.environment, Mapping)
            or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in self.environment.items()
            )
        ):
            raise TypeError("environment must map strings to strings or be None")
        if type(self.enable_signal_resize) is not bool:
            raise TypeError("enable_signal_resize must be a boolean")


@dataclass(frozen=True, slots=True)
class _Write:
    at: Point
    style: Style
    cells: tuple[Cell, ...]


@dataclass(frozen=True, slots=True)
class _Clear:
    rect: Rect
    style: Style


_Operation = _Write | _Clear


_owner_lock = threading.Lock()
_active_owner: object | None = None


_BASIC_RGB = (
    (0, 0, 0),
    (205, 0, 0),
    (0, 205, 0),
    (205, 205, 0),
    (0, 0, 238),
    (205, 0, 205),
    (0, 205, 205),
    (229, 229, 229),
    (127, 127, 127),
    (255, 0, 0),
    (0, 255, 0),
    (255, 255, 0),
    (92, 92, 255),
    (255, 0, 255),
    (0, 255, 255),
    (255, 255, 255),
)


def _nearest_basic(red: int, green: int, blue: int, count: int) -> int:
    usable = min(max(count, 1), len(_BASIC_RGB))
    return min(
        range(usable),
        key=lambda index: sum(
            (actual - wanted) ** 2
            for actual, wanted in zip(
                _BASIC_RGB[index], (red, green, blue), strict=True
            )
        ),
    )


def _rgb_to_256(red: int, green: int, blue: int) -> int:
    if red == green == blue:
        if red < 8:
            return 16
        if red > 248:
            return 231
        return 232 + round((red - 8) / 247 * 23)
    levels = (0, 95, 135, 175, 215, 255)
    components = tuple(
        min(range(6), key=lambda index: abs(levels[index] - channel))
        for channel in (red, green, blue)
    )
    return 16 + 36 * components[0] + 6 * components[1] + components[2]


def _known_terminal(term: str) -> bool:
    folded = term.lower()
    return any(
        marker in folded
        for marker in (
            "xterm",
            "screen",
            "tmux",
            "rxvt",
            "kitty",
            "alacritty",
            "wezterm",
            "foot",
        )
    )


class CursesBackend(Backend):
    """One-window ncurses adapter; construction performs no terminal I/O."""

    def __init__(
        self,
        config: CursesConfig | None = None,
        *,
        clock: Clock | None = None,
        _api: _CursesApi | None = None,
    ) -> None:
        self._config = config or CursesConfig()
        self._clock: _Clock = clock if clock is not None else _MonotonicClock()
        self._api = _api
        self._screen: _CursesWindow | None = None
        self._profile: CapabilityProfile | None = None
        self._size = self._config.initial_size
        self._initialized = False
        self._shutdown = False
        self._claimed = False
        self._input_fd = self._config.input_fd
        self._resize_read_fd = -1
        self._resize_write_fd = -1
        self._old_sigwinch: object | None = None
        self._old_sigint: object | None = None
        self._old_sigquit: object | None = None
        self._signal_installed = False
        self._old_esc_delay: int | None = None
        self._events: deque[Event] = deque()
        self._shutdown_requested = False
        self._pending_resize_since = -1
        self._in_paste = False
        self._paste_text = ""
        self._paste_received = 0
        self._paste_truncated = False
        self._effective_modes = InputModes()
        self._in_transaction = False
        self._operations: list[_Operation] = []
        self._staged_cells = 0
        self._staged_cursor: Cursor | None = None
        self._pair_cache: OrderedDict[tuple[int, int], int] = OrderedDict()
        self._next_pair = 1
        self._pair_limit = 0
        self._default_colors = False
        self._recoverable_failures = 0
        self._pair_evictions = 0
        self._titles_dropped = 0
        self._cleanup_errors = 0
        self._full_damage_requested = False
        self._theme_epoch = -1

    def _resolve_api(self) -> _CursesApi:
        if self._api is not None:
            return self._api
        if _stdlib_curses is None or os.name != "posix":
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "the stdlib curses backend is unavailable on this platform",
            )
        self._api = cast(_CursesApi, _stdlib_curses)
        return self._api

    def _claim(self) -> None:
        global _active_owner
        with _owner_lock:
            if _active_owner is not None and _active_owner is not self:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "initialize",
                    "another curses backend owns the process terminal",
                )
            _active_owner = self
            self._claimed = True

    def _release_claim(self) -> None:
        global _active_owner
        with _owner_lock:
            if _active_owner is self:
                _active_owner = None
            self._claimed = False

    def _environment(self) -> dict[str, str]:
        return dict(
            self._config.environment
            if self._config.environment is not None
            else os.environ
        )

    def _api_int(self, name: str, fallback: int = 0) -> int:
        value = getattr(self._resolve_api(), name, fallback)
        return value if type(value) is int else fallback

    def _api_callable(self, name: str) -> Callable[..., Any] | None:
        value = getattr(self._resolve_api(), name, None)
        return cast(Callable[..., Any], value) if callable(value) else None

    def _create_resize_pipe(self) -> None:
        if hasattr(os, "pipe2"):
            flags = getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
            self._resize_read_fd, self._resize_write_fd = os.pipe2(flags)
        else:  # pragma: no cover - old POSIX Python fallback
            self._resize_read_fd, self._resize_write_fd = os.pipe()
            for descriptor in (self._resize_read_fd, self._resize_write_fd):
                os.set_blocking(descriptor, False)
                os.set_inheritable(descriptor, False)

    def _install_resize_handler(self) -> None:
        if not self._config.enable_signal_resize or not hasattr(signal, "SIGWINCH"):
            return
        if threading.current_thread() is not threading.main_thread():
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "curses resize handling must be installed on the main thread",
            )
        self._create_resize_pipe()
        descriptor = self._resize_write_fd

        def notify(signum: int, _frame: FrameType | None) -> None:
            marker = b"r"
            if signum == signal.SIGINT:
                marker = b"i"
            elif hasattr(signal, "SIGQUIT") and signum == signal.SIGQUIT:
                marker = b"q"
            try:
                os.write(descriptor, marker)
            except (BlockingIOError, OSError):
                pass

        self._old_sigwinch = signal.getsignal(signal.SIGWINCH)
        self._old_sigint = signal.getsignal(signal.SIGINT)
        if hasattr(signal, "SIGQUIT"):
            self._old_sigquit = signal.getsignal(signal.SIGQUIT)
        self._signal_installed = True
        try:
            signal.signal(signal.SIGWINCH, notify)
            signal.signal(signal.SIGINT, notify)
            if hasattr(signal, "SIGQUIT"):
                signal.signal(signal.SIGQUIT, notify)
        except (OSError, ValueError):
            self._restore_resize_handler()
            raise

    def _restore_resize_handler(self) -> None:
        if self._signal_installed:
            for selected, previous in (
                (getattr(signal, "SIGWINCH", None), self._old_sigwinch),
                (signal.SIGINT, self._old_sigint),
                (getattr(signal, "SIGQUIT", None), self._old_sigquit),
            ):
                if selected is None or previous is None:
                    continue
                try:
                    signal.signal(selected, cast(Any, previous))
                except (OSError, ValueError):
                    self._cleanup_errors += 1
        self._signal_installed = False
        self._old_sigwinch = None
        self._old_sigint = None
        self._old_sigquit = None
        for descriptor in (self._resize_read_fd, self._resize_write_fd):
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    self._cleanup_errors += 1
        self._resize_read_fd = -1
        self._resize_write_fd = -1

    def _read_size(self) -> Size:
        if self._screen is None:
            return self._size
        rows, columns = self._screen.getmaxyx()
        if rows <= 0 or columns <= 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "size",
                "curses reported an impossible terminal size",
            )
        return Size(columns, rows)

    def _terminfo(self, name: str) -> bytes | None:
        try:
            return self._resolve_api().tigetstr(name)
        except BaseException as error:
            if isinstance(error, self._resolve_api().error):
                return None
            raise

    def _discover_profile(self) -> CapabilityProfile:
        api = self._resolve_api()
        environment = self._environment()
        term = environment.get("TERM", "")
        known = _known_terminal(term)
        has_colors = False
        color_count = 0
        pair_count = 0
        try:
            has_colors = api.has_colors()
            if has_colors:
                api.start_color()
                color_count = max(self._api_int("COLORS"), 0)
                pair_count = max(self._api_int("COLOR_PAIRS"), 0)
                try:
                    api.use_default_colors()
                    self._default_colors = True
                except BaseException as error:
                    if not isinstance(error, api.error):
                        raise
        except BaseException as error:
            if not isinstance(error, api.error):
                raise
            has_colors = False
            color_count = 0
            pair_count = 0

        no_color = "NO_COLOR" in environment
        if no_color or not has_colors or color_count < 8:
            color_level = ColorLevel.MONO
        elif color_count >= 256:
            color_level = ColorLevel.COLORS_256
        elif color_count >= 16:
            color_level = ColorLevel.COLORS_16
        else:
            color_level = ColorLevel.COLORS_8
        self._pair_limit = min(
            self._config.max_color_pairs,
            max(pair_count - 1, 0),
        )

        locale_name = (
            environment.get("LC_ALL")
            or environment.get("LC_CTYPE")
            or environment.get("LANG")
            or locale.getpreferredencoding(False)
        )
        utf8 = "UTF-8" in locale_name.upper() or "UTF8" in locale_name.upper()
        kmous = self._terminfo("kmous")
        mouse = (
            MouseMode.SGR_1006
            if kmous and known
            else (MouseMode.X10 if kmous else MouseMode.NONE)
        )
        cursor_control = bool(self._terminfo("cup"))
        version = getattr(api, "ncurses_version", None)
        if version is None:
            raw_version = getattr(api, "version", "")
            version_text = (
                raw_version.decode("ascii", "replace")
                if isinstance(raw_version, bytes)
                else str(raw_version)
            )
        else:
            major = getattr(version, "major", "")
            minor = getattr(version, "minor", "")
            patch = getattr(version, "patch", "")
            version_text = ".".join(str(item) for item in (major, minor, patch))

        return CapabilityProfile(
            backend=BackendInfo("curses", version_text),
            terminal=TerminalInfo(
                term=term,
                program=environment.get("TERM_PROGRAM", ""),
                profile=("known-curses" if known else "unknown-curses"),
                cache_key=term,
            ),
            size=self._size,
            color=ColorCapabilities(
                color_level,
                no_color,
                self._default_colors,
            ),
            attributes=AttributeCapabilities(
                bold=bool(self._api_int("A_BOLD")),
                dim=bool(self._api_int("A_DIM")),
                italic=bool(self._api_int("A_ITALIC")),
                underline=bool(self._api_int("A_UNDERLINE")),
                reverse=bool(self._api_int("A_REVERSE")),
                blink=bool(self._api_int("A_BLINK")),
                strike=bool(self._api_int("A_STRIKEOUT")),
            ),
            unicode=UnicodeCapabilities(utf8=utf8, emoji_wide=utf8),
            input=InputCapabilities(
                mouse=mouse,
                focus_events=False,
                bracketed_paste=known,
                keyboard_protocol=KeyboardProtocol.LEGACY,
            ),
            output=OutputCapabilities(
                cursor_control=cursor_control,
                cursor_shape=False,
                title=False,
                hyperlinks=False,
                clipboard=ClipboardMode.NONE,
                synchronized_output=False,
            ),
            discovery=DiscoveryInfo(
                sources=("terminfo", "env", "profile-db"),
                probes=(),
            ),
        )

    def initialize(self) -> CapabilityProfile:
        if self._initialized:
            assert self._profile is not None
            return self._profile
        reacquiring = self._shutdown
        self._shutdown = False
        if reacquiring:
            self._events.clear()
            self._pending_resize_since = -1
            self._in_paste = False
            self._paste_text = ""
            self._paste_received = 0
            self._paste_truncated = False
            self._shutdown_requested = False
        environment = self._environment()
        if environment.get("TERM", "") == "dumb":
            self._shutdown = True
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "TERM=dumb does not support interactive cursor addressing",
            )
        api = self._resolve_api()
        self._claim()
        try:
            self._screen = api.initscr()
            api.noecho()
            api.cbreak()
            self._screen.keypad(True)
            self._screen.nodelay(True)
            setter = self._api_callable("set_escdelay")
            getter = self._api_callable("get_escdelay")
            if setter is not None:
                if getter is not None:
                    self._old_esc_delay = int(getter())
                setter(self._config.esc_delay_ms)
            try:
                api.curs_set(0)
            except BaseException as error:
                if not isinstance(error, api.error):
                    raise
            self._install_resize_handler()
            if self._input_fd is None:
                self._input_fd = sys.stdin.fileno()
            self._size = self._read_size()
            self._profile = self._discover_profile()
            self._initialized = True
            return self._profile
        except BaseException as error:
            self._rollback_startup()
            self._shutdown = True
            if isinstance(error, BackendError):
                raise
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                f"curses terminal acquisition failed: {type(error).__name__}",
            ) from error

    def _rollback_startup(self) -> None:
        api = self._api
        screen = self._screen
        self._restore_resize_handler()
        if api is not None:
            actions = [
                (lambda: screen.keypad(False)) if screen is not None else None,
                api.nocbreak,
                api.echo,
                api.endwin,
            ]
            setter = self._api_callable("set_escdelay")
            if setter is not None and self._old_esc_delay is not None:
                actions.insert(-1, lambda: setter(self._old_esc_delay))
            for action in actions:
                if action is None:
                    continue
                try:
                    action()
                except BaseException:
                    self._cleanup_errors += 1
        self._screen = None
        self._initialized = False
        self._release_claim()

    def shutdown(self) -> None:
        if self._shutdown:
            return
        api = self._api
        screen = self._screen
        if api is not None and screen is not None:
            actions: list[Callable[[], object]] = []
            if self._effective_modes.bracketed_paste:
                actions.append(lambda: api.putp(b"\x1b[?2004l"))
            if self._effective_modes.mouse is not MouseMode.NONE:
                actions.append(lambda: api.mousemask(0))
            actions.extend(
                (
                    lambda: api.curs_set(1),
                    lambda: screen.nodelay(False),
                    lambda: screen.keypad(False),
                    api.nocbreak,
                    api.echo,
                )
            )
            setter = self._api_callable("set_escdelay")
            if setter is not None and self._old_esc_delay is not None:
                actions.append(lambda: setter(self._old_esc_delay))
            actions.append(api.endwin)
            for action in actions:
                try:
                    action()
                except BaseException:
                    self._cleanup_errors += 1
        self._restore_resize_handler()
        self._release_claim()
        self._screen = None
        self._initialized = False
        self._in_transaction = False
        self._operations.clear()
        self._effective_modes = InputModes()
        self._shutdown = True

    def _require_initialized(self, operation: str) -> _CursesWindow:
        if not self._initialized or self._shutdown or self._screen is None:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "curses backend is not initialized",
            )
        return self._screen

    @property
    def size(self) -> Size:
        return self._size

    def _event(
        self,
        event_type: str,
        payload: object,
        *,
        modifiers: tuple[str, ...] = (),
        direct: bool = False,
    ) -> Event:
        from avui.runtime.event import Event, EventPhase

        return Event(
            event_type,
            source="backend:curses",
            payload=payload,
            modifiers=modifiers,
            phase=EventPhase.DIRECT if direct else EventPhase.TARGET,
        )

    def _queue_event(self, event: Event) -> None:
        if (
            event.type == "input.mouse.moved"
            and self._events
            and self._events[-1].type == "input.mouse.moved"
            and self._events[-1].modifiers == event.modifiers
            and self._events[-1].payload.get("button") == event.payload.get("button")
        ):
            self._events[-1] = event
            return
        if len(self._events) < self._config.max_input_events:
            self._events.append(event)

    @staticmethod
    def _canonical_key(base: str, modifiers: tuple[str, ...]) -> str:
        prefix = [
            name.title()
            for name in ("ctrl", "alt", "shift", "meta")
            if name in modifiers
        ]
        return "+".join((*prefix, base))

    def _key_event(
        self,
        base: str,
        modifiers: tuple[str, ...] = (),
    ) -> Event:
        normalized = tuple(sorted(set(modifiers)))
        return self._event(
            "input.key.pressed",
            {
                "key": self._canonical_key(base, normalized),
                "text": None,
                "repeat": False,
            },
            modifiers=normalized,
        )

    def _control_event(self, character: str) -> Event | None:
        code = ord(character)
        if character in {"\n", "\r"}:
            return self._key_event("Enter")
        if character == "\t":
            return self._key_event("Tab")
        if character in {"\x08", "\x7f"}:
            return self._key_event("Backspace")
        if code == 0:
            return self._key_event("Space", ("ctrl",))
        if 1 <= code <= 26:
            return self._key_event(chr(ord("A") + code - 1), ("ctrl",))
        if code == 28:
            return self._key_event("\\", ("ctrl",))
        if code == 29:
            return self._key_event("]", ("ctrl",))
        if code == 30:
            return self._key_event("^", ("ctrl",))
        if code == 31:
            return self._key_event("_", ("ctrl",))
        return None

    def _emit_text(self, text: str) -> None:
        for cluster in graphemes(text):
            self._queue_event(self._event("input.text", {"text": cluster}))

    def _append_paste(self, text: str) -> None:
        encoded = text.encode("utf-8")
        self._paste_received += len(encoded)
        room = max(
            self._config.paste_cap_bytes - len(self._paste_text.encode("utf-8")),
            0,
        )
        if len(encoded) > room:
            self._paste_truncated = True
        kept = encoded[:room].decode("utf-8", "ignore")
        self._paste_text += kept

    def _finish_paste(self) -> None:
        self._queue_event(
            self._event(
                "input.paste",
                {
                    "text": self._paste_text,
                    "size": self._paste_received,
                    "truncated": self._paste_truncated,
                },
            )
        )
        self._in_paste = False
        self._paste_text = ""
        self._paste_received = 0
        self._paste_truncated = False

    def _process_characters(self, text: str) -> None:
        paste_start = "\x1b[200~"
        paste_end = "\x1b[201~"
        raw_keys = {
            "\x1b[A": "Up",
            "\x1b[B": "Down",
            "\x1b[C": "Right",
            "\x1b[D": "Left",
            "\x1b[H": "Home",
            "\x1b[F": "End",
            "\x1b[Z": "Tab",
            "\x1bOP": "F1",
            "\x1bOQ": "F2",
            "\x1bOR": "F3",
            "\x1bOS": "F4",
            "\x1b[2~": "Insert",
            "\x1b[3~": "Delete",
            "\x1b[5~": "PageUp",
            "\x1b[6~": "PageDown",
        }
        position = 0
        modifiers: tuple[str, ...]
        while position < len(text):
            remaining = text[position:]
            if self._in_paste:
                end = remaining.find(paste_end)
                if end < 0:
                    self._append_paste(remaining)
                    return
                self._append_paste(remaining[:end])
                self._finish_paste()
                position += end + len(paste_end)
                continue
            if remaining.startswith(paste_start):
                self._in_paste = True
                position += len(paste_start)
                continue
            matched = False
            for sequence, name in raw_keys.items():
                if not remaining.startswith(sequence):
                    continue
                modifiers = ("shift",) if sequence == "\x1b[Z" else ()
                self._queue_event(self._key_event(name, modifiers))
                position += len(sequence)
                matched = True
                break
            if matched:
                continue
            character = text[position]
            if character == "\x1b":
                if position + 1 < len(text) and text[position + 1] in "[O":
                    final = position + 2
                    while final < len(text) and not ("@" <= text[final] <= "~"):
                        final += 1
                    position = min(final + 1, len(text))
                    continue
                if position + 1 < len(text) and text[position + 1].isprintable():
                    base = text[position + 1]
                    modifiers = ("alt",)
                    if base.isalpha() and base.isupper():
                        modifiers = ("alt", "shift")
                    self._queue_event(self._key_event(base.upper(), modifiers))
                    position += 2
                else:
                    self._queue_event(self._key_event("Esc"))
                    position += 1
                continue
            control = self._control_event(character)
            if control is not None:
                self._queue_event(control)
                position += 1
                continue
            if 0x80 <= ord(character) <= 0x9F:
                position += 1
                continue
            end = position + 1
            while end < len(text) and text[end] != "\x1b" and ord(text[end]) >= 32:
                end += 1
            self._emit_text(text[position:end])
            position = end

    def _key_name(self, code: int) -> tuple[str, tuple[str, ...]] | None:
        api = self._resolve_api()
        names = {
            "KEY_UP": "Up",
            "KEY_DOWN": "Down",
            "KEY_LEFT": "Left",
            "KEY_RIGHT": "Right",
            "KEY_HOME": "Home",
            "KEY_END": "End",
            "KEY_PPAGE": "PageUp",
            "KEY_NPAGE": "PageDown",
            "KEY_IC": "Insert",
            "KEY_DC": "Delete",
            "KEY_BACKSPACE": "Backspace",
            "KEY_ENTER": "Enter",
            "KEY_BTAB": "Tab",
        }
        for constant, name in names.items():
            if code == self._api_int(constant, -1):
                return name, (("shift",) if constant == "KEY_BTAB" else ())
        shifted = {
            "KEY_SLEFT": "Left",
            "KEY_SRIGHT": "Right",
            "KEY_SHOME": "Home",
            "KEY_SEND": "End",
            "KEY_SDC": "Delete",
            "KEY_SIC": "Insert",
        }
        for constant, name in shifted.items():
            if code == self._api_int(constant, -1):
                return name, ("shift",)
        f0 = self._api_int("KEY_F0", -1000)
        if f0 < code <= f0 + 24:
            return f"F{code - f0}", ()
        keyname = getattr(api, "keyname", None)
        if callable(keyname):
            raw = keyname(code)
            if isinstance(raw, bytes) and raw.startswith(b"k"):
                return None
        return None

    def _mouse_events(self) -> tuple[Event, ...]:
        api = self._resolve_api()
        try:
            _identifier, x, y, _z, state = api.getmouse()
        except BaseException as error:
            if isinstance(error, api.error):
                return ()
            raise
        modifiers = tuple(
            name
            for constant, name in (
                ("BUTTON_SHIFT", "shift"),
                ("BUTTON_CTRL", "ctrl"),
                ("BUTTON_ALT", "alt"),
            )
            if state & self._api_int(constant)
        )
        payload_base = {
            "x": x,
            "y": y,
            "delta_x": 0,
            "delta_y": 0,
            "capture": False,
        }
        events: list[Event] = []
        for number, button in ((1, "left"), (2, "middle"), (3, "right")):
            pressed = state & self._api_int(f"BUTTON{number}_PRESSED")
            released = state & self._api_int(f"BUTTON{number}_RELEASED")
            clicked = state & (
                self._api_int(f"BUTTON{number}_CLICKED")
                | self._api_int(f"BUTTON{number}_DOUBLE_CLICKED")
                | self._api_int(f"BUTTON{number}_TRIPLE_CLICKED")
            )
            payload = {**payload_base, "button": button}
            if pressed or clicked:
                events.append(
                    self._event(
                        "input.mouse.pressed",
                        payload,
                        modifiers=modifiers,
                    )
                )
            if released or clicked:
                events.append(
                    self._event(
                        "input.mouse.released",
                        payload,
                        modifiers=modifiers,
                    )
                )
        for number, delta in ((4, 1), (5, -1)):
            if state & self._api_int(f"BUTTON{number}_PRESSED"):
                events.append(
                    self._event(
                        "input.mouse.wheel",
                        {**payload_base, "button": "none", "delta_y": delta},
                        modifiers=modifiers,
                    )
                )
        if not events and state & self._api_int("REPORT_MOUSE_POSITION"):
            events.append(
                self._event(
                    "input.mouse.moved",
                    {**payload_base, "button": "none"},
                    modifiers=modifiers,
                )
            )
        return tuple(events)

    def _note_resize(self) -> None:
        self._pending_resize_since = self._clock.now_ms

    def _drain_resize_pipe(self) -> bool:
        if self._resize_read_fd < 0:
            return False
        resize_observed = False
        controls: list[Event] = []
        while True:
            try:
                data = os.read(self._resize_read_fd, 4096)
            except BlockingIOError:
                break
            except OSError:
                break
            if not data:
                break
            resize_observed = resize_observed or b"r" in data
            controls.extend(
                self._key_event("C", ("ctrl",))
                if marker == ord("i")
                else self._key_event("\\", ("ctrl",))
                for marker in data
                if marker in (ord("i"), ord("q"))
            )
        room = max(self._config.max_input_events - len(self._events), 0)
        for event in reversed(controls[:room]):
            self._events.appendleft(event)
        if resize_observed:
            self._note_resize()
        return resize_observed or bool(controls)

    def _settle_resize(self) -> None:
        if self._pending_resize_since < 0 or (
            self._clock.now_ms - self._pending_resize_since
            < self._config.resize_settle_ms
        ):
            return
        if self._input_fd is not None:
            try:
                terminal_size = os.get_terminal_size(self._input_fd)
            except OSError:
                terminal_size = None
            resizer = self._api_callable("resizeterm")
            if terminal_size is not None and resizer is not None:
                resizer(terminal_size.lines, terminal_size.columns)
        updater = self._api_callable("update_lines_cols")
        if updater is not None:
            updater()
        old_size = self._size
        new_size = self._read_size()
        self._pending_resize_since = -1
        if new_size == old_size:
            return
        self._size = new_size
        if self._profile is not None:
            self._profile = replace(self._profile, size=new_size)
        self._queue_event(
            self._event(
                "view.resized",
                {
                    "old": {"width": old_size.width, "height": old_size.height},
                    "new": {"width": new_size.width, "height": new_size.height},
                },
                direct=True,
            )
        )

    def _descriptor_ready(self, timeout_ms: int) -> bool:
        descriptors = [
            descriptor
            for descriptor in (self._input_fd, self._resize_read_fd)
            if descriptor is not None and descriptor >= 0
        ]
        if not descriptors:
            if timeout_ms:
                time.sleep(timeout_ms / 1000)
            return False
        while True:
            try:
                ready, _writable, _errors = select.select(
                    descriptors,
                    [],
                    [],
                    timeout_ms / 1000,
                )
                return bool(ready)
            except InterruptedError:
                continue

    def _refill_events(self) -> None:
        screen = self._require_initialized("poll_event")
        self._drain_resize_pipe()
        self._settle_resize()
        characters = ""
        reads = 0
        read_limit = min(
            64,
            self._config.max_input_events - len(self._events),
        )
        api = self._resolve_api()
        while len(self._events) < self._config.max_input_events and reads < read_limit:
            try:
                item = screen.get_wch()
            except BaseException as error:
                if not isinstance(error, api.error):
                    raise
                if (
                    reads == 0
                    and self._input_fd is not None
                    and self._descriptor_ready(0)
                ):
                    self._shutdown_requested = True
                break
            reads += 1
            if isinstance(item, str):
                characters += item
                continue
            if characters:
                self._process_characters(characters)
                characters = ""
            if item == self._api_int("KEY_RESIZE", -1):
                self._note_resize()
            elif item == self._api_int("KEY_MOUSE", -1):
                for event in self._mouse_events():
                    self._queue_event(event)
            else:
                named = self._key_name(item)
                if named is not None:
                    self._queue_event(self._key_event(*named))
        if characters:
            self._process_characters(characters)
        self._settle_resize()

    def poll_event(self) -> Event | None:
        self._require_initialized("poll_event")
        if not self._events:
            self._refill_events()
        return self._events.popleft() if self._events else None

    @property
    def pending_events(self) -> int:
        if self._initialized:
            self._drain_resize_pipe()
            self._settle_resize()
        return len(self._events)

    def _bounded_wait_ms(self, timeout_ms: int) -> int:
        wait_ms = timeout_ms
        if self._pending_resize_since >= 0:
            deadline = self._pending_resize_since + self._config.resize_settle_ms
            wait_ms = min(wait_ms, max(deadline - self._clock.now_ms, 0))
        return wait_ms

    def wait_for_event(self, timeout_ms: int) -> bool:
        self._require_initialized("wait_for_event")
        if type(timeout_ms) is not int or timeout_ms < 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "wait_for_event",
                "timeout must be non-negative",
            )
        if self._events or self._shutdown_requested:
            return True
        ready = self._descriptor_ready(self._bounded_wait_ms(timeout_ms))
        self._drain_resize_pipe()
        self._settle_resize()
        return ready or bool(self._events) or self._shutdown_requested

    async def wait_for_event_async(self, timeout_ms: int) -> bool:
        self._require_initialized("wait_for_event_async")
        if type(timeout_ms) is not int or timeout_ms < 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "wait_for_event_async",
                "timeout must be non-negative",
            )
        if self._events or self._shutdown_requested:
            return True
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()
        descriptor_ready = False

        def notify_ready() -> None:
            nonlocal descriptor_ready
            descriptor_ready = True
            wake.set()

        descriptors = {
            descriptor
            for descriptor in (self._input_fd, self._resize_read_fd)
            if descriptor is not None and descriptor >= 0
        }
        for descriptor in descriptors:
            loop.add_reader(descriptor, notify_ready)
        timer = loop.call_later(self._bounded_wait_ms(timeout_ms) / 1000, wake.set)
        try:
            await wake.wait()
        finally:
            timer.cancel()
            for descriptor in descriptors:
                loop.remove_reader(descriptor)
        self._drain_resize_pipe()
        self._settle_resize()
        return bool(self._events) or self._shutdown_requested or descriptor_ready

    def take_shutdown_request(self) -> bool:
        requested = self._shutdown_requested
        self._shutdown_requested = False
        return requested

    def begin_transaction(self) -> None:
        self._require_initialized("begin_transaction")
        if self._in_transaction:
            raise BackendError(
                BackendErrorKind.FATAL,
                "begin_transaction",
                "nested output transactions are forbidden",
            )
        self._in_transaction = True
        self._operations.clear()
        self._staged_cells = 0
        self._staged_cursor = None

    def _require_transaction(self, operation: str) -> None:
        self._require_initialized(operation)
        if not self._in_transaction:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "called outside a begin_transaction()/commit() pair",
            )

    def _stage_cells(self, count: int) -> None:
        if self._staged_cells + count > self._config.max_transaction_cells:
            self._in_transaction = False
            self._operations.clear()
            raise BackendError(
                BackendErrorKind.FATAL,
                "transaction",
                "staged cell bound exceeded",
            )
        self._staged_cells += count

    def write_run(self, at: Point, style: Style, cells: Sequence[Cell]) -> None:
        self._require_transaction("write_run")
        if not isinstance(at, Point) or not isinstance(style, Style):
            raise TypeError("write_run requires Point and Style values")
        copied = tuple(cells)
        for index, cell in enumerate(copied):
            if not isinstance(cell, Cell) or not cell.well_formed:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "write_run",
                    "malformed cell run",
                )
            if cell.width == 2 and (
                index + 1 >= len(copied) or not copied[index + 1].continuation
            ):
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "write_run",
                    "wide cell is missing its continuation",
                )
            if cell.continuation and (index == 0 or copied[index - 1].width != 2):
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "write_run",
                    "orphan wide-cell continuation",
                )
        self._stage_cells(len(copied))
        self._operations.append(_Write(at, style, copied))

    def clear_region(self, rect: Rect, style: Style) -> None:
        self._require_transaction("clear_region")
        if not isinstance(rect, Rect) or not isinstance(style, Style):
            raise TypeError("clear_region requires Rect and Style values")
        clipped = rect.intersection(Rect(Point(), self._size))
        self._stage_cells(clipped.area)
        if not clipped.empty:
            self._operations.append(_Clear(clipped, style))

    def set_cursor(self, cursor: Cursor) -> None:
        self._require_transaction("set_cursor")
        if not isinstance(cursor, Cursor):
            raise TypeError("cursor must be a Cursor")
        self._staged_cursor = cursor

    def hide_cursor(self) -> None:
        self._require_transaction("hide_cursor")
        self._staged_cursor = None

    def _color_index(self, color: Color | None, *, foreground: bool) -> int:
        if color is None or color.kind is ColorKind.DEFAULT:
            if self._default_colors:
                return -1
            return (
                self._api_int("COLOR_WHITE", 7)
                if foreground
                else self._api_int("COLOR_BLACK", 0)
            )
        colors = max(self._api_int("COLORS"), 0)
        if colors <= 0:
            return 0
        if color.kind in {ColorKind.NAMED, ColorKind.INDEXED}:
            if color.index < colors:
                return color.index
            rgb = _BASIC_RGB[color.index] if color.index < 16 else (0, 0, 0)
        else:
            rgb = (color.red, color.green, color.blue)
        if colors >= 256:
            return _rgb_to_256(*rgb)
        return _nearest_basic(*rgb, colors)

    def _pair(self, style: Style) -> int:
        if (
            self._pair_limit <= 0
            or self.capabilities.color.level is ColorLevel.MONO
            or (style.fg is None and style.bg is None)
        ):
            return 0
        key = (
            self._color_index(style.fg, foreground=True),
            self._color_index(style.bg, foreground=False),
        )
        existing = self._pair_cache.get(key)
        if existing is not None:
            self._pair_cache.move_to_end(key)
            return existing
        if len(self._pair_cache) < self._pair_limit:
            pair = self._next_pair
            self._next_pair += 1
        else:
            _old_key, pair = self._pair_cache.popitem(last=False)
            self._pair_evictions += 1
            self._full_damage_requested = True
            assert self._screen is not None
            self._screen.clearok(True)
        self._resolve_api().init_pair(pair, key[0], key[1])
        self._pair_cache[key] = pair
        return pair

    def _style_attribute(self, style: Style) -> int:
        attributes = 0
        for flag, constant, available in (
            (Attr.BOLD, "A_BOLD", self.capabilities.attributes.bold),
            (Attr.DIM, "A_DIM", self.capabilities.attributes.dim),
            (Attr.ITALIC, "A_ITALIC", self.capabilities.attributes.italic),
            (
                Attr.UNDERLINE,
                "A_UNDERLINE",
                self.capabilities.attributes.underline,
            ),
            (Attr.REVERSE, "A_REVERSE", self.capabilities.attributes.reverse),
            (Attr.BLINK, "A_BLINK", self.capabilities.attributes.blink),
            (Attr.STRIKE, "A_STRIKEOUT", self.capabilities.attributes.strike),
        ):
            if available and style.attrs & flag:
                attributes |= self._api_int(constant)
        pair = self._pair(style)
        if pair:
            attributes |= self._resolve_api().color_pair(pair)
        return attributes

    def _addstr(
        self,
        screen: _CursesWindow,
        y: int,
        x: int,
        text: str,
        attribute: int,
        width: int,
    ) -> None:
        try:
            screen.addstr(y, x, text, attribute)
        except BaseException as error:
            bottom_right = y == self._size.height - 1 and x + width == self._size.width
            if not isinstance(error, self._resolve_api().error) or not bottom_right:
                raise

    def _apply_write(self, screen: _CursesWindow, operation: _Write) -> None:
        attribute = self._style_attribute(operation.style)
        for offset, cell in enumerate(operation.cells):
            if cell.continuation:
                continue
            x = operation.at.x + offset
            y = operation.at.y
            if y < 0 or y >= self._size.height or x < 0:
                continue
            if x + cell.width > self._size.width:
                continue
            self._addstr(screen, y, x, cell.grapheme, attribute, cell.width)

    def _apply_clear(self, screen: _CursesWindow, operation: _Clear) -> None:
        attribute = self._style_attribute(operation.style)
        for y in range(operation.rect.top, operation.rect.bottom):
            text = " " * operation.rect.size.width
            self._addstr(
                screen,
                y,
                operation.rect.left,
                text,
                attribute,
                operation.rect.size.width,
            )

    def commit(self) -> bool:
        self._require_transaction("commit")
        screen = self._require_initialized("commit")
        api = self._resolve_api()
        try:
            for operation in self._operations:
                if isinstance(operation, _Write):
                    self._apply_write(screen, operation)
                else:
                    self._apply_clear(screen, operation)
            if self._staged_cursor is None or not self._staged_cursor.visible:
                try:
                    api.curs_set(0)
                except BaseException as error:
                    if not isinstance(error, api.error):
                        raise
            else:
                cursor = self._staged_cursor
                if Rect(Point(), self._size).contains_point(cursor.at):
                    screen.move(cursor.at.y, cursor.at.x)
                    try:
                        api.curs_set(1)
                    except BaseException as error:
                        if not isinstance(error, api.error):
                            raise
            screen.noutrefresh()
            api.doupdate()
        except BaseException as error:
            self._in_transaction = False
            self._operations.clear()
            self._staged_cells = 0
            if not isinstance(error, api.error):
                raise
            self._recoverable_failures += 1
            try:
                screen.clearok(True)
            except BaseException:
                pass
            if self._recoverable_failures >= self._config.max_recoverable_commits:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "commit",
                    "repeated curses output failure",
                ) from error
            return False
        self._in_transaction = False
        self._operations.clear()
        self._staged_cells = 0
        self._recoverable_failures = 0
        return True

    def set_title(self, title: str) -> None:
        self._require_initialized("set_title")
        if not isinstance(title, str):
            raise TypeError("title must be a string")
        self._titles_dropped += 1

    def set_input_modes(self, requested: InputModes) -> InputModes:
        self._require_initialized("set_input_modes")
        if not isinstance(requested, InputModes):
            raise TypeError("requested modes must be InputModes")
        api = self._resolve_api()
        profile = self.capabilities.input
        paste = requested.bracketed_paste and profile.bracketed_paste
        mouse = MouseMode.NONE
        if (
            requested.mouse is not MouseMode.NONE
            and profile.mouse is not MouseMode.NONE
        ):
            mouse = profile.mouse
        try:
            if paste != self._effective_modes.bracketed_paste:
                api.putp(b"\x1b[?2004h" if paste else b"\x1b[?2004l")
            mask = 0
            if mouse is not MouseMode.NONE:
                for name in (
                    "ALL_MOUSE_EVENTS",
                    "REPORT_MOUSE_POSITION",
                ):
                    mask |= self._api_int(name)
            available_mask, _old_mask = api.mousemask(mask)
            if mouse is not MouseMode.NONE and not available_mask:
                mouse = MouseMode.NONE
        except BaseException as error:
            if isinstance(error, api.error):
                mouse = MouseMode.NONE
            else:
                raise
        self._effective_modes = InputModes(
            bracketed_paste=paste,
            focus_events=False,
            mouse=mouse,
            keyboard_enhancement=False,
        )
        return self._effective_modes

    @property
    def full_damage_requested(self) -> bool:
        return self._full_damage_requested

    def take_full_damage_request(self) -> bool:
        requested = self._full_damage_requested
        self._full_damage_requested = False
        return requested

    def set_theme_epoch(self, epoch: int) -> None:
        super().set_theme_epoch(epoch)
        if epoch == self._theme_epoch:
            return
        self._pair_cache.clear()
        self._next_pair = 1
        self._full_damage_requested = True
        if self._screen is not None:
            try:
                self._screen.clearok(True)
            except BaseException as error:
                api = self._api
                if api is None or not isinstance(error, api.error):
                    raise
        self._theme_epoch = epoch

    @property
    def capabilities(self) -> CapabilityProfile:
        if self._profile is None:
            raise BackendError(
                BackendErrorKind.FATAL,
                "capabilities",
                "capabilities are unavailable before initialization",
            )
        return self._profile

    @property
    def pair_evictions(self) -> int:
        return self._pair_evictions

    @property
    def titles_dropped(self) -> int:
        return self._titles_dropped

    @property
    def cleanup_errors(self) -> int:
        return self._cleanup_errors

    @property
    def initialized(self) -> bool:
        return self._initialized

    @property
    def shutdown_called(self) -> bool:
        return self._shutdown
