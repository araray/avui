"""I1B data/provider/command message migration contract tests.

The data, provider, command, and secret-provider call sites render
user-visible messages through the I0 localization foundation
(``avui.data.messages.translate``) with stable message IDs from the canonical
English catalog. These tests pin the domain contract: fragment parity with the
canonical catalog, typed named placeholders, English rendering including the
escaped-brace grammar, a synthetic reordered-placeholder catalog, ASCII-safe
fallback behavior, and the redaction invariant — no message path can
interpolate a secret value.
"""

from __future__ import annotations

from pathlib import Path
from avui.data.messages import _CATALOG_DOCUMENT, translate
from avui.i18n import (
    Argument,
    AsciiLocalization,
    Catalog,
    CatalogChain,
    Formatter,
    Locale,
)
from avui.secrets import (
    SecretError,
    SecretResolutionError,
    resolution_error_message,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CANONICAL_ENGLISH = _REPO_ROOT / "resources" / "i18n" / "avui.catalog.en.v1.json"


def _domain_message_ids() -> set[str]:
    messages = _CATALOG_DOCUMENT["messages"]
    assert isinstance(messages, dict)
    return set(messages)


def test_domain_fragment_matches_canonical_catalog() -> None:
    """The compiled English fragment stays in sync with the catalog."""

    canonical = Catalog.from_path(_CANONICAL_ENGLISH)
    for message_id in _domain_message_ids():
        message = canonical.find(message_id)
        assert message is not None, message_id
        assert not message.plural, message_id
        assert message.text == _message_text(message_id), message_id
        assert message.comment == _message_comment(message_id), message_id


def _message_text(message_id: str) -> str:
    messages = _CATALOG_DOCUMENT["messages"]
    assert isinstance(messages, dict)
    entry = messages[message_id]
    assert isinstance(entry, dict)
    text = entry["text"]
    assert isinstance(text, str)
    return text


def _message_comment(message_id: str) -> str:
    messages = _CATALOG_DOCUMENT["messages"]
    assert isinstance(messages, dict)
    entry = messages[message_id]
    assert isinstance(entry, dict)
    comment = entry.get("comment", "")
    assert isinstance(comment, str)
    return comment


def test_domain_ids_are_canonical_catalog_entries() -> None:
    """Every migrated domain ID exists in the canonical catalog fragment."""

    canonical = Catalog.from_path(_CANONICAL_ENGLISH)
    owned = {
        message_id
        for message_id in canonical.messages
        if message_id.startswith(("data.", "secrets."))
    }
    # data.row.out_of_range is the I0 parity-fixture entry; it carries no
    # call site yet and stays catalog-only.
    assert owned - _domain_message_ids() == {"data.row.out_of_range"}


def test_translate_renders_typed_placeholders() -> None:
    assert (
        translate(
            "data.provider.refresh.accepted",
            {"provider": Argument.text("'feed'")},
        )
        == "provider 'feed' refresh accepted"
    )
    assert (
        translate(
            "data.command.output_exceeded",
            {"max_output": Argument.number(1024)},
        )
        == "output exceeded max_output (1024 bytes)"
    )
    # Doubled-brace escapes survive the catalog grammar.
    assert (
        translate("data.command.param_slot_unterminated")
        == "unterminated '{params.' slot in command string"
    )
    assert translate("data.command.template_bound") == (
        "resolved command string exceeds the runtime bound"
    )


def test_translate_degrades_bounded_on_unknown_id() -> None:
    result = translate("data.provider.absent.message")
    assert result == "{data.provider.absent.message}"


def test_reordered_placeholder_catalog_changes_word_order_not_values() -> None:
    """Call-site behavior is grammar-driven: a synthetic locale may reorder."""

    document = {
        "catalog_id": "avui.test",
        "fallback": [],
        "language": "en",
        "messages": {
            "data.provider.refresh.invalid_state": {
                "text": "from state {state:text}, provider {provider:text} "
                "cannot refresh"
            }
        },
        "schema": "avui.catalog/v1",
        "version": "1.0.0",
    }
    formatter = Formatter(
        CatalogChain([Catalog(document)]),
        AsciiLocalization(),
        Locale.parse("en"),
    )
    result = formatter.format(
        "data.provider.refresh.invalid_state",
        {
            "provider": Argument.text("'p'"),
            "state": Argument.text("STOPPED"),
        },
    )
    assert result.ok
    assert result.text == "from state STOPPED, provider 'p' cannot refresh"


def test_ascii_fallback_keeps_numbers_machine_safe() -> None:
    """Formatting under the ASCII service stays ASCII-safe (LC_ALL=C path)."""

    result = Formatter(
        CatalogChain([Catalog(_CATALOG_DOCUMENT)]),
        AsciiLocalization(),
        Locale.c(),
    ).format(
        "data.command.timeout",
        {"timeout_ms": Argument.number(1500)},
    )
    assert result.ok
    assert result.text == "timeout after 1500 ms"
    assert result.text.isascii()


def test_secret_resolution_message_carries_kind_never_value() -> None:
    """Redaction invariant: the message shows the closed kind only."""

    message = resolution_error_message(
        SecretResolutionError(SecretError.PROVIDER_UNAVAILABLE, "env", "API_KEY")
    )
    assert message == "secret reference resolution failed: provider-unavailable"
    assert "API_KEY" not in message
    assert not any(marker in message for marker in ("'", '"', "=", ":env", "/"))
