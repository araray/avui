"""Locale contract tests (AVUI-I18N-003/004): tag parsing and
canonicalization, ASCII degradation under C/non-UTF-8 locales, read-only
environment inspection, and the no-ambient-locale-mutation guarantee.

Mirrors cpp/tests/i18n/test_i18n_locale.cpp.
"""

from __future__ import annotations

import locale
import os
from collections.abc import Iterator

import pytest

from avui.i18n import I18nError, Locale


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(name, raising=False)
    yield


def test_parses_and_canonicalizes_tags() -> None:
    assert Locale.parse("en").to_tag() == "en"
    assert Locale.parse("en-US").to_tag() == "en-US"
    assert Locale.parse("en_US").to_tag() == "en-US"
    assert Locale.parse("en-Latn-US").to_tag() == "en-Latn-US"
    assert Locale.parse("EN-us").to_tag() == "en-US"
    assert Locale.parse("en-Latn-US").region == "US"
    assert Locale.parse("en-Latn-US").script == "Latn"
    assert Locale().to_tag() == "en"
    assert not Locale().ascii_degraded


def test_c_locale_is_ascii_degraded() -> None:
    c = Locale.c()
    assert c.to_tag() == "c"
    assert c.ascii_degraded
    assert Locale.parse("C").ascii_degraded
    assert Locale.parse("POSIX").ascii_degraded


def test_codesets_decide_degradation() -> None:
    assert not Locale.parse("en_US.UTF-8").ascii_degraded
    assert not Locale.parse("en_US.utf-8").ascii_degraded
    assert Locale.parse("en_US.ISO-8859-1").ascii_degraded
    assert Locale.parse("en_US.LATIN1").ascii_degraded
    assert Locale.parse("en_US.ISO-8859-1").to_tag() == "en-US"


@pytest.mark.parametrize(
    "tag",
    [
        "",
        "not a locale!",
        "e",
        "toolonglanguagetag",
        "en-US-x-y",
        "en_US.UTF-8@euro",
        "en_12US",
    ],
)
def test_rejects_invalid_tags(tag: str) -> None:
    with pytest.raises(I18nError):
        Locale.parse(tag)


def test_environment_is_read_only_and_degrades(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    assert Locale.from_environment().to_tag() == "en-US"
    monkeypatch.setenv("LC_ALL", "fr_FR")
    assert Locale.from_environment().language == "fr"
    monkeypatch.setenv("LC_ALL", "C")
    assert Locale.from_environment().ascii_degraded
    monkeypatch.setenv("LC_ALL", "en_US.ISO-8859-1")
    assert Locale.from_environment().ascii_degraded
    monkeypatch.setenv("LC_ALL", "@!not-a-locale")
    assert Locale.from_environment().ascii_degraded
    monkeypatch.delenv("LC_ALL")
    monkeypatch.setenv("LC_MESSAGES", "de_DE.UTF-8")
    assert Locale.from_environment().language == "de"
    monkeypatch.delenv("LC_MESSAGES")
    monkeypatch.setenv("LANG", "C")
    assert Locale.from_environment().ascii_degraded
    monkeypatch.delenv("LANG")
    assert Locale.from_environment().to_tag() == "en"


def test_no_ambient_process_locale_mutation(monkeypatch: pytest.MonkeyPatch) -> None:
    # The localization foundation never touches the process locale: capture
    # the current locale settings, run every i18n entry point, and require
    # the settings to be identical afterwards (AVUI-I18N-003/004). A hostile
    # setlocale spy fails the test instead of silently passing.
    before = locale.getlocale(locale.LC_CTYPE)

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("avui.i18n must never call locale.setlocale")

    monkeypatch.setattr(locale, "setlocale", refuse)
    try:
        Locale.parse("en_US.ISO-8859-1")
        Locale.parse("en-US")
        Locale.c()
        Locale.from_environment()
    finally:
        monkeypatch.undo()
    assert locale.getlocale(locale.LC_CTYPE) == before


def test_environment_never_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    # from_environment inspects os.environ read-only; require an unchanged
    # environment across the call.
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    snapshot = dict(os.environ)
    assert Locale.from_environment().to_tag() == "en-US"
    assert dict(os.environ) == snapshot
