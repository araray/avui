"""Catalog contract tests (AVUI-I18N-001): the canonical English catalog,
message metadata, placeholder grammar, fallback chains, fail-closed
validation, and thread-safe immutability.

These mirror cpp/tests/i18n/test_i18n_catalog.cpp and share its fixtures
under tests/i18n/.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from avui.i18n import Catalog, CatalogChain, I18nError, PlaceholderType

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DATA_DIR = _REPO_ROOT / "tests" / "i18n"
_RESOURCES_DIR = _REPO_ROOT / "resources" / "i18n"
_CANONICAL_ENGLISH = _RESOURCES_DIR / "avui.catalog.en.v1.json"


def _invalid(name: str) -> Path:
    return _DATA_DIR / "catalogs" / "invalid" / name


def test_canonical_english_catalog_loads() -> None:
    catalog = Catalog.from_path(_CANONICAL_ENGLISH)
    assert catalog.catalog_id == "avui.framework"
    assert catalog.language == "en"
    assert catalog.version == "1.0.0"
    assert catalog.fallback == ()
    # The migrated semantic IDs are recorded in
    # python/tests/test_domain_messages.py.
    assert len(catalog) >= 14  # wave-1 batches add domain entries


def test_message_lookup_and_metadata() -> None:
    catalog = Catalog.from_path(_CANONICAL_ENGLISH)
    message = catalog.find("core.task.completed")
    assert message is not None
    assert not message.plural
    assert message.text == "Completed {count:number} of {total:number} tasks."
    assert [(p.name, p.type) for p in message.placeholders] == [
        ("count", PlaceholderType.NUMBER),
        ("total", PlaceholderType.NUMBER),
    ]
    assert message.comment == ""

    with_comment = catalog.find("cli.command.failed")
    assert with_comment is not None
    assert with_comment.comment.startswith(
        "Exit codes are machine keys and stay untranslated"
    )
    assert catalog.find("no.such.message") is None


def test_plural_families_carry_other() -> None:
    catalog = Catalog.from_path(_CANONICAL_ENGLISH)
    message = catalog.find("cli.items.selected")
    assert message is not None
    assert message.plural
    assert message.plural_forms["zero"] == "No items selected."
    assert message.plural_forms["one"] == "{count:number} item selected."
    assert message.plural_forms["other"] == "{count:number} items selected."


def test_placeholder_grammar() -> None:
    from avui.i18n import parse_placeholders

    placeholders = parse_placeholders(
        "Hi {who:text}, {{literal}} and }} no; {n:number}."
    )
    assert [(p.name, p.type) for p in placeholders] == [
        ("who", PlaceholderType.TEXT),
        ("n", PlaceholderType.NUMBER),
    ]

    for bad in (
        "Hello {name}.",
        "Hello {name:text",
        "Hello {name:colour}.",
        "Hello {Name:text}.",
        "{a:text} {a:text}",
        "stray } brace",
        "nul\x00inside",
    ):
        with pytest.raises(I18nError):
            parse_placeholders(bad)

    many = "".join(f"{{{i}:number}}" for i in range(33))
    with pytest.raises(I18nError):
        parse_placeholders(many)


def test_fallback_chain_resolves_first_match() -> None:
    chain = CatalogChain(
        [
            Catalog.from_path(_DATA_DIR / "catalogs" / "fr.json"),
            Catalog.from_path(_CANONICAL_ENGLISH),
        ]
    )
    french, origin = chain.find("core.task.completed")
    assert french is not None
    assert origin == "fr"
    assert french.text == "Tâches terminées : {total:number} sur {count:number}."

    english, origin = chain.find("cli.command.failed")
    assert english is not None
    assert origin == "en"
    assert chain.find("test.absent") == (None, None)


@pytest.mark.parametrize(
    "name",
    [
        "bad_schema.json",
        "bad_catalog_id.json",
        "bad_language.json",
        "bad_version.json",
        "missing_messages.json",
        "empty_messages.json",
        "bad_message_id.json",
        "unbalanced_brace.json",
        "untyped_placeholder.json",
        "unknown_type.json",
        "duplicate_placeholder.json",
        "plural_missing_other.json",
        "unknown_plural_category.json",
        "duplicate_fallback.json",
        "both_text_and_plural.json",
        "unknown_member.json",
        "oversized_text.json",
        "not_json.json",
        "invalid_utf8.json",
    ],
)
def test_validation_rejects_invalid_catalogs(name: str) -> None:
    with pytest.raises(I18nError):
        Catalog.from_path(_invalid(name))


def test_catalogs_are_immutable_and_thread_safe() -> None:
    chain = CatalogChain(
        [
            Catalog.from_path(_CANONICAL_ENGLISH),
            Catalog.from_path(_CANONICAL_ENGLISH),
        ]
    )
    results: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def worker() -> None:
        barrier.wait()
        for _ in range(50):
            message, _origin = chain.find("core.task.completed")
            text = "" if message is None else message.text
            with lock:
                results.append(text)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == ["Completed {count:number} of {total:number} tasks."] * 200
