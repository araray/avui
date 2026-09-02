"""Normalized tag values and provenance (AVUI-TAG-001...005)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import unicodedata

from avui.errors import ValidationError

MAX_TAG_LENGTH = 64
MAX_SEGMENT_LENGTH = 32
_TRIM_WHITESPACE = " \t\r\n\v\f"
_TAG_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_."
)


class Provenance(str, Enum):
    CONFIG = "config"
    CODE = "code"
    THEME = "theme"
    PLUGIN = "plugin"


class TagErrorReason(str, Enum):
    EMPTY = "Empty"
    TOO_LONG = "TooLong"
    SEGMENT_TOO_LONG = "SegmentTooLong"
    EMPTY_SEGMENT = "EmptySegment"
    TOO_MANY_SEGMENTS = "TooManySegments"
    INVALID_CHARACTER = "InvalidCharacter"
    INVALID_UTF8 = "InvalidUtf8"
    RESERVED_NAMESPACE = "ReservedNamespace"
    DERIVED_TAG_READ_ONLY = "DerivedTagReadOnly"


class TagError(ValidationError):
    """Typed tag validation failure with source context."""

    def __init__(
        self,
        reason: TagErrorReason,
        value: str,
        source: str = "",
        detail: str = "",
    ) -> None:
        if not isinstance(reason, TagErrorReason):
            raise TypeError("tag error reason must be a TagErrorReason")
        if not isinstance(value, str) or not isinstance(source, str):
            raise TypeError("tag error value and source must be strings")
        self.reason = reason
        self.value = value
        self.source = source
        location = f" ({source})" if source else ""
        super().__init__(f"invalid tag {value!r}{location}: {detail}")


def _fail(
    reason: TagErrorReason,
    raw: str,
    source: str,
    detail: str,
) -> None:
    raise TagError(reason, raw, source, detail)


def normalize_tag(raw: str, source: str = "") -> str:
    """Normalize and validate the closed ASCII tag grammar."""

    if not isinstance(raw, str) or not isinstance(source, str):
        raise TypeError("tag text and source must be strings")
    trimmed = raw.strip(_TRIM_WHITESPACE)
    if not trimmed:
        _fail(TagErrorReason.EMPTY, raw, source, "tag is empty")

    normalized = unicodedata.normalize("NFC", trimmed)
    folded: list[str] = []
    for character in normalized:
        if character == ":":
            folded.append(character)
            continue
        if character not in _TAG_CHARS:
            _fail(
                TagErrorReason.INVALID_CHARACTER,
                raw,
                source,
                "tag grammar admits only ASCII letters, digits, '-', '_', and '.'",
            )
        folded.append(character.lower())
    text = "".join(folded)

    if len(text) > MAX_TAG_LENGTH:
        _fail(
            TagErrorReason.TOO_LONG,
            raw,
            source,
            "normalized form exceeds the 64-character total bound",
        )
    if text.count(":") > 1:
        _fail(
            TagErrorReason.TOO_MANY_SEGMENTS,
            raw,
            source,
            "at most one namespace separator ':' is allowed",
        )
    segments = text.split(":")
    if any(not segment for segment in segments):
        _fail(
            TagErrorReason.EMPTY_SEGMENT,
            raw,
            source,
            "':' requires a non-empty namespace and name",
        )
    if any(len(segment) > MAX_SEGMENT_LENGTH for segment in segments):
        _fail(
            TagErrorReason.SEGMENT_TOO_LONG,
            raw,
            source,
            "a segment exceeds the 32-character bound",
        )
    return text


@dataclass(frozen=True, slots=True, order=True)
class Tag:
    """A normalized tag; direct construction enforces canonical spelling."""

    text: str

    def __post_init__(self) -> None:
        normalized = normalize_tag(self.text)
        if normalized != self.text:
            raise ValueError(
                "Tag must be constructed from normalized text; use Tag.parse"
            )

    @classmethod
    def parse(cls, raw: str, source: str = "") -> Tag:
        return cls(normalize_tag(raw, source))

    @property
    def namespace(self) -> str:
        separator = self.text.find(":")
        return "" if separator < 0 else self.text[:separator]

    @property
    def name(self) -> str:
        separator = self.text.find(":")
        return self.text if separator < 0 else self.text[separator + 1 :]

    @property
    def bare(self) -> bool:
        return ":" not in self.text

    def in_namespace(self, namespace: str) -> bool:
        if not isinstance(namespace, str):
            raise TypeError("namespace must be a string")
        return self.namespace == namespace


def is_reserved_namespace(namespace: str) -> bool:
    return namespace in {"user", "sys", "avui"}


def is_framework_namespace(namespace: str) -> bool:
    return namespace in {"sys", "avui"}


def validate_assignment(tag: Tag, authority: Provenance) -> None:
    if not isinstance(tag, Tag):
        raise TypeError("assignment tag must be a Tag")
    if not isinstance(authority, Provenance):
        raise TypeError("assignment authority must be a Provenance")
    if is_framework_namespace(tag.namespace):
        _fail(
            TagErrorReason.RESERVED_NAMESPACE,
            tag.text,
            "",
            f"namespace {tag.namespace!r} is framework-reserved",
        )


@dataclass(frozen=True, slots=True)
class TagAssignment:
    tag: Tag
    provenance: Provenance

    def __post_init__(self) -> None:
        if not isinstance(self.tag, Tag):
            raise TypeError("tag assignment requires a Tag")
        if not isinstance(self.provenance, Provenance):
            raise TypeError("tag assignment requires a Provenance")
