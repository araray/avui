"""AVUI localization foundation (AVUI-I18N-001..004).

Stable language-neutral message IDs, typed named placeholders, catalog
metadata with fallback chains, injected locale and number/date/duration/plural
formatting services, bounded formatting with safe missing/invalid placeholder
diagnostics, and ASCII-safe English fallback behavior. The canonical English
catalog lives at ``resources/i18n/avui.catalog.en.v1.json`` and is consumed
identically by the C++ and Python realizations; see the parity cases at
``tests/i18n/parity_cases.json``.

This module never reads or mutates the process locale and never requires a
locale library: locales are inert values and formatting is injected through
:class:`LocalizationService` (:class:`AsciiLocalization` is the ASCII-safe
default used under ``LC_ALL=C``).
"""

from __future__ import annotations

from pathlib import Path

from avui.i18n.catalog import (
    MAX_COMMENT_BYTES,
    MAX_MESSAGES,
    MAX_PLACEHOLDERS,
    MAX_TEXT_BYTES,
    Catalog,
    CatalogChain,
    I18nError,
    Message,
    Placeholder,
    PlaceholderType,
    parse_placeholders,
)
from avui.i18n.format import (
    Argument,
    DiagnosticKind,
    FormatDiagnostic,
    FormatOptions,
    FormatResult,
    Formatter,
)
from avui.i18n.locale import Locale
from avui.i18n.services import (
    AsciiLocalization,
    LocalizationService,
    PluralCategory,
    ascii_fold,
    ascii_number,
    plural_category_from_name,
    plural_category_name,
)

__all__ = [
    "MAX_COMMENT_BYTES",
    "MAX_MESSAGES",
    "MAX_PLACEHOLDERS",
    "MAX_TEXT_BYTES",
    "Argument",
    "AsciiLocalization",
    "Catalog",
    "CatalogChain",
    "DiagnosticKind",
    "FormatDiagnostic",
    "FormatOptions",
    "FormatResult",
    "Formatter",
    "I18nError",
    "Locale",
    "LocalizationService",
    "Message",
    "Placeholder",
    "PlaceholderType",
    "PluralCategory",
    "ascii_fold",
    "ascii_number",
    "parse_placeholders",
    "plural_category_from_name",
    "plural_category_name",
]


def default_catalog_candidates(
    env_override: str | None = None,
) -> list[Path]:
    """Ordered canonical English catalog candidates (AVUI-I18N-001).

    The catalog ships inside the package (``avui/resources/i18n/``) so an
    installed distribution needs no source checkout; a source tree resolves
    the repository copy as a fallback, and an explicit environment override
    always wins. Callers pick the first existing candidate.
    """

    candidates: list[Path] = []
    if env_override:
        candidates.append(Path(env_override))
    package_root = Path(__file__).resolve().parents[1]
    candidates.append(
        package_root / "resources" / "i18n" / "avui.catalog.en.v1.json"
    )
    candidates.append(
        package_root.parents[1] / "resources" / "i18n" / "avui.catalog.en.v1.json"
    )
    return candidates
