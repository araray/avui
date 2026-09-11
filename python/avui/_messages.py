"""Domain message seam for the I1C widget/layout/style/accessibility batches.

User-visible messages in the widget, layout, style, tag, event, focus, text,
and accessibility domains are catalog messages (AVUI-I18N-001/002): call sites
pass a stable language-neutral message ID plus typed named arguments, and this
module renders the text through the I0 localization foundation. English is the
canonical fallback language; the catalog is the shared
``resources/i18n/avui.catalog.en.v1.json`` document consumed identically by
the C++ and Python realizations.

``translate`` is the marker seam the ``scripts/i18n_lint.py`` extract check
scans: every message ID literal passed to the marker must be present in the
canonical catalog, so a typo cannot ship as a silent runtime sentinel.

Formatting is total and bounded: a missing message renders its bounded
``{message.id}`` sentinel (visible, ASCII-safe) instead of raising, and
rendering never reads or mutates the process locale (AVUI-I18N-004). The
catalog and formatter are immutable after load and shared across threads;
assembly is guarded so exactly one instance exists.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

from avui.i18n import (
    Argument,
    AsciiLocalization,
    Catalog,
    CatalogChain,
    Formatter,
    I18nError,
    Locale,
    default_catalog_candidates,
)

__all__ = ["Argument", "translate"]

def _canonical_catalog() -> Path:
    """First existing catalog candidate: env override, package, source tree."""

    candidates = default_catalog_candidates(os.environ.get("AVUI_CATALOG_PATH"))
    for candidate in candidates:
        if candidate.is_file():
            return Path(candidate)
    raise I18nError(
        "canonical English catalog not found; set AVUI_CATALOG_PATH",
        parameter="catalog",
    )

_lock = threading.Lock()
_formatter: Formatter | None = None


def _english_formatter() -> Formatter:
    """Build (once) the canonical English formatter; immutable after load."""

    global _formatter
    if _formatter is None:
        with _lock:
            if _formatter is None:
                catalog = Catalog.from_path(_canonical_catalog())
                chain = CatalogChain([catalog])
                _formatter = Formatter(
                    chain,
                    AsciiLocalization(),
                    Locale.parse("en"),
                )
    return _formatter


def translate(message_id: str, /, **arguments: Any) -> str:
    """Render the catalog message ``message_id`` with typed ``arguments``.

    Total and bounded: unknown IDs, missing arguments, or invalid values
    degrade to the foundation's visible sentinels rather than raising, so
    error paths never mask the original failure. Arguments must already be
    typed :class:`avui.i18n.Argument` values (use the ``Argument.text`` /
    ``Argument.number`` factories at the call site).
    """

    return _english_formatter().format(message_id, arguments).text
