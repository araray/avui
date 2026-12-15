"""Bounded terminal probes and the defensive per-TERM cache."""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import stat
import time
from typing import Any, Protocol

from .ansi_vt import ReadResult, ReadStatus
from .base import BackendError, BackendErrorKind
from .capabilities import AmbiguousWidth, KeyboardProtocol, PixelSize
from .discovery import ActiveProbeResults


MAX_PROBE_BYTES = 64 * 1024
MAX_CACHE_BYTES = 64 * 1024
MAX_CACHE_ENTRIES = 64
MAX_PROBE_TIMEOUT_MS = 100
MAX_TERMINAL_KEY_BYTES = 256
MAX_TERMINAL_PROGRAM_BYTES = 256


class ProbeTransport(Protocol):
    def read(self, max_bytes: int) -> ReadResult: ...

    def wait_readable(self, timeout_ms: int) -> bool: ...

    def write_all(self, data: bytes) -> bool: ...


class ProbeRun:
    __slots__ = ("end_of_input", "preserved_input", "results")

    def __init__(
        self,
        results: ActiveProbeResults,
        preserved_input: bytes = b"",
        *,
        end_of_input: bool = False,
    ) -> None:
        self.results = results
        self.preserved_input = preserved_input
        self.end_of_input = end_of_input


def _digits_and_semicolons(value: bytes) -> bool:
    return bool(value) and all(
        0x30 <= byte <= 0x39 or byte == 0x3B for byte in value
    )


def _parse_positive(value: bytes) -> int | None:
    if not value or any(byte < 0x30 or byte > 0x39 for byte in value):
        return None
    parsed = int(value)
    return parsed if parsed > 0 else None


def _parse_position(value: bytes) -> tuple[int, int] | None:
    if value.count(b";") != 1:
        return None
    row_bytes, column_bytes = value.split(b";", 1)
    row = _parse_positive(row_bytes)
    column = _parse_positive(column_bytes)
    return None if row is None or column is None else (row, column)


def _parse_mode_reply(value: bytes) -> tuple[int, int] | None:
    """Parse an exact DECRQM ``?<mode>;<setting>$`` reply body."""

    if not value.startswith(b"?"):
        return None
    rest = value[1:]
    if not rest.endswith(b"$"):
        return None
    fields = rest[:-1].split(b";")
    if len(fields) != 2 or len(fields[1]) != 1:
        return None
    mode = _parse_positive(fields[0])
    setting = fields[1][0]
    if mode is None or not 0x30 <= setting <= 0x39:
        return None
    return (mode, setting - 0x30)


def _parse_window_report(value: bytes) -> PixelSize | None:
    """Parse an exact in-band ``48;<rows>;<cols>;<ph>;<pw>`` report body."""

    fields = value.split(b";")
    if len(fields) != 5 or _parse_positive(fields[0]) != 48:
        return None
    pixel_height = _parse_positive(fields[3])
    pixel_width = _parse_positive(fields[4])
    if _parse_positive(fields[1]) is None or _parse_positive(fields[2]) is None:
        return None
    if pixel_height is None or pixel_width is None:
        return None
    return PixelSize(pixel_width, pixel_height)


def _safe_program(value: bytes) -> str | None:
    if (
        not value
        or len(value) > MAX_TERMINAL_PROGRAM_BYTES
        or any(byte < 0x20 or byte > 0x7E for byte in value)
    ):
        return None
    return value.decode("ascii")


def parse_probe_responses(
    data: bytes,
    *,
    width_requested: bool,
    modes_requested: bool = False,
) -> ProbeRun:
    """Consume only exact probe replies and preserve unrelated user input."""

    if not isinstance(data, bytes):
        raise TypeError("probe input must be bytes")
    if type(width_requested) is not bool:
        raise TypeError("width_requested must be a boolean")
    if type(modes_requested) is not bool:
        raise TypeError("modes_requested must be a boolean")
    if len(data) > MAX_PROBE_BYTES:
        raise ValueError("probe input exceeds the configured bound")

    preserved = bytearray()
    positions: list[tuple[int, int]] = []
    da1 = False
    xtversion = False
    kitty = False
    modes_replied = False
    cursor_control: bool | None = None
    terminal_program: str | None = None
    synchronized_output: bool | None = None
    hyperlinks: bool | None = None
    clipboard: bool | None = None
    in_band_resize: bool | None = None
    pixel_size: PixelSize | None = None
    keyboard_protocol: KeyboardProtocol | None = None
    offset = 0
    while offset < len(data):
        if data[offset] != 0x1B or offset + 1 >= len(data):
            preserved.append(data[offset])
            offset += 1
            continue
        if data[offset + 1] == 0x5B:
            final = offset + 2
            while final < len(data) and not 0x40 <= data[final] <= 0x7E:
                final += 1
            if final >= len(data):
                preserved.extend(data[offset:])
                break
            body = data[offset + 2 : final]
            final_byte = data[final]
            consumed = False
            if (
                final_byte == ord("c")
                and body.startswith(b"?")
                and _digits_and_semicolons(body[1:])
            ):
                da1 = True
                cursor_control = True
                consumed = True
            elif (
                final_byte == ord("u")
                and body.startswith(b"?")
                and _digits_and_semicolons(body[1:])
            ):
                kitty = True
                keyboard_protocol = KeyboardProtocol.KITTY
                consumed = True
            elif final_byte == ord("R") and width_requested:
                position = _parse_position(body)
                if position is not None:
                    positions.append(position)
                    consumed = True
            elif final_byte == ord("y") and modes_requested:
                reply = _parse_mode_reply(body)
                if reply is not None and reply[0] in (2026, 2048):
                    mode, setting = reply
                    affirmed = setting in (1, 2, 3)
                    modes_replied = True
                    if mode == 2026:
                        synchronized_output = affirmed
                    else:
                        in_band_resize = affirmed
                    consumed = True
            elif final_byte == ord("t") and modes_requested:
                report = _parse_window_report(body)
                if report is not None:
                    pixel_size = report
                    modes_replied = True
                    consumed = True
            if not consumed:
                preserved.extend(data[offset : final + 1])
            offset = final + 1
            continue
        if data[offset + 1] == 0x50:
            end = data.find(b"\x1b\\", offset + 2)
            if end < 0:
                preserved.extend(data[offset:])
                break
            body = data[offset + 2 : end]
            program = _safe_program(body[2:]) if body.startswith(b">|") else None
            if program is None:
                preserved.extend(data[offset : end + 2])
            else:
                xtversion = True
                terminal_program = program
                lowered = program.lower()
                modern = any(
                    marker in lowered
                    for marker in ("kitty", "wezterm", "foot", "iterm")
                )
                link_capable = modern or "vte" in lowered
                # BCK-017: a DECRQSS reply outranks name inference; the
                # marker only fills the gap when no query answered.
                if modern and synchronized_output is None:
                    synchronized_output = True
                if link_capable:
                    hyperlinks = True
                if modern:
                    # BCK-020: OSC52 clipboard affirms on the modern
                    # marker set only (D19.6); vte stays unaffirmed.
                    clipboard = True
            offset = end + 2
            continue
        preserved.append(data[offset])
        offset += 1

    emoji_wide: bool | None = None
    ambiguous_width: AmbiguousWidth | None = None
    width = False
    if (
        width_requested
        and len(positions) >= 2
        and positions[0][0] == positions[1][0]
    ):
        emoji_columns = positions[0][1] - 1
        ambiguous_columns = positions[1][1] - positions[0][1]
        if emoji_columns in (1, 2) and ambiguous_columns in (1, 2):
            emoji_wide = emoji_columns == 2
            ambiguous_width = (
                AmbiguousWidth.WIDE
                if ambiguous_columns == 2
                else AmbiguousWidth.NARROW
            )
            width = True

    completed = tuple(
        name
        for name, observed in (
            ("da1", da1),
            ("xtversion", xtversion),
            ("width", width),
            ("kitty-keyboard", kitty),
            ("modes", modes_replied),
        )
        if observed
    )
    return ProbeRun(
        ActiveProbeResults(
            enabled=True,
            completed=completed,
            cursor_control=cursor_control,
            emoji_wide=emoji_wide,
            ambiguous_width=ambiguous_width,
            keyboard_protocol=keyboard_protocol,
            synchronized_output=synchronized_output,
            hyperlinks=hyperlinks,
            clipboard=clipboard,
            terminal_program=terminal_program,
            in_band_resize=in_band_resize,
            pixel_size=pixel_size,
        ),
        bytes(preserved),
    )


def probe_query(*, width: bool, modes: bool = False) -> bytes:
    if type(width) is not bool:
        raise TypeError("width must be a boolean")
    if type(modes) is not bool:
        raise TypeError("modes must be a boolean")
    query = bytearray(b"\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m\x1b[c\x1b[>q")
    if width:
        query.extend("\x1b7\x1b[1;1H😀\x1b[6n¡\x1b[6n\x1b8".encode())
    if modes:
        # BCK-017/018: bounded DECRQSS mode queries. Apple_Terminal is
        # suppressed by the caller, which never sets modes=True for it.
        query.extend(b"\x1b[?2026$p\x1b[?2048$p")
    query.extend(b"\x1b[?u")
    return bytes(query)


def run_active_probes(
    transport: ProbeTransport,
    *,
    timeout_ms: int,
    probe_width: bool,
    probe_modes: bool = False,
) -> ProbeRun:
    """Run one bounded probe batch without allowing resize to spin it."""

    if type(timeout_ms) is not int or timeout_ms <= 0:
        raise ValueError("active probe timeout must be a positive integer")
    if timeout_ms > MAX_PROBE_TIMEOUT_MS:
        raise ValueError(
            "active probe timeout must stay within the 100 ms budget"
        )
    if type(probe_width) is not bool:
        raise TypeError("probe_width must be a boolean")
    if type(probe_modes) is not bool:
        raise TypeError("probe_modes must be a boolean")
    empty = ProbeRun(ActiveProbeResults(enabled=True))
    if not transport.write_all(probe_query(width=probe_width, modes=probe_modes)):
        return empty

    received = bytearray()
    end_of_input = False
    deadline_ns = time.monotonic_ns() + timeout_ms * 1_000_000
    while len(received) < MAX_PROBE_BYTES:
        maximum = min(4096, MAX_PROBE_BYTES - len(received))
        result = transport.read(maximum)
        if not isinstance(result, ReadResult):
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "terminal returned an invalid active-probe read result",
            )
        if result.status is ReadStatus.DATA:
            if len(result.data) > maximum:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "initialize",
                    "terminal exceeded the active-probe input bound",
                )
            received.extend(result.data)
            continue
        if result.status is ReadStatus.END_OF_INPUT:
            end_of_input = True
            break
        remaining_ns = deadline_ns - time.monotonic_ns()
        if remaining_ns <= 0:
            break
        remaining_ms = max(1, (remaining_ns + 999_999) // 1_000_000)
        if not transport.wait_readable(remaining_ms):
            break
    parsed = parse_probe_responses(
        bytes(received),
        width_requested=probe_width,
        modes_requested=probe_modes,
    )
    parsed.end_of_input = end_of_input
    return parsed


def default_probe_cache_path() -> Path | None:
    selected = os.environ.get("XDG_CACHE_HOME")
    if selected:
        return Path(selected) / "avui" / "terminal-probes.json"
    selected = os.environ.get("HOME")
    if selected:
        return Path(selected) / ".cache" / "avui" / "terminal-probes.json"
    return None


def _read_cache_bytes(path: Path) -> bytes | None:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        expected_uid = os.geteuid() if hasattr(os, "geteuid") else info.st_uid
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != expected_uid
            or info.st_mode & 0o022
            or info.st_size < 0
            or info.st_size > MAX_CACHE_BYTES
        ):
            return None
        chunks = bytearray()
        while len(chunks) < info.st_size:
            try:
                chunk = os.read(descriptor, info.st_size - len(chunks))
            except InterruptedError:
                continue
            if not chunk:
                return None
            chunks.extend(chunk)
        return bytes(chunks)
    except OSError:
        return None
    finally:
        _close_quietly(descriptor)


def _cache_document(path: Path) -> dict[str, Any] | None:
    payload = _read_cache_bytes(path)
    if payload is None:
        return None
    try:
        document = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(document, dict)
        or type(document.get("version")) is not int
        or document.get("version") != 1
    ):
        return None
    entries = document.get("entries")
    if not isinstance(entries, dict):
        return None
    return document


def _probe_to_json(results: ActiveProbeResults) -> dict[str, object]:
    value: dict[str, object] = {"completed": list(results.completed)}
    for name in (
        "cursor_control",
        "emoji_wide",
        "synchronized_output",
        "hyperlinks",
        "clipboard",
        "terminal_program",
        "in_band_resize",
    ):
        selected = getattr(results, name)
        if selected is not None:
            value[name] = selected
    if results.ambiguous_width is not None:
        value["ambiguous_width"] = results.ambiguous_width.value
    if results.keyboard_protocol is not None:
        value["keyboard_protocol"] = results.keyboard_protocol.value
    if results.pixel_size is not None:
        value["pixel_size"] = {
            "width": results.pixel_size.width,
            "height": results.pixel_size.height,
        }
    return value


def _cached_optional_bool(value: Mapping[str, object], name: str) -> bool | None:
    selected = value.get(name)
    if selected is None:
        return None
    if type(selected) is not bool:
        raise ValueError(f"cached {name} must be a boolean")
    return selected


def _probe_from_json(value: object) -> ActiveProbeResults | None:
    if not isinstance(value, Mapping):
        return None
    completed_value = value.get("completed")
    if not isinstance(completed_value, list) or any(
        not isinstance(name, str) for name in completed_value
    ):
        return None
    try:
        ambiguous_value = value.get("ambiguous_width")
        ambiguous = (
            None
            if ambiguous_value is None
            else AmbiguousWidth(ambiguous_value)
        )
        keyboard_value = value.get("keyboard_protocol")
        keyboard = (
            None
            if keyboard_value is None
            else KeyboardProtocol(keyboard_value)
        )
        program_value = value.get("terminal_program")
        if program_value is not None and not isinstance(program_value, str):
            return None
        pixel_value = value.get("pixel_size")
        pixel = None
        if pixel_value is not None:
            if not isinstance(pixel_value, Mapping):
                return None
            pixel_width = pixel_value.get("width")
            pixel_height = pixel_value.get("height")
            if (
                type(pixel_width) is not int
                or type(pixel_height) is not int
            ):
                return None
            pixel = PixelSize(pixel_width, pixel_height)
        return ActiveProbeResults(
            cached=True,
            completed=tuple(completed_value),
            cursor_control=_cached_optional_bool(value, "cursor_control"),
            emoji_wide=_cached_optional_bool(value, "emoji_wide"),
            ambiguous_width=ambiguous,
            keyboard_protocol=keyboard,
            synchronized_output=_cached_optional_bool(
                value,
                "synchronized_output",
            ),
            hyperlinks=_cached_optional_bool(value, "hyperlinks"),
            clipboard=_cached_optional_bool(value, "clipboard"),
            terminal_program=program_value,
            in_band_resize=_cached_optional_bool(value, "in_band_resize"),
            pixel_size=pixel,
        )
    except (TypeError, ValueError):
        return None


def load_probe_cache(path: Path, terminal_key: str) -> ActiveProbeResults | None:
    if (
        not isinstance(path, Path)
        or not isinstance(terminal_key, str)
        or not terminal_key
        or len(terminal_key.encode("utf-8")) > MAX_TERMINAL_KEY_BYTES
    ):
        return None
    document = _cache_document(path)
    if document is None:
        return None
    entries = document["entries"]
    assert isinstance(entries, dict)
    return _probe_from_json(entries.get(terminal_key))


def _secure_parent(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    expected_uid = os.geteuid() if hasattr(os, "geteuid") else info.st_uid
    return bool(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == expected_uid
        and not info.st_mode & 0o022
    )


def _write_all(descriptor: int, data: bytes) -> bool:
    offset = 0
    while offset < len(data):
        try:
            written = os.write(descriptor, data[offset:])
        except InterruptedError:
            continue
        except OSError:
            return False
        if written <= 0:
            return False
        offset += written
    return True


def _close_quietly(descriptor: int) -> None:
    try:
        os.close(descriptor)
    except OSError:
        return


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        return


def store_probe_cache(
    path: Path,
    terminal_key: str,
    results: ActiveProbeResults,
) -> None:
    """Best-effort atomic cache storage; every failure degrades silently."""

    if (
        not isinstance(path, Path)
        or not isinstance(terminal_key, str)
        or not terminal_key
        or len(terminal_key.encode("utf-8")) > MAX_TERMINAL_KEY_BYTES
        or not isinstance(results, ActiveProbeResults)
        or not results.completed
    ):
        return
    temporary: Path | None = None
    descriptor = -1
    try:
        parent = path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _secure_parent(parent):
            return
        document = _cache_document(path) or {"version": 1, "entries": {}}
        entries = document["entries"]
        if not isinstance(entries, dict):
            return
        entries[terminal_key] = _probe_to_json(results)
        while len(entries) > MAX_CACHE_ENTRIES:
            selected = next(iter(entries))
            if selected == terminal_key and len(entries) > 1:
                selected = next(key for key in entries if key != terminal_key)
            del entries[selected]
        payload = json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        if len(payload) > MAX_CACHE_BYTES:
            return
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
        )
        for attempt in range(8):
            candidate = path.with_name(
                f"{path.name}.tmp.{os.getpid()}.{attempt}"
            )
            try:
                descriptor = os.open(candidate, flags, 0o600)
            except FileExistsError:
                continue
            temporary = candidate
            break
        if descriptor < 0 or temporary is None:
            return
        if not _write_all(descriptor, payload):
            return
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, path)
        temporary = None
    except (OSError, TypeError, ValueError):
        return
    finally:
        if descriptor >= 0:
            _close_quietly(descriptor)
        if temporary is not None:
            _unlink_quietly(temporary)


__all__ = [
    "ProbeRun",
    "default_probe_cache_path",
    "load_probe_cache",
    "parse_probe_responses",
    "probe_query",
    "run_active_probes",
    "store_probe_cache",
]
