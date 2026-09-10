"""Injected localization services (AVUI-I18N-003).

Pluralization and locale-aware number/date/time/duration formatting integrate
through an optional injected :class:`LocalizationService`; the core never
requires a locale library. The default realization, :class:`AsciiLocalization`,
is locale-independent and ASCII-safe: it is what runs under ``LC_ALL=C`` and
non-UTF-8 locales (AVUI-I18N-004) and it is the deterministic baseline the C++
and Python realizations must reproduce byte-for-byte (parity cases:
``tests/i18n/parity_cases.json``).

All formatting here is deterministic pure computation (UTC calendar
arithmetic, fixed decimal rules); no ambient state, no process-locale
mutation, thread-safe.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Protocol

from avui.i18n.catalog import I18nError
from avui.i18n.locale import Locale


class PluralCategory(Enum):
    """CLDR plural categories used by catalog plural families."""

    ZERO = "zero"
    ONE = "one"
    TWO = "two"
    FEW = "few"
    MANY = "many"
    OTHER = "other"


_PLURAL_CATEGORIES: dict[str, PluralCategory] = {
    category.value: category for category in PluralCategory
}


def plural_category_name(category: PluralCategory) -> str:
    """Spelled name of ``category``."""

    return category.value


def plural_category_from_name(name: str) -> PluralCategory:
    """Parse a spelled plural category; raises :class:`I18nError` if unknown."""

    try:
        return _PLURAL_CATEGORIES[name]
    except (KeyError, TypeError) as error:
        raise I18nError(f"unknown plural category '{name}'") from error


def ascii_number(value: float) -> str:
    """Deterministic ASCII decimal rendering of one double.

    Integral values under 1e15 render as plain digits, otherwise six
    correctly-rounded decimals with trailing zeros (and a trailing ``.``)
    trimmed; ``nan``/``inf``/``-inf`` for non-finite values; ``-0`` is
    normalized to ``0``. Mirrors ``ascii_number`` in the C++ realization.
    """

    if math.isnan(value):
        return "nan"
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    if value == math.floor(value) and abs(value) < 1e15:
        return str(int(value))
    rendered = f"{value:.6f}"
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    if rendered == "-0":
        return "0"
    return rendered


def _civil_from_days(days: int) -> tuple[int, int, int]:
    """Days since 1970-01-01 -> proleptic-Gregorian civil date (Hinnant)."""

    z = days + 719468
    era = (z if z >= 0 else z - 146096) // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    year = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    day = doy - (153 * mp + 2) // 5 + 1
    month = mp + 3 if mp < 10 else mp - 9
    return year + (1 if month <= 2 else 0), month, day


class LocalizationService(Protocol):
    """The optional injected service seam.

    Hosts with a real locale library override this; the core only ever
    depends on this interface.
    """

    def format_number(self, value: float, locale: Locale) -> str:
        """Render one number for ``locale``."""

        ...

    def format_date(self, epoch_seconds: int, locale: Locale) -> str:
        """Render one UTC calendar date for ``locale``."""

        ...

    def format_time(self, epoch_seconds: int, locale: Locale) -> str:
        """Render one UTC time of day for ``locale``."""

        ...

    def format_duration(self, seconds: float, locale: Locale) -> str:
        """Render one non-negative duration for ``locale``."""

        ...

    def select_plural(self, value: float, locale: Locale) -> PluralCategory:
        """Select the plural category of ``value`` for ``locale``."""

        ...


class AsciiLocalization:
    """Default ASCII-safe, locale-independent service.

    Formats: number — see :func:`ascii_number`; date — ``YYYY-MM-DD`` UTC
    (proleptic Gregorian, negative epochs included); time — ``HH:MM:SS`` UTC;
    duration — millisecond decomposition ``1h 1m 1.5s`` with the seconds
    component always rendered (``0s`` for zero, ``0s`` for non-finite or
    negative inputs); plural — English cardinal rules: exactly 1.0 selects
    ``one``, everything else ``other``.
    """

    def format_number(self, value: float, locale: Locale) -> str:
        del locale
        return ascii_number(value)

    def format_date(self, epoch_seconds: int, locale: Locale) -> str:
        del locale
        days = epoch_seconds // 86400 if epoch_seconds >= 0 else -(
            (-epoch_seconds + 86399) // 86400
        )
        year, month, day = _civil_from_days(days)
        return f"{year:04d}-{month:02d}-{day:02d}"

    def format_time(self, epoch_seconds: int, locale: Locale) -> str:
        del locale
        second_of_day = epoch_seconds % 86400
        return (
            f"{second_of_day // 3600:02d}:"
            f"{second_of_day % 3600 // 60:02d}:"
            f"{second_of_day % 60:02d}"
        )

    def format_duration(self, seconds: float, locale: Locale) -> str:
        del locale
        if not math.isfinite(seconds) or seconds < 0:
            return "0s"
        milliseconds = int(math.floor(min(seconds, 9.2e15) * 1000.0 + 0.5))
        hours, remainder = divmod(milliseconds, 3_600_000)
        minutes, remainder = divmod(remainder, 60_000)
        parts: list[str] = []
        if hours > 0:
            parts.append(f"{hours}h")
        if minutes > 0 or hours > 0:
            parts.append(f"{minutes}m")
        parts.append(f"{ascii_number(remainder / 1000)}s")
        return " ".join(parts)

    def select_plural(self, value: float, locale: Locale) -> PluralCategory:
        del locale
        if math.isfinite(value) and value == 1.0:
            return PluralCategory.ONE
        return PluralCategory.OTHER
