"""Bounded, diagnosable message formatting (AVUI-I18N-001/002/004).

The :class:`Formatter` resolves a message ID through a
:class:`~avui.i18n.catalog.CatalogChain`, selects the text (plural categories
through the injected service), and substitutes the caller's typed named
arguments. Formatting is total and safe: a missing message, a missing
argument, a type mismatch, an extra argument, or an invalid value never
aborts or truncates silently — each produces a visible, bounded output plus
an explicit :class:`FormatDiagnostic` for the structured error channel.
Output is bounded by ``FormatOptions.max_output_bytes`` with an ASCII
``...`` overflow marker (AVUI-I18N-004 keeps degradation ASCII-safe).

Parity contract with cpp/include/avui/i18n/format.hpp and
cpp/src/i18n/format.cpp: identical diagnostic kinds, identical renderings,
identical bounds.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Sequence

from avui.i18n.catalog import (
    I18nError,
    CatalogChain,
    PlaceholderType,
    TextSegment,
    parse_segments,
)
from avui.i18n.locale import Locale
from avui.i18n.services import LocalizationService, plural_category_name

MIN_OUTPUT_BYTES = 16
MAX_DETAIL_BYTES = 200
_OVERFLOW_MARKER = "..."


class DiagnosticKind(Enum):
    """Closed set of format diagnostics.

    Every kind is visible in the rendered text (missing messages and
    arguments appear as bounded ``{...}`` sentinels) and in the diagnostics
    list.
    """

    MISSING_MESSAGE = "missing_message"
    MISSING_CATEGORY = "missing_category"
    MISSING_ARGUMENT = "missing_argument"
    TYPE_MISMATCH = "type_mismatch"
    INVALID_ARGUMENT = "invalid_argument"
    EXTRA_ARGUMENT = "extra_argument"
    OVERFLOW = "overflow"


@dataclass(frozen=True)
class FormatDiagnostic:
    """One closed-grammar format finding."""

    kind: DiagnosticKind
    placeholder: str = ""
    detail: str = ""


@dataclass(frozen=True)
class Argument:
    """One typed named argument; construct through the typed factories."""

    type: str
    text_value: str = ""
    number_value: float = 0.0
    epoch_value: int = 0

    @classmethod
    def text(cls, value: str) -> Argument:
        return cls("text", text_value=value)

    @classmethod
    def number(cls, value: float) -> Argument:
        return cls("number", number_value=value)

    @classmethod
    def date(cls, epoch_seconds: int) -> Argument:
        return cls("date", epoch_value=epoch_seconds)

    @classmethod
    def time(cls, epoch_seconds: int) -> Argument:
        return cls("time", epoch_value=epoch_seconds)

    @classmethod
    def duration(cls, seconds: float) -> Argument:
        return cls("duration", number_value=seconds)


@dataclass(frozen=True)
class FormatResult:
    """Bounded rendered text plus the closed diagnostics list."""

    text: str
    diagnostics: tuple[FormatDiagnostic, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.diagnostics


@dataclass(frozen=True)
class FormatOptions:
    """Formatting bounds; rendered messages never exceed ``max_output_bytes``."""

    max_output_bytes: int = 4096


class Formatter:
    """Formats catalog messages with injected locale and services.

    ``chain`` and ``service`` are injected; the locale is injected, never
    read from ambient process state. Instances are immutable and
    thread-safe.
    """

    def __init__(
        self,
        chain: CatalogChain,
        service: LocalizationService,
        locale: Locale,
        options: FormatOptions | None = None,
    ) -> None:
        resolved = options or FormatOptions()
        if resolved.max_output_bytes < MIN_OUTPUT_BYTES:
            raise I18nError(
                f"max_output_bytes must be at least {MIN_OUTPUT_BYTES}",
                parameter="options",
            )
        self._chain = chain
        self._service = service
        self._locale = locale
        self._options = resolved

    @property
    def locale(self) -> Locale:
        return self._locale

    def format(
        self, message_id: str, args: Mapping[str, Argument] | None = None
    ) -> FormatResult:
        """Format the simple (non-plural) message ``message_id``."""

        return self._render(message_id, False, 0.0, args or {})

    def format_plural(
        self,
        message_id: str,
        count: float,
        args: Mapping[str, Argument] | None = None,
    ) -> FormatResult:
        """Format the plural message ``message_id`` for ``count``."""

        return self._render(message_id, True, count, args or {})

    def _render(
        self,
        message_id: str,
        plural_request: bool,
        count: float,
        args: Mapping[str, Argument],
    ) -> FormatResult:
        diagnostics: list[FormatDiagnostic] = []
        pieces: list[str] = []
        overflow = False
        total_bytes = 0

        def add(
            kind: DiagnosticKind, placeholder: str, detail: str
        ) -> None:
            diagnostics.append(
                FormatDiagnostic(kind, placeholder, detail[:MAX_DETAIL_BYTES])
            )

        def emit(piece: str) -> None:
            nonlocal overflow, total_bytes
            if overflow:
                return
            size = len(piece.encode("utf-8", "replace"))
            if total_bytes + size > self._options.max_output_bytes:
                overflow = True
                return
            total_bytes += size
            pieces.append(piece)

        message, _origin = self._chain.find(message_id)
        if message is None:
            emit("{" + message_id + "}")
            add(
                DiagnosticKind.MISSING_MESSAGE,
                "",
                f'no catalog in the fallback chain has message "{message_id}"',
            )
            return self._finish(pieces, diagnostics, overflow)

        sentinel = False
        selected: str | None = None
        if message.plural != plural_request:
            if plural_request:
                add(
                    DiagnosticKind.TYPE_MISMATCH,
                    "",
                    f'message "{message_id}" is not plural; use format()',
                )
            else:
                add(
                    DiagnosticKind.MISSING_CATEGORY,
                    "",
                    f'message "{message_id}" is plural; use format_plural()',
                )
            sentinel = True
        elif message.plural:
            category = self._service.select_plural(count, self._locale)
            forms = message.plural_forms
            selected = forms.get(plural_category_name(category))
            if selected is None:
                selected = forms.get("other")
            if selected is None:
                emit("{" + message_id + "}")
                add(
                    DiagnosticKind.MISSING_CATEGORY,
                    "",
                    f'plural message "{message_id}" lacks form '
                    f'"{plural_category_name(category)}" and \'other\'',
                )
                return self._finish(pieces, diagnostics, overflow)
        else:
            selected = message.text

        placeholders: Sequence[TextSegment] = ()
        if sentinel:
            emit("{" + message_id + "}")
        else:
            assert selected is not None
            try:
                placeholders = parse_segments(selected)
                for segment in placeholders:
                    if segment.is_placeholder:
                        try:
                            PlaceholderType(segment.type_name)
                        except ValueError as error:
                            raise I18nError(
                                f"unknown placeholder type "
                                f"'{segment.type_name}'"
                            ) from error
            except I18nError as error:
                # Catalogs are validated at load, so this is unreachable for
                # loaded catalogs; formatting stays total by degrading.
                emit("{" + message_id + "}")
                add(DiagnosticKind.INVALID_ARGUMENT, "", str(error))
                return self._finish(pieces, diagnostics, overflow)

        referenced: list[str] = []
        for segment in placeholders:
            if not segment.is_placeholder:
                emit(segment.content)
                continue
            placeholder_name = segment.content
            placeholder_type = segment.type_name
            referenced.append(placeholder_name)
            argument = args.get(placeholder_name)
            if argument is None:
                emit("{" + placeholder_name + "}")
                add(
                    DiagnosticKind.MISSING_ARGUMENT,
                    placeholder_name,
                    f'no argument supplied for placeholder "{placeholder_name}"',
                )
                continue
            invalid = False
            rendered = ""
            expected = placeholder_type
            if argument.type != expected:
                article = "" if expected == "text" else " a"
                add(
                    DiagnosticKind.TYPE_MISMATCH,
                    placeholder_name,
                    f'placeholder "{placeholder_name}" expects'
                    f"{article} {expected}",
                )
            if expected == "text":
                if "\x00" in argument.text_value:
                    invalid = True
                    rendered = argument.text_value.replace("\x00", "")
                else:
                    rendered = argument.text_value
                if any(0xD800 <= ord(ch) <= 0xDFFF for ch in rendered):
                    invalid = True
                    rendered = "".join(
                        "\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch
                        for ch in rendered
                    )
            elif expected == "number":
                if not math.isfinite(argument.number_value):
                    invalid = True
                rendered = self._service.format_number(
                    argument.number_value, self._locale
                )
            elif expected == "date":
                rendered = self._service.format_date(argument.epoch_value, self._locale)
            elif expected == "time":
                rendered = self._service.format_time(argument.epoch_value, self._locale)
            else:  # duration
                if not math.isfinite(argument.number_value) or (
                    argument.number_value < 0
                ):
                    invalid = True
                rendered = self._service.format_duration(
                    argument.number_value, self._locale
                )
            if invalid:
                add(
                    DiagnosticKind.INVALID_ARGUMENT,
                    placeholder_name,
                    f'argument "{placeholder_name}" is outside the closed '
                    "value domain",
                )
            emit(rendered)
        for name in sorted(args):
            if name not in referenced:
                add(
                    DiagnosticKind.EXTRA_ARGUMENT,
                    name,
                    f'argument "{name}" is not referenced by the message',
                )
        return self._finish(pieces, diagnostics, overflow)

    def _finish(
        self,
        pieces: list[str],
        diagnostics: list[FormatDiagnostic],
        overflow: bool,
    ) -> FormatResult:
        text = "".join(pieces)
        if overflow:
            keep = self._options.max_output_bytes - len(_OVERFLOW_MARKER)
            encoded = text.encode("utf-8")
            if len(encoded) > keep:
                text = encoded[:keep].decode("utf-8", errors="ignore")
            text += _OVERFLOW_MARKER
            diagnostics.append(
                FormatDiagnostic(
                    DiagnosticKind.OVERFLOW,
                    "",
                    f"formatted output exceeded the "
                    f"{self._options.max_output_bytes}-byte bound",
                )
            )
        return FormatResult(text, tuple(diagnostics))
