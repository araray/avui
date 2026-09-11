"""CLI/doctor message localization marker (I1D domain seam over I0).

The standalone CLI, native doctor, and inspector render human-readable
reports through stable catalog entries in the canonical English catalog
(``resources/i18n/avui.catalog.en.v1.json``). Call sites pass the
language-neutral message ID plus typed named arguments; this module resolves
the ID through the I0 :class:`~avui.i18n.Formatter` and returns the bounded
rendered text. Machine channels — deterministic JSON reports, exit codes,
error codes, schema IDs, paths, and flag spellings — never pass through
here; only human-facing report labels, summaries, and fault sentences do.

The canonical English catalog is the shipped language, so English output is
byte-stable with the pre-migration strings. If the catalog cannot be located
(override it with ``AVUI_I18N_CATALOG``), formatting degrades to the
visible ``{message_id}`` sentinel exactly like a missing catalog message —
never a silent abort. Formatting is bounded and ASCII-safe through
:class:`~avui.i18n.AsciiLocalization`, the service used under ``LC_ALL=C``.
"""

from __future__ import annotations

import os
import threading
from typing import IO, Mapping

from avui.i18n import (
    Argument,
    AsciiLocalization,
    Catalog,
    CatalogChain,
    FormatResult,
    Formatter,
    Locale,
)

from avui.i18n import default_catalog_candidates

SupportsWrite = IO[str]

ENV_CATALOG_OVERRIDE = "AVUI_I18N_CATALOG"
_CATALOG_RELATIVE = ("resources", "i18n", "avui.catalog.en.v1.json")

_lock = threading.Lock()
_chain: CatalogChain | None = None
_formatter: Formatter | None = None
_degraded = False


def catalog_path() -> str:
    """Filesystem path of the canonical English catalog.

    ``AVUI_I18N_CATALOG`` overrides the shipped location, which is resolved
    relative to this module inside a source checkout.
    """

    override = os.environ.get(ENV_CATALOG_OVERRIDE)
    if override:
        # The override wins verbatim (and fails closed at load if unreadable).
        return override
    for candidate in default_catalog_candidates(None):
        if candidate.is_file():
            return str(candidate)
    root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    return os.path.join(root, *_CATALOG_RELATIVE)


def _load() -> tuple[CatalogChain, Formatter] | None:
    """Lazily load the canonical catalog; ``None`` means degraded sentinel mode."""

    global _chain, _formatter, _degraded
    with _lock:
        if _chain is not None and _formatter is not None:
            return _chain, _formatter
        if _degraded:
            return None
        try:
            chain = CatalogChain([Catalog.from_path(catalog_path())])
        except (OSError, ValueError):
            # No terminal I/O here; a missing catalog degrades per call site
            # to the visible sentinel, never a silent empty string.
            _degraded = True
            return None
        _chain = chain
        _formatter = Formatter(chain, AsciiLocalization(), Locale.parse("en"))
        return _chain, _formatter


def default_formatter() -> Formatter | None:
    """The shared ASCII-safe formatter, or ``None`` when degraded."""

    loaded = _load()
    return None if loaded is None else loaded[1]


def _typed_arguments(
    message_id: str, arguments: Mapping[str, object]
) -> dict[str, Argument]:
    """Coerce raw call-site values to the placeholder types the catalog declares."""

    declared: dict[str, str] = {}
    loaded = _load()
    if loaded is not None:
        message, _origin = loaded[0].find(message_id)
        if message is not None:
            declared = {
                placeholder.name: placeholder.type.value
                for placeholder in message.placeholders
            }
    typed: dict[str, Argument] = {}
    for name, value in arguments.items():
        if declared.get(name) == "number":
            if isinstance(value, bool):
                typed[name] = Argument.number(float(value))
            elif isinstance(value, (int, float)):
                typed[name] = Argument.number(float(value))
            else:
                typed[name] = Argument.number(0.0)
        else:
            typed[name] = Argument.text(str(value))
    return typed


def format_message(
    message_id: str, arguments: Mapping[str, object] | None = None
) -> FormatResult:
    """Format ``message_id`` with the declared typed arguments.

    The full :class:`~avui.i18n.FormatResult` is returned so callers that
    care can surface the diagnostics channel; :func:`translate` keeps only
    the rendered text.
    """

    loaded = _load()
    if loaded is None:
        return FormatResult("{" + message_id + "}")
    return loaded[1].format(message_id, _typed_arguments(message_id, arguments or {}))


def translate(message_id: str, **arguments: object) -> str:
    """Render one catalog message; the marker checked by ``i18n_lint extract``."""

    return format_message(message_id, arguments).text


def format_plural_message(
    message_id: str, count: float, arguments: Mapping[str, object] | None = None
) -> FormatResult:
    """Format the plural message ``message_id`` for ``count``."""

    loaded = _load()
    if loaded is None:
        return FormatResult("{" + message_id + "}")
    typed = _typed_arguments(message_id, arguments or {})
    typed.setdefault("count", Argument.number(float(count)))
    return loaded[1].format_plural(message_id, float(count), typed)


def translate_plural(message_id: str, count: float, **arguments: object) -> str:
    """Render one plural catalog message for ``count``."""

    return format_plural_message(message_id, count, arguments).text


def write_line(
    stream: SupportsWrite, message_id: str, /, **arguments: object
) -> None:
    """Write one rendered message plus a line terminator to ``stream``.

    Writers use this instead of appending ``"\\n"`` to a :func:`translate`
    result so no translated fragment is ever concatenated with literals at
    the call site.
    """

    stream.write(format_message(message_id, arguments).text + "\n")


__all__ = [
    "ENV_CATALOG_OVERRIDE",
    "catalog_path",
    "default_formatter",
    "format_message",
    "format_plural_message",
    "translate",
    "translate_plural",
    "write_line",
]
