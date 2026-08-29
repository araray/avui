"""Semantic style tokens and authoring patches (AVUI-STY-001)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from avui.render import Attr, Color, Style

TOKEN_SURFACE_DEFAULT = "surface.default"
TOKEN_TEXT_PRIMARY = "text.primary"
TOKEN_STATUS_ERROR = "status.error"
TOKEN_FOCUS_BORDER = "focus.border"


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


def valid_token_name(name: str) -> bool:
    if not isinstance(name, str):
        return False
    if not name or len(name) > 64:
        return False
    segments = name.split(".")
    return all(
        segment
        and len(segment) <= 32
        and all(
            "a" <= character <= "z" or "0" <= character <= "9" or character in "-_"
            for character in segment
        )
        for segment in segments
    )


def normalize_token_name(name: str) -> str | None:
    if not isinstance(name, str):
        raise TypeError("token name must be a string")
    normalized = name.lower()
    return normalized if valid_token_name(normalized) else None


@dataclass(frozen=True, slots=True)
class ColorRef:
    color: Color | None = None
    token: str | None = None

    def __post_init__(self) -> None:
        if self.color is not None and not isinstance(self.color, Color):
            raise TypeError("color reference color must be a Color or None")
        if self.token is not None and not isinstance(self.token, str):
            raise TypeError("color reference token must be a string or None")
        if self.color is not None and self.token is not None:
            raise ValueError("color reference cannot contain both color and token")


@dataclass(frozen=True, slots=True)
class StylePatch:
    token: str | None = None
    fg: ColorRef | None = None
    bg: ColorRef | None = None
    attrs: Attr = Attr.NONE

    def __post_init__(self) -> None:
        if self.token is not None and not isinstance(self.token, str):
            raise TypeError("style patch token must be a string or None")
        if self.fg is not None and not isinstance(self.fg, ColorRef):
            raise TypeError("style patch foreground must be a ColorRef or None")
        if self.bg is not None and not isinstance(self.bg, ColorRef):
            raise TypeError("style patch background must be a ColorRef or None")
        if not isinstance(self.attrs, Attr):
            raise TypeError("style patch attrs must be an Attr set")


class TokenTable:
    def __init__(self) -> None:
        self._tokens: dict[str, Style] = {}

    def define(
        self,
        name: str,
        value: Style,
        diagnostics: list[Diagnostic] | None = None,
    ) -> bool:
        if not isinstance(value, Style):
            raise TypeError("token value must be a Style")
        normalized = normalize_token_name(name)
        if normalized is None:
            if diagnostics is not None:
                diagnostics.append(
                    Diagnostic(
                        DiagnosticSeverity.ERROR,
                        "style.token.name",
                        name,
                        f"invalid token name {name!r}",
                        "use dot-separated [a-z 0-9 - _] segments",
                    )
                )
            return False
        self._tokens[normalized] = value
        return True

    def find(self, name: str) -> Style | None:
        if not isinstance(name, str):
            raise TypeError("token lookup name must be a string")
        return self._tokens.get(name)

    def contains(self, name: str) -> bool:
        return self.find(name) is not None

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
    if not isinstance(patch, StylePatch) or not isinstance(tokens, TokenTable):
        raise TypeError("resolve_patch requires StylePatch and TokenTable values")

    def unknown(name: str) -> None:
        if diagnostics is not None:
            diagnostics.append(
                Diagnostic(
                    DiagnosticSeverity.ERROR,
                    "style.token.unknown",
                    context,
                    f"unknown semantic token {name!r}",
                    "define the token or use a concrete color",
                )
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
