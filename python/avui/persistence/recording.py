"""Bounded ``avui.record/v1`` application recording and headless replay."""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from copy import deepcopy
import importlib
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from typing import TYPE_CHECKING, Callable, Final, Iterator, Mapping, Protocol, cast
from urllib.parse import unquote

from avui import __version__
from avui.backend import CapabilityProfile, HeadlessBackend, HeadlessConfig
from avui.core import Point, Rect, Size
from avui.core.persistence import JsonValue, exact_json_value
from avui.data import Sample, SampleQuality
from avui.data.provider import PollResult, Provider, ProviderMode
from avui.data.provider_registry import ProviderRegistration
from avui.data.redaction import REDACTION_MASK, RedactionPolicy, Redactor
from avui.errors import PersistenceError
from avui.render import ClearOp, DisplayList, RunOp, Style
from avui.runtime import Event, VirtualClock

if TYPE_CHECKING:
    from avui.control.recording import LoadedProtocolRecording, ProtocolRecorder
    from avui.config import (
        ConstructionPlan,
        DeclarativeRuntimeHost,
        SecurityValidationOptions,
        SourceDocument,
    )
    from avui.data.provider import ProviderConfig
    from avui.data.provider_registry import (
        ProviderFactoryServices,
        ProviderRegistry,
    )


RECORDING_SCHEMA: Final = "avui.record/v1"
RECORDING_METADATA_SCHEMA: Final = "avui.record-metadata/v1"
REPLAY_METADATA_SCHEMA: Final = "avui.replay-metadata/v1"
DEFAULT_MAX_RECORDING_BYTES: Final = 256 * 1024 * 1024
MINIMUM_MAX_RECORDING_BYTES: Final = 16 * 1024
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_STREAM_NAMES: Final[tuple[str, ...]] = (
    "inputs",
    "providers",
    "capabilities",
    "clock",
    "display",
)
# A1 (AVUI-A11Y-004): optional semantic-tree snapshot stream. The key is
# emitted once a snapshot is captured and accepted as absent on load, so
# recordings written before the stream existed still load.
_SEMANTIC_STREAM_NAME: Final[str] = "semantic"
SEMANTIC_SNAPSHOT_SCHEMA: Final = "avui.semantic/v1"

# Replay mode selector and reconstruction kinds (ADR-0003 §1/§6).
REPLAY_MODE_AUTO: Final = "auto"
REPLAY_MODE_STORED: Final = "stored"
REPLAY_MODE_RECONSTRUCT: Final = "reconstruct"
REPLAY_MODES: Final = (REPLAY_MODE_AUTO, REPLAY_MODE_STORED, REPLAY_MODE_RECONSTRUCT)

# Stable replay outcome codes (ADR-0003 §6 failure table).
OUTCOME_VERIFIED: Final = "verified"
OUTCOME_DIVERGED: Final = "diverged"
OUTCOME_VERIFIED_STORED: Final = "verified-stored"
OUTCOME_DIVERGED_STORED: Final = "diverged-stored"
OUTCOME_RECONSTRUCTION_UNAVAILABLE: Final = "reconstruction-unavailable"
OUTCOME_INVALID_RECORDING: Final = "invalid-recording"
OUTCOME_NO_FRAMES: Final = "no-frames"


class RecordingError(PersistenceError):
    """A recording is malformed, corrupt, unsafe, or cannot be reproduced."""


class RecordingIOError(RecordingError):
    """A recording path could not be read or written."""


@dataclass(frozen=True, slots=True)
class ReconstructionContract:
    """The embedded self-contained reconstruction section (ADR-0003 §2)."""

    kind: str
    schema: str | None = None
    redacted: bool = False
    persistence_seed_applied: bool = False
    document: dict[str, JsonValue] | None = None

    @property
    def reconstructable(self) -> bool:
        return self.kind == "declarative" and self.document is not None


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


def _digest_document(document: Mapping[str, object], *, legacy: bool = False) -> str:
    selected = dict(document)
    if legacy:
        # Early v1 writers excluded this whole member. Read those files only
        # after validating the algorithm and the exact shape of the member.
        selected.pop("integrity")
    else:
        selected["integrity"] = {"algorithm": "sha256", "digest": "sha256:" + "0" * 64}
    return f"sha256:{sha256(_canonical_bytes(selected)).hexdigest()}"


def _embedded_reconstruction_document(
    configuration: JsonValue, document: object | None
) -> tuple[JsonValue, str] | None:
    """Resolve the normalized document embedded for reconstruction (ADR-0003 §2)."""

    selected: object
    if document is not None:
        selected = document
    elif (
        isinstance(configuration, dict)
        and configuration.get("schema") == "avui.app/v1"
    ):
        # The ordinary declarative hosts pass their already-validated normalized
        # application document as the recording configuration; it embeds directly.
        selected = configuration
    else:
        return None
    value = exact_json_value(selected, context="recording reconstruction document")
    if not isinstance(value, dict):
        raise RecordingError("recording reconstruction document must be an object")
    schema = value.get("schema")
    if (
        not isinstance(schema, str)
        or not schema
        or len(schema.encode("utf-8")) > 128
        or "\x00" in schema
    ):
        raise RecordingError("recording reconstruction document schema is invalid")
    return value, schema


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
    semantic_snapshots: int
    size_bytes: int
    reconstructable: bool = False
    reconstruction_redacted: bool = False

    def to_json(self) -> dict[str, JsonValue]:
        streams: dict[str, JsonValue] = {
            "inputs": self.input_events,
            "providers": self.provider_samples,
            "capabilities": self.capability_profiles,
            "clock": self.clock_ticks,
            "display": self.frames,
        }
        if self.semantic_snapshots:
            # Mirrors the optional envelope stream: the count appears only
            # once a semantic snapshot exists, so a recording without
            # semantic capture keeps the pre-A11Y-004 metadata document.
            streams["semantic"] = self.semantic_snapshots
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
            "streams": streams,
            "truncated": self.truncated,
            "redaction_applied": self.redaction_applied,
            "size_bytes": self.size_bytes,
            "reconstructable": self.reconstructable,
            "reconstruction_redacted": self.reconstruction_redacted,
        }


@dataclass(frozen=True, slots=True)
class LoadedRecording:
    header: dict[str, JsonValue]
    inputs: tuple[Event, ...]
    providers: tuple[Sample, ...]
    capabilities: tuple[tuple[int, CapabilityProfile], ...]
    clock: tuple[tuple[int, int], ...]
    display: tuple[DisplayList, ...]
    semantic: tuple[tuple[int, int, dict[str, JsonValue]], ...]
    truncated: bool
    redaction_applied: bool
    size_limit: int
    size_bytes: int
    integrity_digest: str
    path: Path | None = None
    reconstruction: ReconstructionContract | None = None
    wall_clock_observed: bool = False

    protocol: dict[str, LoadedProtocolRecording] = field(default_factory=dict)

    @property
    def metadata(self) -> RecordingMetadata:
        application = cast(dict[str, JsonValue], self.header["application"])
        implementation = cast(dict[str, JsonValue], self.header["implementation"])
        reconstruction = self.reconstruction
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
            len(self.semantic),
            self.size_bytes,
            reconstruction.reconstructable if reconstruction else False,
            reconstruction.redacted if reconstruction else False,
        )


@dataclass(frozen=True, slots=True)
class ReplayResult:
    ok: bool
    frames_verified: int
    first_divergent_frame: int | None
    reason: str | None
    truncated: bool
    recording: RecordingMetadata
    outcome: str = OUTCOME_DIVERGED_STORED
    mode: str = "verification"
    strategy: str = "stored"
    reconstructable: bool = False
    redacted: bool = False
    determinism_wall_clock_observed: bool = False

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "$schema": REPLAY_METADATA_SCHEMA,
            "ok": self.ok,
            "outcome": self.outcome,
            "mode": self.mode,
            "strategy": self.strategy,
            "reconstructable": self.reconstructable,
            "redacted": self.redacted,
            "determinism_wall_clock_observed": self.determinism_wall_clock_observed,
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
        document: object | None = None,
        persistence_seed_applied: bool = False,
        wall_clock_observed: bool = False,
        max_bytes: int = DEFAULT_MAX_RECORDING_BYTES,
        redaction_policy: RedactionPolicy | None = None,
        implementation_name: str = "avui-python",
        implementation_version: str = __version__,
    ) -> None:
        if type(max_bytes) is not int or not (
            MINIMUM_MAX_RECORDING_BYTES <= max_bytes <= DEFAULT_MAX_RECORDING_BYTES
        ):
            raise ValueError("recording max_bytes must be between 16 KiB and 256 MiB")
        if type(persistence_seed_applied) is not bool:
            raise TypeError("recording persistence_seed_applied must be a boolean")
        if type(wall_clock_observed) is not bool:
            raise TypeError("recording wall_clock_observed must be a boolean")
        self._redactor = Redactor(redaction_policy)
        raw_configuration = exact_json_value(
            configuration, context="recording configuration"
        )
        embedded = _embedded_reconstruction_document(raw_configuration, document)
        if embedded is None:
            raw_document: JsonValue | None = None
            redacted_document: JsonValue | None = None
            digest_source = raw_configuration
            reconstruction_kind = "none"
            document_schema: str | None = None
        else:
            raw_document, document_schema = embedded
            redacted_document = self._redact_reconstruction_document(raw_document)
            digest_source = redacted_document
            reconstruction_kind = "declarative"
        redacted_configuration = self._redactor.redact(raw_configuration)
        document_redacted = redacted_document is not None and (
            redacted_document != raw_document
        )
        self._redaction_applied = (
            redacted_configuration != raw_configuration or document_redacted
        )
        self._reconstruction = ReconstructionContract(
            kind=reconstruction_kind,
            schema=document_schema,
            redacted=document_redacted,
            persistence_seed_applied=persistence_seed_applied,
            document=cast(
                "dict[str, JsonValue] | None",
                deepcopy(redacted_document) if redacted_document is not None else None,
            ),
        )
        header: dict[str, JsonValue] = {
            "implementation": {
                "name": _text(implementation_name, "implementation name"),
                "version": _text(implementation_version, "implementation version"),
            },
            "configuration_digest": configuration_digest(digest_source),
            "application": {
                "id": _text(application_id, "application id"),
                "version": _text(application_version, "application version"),
            },
            "clock": {"kind": "monotonic", "unit": "ms"},
        }
        if wall_clock_observed:
            header["determinism"] = {"wall_clock_observed": True}
        self._header = header
        self._protocol: dict[str, dict[str, object]] = {}
        self._streams: dict[str, list[JsonValue]] = {
            name: [] for name in (*_STREAM_NAMES, _SEMANTIC_STREAM_NAME)
        }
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
    def reconstruction(self) -> ReconstructionContract:
        """The reconstruction section this recording will carry (ADR-0003)."""

        return self._reconstruction

    def _redact_reconstruction_document(self, document: JsonValue) -> JsonValue:
        """Redact the embedded document with schema-valid placeholders.

        The shared redaction filter masks every value under a sensitive key.
        ADR-0003 §4 requires placeholders to remain valid against the
        application schema, so a non-string scalar (a boolean or numeric
        structural flag such as ``password: false``) keeps its original
        value: it cannot carry a secret value. String, list, and object
        values keep the shared masked placeholder.
        """

        return _restore_structural_scalars(
            document, self._redactor.redact(document)
        )

    @property
    def frames(self) -> int:
        return len(self._streams["display"])

    @property
    def semantic_entries(self) -> tuple[tuple[int, int, dict[str, JsonValue]], ...]:
        """Captured semantic snapshots as (sequence, tick, tree) tuples."""

        entries: list[tuple[int, int, dict[str, JsonValue]]] = []
        for raw in self._streams[_SEMANTIC_STREAM_NAME]:
            entry = cast("dict[str, JsonValue]", raw)
            entries.append(
                (
                    cast(int, entry["sequence"]),
                    cast(int, entry["tick_ms"]),
                    cast("dict[str, JsonValue]", entry["tree"]),
                )
            )
        return tuple(entries)

    def _streams_document(self) -> dict[str, JsonValue]:
        # The semantic stream key is emitted only once a snapshot exists so
        # recordings without semantic capture stay byte-identical to the
        # pre-A11Y-004 envelope (existing golden digests keep validating).
        streams: dict[str, JsonValue] = {
            name: deepcopy(self._streams[name]) for name in _STREAM_NAMES
        }
        if self._streams[_SEMANTIC_STREAM_NAME]:
            streams[_SEMANTIC_STREAM_NAME] = deepcopy(
                self._streams[_SEMANTIC_STREAM_NAME]
            )
        return streams

    def _document(self, *, digest: str | None = None) -> dict[str, object]:
        document: dict[str, object] = {
            "$schema": RECORDING_SCHEMA,
            "header": deepcopy(self._header),
            "streams": self._streams_document(),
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
        reconstruction = self._reconstruction
        if reconstruction.kind == "declarative":
            document["reconstruction"] = {
                "kind": "declarative",
                "schema": reconstruction.schema,
                "redacted": reconstruction.redacted,
                "persistence_seed_applied": reconstruction.persistence_seed_applied,
                "document": deepcopy(reconstruction.document),
            }
        else:
            document["reconstruction"] = {"kind": "none"}
        if self._protocol:
            document["protocol"] = self._protocol
        return document

    def capture_protocol(self, session: ProtocolRecorder) -> bool:
        """Attach one immutable, verified session under the application byte limit."""
        from avui.control.recording import ProtocolRecorder, decode_protocol_recording

        if not isinstance(session, ProtocolRecorder):
            raise TypeError("capture_protocol requires a ProtocolRecorder")
        if not self._append(()):
            return False
        loaded = decode_protocol_recording(session.to_bytes())
        key = loaded.header.session_id
        application = cast(dict[str, JsonValue], self._header["application"])
        if loaded.header.application != f"avui://app/{application['id']}":
            raise RecordingError("protocol session belongs to a different application")
        if key in self._protocol:
            raise RecordingError("duplicate protocol session")
        document = deepcopy(session.document())
        if self._redactor.redact(document["streams"]) != document["streams"]:
            raise RecordingError("protocol session requires the application redaction policy")
        previous = self._redaction_applied
        self._redaction_applied |= loaded.redaction_applied
        self._protocol[key] = document
        size = len(_canonical_bytes(self._document())) + 1
        if size > self._max_bytes:
            del self._protocol[key]
            self._redaction_applied = previous
            return self._truncate()
        self._size_bytes = size
        return True

    def _append(self, additions: tuple[tuple[str, JsonValue], ...]) -> bool:
        if self._finalized:
            raise RecordingError("cannot capture after recording finalization")
        if self._truncated:
            return False
        delta = 0
        pending_counts: dict[str, int] = {}
        for name, value in additions:
            delta += len(_canonical_bytes(value))
            if (
                name == _SEMANTIC_STREAM_NAME
                and not self._streams[name]
                and not pending_counts.get(name)
            ):
                # First semantic entry also materializes the stream key and
                # its array (sorted last in the canonical streams object):
                # one comma, the quoted key and colon, and both brackets.
                delta += len(_SEMANTIC_STREAM_NAME) + 6
            if self._streams[name] or pending_counts.get(name, 0):
                delta += 1
            pending_counts[name] = pending_counts.get(name, 0) + 1
        if self._size_bytes + delta <= self._max_bytes:
            for name, value in additions:
                self._streams[name].append(value)
            self._size_bytes += delta
            return True
        return self._truncate()

    def _truncate(self) -> bool:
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

    def capture_semantic(
        self, sequence: int, tick_ms: int, document: Mapping[str, object]
    ) -> bool:
        """Capture one semantic-tree snapshot at a frame boundary (A11Y-004).

        The snapshot is redacted with the shared key filter before it enters
        the recording, and the stream stays sequence-aligned with the display
        stream so replay can verify each recorded boundary.
        """

        selected_sequence = _unsigned(sequence, "semantic sequence")
        selected_tick = _unsigned(tick_ms, "clock tick")
        if (
            not isinstance(document, Mapping)
            or document.get("$schema") != SEMANTIC_SNAPSHOT_SCHEMA
        ):
            raise TypeError(
                "recording semantic snapshot must be an avui.semantic/v1 document"
            )
        selected_tree = self._redact(cast(JsonValue, document))
        if not isinstance(selected_tree, dict):
            raise RecordingError("redaction invalidated the semantic snapshot")
        entry = cast(
            JsonValue,
            {
                "sequence": selected_sequence,
                "tick_ms": selected_tick,
                "tree": selected_tree,
            },
        )
        return self._append(((_SEMANTIC_STREAM_NAME, entry),))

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
        encoded = self._encoded()
        # Reject invalid streams before touching an existing destination.
        metadata = decode_recording(encoded, path=path).metadata
        temporary_name: str | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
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
        self._written_metadata = metadata
        return self._written_metadata


def _restore_structural_scalars(
    original: JsonValue, redacted: JsonValue
) -> JsonValue:
    """Keep schema-valid scalars that the key-name redaction masked."""

    if isinstance(original, dict) and isinstance(redacted, dict):
        restored: dict[str, JsonValue] = {}
        for key, value in redacted.items():
            source = original.get(key, value)
            restored[key] = _restore_structural_scalars(source, value)
        return restored
    if isinstance(original, list) and isinstance(redacted, list):
        return [
            _restore_structural_scalars(source, value)
            for source, value in zip(original, redacted)
        ]
    if redacted == REDACTION_MASK and isinstance(original, (bool, int, float)):
        return original
    if redacted == REDACTION_MASK and original is None:
        return None
    return redacted


def _validate_header(value: object) -> tuple[dict[str, JsonValue], bool]:
    header = _object(value, "header")
    expected_keys = {"implementation", "configuration_digest", "application", "clock"}
    if not set(header) <= expected_keys | {"determinism"} or not expected_keys <= set(
        header
    ):
        raise RecordingError("recording header has unknown or missing fields")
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
    wall_clock_observed = False
    if "determinism" in header:
        determinism = _object(header["determinism"], "determinism header")
        _exact_keys(determinism, {"wall_clock_observed"}, "determinism header")
        observed = determinism["wall_clock_observed"]
        if type(observed) is not bool:
            raise RecordingError("recording determinism flag must be boolean")
        wall_clock_observed = observed
    return cast(
        dict[str, JsonValue],
        exact_json_value(header, context="recording header"),
    ), wall_clock_observed


def _validate_reconstruction(
    value: object, header_digest: str
) -> ReconstructionContract:
    section = _object(value, "reconstruction")
    kind = section.get("kind")
    if kind == "none":
        _exact_keys(section, {"kind"}, "reconstruction")
        return ReconstructionContract(kind="none")
    if kind != "declarative":
        raise RecordingError("recording reconstruction kind is unsupported")
    _exact_keys(
        section,
        {"kind", "schema", "redacted", "persistence_seed_applied", "document"},
        "reconstruction",
    )
    schema = section["schema"]
    if (
        not isinstance(schema, str)
        or not schema
        or "\x00" in schema
        or len(schema.encode("utf-8")) > 128
    ):
        raise RecordingError("recording reconstruction schema is invalid")
    if type(section["redacted"]) is not bool:
        raise RecordingError("recording reconstruction redacted flag must be boolean")
    if type(section["persistence_seed_applied"]) is not bool:
        raise RecordingError(
            "recording reconstruction persistence seed flag must be boolean"
        )
    document = _object(section["document"], "reconstruction document")
    selected = cast(
        dict[str, JsonValue],
        exact_json_value(document, context="reconstruction document"),
    )
    if configuration_digest(selected) != header_digest:
        raise RecordingError(
            "recording configuration digest does not bind its embedded document"
        )
    return ReconstructionContract(
        kind="declarative",
        schema=schema,
        redacted=section["redacted"],
        persistence_seed_applied=section["persistence_seed_applied"],
        document=selected,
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
    expected_members = {"$schema", "header", "streams", "redaction", "truncation", "integrity"}
    if not set(document) <= expected_members | {"reconstruction", "protocol"} or (
        not expected_members <= set(document)
    ):
        raise RecordingError("recording envelope has unknown or missing fields")
    if document["$schema"] != RECORDING_SCHEMA:
        raise RecordingError(f"recording schema must be {RECORDING_SCHEMA!r}")
    integrity = _object(document["integrity"], "integrity")
    _exact_keys(integrity, {"algorithm", "digest"}, "integrity")
    if integrity["algorithm"] != "sha256":
        raise RecordingError("recording integrity algorithm is unsupported")
    digest = integrity["digest"]
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        raise RecordingError("recording integrity digest is invalid")
    if digest != _digest_document(document) and digest != _digest_document(document, legacy=True):
        raise RecordingError("recording integrity digest does not match its content")

    header, wall_clock_observed = _validate_header(document["header"])
    reconstruction: ReconstructionContract | None = None
    if "reconstruction" in document:
        reconstruction = _validate_reconstruction(
            document["reconstruction"],
            cast(str, header["configuration_digest"]),
        )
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
    semantic_stream: list[object] = []
    expected_stream_keys: set[str] = set(_STREAM_NAMES)
    if _SEMANTIC_STREAM_NAME in streams:
        # The stream is optional so recordings written before A11Y-004
        # semantic capture still load; when present it must be an array.
        expected_stream_keys.add(_SEMANTIC_STREAM_NAME)
        if type(streams[_SEMANTIC_STREAM_NAME]) is not list:
            raise RecordingError(
                f"recording stream {_SEMANTIC_STREAM_NAME!r} must be an array"
            )
        semantic_stream = cast(list[object], streams[_SEMANTIC_STREAM_NAME])
    _exact_keys(streams, expected_stream_keys, "streams")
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
    semantic: list[tuple[int, int, dict[str, JsonValue]]] = []
    for raw_entry in semantic_stream:
        entry = _object(raw_entry, "semantic entry")
        _exact_keys(entry, {"sequence", "tick_ms", "tree"}, "semantic entry")
        tree = _object(entry["tree"], "semantic tree")
        if tree.get("$schema") != SEMANTIC_SNAPSHOT_SCHEMA:
            raise RecordingError("recording semantic tree schema is unsupported")
        semantic.append(
            (
                _unsigned(entry["sequence"], "semantic sequence"),
                _unsigned(entry["tick_ms"], "semantic tick"),
                cast(dict[str, JsonValue], tree),
            )
        )
    _ordered_sequences(
        tuple(sequence for sequence, _tick, _tree in semantic), "semantic"
    )
    _ordered_sequences(tuple(event.seq for event in inputs), "input")
    # Providers allocate independent counters. Interleaving is meaningful,
    # so check each source in delivery order without sorting or renumbering.
    last_sample: dict[str, int] = {}
    for sample in providers:
        if sample.sequence <= last_sample.get(sample.source_id, -1):
            raise RecordingError("recording provider sequence is not strictly increasing")
        last_sample[sample.source_id] = sample.sequence
    _ordered_sequences(
        tuple(sequence for sequence, _profile in capabilities), "capability"
    )
    _ordered_sequences(tuple(sequence for sequence, _tick in clock), "clock")
    _ordered_sequences(tuple(frame.seq for frame in display), "display")
    if tuple(sequence for sequence, _tick in clock) != tuple(
        frame.seq for frame in display
    ):
        raise RecordingError("recording clock and display streams are not aligned")
    # Frame-boundary alignment (A11Y-004): every semantic snapshot must belong
    # to a recorded display frame and carry that frame's clock tick.
    display_sequences = {frame.seq for frame in display}
    clock_boundaries = set(clock)
    for sequence, tick, _tree in semantic:
        if sequence not in display_sequences:
            raise RecordingError(
                "recording semantic stream is not aligned with the display stream"
            )
        if (sequence, tick) not in clock_boundaries:
            raise RecordingError(
                "recording semantic tick diverges from the clock stream"
            )

    protocol: dict[str, LoadedProtocolRecording] = {}
    if "protocol" in document:
        from avui.control.recording import ProtocolRecordingError, decode_protocol_recording

        application = cast(dict[str, JsonValue], header["application"])
        for key, value in _object(document["protocol"], "protocol").items():
            try:
                session = decode_protocol_recording(_canonical_bytes(value) + b"\n")
            except ProtocolRecordingError as error:
                raise RecordingError("invalid embedded protocol recording") from error
            if (session.header.session_id != key
                    or session.header.application != f"avui://app/{application['id']}"
                    or (session.redaction_applied and not redaction["applied"])):
                raise RecordingError("protocol identity or redaction mismatch")
            protocol[key] = session

    return LoadedRecording(
        header,
        inputs,
        providers,
        tuple(capabilities),
        tuple(clock),
        display,
        tuple(semantic),
        truncated,
        redaction["applied"],
        size_limit,
        len(payload),
        digest,
        path,
        reconstruction,
        wall_clock_observed,
        protocol,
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


def _stored_verification(recording: LoadedRecording) -> ReplayResult:
    if not recording.display:
        return ReplayResult(
            False,
            0,
            None,
            "recording contains no display frames",
            recording.truncated,
            recording.metadata,
            outcome=OUTCOME_NO_FRAMES,
            strategy="stored",
            reconstructable=False,
            redacted=recording.redaction_applied,
            determinism_wall_clock_observed=recording.wall_clock_observed,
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
                outcome=OUTCOME_DIVERGED_STORED,
                strategy="stored",
                reconstructable=False,
                redacted=recording.redaction_applied,
                determinism_wall_clock_observed=recording.wall_clock_observed,
            )
        if actual.serialize() != expected.serialize():
            return ReplayResult(
                False,
                index,
                index,
                "replayed display list diverged from the recorded frame",
                recording.truncated,
                recording.metadata,
                outcome=OUTCOME_DIVERGED_STORED,
                strategy="stored",
                reconstructable=False,
                redacted=recording.redaction_applied,
                determinism_wall_clock_observed=recording.wall_clock_observed,
            )
    return ReplayResult(
        True,
        len(recording.display),
        None,
        None,
        recording.truncated,
        recording.metadata,
        outcome=OUTCOME_VERIFIED_STORED,
        strategy="stored",
        reconstructable=False,
        redacted=recording.redaction_applied,
        determinism_wall_clock_observed=recording.wall_clock_observed,
    )


def verify_recording(recording: LoadedRecording) -> ReplayResult:
    """Stored-frame verification: re-render each recorded frame headlessly.

    This is the ADR-0003 fallback mode. It verifies storage fidelity, not the
    deterministic-runtime conformance of a reconstructed replay; use
    :func:`replay_recording` for the full SER-023 verification.
    """

    if not isinstance(recording, LoadedRecording):
        raise TypeError("replay requires a LoadedRecording")
    return _stored_verification(recording)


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


# ---
# Reconstructed application replay (AVUI-SER-023, ADR-0003 §§1–6).
# ---

RECONSTRUCTION_SUPPORTED_SCHEMA: Final = "avui.app/v1"
_MAX_QUIET_CYCLES: Final = 64
_MAX_DRIVER_ITERATIONS: Final = 4096
_MAX_DIFF_TEXT: Final = 160
_MAX_REASON_TEXT: Final = 512
_STREAM_PRIORITY: Final = {"input": 0, "provider": 1}


class _AdvanceableClock(Protocol):
    """The subset of the runtime clock the replay driver owns."""

    @property
    def now_ms(self) -> int: ...

    def set(self, now_ms: int) -> None: ...


class ReplaySampleGate:
    """Bounded release queue feeding one scripted replay provider."""

    __slots__ = ("_pending",)

    def __init__(self) -> None:
        self._pending: deque[Sample] = deque()

    def release(self, sample: Sample) -> None:
        if not isinstance(sample, Sample):
            raise TypeError("replay sample gates release Sample values")
        self._pending.append(sample)

    def take(self) -> Sample | None:
        return self._pending.popleft() if self._pending else None

    def __len__(self) -> int:
        return len(self._pending)


class _ScriptedReplayProvider(Provider):
    """PULL provider that re-delivers recorded samples through the manager."""

    def __init__(self, config: ProviderConfig, gate: ReplaySampleGate) -> None:
        # Provider.__init__ validates the exact ProviderConfig type.
        super().__init__(replace(config, mode=ProviderMode.PULL))
        self._gate = gate

    def poll(self) -> PollResult:
        sample = self._gate.take()
        if sample is None:
            return PollResult(no_sample=True)
        if sample.quality is SampleQuality.ERROR:
            return PollResult.failure("recorded provider sample failed")
        return PollResult(
            value=sample.value,
            degraded=sample.quality is SampleQuality.DEGRADED,
            metadata=dict(sample.metadata),
        )


@dataclass(frozen=True, slots=True)
class ReplayBlueprint:
    """Everything an injected replay construction hook needs to build a runtime."""

    plan: ConstructionPlan
    document: SourceDocument
    config_path: Path
    frame_size: Size
    max_frames: int
    force_ascii: bool
    sample_gates: Mapping[str, ReplaySampleGate]
    capability_profile: CapabilityProfile | None
    verification_recorder: ApplicationRecorder | None = None


class ReplayRuntime(Protocol):
    """The driving surface the replay engine needs from a constructed runtime."""

    clock: _AdvanceableClock

    def start(self) -> None: ...

    def close(self) -> None: ...

    def run_cycles(self, limit: int = _MAX_QUIET_CYCLES) -> bool: ...

    def deliver_input(self, event: Event) -> None: ...

    def release_sample(self, sample: Sample) -> None: ...

    def committed_frames(self) -> tuple[DisplayList, ...]: ...


ReplayRuntimeFactory = Callable[[ReplayBlueprint], ReplayRuntime]


@dataclass(frozen=True, slots=True)
class ReplayConstruction:
    """Explicit injected construction hooks for one replay invocation."""

    security_options: object | None = None
    force_ascii: bool = False
    runtime_factory: ReplayRuntimeFactory | None = None

    def __post_init__(self) -> None:
        if type(self.force_ascii) is not bool:
            raise TypeError("replay force_ascii must be a boolean")
        if self.runtime_factory is not None and not callable(self.runtime_factory):
            raise TypeError("replay runtime factory must be callable or None")


def _provider_id_from_address(address: str) -> str | None:
    marker = "/provider/"
    index = address.rfind(marker)
    if index < 0:
        return None
    return unquote(address[index + len(marker) :])


def _replay_provider_registry(
    gates: Mapping[str, ReplaySampleGate],
) -> ProviderRegistry:
    from avui.config import core_provider_registry

    registry = core_provider_registry()

    def create(
        config: ProviderConfig,
        _declaration: dict[str, object],
        _services: ProviderFactoryServices,
    ) -> Provider:
        gate = gates.get(config.id) or ReplaySampleGate()
        return _ScriptedReplayProvider(config, gate)

    for name in sorted(registry.names):
        result = registry.add(
            ProviderRegistration(
                name,
                ProviderMode.PULL,
                "replace",
                configured_factory=create,
                origin="avui:replay",
                override_existing=True,
            )
        )
        if not result.ok:
            raise RecordingError(
                "reconstruction provider staging failed for type "
                f"{name!r}: {result.diagnostic}"
            )
    return registry


def _build_declarative_replay_runtime(
    blueprint: ReplayBlueprint,
) -> ReplayRuntime:
    """Construct the ordinary declarative host on the replay virtual clock."""

    from avui.config import (
        DeclarativeRuntimeHost,
        RuntimeHostConfig,
        RuntimeProviderServices,
    )

    clock = VirtualClock()
    backend = HeadlessBackend(
        HeadlessConfig(blueprint.frame_size, max_recorded_frames=blueprint.max_frames),
        profile=blueprint.capability_profile,
    )
    registry = _replay_provider_registry(blueprint.sample_gates)
    with _application_default_clock(clock):
        host = DeclarativeRuntimeHost(
            blueprint.plan,
            blueprint.document,
            blueprint.config_path,
            RuntimeHostConfig(
                activate_providers=True,
                force_ascii=blueprint.force_ascii,
                persistence_enabled=False,
                watch_theme=False,
                provider_services=RuntimeProviderServices(registry=registry),
                recording=blueprint.verification_recorder,
            ),
            backend,
        )
    return _DeclarativeReplayRuntime(
        host, clock, backend, blueprint.sample_gates, blueprint.verification_recorder
    )


@contextmanager
def _application_default_clock(clock: VirtualClock) -> Iterator[None]:
    """Scope the runtime Application default clock to a replay construction.

    TRANSITIONAL SEAM (B02-R2 integration delta): the ordinary declarative
    host cannot yet accept a caller-supplied clock. Until
    ``RuntimeHostConfig.clock`` exists, replay construction installs its
    virtual clock through this scoped substitution of the Application
    default-clock symbol, restored before the block returns. Replay
    construction is single-threaded and never leaves the substitution active.
    """

    application_module = importlib.import_module("avui.runtime.application")
    original_system_clock = getattr(application_module, "SystemClock")

    def replay_system_clock() -> VirtualClock:
        return clock

    setattr(application_module, "SystemClock", replay_system_clock)
    try:
        yield
    finally:
        setattr(application_module, "SystemClock", original_system_clock)


class _DeclarativeReplayRuntime:
    """Drive one ordinary DeclarativeRuntimeHost from recorded streams."""

    def __init__(
        self,
        host: DeclarativeRuntimeHost,
        clock: VirtualClock,
        backend: HeadlessBackend,
        gates: Mapping[str, ReplaySampleGate],
        verification_recorder: ApplicationRecorder | None = None,
    ) -> None:
        self._host = host
        self.clock: _AdvanceableClock = clock
        self._backend = backend
        self._gates = gates
        self._verification_recorder = verification_recorder
        application = host.plan.value.get("application")
        name = application.get("name") if isinstance(application, dict) else None
        self._session_title = name if isinstance(name, str) else None

    def start(self) -> None:
        self._host.start()

    def close(self) -> None:
        self._host.close()

    def run_cycles(self, limit: int = _MAX_QUIET_CYCLES) -> bool:
        from avui.runtime import AppState

        worked = False
        for _ in range(limit):
            if self._host.application.state is not AppState.RUNNING:
                break
            cycle = self._host.session.run_cycle()
            if not cycle.did_work:
                break
            worked = True
        return worked

    def deliver_input(self, event: Event) -> None:
        if event.type == "view.resized" and isinstance(event.payload, dict):
            new = event.payload.get("new")
            if (
                isinstance(new, dict)
                and type(new.get("width")) is int
                and type(new.get("height")) is int
            ):
                self._backend.resize(Size(new["width"], new["height"]))
        self._backend.push_event(event)

    def release_sample(self, sample: Sample) -> None:
        provider_id = _provider_id_from_address(sample.source_id)
        if provider_id is None:
            return
        gate = self._gates.get(provider_id)
        if gate is None:
            return
        gate.release(sample)
        provider = self._host.providers.manager.lookup(provider_id)
        if provider is not None:
            provider.request_refresh()

    def committed_frames(self) -> tuple[DisplayList, ...]:
        """Newly produced frames, mirroring the recorded display-stream shape.

        The recorded stream carries the frame pipeline's display lists, which
        do not include the session-level terminal title the host sets from the
        application name; backend snapshots do. The session-injected title is
        therefore normalized out so both sides describe the same artifact.
        """

        frames = self._backend.recorded_frames
        if self._session_title is None:
            return frames
        return tuple(
            replace(frame, title=None)
            if frame.title == self._session_title
            else frame
            for frame in frames
        )

    def verification_semantic_stream(
        self,
    ) -> tuple[tuple[int, int, dict[str, JsonValue]], ...]:
        """Semantic snapshots the replay captured at its frame boundaries."""

        if self._verification_recorder is None:
            return ()
        return self._verification_recorder.semantic_entries


def _bounded_text(value: object, limit: int) -> str:
    try:
        text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        text = repr(value)
    if len(text) > limit:
        return text[: limit - 1] + "\u2026"
    return text


def _frame_content(frame: DisplayList) -> dict[str, object]:
    encoded: dict[str, object] = dict(frame.to_json())
    encoded.pop("seq", None)
    encoded.pop("epoch", None)
    return encoded


def _semantic_document_text(tree: Mapping[str, object]) -> str:
    return json.dumps(tree, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _bounded_frame_diff(expected: DisplayList, actual: DisplayList) -> str:
    left = _frame_content(expected)
    right = _frame_content(actual)
    for key in sorted(set(left) | set(right)):
        if left.get(key) != right.get(key):
            if key == "ops":
                left_ops = left.get("ops")
                right_ops = right.get("ops")
                if isinstance(left_ops, list) and isinstance(right_ops, list):
                    for index, (one, other) in enumerate(
                        zip(left_ops, right_ops)
                    ):
                        if one != other:
                            return (
                                f"ops[{index}] differs: recorded "
                                f"{_bounded_text(one, _MAX_DIFF_TEXT)}; replayed "
                                f"{_bounded_text(other, _MAX_DIFF_TEXT)}"
                            )
                    return (
                        "op count differs: recorded "
                        f"{len(left_ops)}; replayed {len(right_ops)}"
                    )
            return (
                f"{key} differs: recorded {_bounded_text(left.get(key), _MAX_DIFF_TEXT)}"
                f"; replayed {_bounded_text(right.get(key), _MAX_DIFF_TEXT)}"
            )
    return "frame content differs"


@dataclass(frozen=True, slots=True)
class _TimelineEntry:
    timestamp_ms: int
    priority: int
    kind: str
    payload: object


def _sample_gates(
    recording: LoadedRecording, horizon_ms: int
) -> dict[str, ReplaySampleGate]:
    """Build per-provider gates, pre-releasing samples inside the first frame."""
    gates: dict[str, ReplaySampleGate] = {}
    for sample in recording.providers:
        provider_id = _provider_id_from_address(sample.source_id)
        if provider_id is None:
            continue
        gate = gates.setdefault(provider_id, ReplaySampleGate())
        if sample.timestamp_ms <= horizon_ms:
            gate.release(sample)
    return gates


def _replay_timeline(
    recording: LoadedRecording, horizon_ms: int
) -> deque[_TimelineEntry]:
    entries: list[_TimelineEntry] = []
    for event in recording.inputs:
        entries.append(_TimelineEntry(event.ts_ms, 0, "input", event))
    for sample in recording.providers:
        if sample.timestamp_ms <= horizon_ms:
            # Pre-released into its gate before startup; see _sample_gates.
            continue
        entries.append(_TimelineEntry(sample.timestamp_ms, 1, "provider", sample))
    entries.sort(key=lambda entry: (entry.timestamp_ms, entry.priority))
    return deque(entries)


def _bounded_diagnostics(diagnostics: object) -> str:
    messages: list[str] = []
    if isinstance(diagnostics, (list, tuple)):
        for diagnostic in diagnostics:
            message = getattr(diagnostic, "message", None)
            if isinstance(message, str) and message:
                messages.append(message)
            if len(messages) == 3:
                break
    return "; ".join(_bounded_text(message, 200) for message in messages)


def _load_embedded_application(
    document: Mapping[str, JsonValue],
    security_options: SecurityValidationOptions | None,
) -> tuple[ConstructionPlan, SourceDocument]:
    """Run the inert declarative pipeline over the embedded document."""

    from avui.config import (
        SecurityValidationOptions,
        TrustStance,
        build_app_construction_plan,
        parse_app_source,
        validate_app_references,
        validate_app_registry,
        validate_app_semantics,
        validate_app_security,
        validate_app_structure,
    )

    try:
        text = json.dumps(
            dict(document), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
    except (TypeError, ValueError) as error:
        raise RecordingError("reconstruction document is not exact JSON") from error
    options = security_options
    if options is None:
        options = SecurityValidationOptions(
            trust=TrustStance.RESTRICTED,
            profile_override="restricted",
        )
    result = parse_app_source(text, "<avui-recording>")
    stages = (
        validate_app_structure,
        validate_app_registry,
        validate_app_references,
        validate_app_semantics,
        lambda document_value: validate_app_security(document_value, options),
    )
    diagnostics: list[object] = list(result.diagnostics)
    for stage in stages:
        if result.document is None:
            break
        result = stage(result.document)
        diagnostics.extend(result.diagnostics)
    failed = result.document is None or any(
        getattr(getattr(diagnostic, "severity", None), "value", "") == "error"
        for diagnostic in diagnostics
    )
    if failed:
        detail = _bounded_diagnostics(diagnostics)
        raise RecordingError(
            f"reconstruction is unavailable: {detail or 'document failed validation'}"
        )
    validated = result.document
    assert validated is not None
    plan_result = build_app_construction_plan(validated)
    diagnostics.extend(plan_result.source.diagnostics)
    if (
        plan_result.plan is None
        or plan_result.source.document is None
        or plan_result.has_errors
    ):
        detail = _bounded_diagnostics(diagnostics)
        raise RecordingError(
            f"reconstruction is unavailable: {detail or 'document failed construction'}"
        )
    return plan_result.plan, plan_result.source.document


def _reconstructed_replay(
    recording: LoadedRecording,
    construction: ReplayConstruction,
) -> ReplayResult:
    from avui.config import SecurityValidationOptions

    reconstruction = recording.reconstruction
    assert reconstruction is not None and reconstruction.document is not None
    security_options = construction.security_options
    if security_options is not None and not isinstance(
        security_options, SecurityValidationOptions
    ):
        raise TypeError("replay security options have the wrong type")
    try:
        plan, document = _load_embedded_application(
            reconstruction.document, security_options
        )
    except RecordingError:
        raise
    frame_size = (
        recording.display[0].size if recording.display else Size(80, 24)
    )
    horizon = recording.clock[0][1] if recording.clock else 0
    gates = _sample_gates(recording, horizon)
    verification_recorder: ApplicationRecorder | None = None
    if recording.semantic:
        application = cast(dict[str, JsonValue], recording.header["application"])
        verification_recorder = ApplicationRecorder(
            application_id=cast(str, application["id"]),
            application_version=cast(str, application["version"]),
            configuration=reconstruction.document,
            max_bytes=recording.size_limit,
        )
    blueprint = ReplayBlueprint(
        plan=plan,
        document=document,
        config_path=recording.path if recording.path is not None else Path("<memory>"),
        frame_size=frame_size,
        max_frames=len(recording.display) + 8,
        force_ascii=construction.force_ascii,
        sample_gates=gates,
        capability_profile=(
            recording.capabilities[0][1] if recording.capabilities else None
        ),
        verification_recorder=verification_recorder,
    )
    factory = construction.runtime_factory or _build_declarative_replay_runtime
    runtime = factory(blueprint)
    try:
        runtime.start()
        return _drive_replay(runtime, recording)
    finally:
        runtime.close()


def _drive_replay(
    runtime: ReplayRuntime,
    recording: LoadedRecording,
) -> ReplayResult:
    frames = recording.display
    ticks = tuple(tick for _sequence, tick in recording.clock)
    entries = _replay_timeline(recording, ticks[0] if ticks else 0)
    metadata = recording.metadata
    recorded_semantic = {sequence: tree for sequence, _tick, tree in recording.semantic}
    consumed = 0
    harvested = 0
    iterations = 0
    driver_bound = len(entries) + len(frames) * 4 + 128

    def fresh_frames() -> tuple[DisplayList, ...]:
        nonlocal harvested
        produced = runtime.committed_frames()
        selected = produced[harvested:]
        harvested = len(produced)
        return selected

    while consumed < len(frames):
        iterations += 1
        if iterations > _MAX_DRIVER_ITERATIONS or iterations > driver_bound:
            return ReplayResult(
                False,
                consumed,
                consumed,
                "replay exceeded its deterministic scheduling bound",
                recording.truncated,
                metadata,
                outcome=OUTCOME_DIVERGED,
                mode="verification",
                strategy="reconstructed",
                reconstructable=True,
                redacted=recording.redaction_applied,
                determinism_wall_clock_observed=recording.wall_clock_observed,
            )
        tick = ticks[consumed] if consumed < len(ticks) else None
        if tick is None:
            return ReplayResult(
                False,
                consumed,
                consumed,
                "recording clock stream ended before its display stream",
                recording.truncated,
                metadata,
                outcome=OUTCOME_DIVERGED,
                mode="verification",
                strategy="reconstructed",
                reconstructable=True,
                redacted=recording.redaction_applied,
                determinism_wall_clock_observed=recording.wall_clock_observed,
            )
        next_entry = entries[0].timestamp_ms if entries else None
        target = tick if next_entry is None else min(tick, next_entry)
        if target > runtime.clock.now_ms:
            runtime.clock.set(target)
        fed = 0
        while entries and entries[0].timestamp_ms <= runtime.clock.now_ms:
            entry = entries.popleft()
            fed += 1
            if entry.kind == "input":
                runtime.deliver_input(cast(Event, entry.payload))
            elif entry.kind == "provider":
                runtime.release_sample(cast(Sample, entry.payload))
        runtime.run_cycles()
        for produced in fresh_frames():
            if consumed >= len(frames):
                break
            expected = frames[consumed]
            if _frame_content(expected) != _frame_content(produced):
                return ReplayResult(
                    False,
                    consumed,
                    consumed,
                    (
                        f"replayed frame {consumed} diverges: "
                        f"{_bounded_frame_diff(expected, produced)}"
                    ),
                    recording.truncated,
                    metadata,
                    outcome=OUTCOME_DIVERGED,
                    mode="verification",
                    strategy="reconstructed",
                    reconstructable=True,
                    redacted=recording.redaction_applied,
                    determinism_wall_clock_observed=recording.wall_clock_observed,
                )
            consumed += 1
        if consumed >= len(frames):
            break
        if (
            fed == 0
            and runtime.clock.now_ms >= ticks[consumed]
        ):
            return ReplayResult(
                False,
                consumed,
                consumed,
                f"replay produced no frame {consumed} at recorded tick "
                f"{ticks[consumed]}",
                recording.truncated,
                metadata,
                outcome=OUTCOME_DIVERGED,
                mode="verification",
                strategy="reconstructed",
                reconstructable=True,
                redacted=recording.redaction_applied,
                determinism_wall_clock_observed=recording.wall_clock_observed,
            )
    semantic_reader = getattr(runtime, "verification_semantic_stream", None)
    if recorded_semantic and callable(semantic_reader):
        fresh_semantic = {
            sequence: tree
            for sequence, _tick, tree in cast(
                "tuple[tuple[int, int, dict[str, JsonValue]], ...]", semantic_reader()
            )
        }
        for sequence in sorted(recorded_semantic):
            if sequence not in fresh_semantic:
                return ReplayResult(
                    False,
                    consumed,
                    consumed,
                    f"replay produced no semantic snapshot at frame {sequence}",
                    recording.truncated,
                    metadata,
                    outcome=OUTCOME_DIVERGED,
                    mode="verification",
                    strategy="reconstructed",
                    reconstructable=True,
                    redacted=recording.redaction_applied,
                    determinism_wall_clock_observed=recording.wall_clock_observed,
                )
            if _semantic_document_text(
                fresh_semantic[sequence]
            ) != _semantic_document_text(recorded_semantic[sequence]):
                return ReplayResult(
                    False,
                    consumed,
                    consumed,
                    (
                        f"replayed semantic tree at frame {sequence} diverges: "
                        f"{_bounded_text(fresh_semantic[sequence], _MAX_DIFF_TEXT)} "
                        f"vs {_bounded_text(recorded_semantic[sequence], _MAX_DIFF_TEXT)}"
                    ),
                    recording.truncated,
                    metadata,
                    outcome=OUTCOME_DIVERGED,
                    mode="verification",
                    strategy="reconstructed",
                    reconstructable=True,
                    redacted=recording.redaction_applied,
                    determinism_wall_clock_observed=recording.wall_clock_observed,
                )
    return ReplayResult(
        True,
        len(frames),
        None,
        None,
        recording.truncated,
        metadata,
        outcome=OUTCOME_VERIFIED,
        mode="verification",
        strategy="reconstructed",
        reconstructable=True,
        redacted=recording.redaction_applied,
        determinism_wall_clock_observed=recording.wall_clock_observed,
    )


def replay_recording(
    recording: LoadedRecording,
    *,
    mode: str = REPLAY_MODE_AUTO,
    construction: ReplayConstruction | None = None,
) -> ReplayResult:
    """Verify a recording by reconstructing its application (AVUI-SER-023).

    Reconstructed replay rebuilds the application from the embedded document
    through the ordinary inert pipeline, feeds the recorded streams through
    public runtime paths on the replay clock, and compares newly produced
    display lists with the recorded frames. Recordings without a usable
    reconstruction section fall back to stored-frame verification under
    ``auto`` and are a content failure under ``reconstruct``.
    """

    if not isinstance(recording, LoadedRecording):
        raise TypeError("replay requires a LoadedRecording")
    if mode not in REPLAY_MODES:
        raise ValueError(f"replay mode must be one of {REPLAY_MODES!r}")
    settings = construction or ReplayConstruction()
    if not isinstance(settings, ReplayConstruction):
        raise TypeError("replay construction must be a ReplayConstruction")
    reconstruction = recording.reconstruction
    supported = bool(
        reconstruction is not None
        and reconstruction.reconstructable
        and reconstruction.schema == RECONSTRUCTION_SUPPORTED_SCHEMA
    )
    metadata = recording.metadata
    flags = dict(
        reconstructable=supported,
        redacted=recording.redaction_applied,
        determinism_wall_clock_observed=recording.wall_clock_observed,
    )

    def unavailable_outcome(detail: str) -> ReplayResult:
        return ReplayResult(
            False,
            0,
            None,
            detail,
            recording.truncated,
            metadata,
            outcome=OUTCOME_RECONSTRUCTION_UNAVAILABLE,
            mode="verification",
            strategy="reconstructed",
            **flags,
        )

    if mode == REPLAY_MODE_RECONSTRUCT and not supported:
        kind = reconstruction.kind if reconstruction is not None else "absent"
        schema = (
            reconstruction.schema
            if reconstruction is not None and reconstruction.schema is not None
            else "unknown"
        )
        return unavailable_outcome(
            "recording cannot support reconstruction "
            f"(kind: {kind}; embedded schema: {schema})"
        )
    if mode == REPLAY_MODE_STORED or (
        mode == REPLAY_MODE_AUTO and not supported
    ):
        result = _stored_verification(recording)
        return replace(
            result,
            reconstructable=flags["reconstructable"],
            redacted=flags["redacted"],
            determinism_wall_clock_observed=flags[
                "determinism_wall_clock_observed"
            ],
        )
    assert reconstruction is not None and reconstruction.document is not None
    if not recording.display:
        return ReplayResult(
            False,
            0,
            None,
            "recording contains no display frames",
            recording.truncated,
            metadata,
            outcome=OUTCOME_NO_FRAMES,
            mode="verification",
            strategy="reconstructed",
            **flags,
        )
    try:
        return _reconstructed_replay(recording, settings)
    except RecordingError as error:
        return unavailable_outcome(_bounded_text(str(error), _MAX_REASON_TEXT))


class RecordingScrubber:
    """Scripted scrub of stored frames through the headless backend."""

    def __init__(self, recording: LoadedRecording) -> None:
        if not isinstance(recording, LoadedRecording):
            raise TypeError("scrubbing requires a LoadedRecording")
        self._recording = recording
        self._rendered: dict[int, DisplayList] = {}

    def __len__(self) -> int:
        return len(self._recording.display)

    def __enter__(self) -> RecordingScrubber:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def frame(self, index: int) -> DisplayList:
        rendered = self._rendered.get(index)
        if rendered is not None:
            return rendered
        if type(index) is not int or not 0 <= index < len(self._recording.display):
            raise IndexError("scrub frame index is outside the recording")
        rendered = _apply_frame(
            HeadlessBackend(
                HeadlessConfig(self._recording.display[index].size, max_recorded_frames=1)
            ),
            self._recording.display[index],
        )
        self._rendered[index] = rendered
        return rendered

    def plain_text(self, index: int) -> str:
        return "\n".join(line.rstrip(" ") for line in _canvas_lines(self.frame(index)))

    def close(self) -> None:
        self._rendered.clear()


def _canvas_lines(frame: DisplayList) -> list[str]:
    from avui.render.canvas import Canvas

    canvas = Canvas(frame.size)
    for operation in frame.ops:
        if isinstance(operation, RunOp):
            for offset, cell in enumerate(operation.cells):
                if cell.continuation:
                    continue
                point = Point(operation.at.x + offset, operation.at.y)
                if canvas.in_bounds(point):
                    canvas.set_cell(point, cell)
    lines: list[str] = []
    for row in canvas.rows():
        lines.append("".join(cell.grapheme for cell in row if not cell.continuation))
    return lines


__all__ = [
    "DEFAULT_MAX_RECORDING_BYTES",
    "MINIMUM_MAX_RECORDING_BYTES",
    "RECORDING_METADATA_SCHEMA",
    "RECORDING_SCHEMA",
    "REPLAY_METADATA_SCHEMA",
    "REPLAY_MODE_AUTO",
    "REPLAY_MODE_RECONSTRUCT",
    "REPLAY_MODE_STORED",
    "ApplicationRecorder",
    "LoadedRecording",
    "RecordingError",
    "RecordingIOError",
    "RecordingMetadata",
    "RecordingScrubber",
    "ReconstructionContract",
    "ReplayBlueprint",
    "ReplayConstruction",
    "ReplayResult",
    "ReplayRuntime",
    "ReplaySampleGate",
    "configuration_digest",
    "decode_recording",
    "load_recording",
    "replay_recording",
    "verify_recording",
]
