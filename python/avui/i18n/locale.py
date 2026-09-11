"""Locale model for the AVUI localization foundation (AVUI-I18N-003/004).

A :class:`Locale` is an inert value carried to the injected formatting
services — the core never reads the process locale, never mutates it, and
never imports a locale library (AVUI-I18N-003). :meth:`Locale.from_environment`
performs a read-only inspection of ``LC_ALL``/``LC_MESSAGES``/``LANG`` for
hosts that want to seed the injected locale: ``C``/``POSIX`` locales and
non-UTF-8 codesets select the ASCII-degraded C locale (AVUI-I18N-004) and
never change the environment or the process locale.

Parity contract with cpp/include/avui/i18n/locale.hpp and
cpp/src/i18n/locale.cpp: identical tag grammar, identical canonicalization,
identical environment mapping.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from avui.i18n.catalog import I18nError

_LANGUAGE_RE = re.compile(r"^[a-zA-Z]{2,8}$", re.ASCII)
_SCRIPT_RE = re.compile(r"^[a-zA-Z]{4}$", re.ASCII)
_REGION_ALPHA_RE = re.compile(r"^[a-zA-Z]{2}$", re.ASCII)
_REGION_DIGIT_RE = re.compile(r"^[0-9]{3}$", re.ASCII)


@dataclass(frozen=True)
class Locale:
    """An inert locale value: language, optional script, optional region.

    ``ascii_degraded`` is true for the C locale and for locales whose codeset
    is not UTF-8; such locales must receive ASCII-safe messages and fallback
    formatting (AVUI-I18N-004). Codeset subtags never appear in the
    canonical tag. The default locale is English.
    """

    language: str = "en"
    script: str = ""
    region: str = ""
    ascii_degraded: bool = False

    @classmethod
    def parse(cls, tag: str) -> Locale:
        """Parse a BCP 47-lite tag; raises :class:`I18nError` when malformed.

        Accepts ``en``, ``en-US``, ``en-Latn-US``, ``C``, ``POSIX`` with
        ``-`` or ``_`` separators and an optional ``.CODESET`` subtag.
        """

        if not isinstance(tag, str) or not tag or len(tag) > 64:
            raise I18nError(f'invalid locale tag "{tag}"', parameter="tag")
        if tag in ("C", "POSIX", "c", "posix"):
            return cls.c()
        if "@" in tag:
            raise I18nError(
                f'locale modifiers are not supported: "{tag}"', parameter="tag"
            )
        body = tag
        ascii_degraded = False
        dot = body.find(".")
        if dot >= 0:
            normalized = body[dot + 1 :].lower().replace("-", "")
            if normalized != "utf8":
                # Non-UTF-8 codeset: ASCII-degraded messages (AVUI-I18N-004).
                ascii_degraded = True
            body = body[:dot]
        parts = re.split(r"[-_]", body)
        if not 1 <= len(parts) <= 3:
            raise I18nError(f'malformed locale tag "{tag}"', parameter="tag")
        language = parts[0].lower()
        if not _LANGUAGE_RE.match(language):
            raise I18nError(
                f'malformed locale language subtag in "{tag}"', parameter="tag"
            )
        script = ""
        region = ""
        index = 1
        if index < len(parts) and _SCRIPT_RE.match(parts[index]):
            script = parts[index][:1].upper() + parts[index][1:].lower()
            index += 1
        if index < len(parts):
            region = cls._parse_region(parts[index], tag)
            index += 1
        if index != len(parts):
            raise I18nError(f'malformed locale tag "{tag}"', parameter="tag")
        return cls(language, script, region, ascii_degraded)

    @classmethod
    def c(cls) -> Locale:
        """The ASCII-degraded C locale (``LC_ALL=C`` behavior)."""

        return cls("c", ascii_degraded=True)

    @classmethod
    def from_environment(cls) -> Locale:
        """Read-only inspection of the ambient locale variables.

        Consults ``LC_ALL``, then ``LC_MESSAGES``, then ``LANG``; unset or
        empty falls back to English; ``C``/``POSIX`` and non-UTF-8 codesets
        degrade to the C locale; unparsable values degrade rather than abort
        (AVUI-I18N-004). Never mutates the environment or the process locale.
        """

        for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
            value = os.environ.get(name)
            if not value:
                continue
            try:
                return Locale.parse(value)
            except I18nError:
                return cls.c()
        return cls()

    @staticmethod
    def _parse_region(subtag: str, tag: str) -> str:
        if _REGION_ALPHA_RE.match(subtag):
            return subtag.upper()
        if _REGION_DIGIT_RE.match(subtag):
            return subtag
        raise I18nError(
            f'malformed locale region subtag in "{tag}"', parameter="tag"
        )

    def to_tag(self) -> str:
        """Canonical tag (``-``-joined); codesets are never rendered."""

        if self.language == "c":
            return "c"
        parts = [self.language]
        if self.script:
            parts.append(self.script)
        if self.region:
            parts.append(self.region)
        return "-".join(parts)
