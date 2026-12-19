"""Bounded formatting contract tests (AVUI-I18N-001..004): the cross-runtime
parity matrix, the plural-category matrix, safe missing/wrong/extra-field
diagnostics, bounds, ASCII degradation, and thread safety.

Mirrors cpp/tests/i18n/test_i18n_format.cpp and executes the same shared
parity matrix at tests/i18n/parity_cases.json.
"""

from __future__ import annotations

import json
import math
import threading
from pathlib import Path

import pytest

from avui.i18n import (
    Argument,
    AsciiLocalization,
    Catalog,
    CatalogChain,
    DiagnosticKind,
    FormatOptions,
    Formatter,
    Locale,
    LocalizationService,
    PluralCategory,
    ascii_fold,
    ascii_number,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DATA_DIR = _REPO_ROOT / "tests" / "i18n"
_RESOURCES_DIR = _REPO_ROOT / "resources" / "i18n"

_ARGUMENT_FACTORIES = {
    "text": Argument.text,
    "number": Argument.number,
    "date": Argument.date,
    "time": Argument.time,
    "duration": Argument.duration,
}


def _english() -> Catalog:
    return Catalog.from_path(_RESOURCES_DIR / "avui.catalog.en.v1.json")


def test_parity_matrix() -> None:
    document = json.loads((_DATA_DIR / "parity_cases.json").read_text("utf-8"))
    assert document["schema"] == "avui.i18n.parity-cases/v1"
    assert len(document["cases"]) >= 20

    catalogs = {
        name: Catalog.from_path(_REPO_ROOT / relative)
        for name, relative in document["catalogs"].items()
    }
    service = AsciiLocalization()
    for case in document["cases"]:
        chain = CatalogChain([catalogs[name] for name in case["catalogs"]])
        options = None
        if "max_output_bytes" in case:
            options = FormatOptions(case["max_output_bytes"])
        formatter = Formatter(
            chain, service, Locale.parse(case["locale"]), options
        )
        args = {
            name: _ARGUMENT_FACTORIES[spec["type"]](spec["value"])
            for name, spec in case.get("args", {}).items()
        }
        if case["kind"] == "plural":
            result = formatter.format_plural(case["message"], case["count"], args)
        else:
            result = formatter.format(case["message"], args)
        assert result.text == case["expected_text"], case["id"]
        actual = [(d.kind.value, d.placeholder) for d in result.diagnostics]
        expected = [
            (d["kind"], d.get("placeholder", ""))
            for d in case["expected_diagnostics"]
        ]
        assert actual == expected, case["id"]


def test_ascii_number_formatting() -> None:
    service = AsciiLocalization()
    en = Locale.parse("en-US")
    assert service.format_number(0.0, en) == "0"
    assert service.format_number(-0.0, en) == "0"
    assert service.format_number(42.0, en) == "42"
    assert service.format_number(-3.0, en) == "-3"
    assert service.format_number(3.5, en) == "3.5"
    assert service.format_number(0.25, en) == "0.25"
    assert service.format_number(1234567.891, en) == "1234567.891"
    assert service.format_number(999999999999999.0, en) == "999999999999999"
    assert service.format_number(math.nan, en) == "nan"
    assert service.format_number(math.inf, en) == "inf"
    assert service.format_number(-math.inf, en) == "-inf"
    assert service.format_number(1e15 + 0.5, en) == "1000000000000000.5"


def test_ascii_date_and_duration_formatting() -> None:
    service = AsciiLocalization()
    en = Locale.parse("en-US")
    assert service.format_date(0, en) == "1970-01-01"
    assert service.format_date(1700000000, en) == "2023-11-14"
    assert service.format_date(-86400, en) == "1969-12-31"
    assert service.format_date(-1, en) == "1969-12-31"
    assert service.format_time(0, en) == "00:00:00"
    assert service.format_time(86399, en) == "23:59:59"
    assert service.format_time(1700000000, en) == "22:13:20"

    assert service.format_duration(0, en) == "0s"
    assert service.format_duration(0.999, en) == "0.999s"
    assert service.format_duration(59.9995, en) == "1m 0s"
    assert service.format_duration(60, en) == "1m 0s"
    assert service.format_duration(3661.5, en) == "1h 1m 1.5s"
    assert service.format_duration(7200, en) == "2h 0m 0s"
    assert service.format_duration(-1, en) == "0s"
    assert service.format_duration(math.nan, en) == "0s"


class _MatrixPluralService(LocalizationService):
    """Synthetic plural service driving the whole category matrix."""

    def __init__(self, base: AsciiLocalization) -> None:
        self._base = base

    def format_number(self, value: float, locale: Locale) -> str:
        return self._base.format_number(value, locale)

    def format_date(self, epoch_seconds: int, locale: Locale) -> str:
        return self._base.format_date(epoch_seconds, locale)

    def format_time(self, epoch_seconds: int, locale: Locale) -> str:
        return self._base.format_time(epoch_seconds, locale)

    def format_duration(self, seconds: float, locale: Locale) -> str:
        return self._base.format_duration(seconds, locale)

    def select_plural(self, value: float, locale: Locale) -> PluralCategory:
        if not math.isfinite(value) or value < 0.5:
            return PluralCategory.ZERO
        if value == 1.0:
            return PluralCategory.ONE
        if value == 2.0:
            return PluralCategory.TWO
        if value < 10.0:
            return PluralCategory.FEW
        if value < 100.0:
            return PluralCategory.MANY
        return PluralCategory.OTHER


def test_plural_category_matrix() -> None:
    catalog = Catalog.from_path(_DATA_DIR / "catalogs" / "plural_categories.json")
    base = AsciiLocalization()
    matrix = _MatrixPluralService(base)
    formatter = Formatter(CatalogChain([catalog]), matrix, Locale.parse("en-US"))

    matrix_cases: list[tuple[float, str]] = [
        (0.0, "No items (0 requested)."),
        (1.0, "1 one item."),
        (2.0, "2 two items."),
        (3.0, "3 few items."),
        (42.0, "42 many items."),
        (100.0, "100 other items."),
    ]
    for count, expected in matrix_cases:
        result = formatter.format_plural(
            "test.categories.selected", count, {"count": Argument.number(count)}
        )
        assert result.ok
        assert result.text == expected

    # The default English service selects other (never zero) for 0.
    english_formatter = Formatter(
        CatalogChain([catalog]), base, Locale.parse("en-US")
    )
    result = english_formatter.format_plural(
        "test.categories.selected", 0.0, {"count": Argument.number(0.0)}
    )
    assert result.text == "0 other items."


def test_missing_message_and_wrong_entry_kind() -> None:
    catalog = Catalog.from_path(_DATA_DIR / "catalogs" / "fr.json")
    formatter = Formatter(
        CatalogChain([catalog]), AsciiLocalization(), Locale.parse("fr-FR")
    )

    missing = formatter.format("test.absent.message")
    assert missing.text == "{test.absent.message}"
    assert [d.kind for d in missing.diagnostics] == [
        DiagnosticKind.MISSING_MESSAGE
    ]

    wrong_kind = formatter.format(
        "core.files.found", {"count": Argument.number(1)}
    )
    assert wrong_kind.text == "{core.files.found}"
    assert [d.kind for d in wrong_kind.diagnostics] == [
        DiagnosticKind.MISSING_CATEGORY,
        DiagnosticKind.EXTRA_ARGUMENT,
    ]
    assert "is plural" in wrong_kind.diagnostics[0].detail

    not_plural = formatter.format_plural("cli.help.usage", 1.0)
    assert [d.kind for d in not_plural.diagnostics] == [
        DiagnosticKind.TYPE_MISMATCH
    ]
    assert "is not plural" in not_plural.diagnostics[0].detail


def test_placeholder_diagnostics() -> None:
    formatter = Formatter(
        CatalogChain([_english()]), AsciiLocalization(), Locale.parse("en-US")
    )

    missing = formatter.format("cli.help.usage")
    assert missing.text == "Usage: {program} {subcommand}."
    assert [(d.kind, d.placeholder) for d in missing.diagnostics] == [
        (DiagnosticKind.MISSING_ARGUMENT, "program"),
        (DiagnosticKind.MISSING_ARGUMENT, "subcommand"),
    ]

    mismatch = formatter.format(
        "core.task.completed",
        {"count": Argument.text("oops"), "total": Argument.number(10)},
    )
    assert mismatch.text == "Completed 0 of 10 tasks."
    assert [(d.kind, d.placeholder) for d in mismatch.diagnostics] == [
        (DiagnosticKind.TYPE_MISMATCH, "count")
    ]
    assert mismatch.diagnostics[0].detail == (
        'placeholder "count" expects a number'
    )

    extra = formatter.format(
        "core.escape.braces", {"unused": Argument.number(1)}
    )
    assert extra.text == "Type {name:number} syntax, not {name}."
    assert [(d.kind, d.placeholder) for d in extra.diagnostics] == [
        (DiagnosticKind.EXTRA_ARGUMENT, "unused")
    ]

    nul = formatter.format(
        "core.session.started",
        {
            "session": Argument.text("a\x00b"),
            "date": Argument.date(0),
            "time": Argument.time(0),
        },
    )
    assert [(d.kind, d.placeholder) for d in nul.diagnostics] == [
        (DiagnosticKind.INVALID_ARGUMENT, "session")
    ]
    assert nul.text == "Session ab started on 1970-01-01 at 00:00:00."

    surrogate = formatter.format(
        "core.session.started",
        {
            "session": Argument.text("bad \ud800\udcff"),
            "date": Argument.date(0),
            "time": Argument.time(0),
        },
    )
    assert [(d.kind, d.placeholder) for d in surrogate.diagnostics] == [
        (DiagnosticKind.INVALID_ARGUMENT, "session")
    ]
    assert "bad \ufffd\ufffd" in surrogate.text

    nan_number = formatter.format(
        "data.row.out_of_range", {"row": Argument.number(math.nan)}
    )
    assert [(d.kind, d.placeholder) for d in nan_number.diagnostics] == [
        (DiagnosticKind.INVALID_ARGUMENT, "row")
    ]
    assert nan_number.text == "Row nan is outside the table bounds."

    negative = formatter.format(
        "core.operation.duration", {"elapsed": Argument.duration(-2)}
    )
    assert [d.kind for d in negative.diagnostics] == [
        DiagnosticKind.INVALID_ARGUMENT
    ]
    assert negative.text == "Operation finished in 0s."


def test_bounded_output() -> None:
    catalog = Catalog.from_path(_DATA_DIR / "catalogs" / "bounds.json")
    formatter = Formatter(
        CatalogChain([catalog]),
        AsciiLocalization(),
        Locale.parse("en-US"),
        FormatOptions(64),
    )

    result = formatter.format("test.long.literal")
    assert result.text == "..."
    assert result.text.isascii()
    assert [d.kind for d in result.diagnostics] == [DiagnosticKind.OVERFLOW]

    dropped = formatter.format(
        "test.long.repeat", {"count": Argument.number(5)}
    )
    assert dropped.text.endswith("...")
    assert len(dropped.text.encode("utf-8")) <= 64

    with pytest.raises(Exception, match="max_output_bytes"):
        Formatter(
            CatalogChain([catalog]),
            AsciiLocalization(),
            Locale.parse("en-US"),
            FormatOptions(8),
        )


def test_ascii_degradation_under_c_locale() -> None:
    # English fallback messages under LC_ALL=C must be pure ASCII
    # (AVUI-I18N-004).
    formatter = Formatter(
        CatalogChain([_english()]), AsciiLocalization(), Locale.c()
    )
    for message_id in _english().messages:
        result = formatter.format(message_id)
        assert result.text.isascii(), f"{message_id} -> {result.text}"


def test_formatter_is_thread_safe() -> None:
    formatter = Formatter(
        CatalogChain([_english()]), AsciiLocalization(), Locale.parse("en-US")
    )
    results: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def worker() -> None:
        barrier.wait()
        for _ in range(25):
            result = formatter.format(
                "core.task.completed",
                {"count": Argument.number(3), "total": Argument.number(10)},
            )
            with lock:
                results.append(result.text)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == ["Completed 3 of 10 tasks."] * 100


def test_ascii_fold_bounded_plain_ascii() -> None:
    # The bounded plain-ASCII fold: Latin letters lose their accents,
    # symbols gain named spellings, typographic punctuation maps to its
    # ASCII lookalike, unmapped clusters collapse to one '?' per cluster.
    assert ascii_fold("Olá, AVUI.") == "Ola, AVUI."
    assert ascii_fold("café — naïve “quotes”…") == 'cafe - naive "quotes"...'
    assert ascii_fold("e\u0301tude") == "etude"
    assert ascii_fold("こんにちは、AVUI。") == "?????,AVUI."
    assert ascii_fold("50°C ±1") == "50degC +/-1"
    assert ascii_fold("£¥ ©®") == "GBPYEN (c)(R)"
    assert ascii_fold("¼ ½ ¾") == "1/4 1/2 3/4"
    assert ascii_fold("ß æ Ø þ") == "ss ae O th"
    assert ascii_fold("¡¿!") == "!?!"
    assert ascii_fold("AVUI") == "AVUI"
    # Fold is not a sanitizer: C0 controls inside ASCII clusters pass.
    assert ascii_fold("a\x01b") == "a\x01b"


def test_ascii_fold_cluster_rules() -> None:
    # Zero-width attachments fold away; a cluster whose code points all
    # fold away vanishes (the renderer skips width-0 clusters too).
    assert ascii_fold("\u00ad") == ""  # soft hyphen (Cf)
    assert ascii_fold("\u0301") == ""  # lone combining mark (Mn)
    assert ascii_fold("\u200d") == ""  # zero-width joiner (Cf)
    # An unmapped code point collapses its whole cluster to one '?'.
    assert ascii_fold("aαb") == "a?b"
    assert ascii_fold("eα\u0301") == "e?"
    assert ascii_fold("😀") == "?"
    assert ascii_fold("あ") == "?"
    # U+FFFD — including ones decoded from lone surrogates — folds to '?'.
    assert ascii_fold("\ufffd") == "?"
    assert ascii_fold("a\ud800b") == "a?b"
    # A surrogate lead in raw bytes stops at the lead alone, so the bytes
    # path carries one U+FFFD per byte — the str mirror of the C++ case.
    assert ascii_fold("a\ufffd\ufffd\ufffdb") == "a???b"


def test_ascii_fold_covers_latin1_supplement() -> None:
    # Every Latin-1 Supplement code point except the soft hyphen
    # (U+00AD, a zero-width format control that folds away) maps to
    # non-empty plain ASCII.
    for code_point in range(0xA0, 0x100):
        folded = ascii_fold(chr(code_point))
        assert folded.isascii(), hex(code_point)
        if code_point == 0xAD:
            assert folded == ""
        else:
            assert folded, hex(code_point)


def test_ascii_number_public_helper() -> None:
    # Public parity mirror of the C++ avui::i18n::ascii_number.
    assert ascii_number(0.0) == "0"
    assert ascii_number(-0.0) == "0"
    assert ascii_number(42.0) == "42"
    assert ascii_number(3.5) == "3.5"
    assert ascii_number(1234567.891) == "1234567.891"
    assert ascii_number(math.nan) == "nan"
    assert ascii_number(math.inf) == "inf"
    assert ascii_number(-math.inf) == "-inf"
