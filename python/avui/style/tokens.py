"""Semantic style tokens and authoring patches (AVUI-STY-001)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
import re

from avui.errors import ArgumentError
from avui.render import Attr, Color, Style
from avui.text import sanitize


TOKEN_SURFACE_DEFAULT = "surface.default"
TOKEN_TEXT_PRIMARY = "text.primary"
TOKEN_STATUS_ERROR = "status.error"
TOKEN_FOCUS_BORDER = "focus.border"

MAX_STYLE_TOKENS = 4096
MAX_STYLE_DIAGNOSTICS = 4096
MAX_STYLE_DIAGNOSTIC_BYTES = 4096

_MAX_TOKEN_NAME_BYTES = 64
_MAX_TOKEN_SEGMENT_BYTES = 32
_MAX_DIAGNOSTIC_CODE_BYTES = 128
_TOKEN_PREVIEW_CHARACTERS = _MAX_TOKEN_NAME_BYTES + 1
_STABLE_DIAGNOSTIC_CODE = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)+$")


def _style_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
    )


def _bounded_text(
    value: object,
    parameter: str,
    source: str,
    maximum_bytes: int,
    *,
    allow_empty: bool = False,
    display_safe: bool = False,
) -> str:
    if type(value) is not str or (not allow_empty and not value):
        qualifier = "text" if allow_empty else "non-empty text"
        raise _style_argument(
            f"style {parameter} must be {qualifier}",
            parameter,
            source,
        )
    # Every Unicode scalar occupies at least one UTF-8 byte. Reject a hostile
    # giant string without first allocating another giant byte string.
    if len(value) > maximum_bytes:
        raise _style_argument(
            f"style {parameter} exceeds its UTF-8 byte bound",
            parameter,
            source,
            context={"maximum_bytes": maximum_bytes},
        )
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _style_argument(
            f"style {parameter} must contain valid Unicode text",
            parameter,
            source,
        ) from error
    if len(encoded) > maximum_bytes:
        raise _style_argument(
            f"style {parameter} exceeds its UTF-8 byte bound",
            parameter,
            source,
            context={"maximum_bytes": maximum_bytes},
        )
    if not display_safe:
        if "\x00" in value:
            raise _style_argument(
                f"style {parameter} must not contain NUL",
                parameter,
                source,
            )
        return value
    safe = sanitize(value).replace("\r", " ").replace("\n", " ").strip()
    if not safe and not allow_empty:
        raise _style_argument(
            f"style {parameter} must contain displayable text",
            parameter,
            source,
        )
    if len(safe.encode("utf-8")) > maximum_bytes:
        raise _style_argument(
            f"style {parameter} expands beyond its UTF-8 byte bound after sanitization",
            parameter,
            source,
            context={"maximum_bytes": maximum_bytes},
        )
    return safe


def _ascii_normalize_token_name(name: str) -> str | None:
    if not name or len(name) > _MAX_TOKEN_NAME_BYTES:
        return None
    normalized = "".join(
        chr(ord(character) + 32) if "A" <= character <= "Z" else character
        for character in name
    )
    return normalized if valid_token_name(normalized) else None


def _token_argument(
    value: object,
    parameter: str,
    source: str,
    *,
    optional: bool = False,
) -> str | None:
    if optional and value is None:
        return None
    if type(value) is not str:
        raise _style_argument(
            f"style {parameter} must be a token-name string",
            parameter,
            source,
        )
    normalized = _ascii_normalize_token_name(value)
    if normalized is None:
        raise _style_argument(
            f"style {parameter} must be a bounded dot-separated token name",
            parameter,
            source,
            context={
                "maximum_bytes": _MAX_TOKEN_NAME_BYTES,
                "maximum_segment_bytes": _MAX_TOKEN_SEGMENT_BYTES,
            },
        )
    return normalized


class DiagnosticSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class Diagnostic:
    severity: DiagnosticSeverity
    code: str
    context: str
    message: str
    hint: str

    def __post_init__(self) -> None:
        source = "avui.style.Diagnostic"
        if not isinstance(self.severity, DiagnosticSeverity):
            raise _style_argument(
                "style diagnostic severity must be a DiagnosticSeverity",
                "severity",
                source,
            )
        code = _bounded_text(
            self.code,
            "code",
            source,
            _MAX_DIAGNOSTIC_CODE_BYTES,
        )
        if _STABLE_DIAGNOSTIC_CODE.fullmatch(code) is None:
            raise _style_argument(
                "style diagnostic code must be a stable dotted identifier",
                "code",
                source,
            )
        object.__setattr__(
            self,
            "context",
            _bounded_text(
                self.context,
                "context",
                source,
                MAX_STYLE_DIAGNOSTIC_BYTES,
                allow_empty=True,
                display_safe=True,
            ),
        )
        for field_name in ("message", "hint"):
            object.__setattr__(
                self,
                field_name,
                _bounded_text(
                    getattr(self, field_name),
                    field_name,
                    source,
                    MAX_STYLE_DIAGNOSTIC_BYTES,
                    display_safe=True,
                ),
            )


_DIAGNOSTICS_TRUNCATED = Diagnostic(
    DiagnosticSeverity.WARNING,
    "style.diagnostics.truncated",
    "style",
    "additional style diagnostics were dropped at the retention limit",
    "fix earlier diagnostics before compiling the theme again",
)


def _diagnostic_list(
    diagnostics: object,
    parameter: str,
    source: str,
) -> list[Diagnostic] | None:
    if diagnostics is None:
        return None
    if type(diagnostics) is not list:
        raise _style_argument(
            "style diagnostics must be a list or None",
            parameter,
            source,
        )
    return diagnostics


def _append_diagnostic(
    diagnostics: list[Diagnostic] | None,
    diagnostic: Diagnostic,
) -> None:
    if diagnostics is None or len(diagnostics) >= MAX_STYLE_DIAGNOSTICS:
        return
    if len(diagnostics) == MAX_STYLE_DIAGNOSTICS - 1:
        diagnostics.append(_DIAGNOSTICS_TRUNCATED)
        return
    diagnostics.append(diagnostic)


def _safe_token_preview(name: str) -> str:
    preview = sanitize(name[:_TOKEN_PREVIEW_CHARACTERS])
    preview = preview.replace("\r", " ").replace("\n", " ").strip()
    if not preview:
        preview = "<invalid>"
    if len(name) > _MAX_TOKEN_NAME_BYTES:
        preview = preview[:_MAX_TOKEN_NAME_BYTES] + "…"
    return preview


def valid_token_name(name: str) -> bool:
    if type(name) is not str:
        return False
    if not name or len(name) > _MAX_TOKEN_NAME_BYTES:
        return False
    segments = name.split(".")
    return all(
        segment
        and len(segment) <= _MAX_TOKEN_SEGMENT_BYTES
        and all(
            "a" <= character <= "z"
            or "0" <= character <= "9"
            or character in "-_"
            for character in segment
        )
        for segment in segments
    )


def normalize_token_name(name: str) -> str | None:
    if type(name) is not str:
        raise _style_argument(
            "style token name must be a string",
            "name",
            "avui.style.normalize_token_name",
        )
    return _ascii_normalize_token_name(name)


@dataclass(frozen=True, slots=True)
class ColorRef:
    color: Color | None = None
    token: str | None = None

    def __post_init__(self) -> None:
        source = "avui.style.ColorRef"
        if self.color is not None and not isinstance(self.color, Color):
            raise _style_argument(
                "style color reference color must be a Color or None",
                "color",
                source,
            )
        if self.color is not None and self.token is not None:
            raise _style_argument(
                "style color reference cannot contain both color and token",
                "color/token",
                source,
            )
        object.__setattr__(
            self,
            "token",
            _token_argument(self.token, "token", source, optional=True),
        )


@dataclass(frozen=True, slots=True)
class StylePatch:
    token: str | None = None
    fg: ColorRef | None = None
    bg: ColorRef | None = None
    attrs: Attr = Attr.NONE

    def __post_init__(self) -> None:
        source = "avui.style.StylePatch"
        object.__setattr__(
            self,
            "token",
            _token_argument(self.token, "token", source, optional=True),
        )
        if self.fg is not None and not isinstance(self.fg, ColorRef):
            raise _style_argument(
                "style patch foreground must be a ColorRef or None",
                "fg",
                source,
            )
        if self.bg is not None and not isinstance(self.bg, ColorRef):
            raise _style_argument(
                "style patch background must be a ColorRef or None",
                "bg",
                source,
            )
        if not isinstance(self.attrs, Attr):
            raise _style_argument(
                "style patch attrs must be an Attr set",
                "attrs",
                source,
            )


class TokenTable:
    def __init__(self) -> None:
        self._tokens: dict[str, Style] = {}

    def define(
        self,
        name: str,
        value: Style,
        diagnostics: list[Diagnostic] | None = None,
    ) -> bool:
        source = "avui.style.TokenTable.define"
        if type(name) is not str:
            raise _style_argument(
                "style token name must be a string",
                "name",
                source,
            )
        if not isinstance(value, Style):
            raise _style_argument(
                "style token value must be a Style",
                "value",
                source,
            )
        selected_diagnostics = _diagnostic_list(diagnostics, "diagnostics", source)
        normalized = _ascii_normalize_token_name(name)
        if normalized is None:
            preview = _safe_token_preview(name)
            _append_diagnostic(
                selected_diagnostics,
                Diagnostic(
                    DiagnosticSeverity.ERROR,
                    "style.token.name",
                    preview,
                    f"invalid token name {preview!r}",
                    "use dot-separated [a-z 0-9 - _] segments",
                ),
            )
            return False
        if normalized not in self._tokens and len(self._tokens) >= MAX_STYLE_TOKENS:
            _append_diagnostic(
                selected_diagnostics,
                Diagnostic(
                    DiagnosticSeverity.ERROR,
                    "style.token.capacity",
                    normalized,
                    "semantic token table reached its definition limit",
                    "remove an unused definition before adding another token",
                ),
            )
            return False
        self._tokens[normalized] = value
        return True

    def find(self, name: str) -> Style | None:
        if type(name) is not str:
            raise _style_argument(
                "style token lookup name must be a string",
                "name",
                "avui.style.TokenTable.find",
            )
        if len(name) > _MAX_TOKEN_NAME_BYTES:
            return None
        return self._tokens.get(name)

    def contains(self, name: str) -> bool:
        if type(name) is not str:
            raise _style_argument(
                "style token lookup name must be a string",
                "name",
                "avui.style.TokenTable.contains",
            )
        return False if len(name) > _MAX_TOKEN_NAME_BYTES else name in self._tokens

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._tokens))

    def __len__(self) -> int:
        return len(self._tokens)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, TokenTable) and self._tokens == other._tokens


def resolve_patch(
    patch: StylePatch,
    tokens: TokenTable,
    diagnostics: list[Diagnostic] | None = None,
    context: str = "",
) -> Style:
    source = "avui.style.resolve_patch"
    if not isinstance(patch, StylePatch):
        raise _style_argument(
            "style patch must be a StylePatch",
            "patch",
            source,
        )
    if not isinstance(tokens, TokenTable):
        raise _style_argument(
            "style tokens must be a TokenTable",
            "tokens",
            source,
        )
    selected_diagnostics = _diagnostic_list(diagnostics, "diagnostics", source)
    selected_context = _bounded_text(
        context,
        "context",
        source,
        MAX_STYLE_DIAGNOSTIC_BYTES,
        allow_empty=True,
        display_safe=True,
    )

    def unknown(name: str) -> None:
        _append_diagnostic(
            selected_diagnostics,
            Diagnostic(
                DiagnosticSeverity.ERROR,
                "style.token.unknown",
                selected_context,
                f"unknown semantic token {name!r}",
                "define the token or use a concrete color",
            ),
        )

    resolved = Style()
    if patch.token is not None:
        base = tokens.find(patch.token)
        if base is None:
            unknown(patch.token)
        else:
            resolved = base

    foreground: Color | None = None
    background: Color | None = None
    if patch.fg is not None:
        if patch.fg.color is not None:
            foreground = patch.fg.color
        elif patch.fg.token is not None:
            token = tokens.find(patch.fg.token)
            if token is None:
                unknown(patch.fg.token)
            else:
                foreground = token.fg
    if patch.bg is not None:
        if patch.bg.color is not None:
            background = patch.bg.color
        elif patch.bg.token is not None:
            token = tokens.find(patch.bg.token)
            if token is None:
                unknown(patch.bg.token)
            else:
                background = token.bg
    return resolved.merge(Style(foreground, background, patch.attrs))
