"""Message catalog for the AVUI localization foundation (AVUI-I18N-001).

A catalog is the unit of translation: catalog metadata (identity, language,
version, fallback chain) plus message entries keyed by stable
language-neutral message IDs. Every localizable string is one catalog entry
with typed named placeholders (AVUI-I18N-002) — messages are never assembled
by word-order-dependent concatenation. The document grammar is the shared
``avui.catalog/v1`` schema (``schemas/avui.catalog.v1.schema.json``); loading
is fail-closed, so a malformed catalog is a construction error, never a
best-effort read.

Parity contract with cpp/include/avui/i18n/catalog.hpp and
cpp/src/i18n/catalog.cpp: identical document grammar, identical validation
order, identical error conditions, and the same canonical English catalog
(``resources/i18n/avui.catalog.en.v1.json``).

Backend-neutral: no terminal I/O, no ambient state, and no process-locale
mutation (AVUI-I18N-004); catalogs are immutable after load and safe to share
across threads.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TypeAlias

from avui.errors import ArgumentError, ErrorScope

MAX_TEXT_BYTES = 4096
MAX_COMMENT_BYTES = 1024
MAX_PLACEHOLDERS = 32
MAX_MESSAGES = 4096

_CATALOG_SCHEMA = "avui.catalog/v1"

_MESSAGE_ID_RE = re.compile(
    r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$", re.ASCII
)
_PLACEHOLDER_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$", re.ASCII)
_CATALOG_ID_RE = re.compile(
    r"^[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+$", re.ASCII
)
_VERSION_RE = re.compile(
    r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$", re.ASCII
)


class I18nError(ArgumentError):
    """Domain error for closed-grammar violations of the localization surface.

    Malformed catalogs, invalid message IDs, invalid locale tags, and invalid
    placeholder grammar all raise this; the C++ realization throws the
    identically-named ``avui::i18n::I18nError``.
    """

    default_code = "i18n.grammar"
    default_scope = ErrorScope.PROPERTY

    def __init__(self, message: str, *, parameter: str = "document") -> None:
        super().__init__(message, parameter=parameter)


class PlaceholderType(Enum):
    """Typed placeholder kinds selecting the injected formatting service."""

    TEXT = "text"
    NUMBER = "number"
    DATE = "date"
    TIME = "time"
    DURATION = "duration"


@dataclass(frozen=True)
class Placeholder:
    """One typed named placeholder of a message text."""

    name: str
    type: PlaceholderType


@dataclass(frozen=True)
class TextSegment:
    """One literal or placeholder segment of a parsed message text."""

    is_placeholder: bool
    content: str
    type_name: str = ""


def parse_segments(text: str) -> list[TextSegment]:
    """Parse one message text into literal and placeholder segments.

    Grammar: ``{{`` and ``}}`` are escaped literal braces; ``{name:type}`` is
    a placeholder with ``name`` matching ``[a-z][a-z0-9_]*`` and a spelled
    type; anything else inside braces is a grammar violation. Mirrors
    ``detail::parse_segments`` in the C++ realization.
    """
    if "\x00" in text:
        raise I18nError("message text must not contain NUL")
    segments: list[TextSegment] = []
    literal: list[str] = []
    seen: list[str] = []
    placeholder_count = 0
    index = 0
    length = len(text)

    def flush() -> None:
        if literal:
            segments.append(TextSegment(False, "".join(literal)))
            literal.clear()

    while index < length:
        char = text[index]
        if char == "{":
            if index + 1 < length and text[index + 1] == "{":
                literal.append("{")
                index += 2
                continue
            close = text.find("}", index + 1)
            if close < 0:
                raise I18nError("message text has an unbalanced '{'")
            inner = text[index + 1 : close]
            colon = inner.find(":")
            if colon <= 0 or colon + 1 == len(inner) or ":" in inner[colon + 1 :]:
                raise I18nError(
                    f"placeholder '{{{inner}}}' is malformed; expected "
                    "{name:type} with a typed placeholder"
                )
            name = inner[:colon]
            type_name = inner[colon + 1 :]
            if not _PLACEHOLDER_NAME_RE.match(name):
                raise I18nError(
                    f'placeholder name "{name}" must match [a-z][a-z0-9_]*'
                )
            if name in seen:
                raise I18nError(f'placeholder "{name}" appears more than once')
            seen.append(name)
            flush()
            segments.append(TextSegment(True, name, type_name))
            placeholder_count += 1
            index = close + 1
            continue
        if char == "}":
            if index + 1 < length and text[index + 1] == "}":
                literal.append("}")
                index += 2
                continue
            raise I18nError("message text has a stray '}'; escape it as '}}'")
        literal.append(char)
        index += 1
    if placeholder_count > MAX_PLACEHOLDERS:
        raise I18nError(
            f"message text exceeds the {MAX_PLACEHOLDERS}-placeholder bound"
        )
    flush()
    return segments


def parse_placeholders(text: str) -> list[Placeholder]:
    """Parse one message text into its typed placeholders, in first-use order."""

    placeholders: list[Placeholder] = []
    for segment in parse_segments(text):
        if segment.is_placeholder:
            try:
                placeholder_type = PlaceholderType(segment.type_name)
            except ValueError as error:
                raise I18nError(
                    f"unknown placeholder type '{segment.type_name}'"
                ) from error
            placeholders.append(Placeholder(segment.content, placeholder_type))
    return placeholders


@dataclass(frozen=True)
class Message:
    """One catalog entry: a simple text or a plural family.

    For plural families ``other`` is always present, so every count resolves;
    forms may legitimately differ in which placeholders they use, and each
    form is self-describing.
    """

    plural: bool
    text: str = ""
    plural_forms: Mapping[str, str] = field(default_factory=dict)
    comment: str = ""

    @property
    def placeholders(self) -> list[Placeholder]:
        """Typed placeholders of the renderable text(s), in first-use order."""

        if self.plural:
            first_form = next(iter(self.plural_forms.values()))
            return parse_placeholders(first_form)
        return parse_placeholders(self.text)


JsonDocument: TypeAlias = Mapping[str, object]


def _validate_text(text: str, maximum: int, field_name: str) -> None:
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError as error:
        raise I18nError(f"{field_name} is not well-formed UTF-8") from error
    if len(encoded) > maximum:
        raise I18nError(f"{field_name} exceeds the {maximum}-byte bound")
    if "\x00" in text:
        raise I18nError(f"{field_name} must not contain NUL")


def _require_string(document: JsonDocument, key: str) -> str:
    if key not in document:
        raise I18nError(f"catalog is missing the '{key}' member")
    value = document[key]
    if not isinstance(value, str):
        raise I18nError(f"catalog '{key}' must be a string")
    return value


def _parse_message_body(body: JsonDocument, message_id: str) -> Message:
    if not isinstance(body, Mapping):
        raise I18nError(f"message '{message_id}' must be an object")
    unknown = set(body) - {"text", "plural", "comment"}
    if unknown:
        raise I18nError(
            f"message '{message_id}' has unknown member '{sorted(unknown)[0]}'"
        )
    has_text = "text" in body
    has_plural = "plural" in body
    if has_text == has_plural:
        raise I18nError(
            f"message '{message_id}' must carry exactly one of "
            "'text' or 'plural'"
        )
    comment = ""
    if "comment" in body:
        comment_value = body["comment"]
        if not isinstance(comment_value, str):
            raise I18nError(f"message '{message_id}' comment must be a string")
        _validate_text(
            comment_value,
            MAX_COMMENT_BYTES,
            f"message '{message_id}' comment",
        )
        comment = comment_value
    if has_text:
        text_value = body["text"]
        if not isinstance(text_value, str):
            raise I18nError(f"message '{message_id}' text must be a string")
        _validate_text(text_value, MAX_TEXT_BYTES, f"message '{message_id}'")
        placeholders = parse_placeholders(text_value)
        if len(placeholders) > MAX_PLACEHOLDERS:
            raise I18nError(
                f"message '{message_id}' exceeds the "
                f"{MAX_PLACEHOLDERS}-placeholder bound"
            )
        return Message(False, text=text_value, comment=comment)
    forms = body["plural"]
    if not isinstance(forms, Mapping) or not forms:
        raise I18nError(
            f"message '{message_id}' plural family must be a non-empty object"
        )
    normalized: dict[str, str] = {}
    from avui.i18n.services import plural_category_from_name

    for category, form in forms.items():
        plural_category_from_name(category)  # fail closed on unknown categories
        if not isinstance(form, str):
            raise I18nError(
                f"message '{message_id}' form '{category}' must be a string"
            )
        _validate_text(
            form, MAX_TEXT_BYTES, f"message '{message_id}' form '{category}'"
        )
        form_signature = parse_placeholders(form)
        if len(form_signature) > MAX_PLACEHOLDERS:
            raise I18nError(
                f"message '{message_id}' exceeds the "
                f"{MAX_PLACEHOLDERS}-placeholder bound"
            )
        normalized[category] = form
    if "other" not in normalized:
        raise I18nError(
            f"message '{message_id}' plural family lacks the required 'other' "
            "form"
        )
    return Message(True, plural_forms=normalized, comment=comment)


class Catalog:
    """An immutable, validated ``avui.catalog/v1`` message catalog."""

    def __init__(self, document: JsonDocument) -> None:
        if not isinstance(document, Mapping):
            raise I18nError("catalog document must be a JSON object")
        unknown = set(document) - {
            "schema",
            "catalog_id",
            "language",
            "version",
            "fallback",
            "messages",
            "comment",
        }
        if unknown:
            raise I18nError(f"catalog has unknown member '{sorted(unknown)[0]}'")
        schema = _require_string(document, "schema")
        if schema != _CATALOG_SCHEMA:
            raise I18nError(
                f'catalog schema must be "{_CATALOG_SCHEMA}", got "{schema}"'
            )
        catalog_id = _require_string(document, "catalog_id")
        if not _CATALOG_ID_RE.match(catalog_id):
            raise I18nError(
                f'catalog_id "{catalog_id}" is not a dotted lowercase catalog '
                "identity"
            )
        self._catalog_id = catalog_id

        from avui.i18n.locale import Locale

        self._language = Locale.parse(_require_string(document, "language")).to_tag()
        version = _require_string(document, "version")
        if not _VERSION_RE.match(version):
            raise I18nError(f'catalog version "{version}" is not semantic versioning')
        self._version = version

        fallback: list[str] = []
        if "fallback" in document:
            raw_fallback = document["fallback"]
            if not isinstance(raw_fallback, list):
                raise I18nError("catalog fallback must be an array of language tags")
            for tag in raw_fallback:
                if not isinstance(tag, str):
                    raise I18nError("catalog fallback entries must be strings")
                canonical = Locale.parse(tag).to_tag()
                if canonical in fallback:
                    raise I18nError(f'catalog fallback chain repeats "{canonical}"')
                fallback.append(canonical)
        self._fallback = tuple(fallback)

        if "messages" not in document:
            raise I18nError("catalog is missing the 'messages' member")
        messages = document["messages"]
        if not isinstance(messages, Mapping):
            raise I18nError("catalog messages must be an object")
        if not messages:
            raise I18nError("catalog must declare at least one message")
        if len(messages) > MAX_MESSAGES:
            raise I18nError(
                f"catalog exceeds the {MAX_MESSAGES}-message bound"
            )
        parsed: dict[str, Message] = {}
        for message_id, body in messages.items():
            if not _MESSAGE_ID_RE.match(message_id):
                raise I18nError(
                    f'message id "{message_id}" is not a stable '
                    "language-neutral message ID"
                )
            parsed[message_id] = _parse_message_body(body, message_id)
        self._messages: Mapping[str, Message] = dict(parsed)

    @classmethod
    def from_json_text(cls, json_text: str | bytes) -> Catalog:
        """Parse, validate, and adopt one ``avui.catalog/v1`` document."""

        try:
            document = json.loads(json_text)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise I18nError(f"catalog is not valid JSON: {error}") from error
        return cls(document)

    @classmethod
    def from_path(cls, path: str | Path) -> Catalog:
        """Load one catalog from a UTF-8 JSON file."""

        try:
            raw = Path(path).read_bytes()
        except OSError as error:
            raise I18nError(f"catalog file '{path}' is unreadable: {error}") from error
        try:
            document = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise I18nError(f"catalog is not valid JSON: {error}") from error
        return cls(document)

    @property
    def catalog_id(self) -> str:
        return self._catalog_id

    @property
    def language(self) -> str:
        return self._language

    @property
    def version(self) -> str:
        return self._version

    @property
    def fallback(self) -> tuple[str, ...]:
        """Ordered fallback chain of language tags (may be empty)."""

        return self._fallback

    @property
    def messages(self) -> Mapping[str, Message]:
        return self._messages

    def find(self, message_id: str) -> Message | None:
        """Return the entry for ``message_id``, or ``None`` when absent."""

        return self._messages.get(message_id)

    def __len__(self) -> int:
        return len(self._messages)

    def __iter__(self) -> Iterator[str]:
        return iter(self._messages)


class CatalogChain:
    """Fallback resolution over an ordered list of catalogs.

    The first catalog in the chain containing a message ID wins
    (most-specific language first; English last for framework chains). The
    chain owns its catalogs, so returned messages stay valid for its
    lifetime.
    """

    def __init__(self, catalogs: list[Catalog]) -> None:
        self._catalogs = tuple(catalogs)

    @property
    def catalogs(self) -> tuple[Catalog, ...]:
        return self._catalogs

    def find(self, message_id: str) -> tuple[Message | None, str | None]:
        """Resolve ``message_id``; returns ``(message, origin_language)``."""

        for catalog in self._catalogs:
            message = catalog.find(message_id)
            if message is not None:
                return message, catalog.language
        return None, None
