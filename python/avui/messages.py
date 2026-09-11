"""User-facing message seam for AVUI domain modules (AVUI-I18N-001/002).

The call-site migration batches (I1A–I1D) replace user-visible concatenated
strings with stable catalog messages. This seam is the single lookup point
those call sites use:

* ``translate(message_id, **args)`` formats a simple catalog message with
  typed named arguments through the canonical English catalog
  (``resources/i18n/avui.catalog.en.v1.json``), the ASCII-safe
  :class:`~avui.i18n.AsciiLocalization` service, and the English locale;
* ``translate_plural(message_id, count, **args)`` formats plural families;
* ``formatter(locale=...)`` exposes the underlying :class:`~avui.i18n.Formatter`
  so hosts can inject another locale over the same catalog chain.

The catalog is loaded lazily once, fail-closed (a missing or malformed
catalog raises :class:`~avui.i18n.I18nError` instead of degrading silently),
and cached; instances are immutable and safe to share across threads. The
module never reads or mutates the process locale. Hosts that ship catalogs
outside a source checkout point ``AVUI_CATALOG_PATH`` at an English catalog
document; the default resolves the canonical resource relative to this file.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Union

from avui.i18n import (
    Argument,
    AsciiLocalization,
    Catalog,
    CatalogChain,
    Formatter,
    I18nError,
    Locale,
)

from avui.i18n import default_catalog_candidates

_CATALOG_FILE = "avui.catalog.en.v1.json"

ArgValue = Union[str, int, float]

_FORMATTER: Formatter | None = None


def english_catalog() -> Catalog:
    """Load and cache the canonical English catalog, fail-closed."""

    candidates = default_catalog_candidates(
        os.environ.get("AVUI_CATALOG_PATH")
    )
    if not any(candidate.name == _CATALOG_FILE for candidate in candidates):
        candidates.append(
            Path(__file__).resolve().parents[2]
            / "resources"
            / "i18n"
            / _CATALOG_FILE
        )
    for candidate in candidates:
        if candidate.is_file():
            return Catalog.from_path(candidate)
    raise I18nError(
        "canonical English catalog not found; set AVUI_CATALOG_PATH",
        parameter="catalog",
    )


def formatter(locale: Locale | None = None) -> Formatter:
    """The English-chain formatter with the injected localization service."""

    global _FORMATTER
    resolved = locale or Locale()
    if locale is None or resolved == Locale():
        if _FORMATTER is None:
            chain = CatalogChain([english_catalog()])
            _FORMATTER = Formatter(chain, AsciiLocalization(), Locale())
        return _FORMATTER
    return Formatter(
        CatalogChain([english_catalog()]), AsciiLocalization(), resolved
    )


def _typed_args(message_id: str, args: dict[str, ArgValue]) -> dict[str, Argument]:
    """Type caller arguments from the catalog's declared placeholder types."""

    message = english_catalog().find(message_id)
    if message is None:
        return {}
    typed: dict[str, Argument] = {}
    for placeholder in message.placeholders:
        value = args.get(placeholder.name)
        if value is None:
            continue
        kind = placeholder.type
        if kind.value == "number":
            typed[placeholder.name] = Argument.number(float(value))
        elif kind.value == "duration":
            typed[placeholder.name] = Argument.duration(float(value))
        elif kind.value == "date":
            typed[placeholder.name] = Argument.date(int(value))
        elif kind.value == "time":
            typed[placeholder.name] = Argument.time(int(value))
        else:
            typed[placeholder.name] = Argument.text(str(value))
    return typed


def translate(message_id: str, /, **args: ArgValue) -> str:
    """Format the user-visible message ``message_id`` in English."""

    return formatter().format(message_id, _typed_args(message_id, args)).text


def translate_plural(message_id: str, count: float, /, **args: ArgValue) -> str:
    """Format the plural message ``message_id`` for ``count`` in English."""

    return (
        formatter()
        .format_plural(message_id, count, _typed_args(message_id, args))
        .text
    )


def reset_cache() -> None:
    """Drop the cached formatter (used by tests and catalog reloads)."""

    global _FORMATTER
    _FORMATTER = None
