"""Bounded ``avui.record/v1`` application recording and headless replay."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Final, Mapping, cast

from avui import __version__
from avui.backend import CapabilityProfile, HeadlessBackend, HeadlessConfig
from avui.core import Point, Rect
from avui.core.persistence import JsonValue, exact_json_value
from avui.data import Sample
from avui.data.redaction import RedactionPolicy, Redactor
from avui.errors import PersistenceError
from avui.render import ClearOp, DisplayList, RunOp, Style
from avui.runtime import Event


RECORDING_SCHEMA: Final = "avui.record/v1"
RECORDING_METADATA_SCHEMA: Final = "avui.record-metadata/v1"
REPLAY_METADATA_SCHEMA: Final = "avui.replay-metadata/v1"
DEFAULT_MAX_RECORDING_BYTES: Final = 256 * 1024 * 1024
MINIMUM_MAX_RECORDING_BYTES: Final = 16 * 1024
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_STREAM_NAMES = ("inputs", "providers", "capabilities", "clock", "display")


class RecordingError(PersistenceError):
    """A recording is malformed, corrupt, unsafe, or cannot be reproduced."""


class RecordingIOError(RecordingError):
    """A recording path could not be read or written."""


def _canonical_bytes(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise RecordingError("recording content must be exact finite JSON") from error


def configuration_digest(configuration: object) -> str:
    """Return the stable digest stored in a recording header."""

    selected = exact_json_value(configuration, context="recording configuration")
    return f"sha256:{sha256(_canonical_bytes(selected)).hexdigest()}"


def _digest_document(document: Mapping[str, object]) -> str:
    selected = dict(document)
    selected.pop("integrity", None)
    return f"sha256:{sha256(_canonical_bytes(selected)).hexdigest()}"


def _text(value: object, name: str, maximum: int = 512) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or len(value.encode("utf-8")) > maximum
    ):
        raise RecordingError(f"recording {name} must be non-empty bounded text")
    return value


def _object(value: object, name: str) -> dict[str, object]:
    if type(value) is not dict or any(not isinstance(key, str) for key in value):
        raise RecordingError(f"recording {name} must be an object")
    return cast(dict[str, object], value)


def _exact_keys(value: Mapping[str, object], expected: set[str], name: str) -> None:
    if set(value) != expected:
        raise RecordingError(f"recording {name} has unknown or missing fields")


def _unsigned(value: object, name: str) -> int:
    if type(value) is not int or not 0 <= value <= 2**64 - 1:
        raise RecordingError(f"recording {name} must be an unsigned integer")
    return value


@dataclass(frozen=True, slots=True)
class RecordingMetadata:
    path: Path | None
    application_id: str
    application_version: str
    implementation_name: str
    implementation_version: str
    configuration_digest: str
    input_events: int
    provider_samples: int
    capability_profiles: int
    clock_ticks: int
    frames: int
    truncated: bool
    redaction_applied: bool
    size_bytes: int

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "$schema": RECORDING_METADATA_SCHEMA,
            "path": None if self.path is None else str(self.path),
            "recording_schema": RECORDING_SCHEMA,
            "application": {
                "id": self.application_id,
                "version": self.application_version,
            },
            "implementation": {
                "name": self.implementation_name,
                "version": self.implementation_version,
            },
            "configuration_digest": self.configuration_digest,
            "streams": {
                "inputs": self.input_events,
                "providers": self.provider_samples,
                "capabilities": self.capability_profiles,
                "clock": self.clock_ticks,
                "display": self.frames,
            },
            "truncated": self.truncated,
            "redaction_applied": self.redaction_applied,
            "size_bytes": self.size_bytes,
        }


@dataclass(frozen=True, slots=True)
class LoadedRecording:
    header: dict[str, JsonValue]
    inputs: tuple[Event, ...]
    providers: tuple[Sample, ...]
    capabilities: tuple[tuple[int, CapabilityProfile], ...]
    clock: tuple[tuple[int, int], ...]
    display: tuple[DisplayList, ...]
    truncated: bool
    redaction_applied: bool
    size_limit: int
    size_bytes: int
    integrity_digest: str
    path: Path | None = None

    @property
    def metadata(self) -> RecordingMetadata:
        application = cast(dict[str, JsonValue], self.header["application"])
        implementation = cast(dict[str, JsonValue], self.header["implementation"])
        return RecordingMetadata(
            self.path,
            cast(str, application["id"]),
            cast(str, application["version"]),
            cast(str, implementation["name"]),
            cast(str, implementation["version"]),
            cast(str, self.header["configuration_digest"]),
            len(self.inputs),
            len(self.providers),
            len(self.capabilities),
            len(self.clock),
            len(self.display),
            self.truncated,
            self.redaction_applied,
            self.size_bytes,
        )


@dataclass(frozen=True, slots=True)
class ReplayResult:
    ok: bool
    frames_verified: int
    first_divergent_frame: int | None
    reason: str | None
    truncated: bool
    recording: RecordingMetadata

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "$schema": REPLAY_METADATA_SCHEMA,
            "ok": self.ok,
            "mode": "verification",
            "frames_verified": self.frames_verified,
            "first_divergent_frame": self.first_divergent_frame,
            "reason": self.reason,
            "truncated": self.truncated,
            "live_sources_activated": False,
            "network_accessed": False,
            "recording": self.recording.to_json(),
        }


class ApplicationRecorder:
    """Capture the five deterministic application streams under one size bound."""

    def __init__(
        self,
        *,
        application_id: str,
        application_version: str,
        configuration: object,
        max_bytes: int = DEFAULT_MAX_RECORDING_BYTES,
        redaction_policy: RedactionPolicy | None = None,
        implementation_name: str = "avui-python",
        implementation_version: str = __version__,
    ) -> None:
        if type(max_bytes) is not int or not (
            MINIMUM_MAX_RECORDING_BYTES <= max_bytes <= DEFAULT_MAX_RECORDING_BYTES
        ):
            raise ValueError("recording max_bytes must be between 16 KiB and 256 MiB")
        self._redactor = Redactor(redaction_policy)
        raw_configuration = exact_json_value(
            configuration, context="recording configuration"
        )
        redacted_configuration = self._redactor.redact(raw_configuration)
        self._redaction_applied = redacted_configuration != raw_configuration
        self._header: dict[str, JsonValue] = {
            "implementation": {
                "name": _text(implementation_name, "implementation name"),
                "version": _text(implementation_version, "implementation version"),
            },
            "configuration_digest": configuration_digest(redacted_configuration),
            "application": {
                "id": _text(application_id, "application id"),
                "version": _text(application_version, "application version"),
            },
            "clock": {"kind": "monotonic", "unit": "ms"},
        }
        self._streams: dict[str, list[JsonValue]] = {name: [] for name in _STREAM_NAMES}
        self._max_bytes = max_bytes
        self._truncated = False
        self._last_capabilities: JsonValue | None = None
        self._finalized = False
        self._written_metadata: RecordingMetadata | None = None
        self._size_bytes = len(_canonical_bytes(self._document())) + 1
        if self._size_bytes > self._max_bytes:
            raise RecordingError("recording size bound cannot hold its metadata")

    @property
    def truncated(self) -> bool:
        return self._truncated

    @property
    def frames(self) -> int:
        return len(self._streams["display"])

    def _document(self, *, digest: str | None = None) -> dict[str, object]:
        return {
            "$schema": RECORDING_SCHEMA,
            "header": deepcopy(self._header),
            "streams": deepcopy(self._streams),
            "redaction": {
                "applied": self._redaction_applied,
                "policy": "default-redact",
            },
            "truncation": {
                "truncated": self._truncated,
                "reason": "size-limit" if self._truncated else None,
                "size_limit": self._max_bytes,
            },
            "integrity": {
                "algorithm": "sha256",
                "digest": digest or f"sha256:{'0' * 64}",
            },
        }

    def _append(self, additions: tuple[tuple[str, JsonValue], ...]) -> bool:
        if self._finalized:
            raise RecordingError("cannot capture after recording finalization")
        if self._truncated:
            return False
        delta = 0
        pending_counts: dict[str, int] = {}
        for name, value in additions:
            delta += len(_canonical_bytes(value))
            if self._streams[name] or pending_counts.get(name, 0):
                delta += 1
            pending_counts[name] = pending_counts.get(name, 0) + 1
        if self._size_bytes + delta <= self._max_bytes:
            for name, value in additions:
                self._streams[name].append(value)
            self._size_bytes += delta
            return True
        self._truncated = True
        self._size_bytes += 7
        if self._size_bytes > self._max_bytes:
            raise RecordingError(
                "recording size bound cannot hold its metadata and truncation marker"
            )
        return False

    def _redact(self, value: object) -> JsonValue:
        raw = exact_json_value(value, context="recording stream item")
        selected = self._redactor.redact(raw)
        if not self._redaction_applied and selected != raw:
            self._redaction_applied = True
            self._size_bytes -= 1
        return selected

    def capture_input(self, event: Event) -> bool:
        if not isinstance(event, Event):
            raise TypeError("recording input must be an Event")
        selected = self._redact(event.to_json())
        Event.from_json(selected)
        return self._append((("inputs", selected),))

    def capture_provider(self, sample: Sample) -> bool:
        if not isinstance(sample, Sample):
            raise TypeError("recording provider input must be a Sample")
        selected = self._redact(sample.to_json())
        Sample.from_json(selected)
        return self._append((("providers", selected),))

    def capture_capabilities(self, sequence: int, profile: CapabilityProfile) -> bool:
        selected_sequence = _unsigned(sequence, "capability sequence")
        if not isinstance(profile, CapabilityProfile):
            raise TypeError("recording capabilities must be a CapabilityProfile")
        selected_profile = self._redact(profile.to_json())
        CapabilityProfile.from_json(selected_profile)
        if selected_profile == self._last_capabilities:
            return True
        entry = cast(
            JsonValue,
            {"sequence": selected_sequence, "profile": selected_profile},
        )
        appended = self._append((("capabilities", entry),))
        if appended:
            self._last_capabilities = deepcopy(selected_profile)
        return appended

    def capture_frame(self, tick_ms: int, frame: DisplayList) -> bool:
        selected_tick = _unsigned(tick_ms, "clock tick")
        if not isinstance(frame, DisplayList):
            raise TypeError("recording frame must be a DisplayList")
        selected_frame = self._redact(frame.to_json())
        DisplayList.from_json(selected_frame)
        clock = cast(
            JsonValue,
            {"sequence": frame.seq, "tick_ms": selected_tick},
        )
        return self._append((("clock", clock), ("display", selected_frame)))

    def _encoded(self) -> bytes:
        document = self._document()
        digest = _digest_document(document)
        encoded = _canonical_bytes(self._document(digest=digest)) + b"\n"
        if len(encoded) != self._size_bytes:
            raise AssertionError("incremental recording size accounting diverged")
        if self._size_bytes > self._max_bytes:
            raise RecordingError("final recording exceeds its declared size bound")
        return encoded

    def finalize(self, path: Path) -> RecordingMetadata:
        if not isinstance(path, Path):
            raise TypeError("recording path must be a Path")
        if self._written_metadata is not None:
            if path != self._written_metadata.path:
                raise RecordingError("recording was already finalized to another path")
            return self._written_metadata
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        encoded = self._encoded()
        temporary_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "wb",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temporary_name = stream.name
                if os.name != "nt":
                    os.fchmod(stream.fileno(), 0o600)
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, path)
            temporary_name = None
            if os.name != "nt":
                path.chmod(0o600)
        except OSError as error:
            raise RecordingIOError(f"cannot write recording: {error}") from error
        finally:
            if temporary_name is not None:
                try:
                    Path(temporary_name).unlink()
                except OSError:
                    pass
        self._finalized = True
        loaded = load_recording(path, max_bytes=self._max_bytes)
        self._written_metadata = loaded.metadata
        return self._written_metadata


def _validate_header(value: object) -> dict[str, JsonValue]:
    header = _object(value, "header")
    _exact_keys(
        header,
        {"implementation", "configuration_digest", "application", "clock"},
        "header",
    )
    implementation = _object(header["implementation"], "implementation")
    _exact_keys(implementation, {"name", "version"}, "implementation")
    _text(implementation["name"], "implementation name")
    _text(implementation["version"], "implementation version")
    application = _object(header["application"], "application")
    _exact_keys(application, {"id", "version"}, "application")
    _text(application["id"], "application id")
    _text(application["version"], "application version")
    clock = _object(header["clock"], "clock header")
    _exact_keys(clock, {"kind", "unit"}, "clock header")
    if clock != {"kind": "monotonic", "unit": "ms"}:
        raise RecordingError("recording clock header is unsupported")
    digest = header["configuration_digest"]
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        raise RecordingError("recording configuration digest is invalid")
    return cast(
        dict[str, JsonValue],
        exact_json_value(header, context="recording header"),
    )


def _ordered_sequences(values: tuple[int, ...], name: str) -> None:
    if any(current <= previous for previous, current in zip(values, values[1:])):
        raise RecordingError(f"recording {name} sequence is not strictly increasing")


def decode_recording(payload: bytes, *, path: Path | None = None) -> LoadedRecording:
    try:
        document_value = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RecordingError(f"recording is not valid JSON: {error}") from error
    document = _object(document_value, "envelope")
    _exact_keys(
        document,
        {"$schema", "header", "streams", "redaction", "truncation", "integrity"},
        "envelope",
    )
    if document["$schema"] != RECORDING_SCHEMA:
        raise RecordingError(f"recording schema must be {RECORDING_SCHEMA!r}")
    integrity = _object(document["integrity"], "integrity")
    _exact_keys(integrity, {"algorithm", "digest"}, "integrity")
    if integrity["algorithm"] != "sha256":
        raise RecordingError("recording integrity algorithm is unsupported")
    digest = integrity["digest"]
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        raise RecordingError("recording integrity digest is invalid")
    if digest != _digest_document(document):
        raise RecordingError("recording integrity digest does not match its content")

    header = _validate_header(document["header"])
    redaction = _object(document["redaction"], "redaction")
    _exact_keys(redaction, {"applied", "policy"}, "redaction")
    if type(redaction["applied"]) is not bool:
        raise RecordingError("recording redaction applied flag must be boolean")
    if redaction["policy"] != "default-redact":
        raise RecordingError("recording redaction policy is unsupported")
    truncation = _object(document["truncation"], "truncation")
    _exact_keys(truncation, {"truncated", "reason", "size_limit"}, "truncation")
    truncated = truncation["truncated"]
    if type(truncated) is not bool:
        raise RecordingError("recording truncated flag must be boolean")
    if truncation["reason"] != ("size-limit" if truncated else None):
        raise RecordingError("recording truncation reason is inconsistent")
    size_limit = _unsigned(truncation["size_limit"], "size limit")
    if not MINIMUM_MAX_RECORDING_BYTES <= size_limit <= DEFAULT_MAX_RECORDING_BYTES:
        raise RecordingError("recording size limit is outside supported bounds")
    if len(payload) > size_limit:
        raise RecordingError("recording exceeds its declared size limit")

    streams = _object(document["streams"], "streams")
    _exact_keys(streams, set(_STREAM_NAMES), "streams")
    for name in _STREAM_NAMES:
        if type(streams[name]) is not list:
            raise RecordingError(f"recording stream {name!r} must be an array")

    inputs = tuple(
        Event.from_json(item) for item in cast(list[object], streams["inputs"])
    )
    providers = tuple(
        Sample.from_json(item) for item in cast(list[object], streams["providers"])
    )
    capabilities: list[tuple[int, CapabilityProfile]] = []
    for raw_entry in cast(list[object], streams["capabilities"]):
        entry = _object(raw_entry, "capability entry")
        _exact_keys(entry, {"sequence", "profile"}, "capability entry")
        capabilities.append(
            (
                _unsigned(entry["sequence"], "capability sequence"),
                CapabilityProfile.from_json(entry["profile"]),
            )
        )
    clock: list[tuple[int, int]] = []
    for raw_entry in cast(list[object], streams["clock"]):
        entry = _object(raw_entry, "clock entry")
        _exact_keys(entry, {"sequence", "tick_ms"}, "clock entry")
        clock.append(
            (
                _unsigned(entry["sequence"], "clock sequence"),
                _unsigned(entry["tick_ms"], "clock tick"),
            )
        )
    display = tuple(
        DisplayList.from_json(item) for item in cast(list[object], streams["display"])
    )
    _ordered_sequences(tuple(event.seq for event in inputs), "input")
    _ordered_sequences(tuple(sample.sequence for sample in providers), "provider")
    _ordered_sequences(
        tuple(sequence for sequence, _profile in capabilities), "capability"
    )
    _ordered_sequences(tuple(sequence for sequence, _tick in clock), "clock")
    _ordered_sequences(tuple(frame.seq for frame in display), "display")
    if tuple(sequence for sequence, _tick in clock) != tuple(
        frame.seq for frame in display
    ):
        raise RecordingError("recording clock and display streams are not aligned")

    return LoadedRecording(
        header,
        inputs,
        providers,
        tuple(capabilities),
        tuple(clock),
        display,
        truncated,
        redaction["applied"],
        size_limit,
        len(payload),
        digest,
        path,
    )


def load_recording(
    path: Path, *, max_bytes: int = DEFAULT_MAX_RECORDING_BYTES
) -> LoadedRecording:
    if not isinstance(path, Path):
        raise TypeError("recording path must be a Path")
    if type(max_bytes) is not int or not (
        MINIMUM_MAX_RECORDING_BYTES <= max_bytes <= DEFAULT_MAX_RECORDING_BYTES
    ):
        raise ValueError("recording read bound is invalid")
    try:
        size = path.stat().st_size
        if size > max_bytes:
            raise RecordingError("recording exceeds the configured read bound")
        payload = path.read_bytes()
    except OSError as error:
        raise RecordingIOError(f"cannot read recording: {error}") from error
    return decode_recording(payload, path=path)


def _apply_frame(backend: HeadlessBackend, frame: DisplayList) -> DisplayList:
    backend.initialize()
    try:
        backend.begin_transaction()
        backend.clear_region(Rect(Point(), frame.size), Style())
        for operation in frame.ops:
            if isinstance(operation, RunOp):
                backend.write_run(operation.at, operation.style, operation.cells)
            elif isinstance(operation, ClearOp):
                backend.clear_region(operation.rect, operation.style)
        if frame.cursor is None:
            backend.hide_cursor()
        else:
            backend.set_cursor(frame.cursor)
        if frame.title is not None:
            backend.set_title(frame.title)
        if not backend.commit():
            raise RecordingError("headless replay commit was rejected")
        return replace(
            backend.snapshot(),
            seq=frame.seq,
            epoch=frame.epoch,
            cursor=frame.cursor,
        )
    finally:
        backend.shutdown()


def verify_recording(recording: LoadedRecording) -> ReplayResult:
    if not isinstance(recording, LoadedRecording):
        raise TypeError("replay requires a LoadedRecording")
    if not recording.display:
        return ReplayResult(
            False,
            0,
            None,
            "recording contains no display frames",
            recording.truncated,
            recording.metadata,
        )
    for index, expected in enumerate(recording.display):
        try:
            actual = _apply_frame(
                HeadlessBackend(HeadlessConfig(expected.size, max_recorded_frames=1)),
                expected,
            )
        except Exception as error:
            return ReplayResult(
                False,
                index,
                index,
                str(error),
                recording.truncated,
                recording.metadata,
            )
        if actual.serialize() != expected.serialize():
            return ReplayResult(
                False,
                index,
                index,
                "replayed display list diverged from the recorded frame",
                recording.truncated,
                recording.metadata,
            )
    return ReplayResult(
        True,
        len(recording.display),
        None,
        None,
        recording.truncated,
        recording.metadata,
    )


__all__ = [
    "DEFAULT_MAX_RECORDING_BYTES",
    "MINIMUM_MAX_RECORDING_BYTES",
    "RECORDING_METADATA_SCHEMA",
    "RECORDING_SCHEMA",
    "REPLAY_METADATA_SCHEMA",
    "ApplicationRecorder",
    "LoadedRecording",
    "RecordingError",
    "RecordingIOError",
    "RecordingMetadata",
    "ReplayResult",
    "configuration_digest",
    "decode_recording",
    "load_recording",
    "verify_recording",
]
