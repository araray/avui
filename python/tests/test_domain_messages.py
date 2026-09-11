"""I1C domain-message migration tests: widget/layout/style/accessibility
user-visible messages rendered through the I0 localization foundation
(AVUI-I18N-001..004 contract applied by the I1C batch).

Covers the I1C contract slice: English rendering through the canonical
catalog, one synthetic reordered-placeholder catalog (call sites must not
depend on placeholder order), ASCII-safe fallback, byte parity of the
embedded C++ domain catalog, and the i18n lint obligations over the migrated
sources.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from avui._messages import translate
from avui.i18n import (
    Argument,
    AsciiLocalization,
    Catalog,
    CatalogChain,
    Formatter,
    Locale,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CANONICAL = _REPO_ROOT / "resources" / "i18n" / "avui.catalog.en.v1.json"
_LINT = _REPO_ROOT / "scripts" / "i18n_lint.py"
_UNITS_CPP = _REPO_ROOT / "cpp" / "src" / "layout" / "units.cpp"
_UNITS_CATALOG_HPP = _REPO_ROOT / "cpp" / "src" / "layout" / "i18n_units_catalog.hpp"

MIGRATED_DOMAINS = (
    "layout.units.",
    "layout.node.",
    "layout.max_passes.",
    "layout.fallback.",
    "style.selector.",
    "tags.query.",
    "tags.hint.",
    "widget.persistence.",
    "widget.inspector.",
)

MIGRATED_SOURCES = (
    "python/avui/_messages.py",
    "python/avui/layout/units.py",
    "python/avui/layout/engine.py",
    "python/avui/layout/fallback.py",
    "python/avui/style/selector.py",
    "python/avui/tags/predicate.py",
    "python/avui/widgets/text_area.py",
    "python/avui/widgets/text_view.py",
    "python/avui/widgets/dev_inspector.py",
)

# The exact I1C catalog contract: owned entry count per domain prefix. The
# prefixes are exclusive to this batch, so the counts compose with the other
# wave-1 domain migrations.
MIGRATED_ENTRY_COUNTS = {
    "layout.units.": 16,
    "layout.node.": 1,
    "layout.max_passes.": 1,
    "layout.fallback.": 1,
    "style.selector.": 13,
    "tags.query.": 25,
    "tags.hint.": 27,
    "widget.persistence.": 1,
    "widget.inspector.": 4,
}

# One recorded semantic-ID expectation per owned domain.
MIGRATED_MESSAGE_IDS = (
    "layout.units.invalid_length",
    "layout.node.duplicate",
    "layout.max_passes.invalid",
    "layout.fallback.too_small",
    "style.selector.too_long",
    "tags.query.unknown_state",
    "tags.hint.event_pattern_form",
    "widget.persistence.invalid_scroll_anchor",
    "widget.inspector.unknown_view",
)


def _catalog() -> Catalog:
    return Catalog.from_path(_CANONICAL)


def test_domain_entries_are_registered_with_semantic_ids() -> None:
    catalog = _catalog()
    for prefix, expected in MIGRATED_ENTRY_COUNTS.items():
        owned = [mid for mid in catalog.messages if mid.startswith(prefix)]
        assert len(owned) == expected, (prefix, sorted(owned))
    # The recorded semantic-ID expectations of the I1C migration.
    for message_id in MIGRATED_MESSAGE_IDS:
        assert catalog.find(message_id) is not None, message_id


def test_english_rendering_through_the_seam() -> None:
    assert (
        translate(
            "layout.units.value_out_of_range",
            name=Argument.text("fr weight"),
            value=Argument.number(0),
            minimum=Argument.number(1),
            maximum=Argument.number(10000),
        )
        == "fr weight value 0 out of range [1, 10000]"
    )
    assert (
        translate(
            "layout.units.invalid_length",
            text=Argument.text("cells("),
            position=Argument.number(6),
            reason=Argument.text("expected a non-negative integer"),
        )
        == "invalid length cells( at character 6: expected a non-negative integer"
    )
    assert translate("layout.node.duplicate") == "duplicate layout node identifier"
    assert (
        translate("style.selector.too_long", limit=Argument.number(512))
        == "selector exceeds the 512-character bound"
    )
    assert (
        translate("tags.query.unknown_state", state=Argument.text(":bogus"))
        == "unknown pseudo-state ':bogus'"
    )
    assert (
        translate("tags.hint.event_pattern_form")
        == "use a dotted name, '*', or a trailing glob such as table.*"
    )
    assert (
        translate(
            "widget.persistence.invalid_scroll_anchor",
            widget=Argument.text("text-view"),
        )
        == "text-view persistence: invalid scroll anchor"
    )
    assert translate("layout.fallback.too_small") == "terminal too small"


def test_call_sites_render_identical_english_text() -> None:
    from avui.layout import TOO_SMALL_MESSAGE
    from avui.layout.units import Length, UnitError, parse_length
    from avui.style import compile_selector
    from avui.tags import compile_query

    with pytest.raises(UnitError) as range_error:
        Length.cells(1_000_001)
    assert str(range_error.value) == "cells value 1000001 out of range [0, 1000000]"

    with pytest.raises(UnitError) as parse_error:
        parse_length("cells(3.5)")
    assert str(parse_error.value) == (
        "invalid length cells(3.5) at character 7: expected ')' closing cells()"
    )

    assert TOO_SMALL_MESSAGE == "terminal too small"

    depth = compile_selector(" ".join(f"A{index}" for index in range(9)))
    depth_diagnostic = next(
        d for d in depth.diagnostics if d.code == "style.selector.depth"
    )
    assert depth_diagnostic.message == "descendant chain has more than 8 compounds"
    assert depth_diagnostic.hint == (
        "flatten the selector; descendant chains are bounded at 8"
    )

    state = compile_query(":bogus")
    assert state.diagnostics[0].message == "unknown pseudo-state ':bogus'"
    assert state.diagnostics[0].hint == "use a pseudo-state from the closed set"


def test_reordered_placeholder_catalog_still_renders() -> None:
    """Call sites must not depend on catalog placeholder order.

    A translation may reorder typed placeholders freely (the lint enforces
    the signature, not the order); formatting follows the catalog text.
    """

    catalog = Catalog.from_json_text(
        json.dumps(
            {
                "schema": "avui.catalog/v1",
                "catalog_id": "avui.test.reordered",
                "language": "en",
                "version": "1.0.0",
                "fallback": [],
                "messages": {
                    "layout.units.value_out_of_range": {
                        "text": (
                            "out of range [{maximum:number}, {minimum:number}] "
                            "is {name:text} value {value:number}"
                        )
                    },
                    "layout.units.minmax_clamp": {"text": "clamped minmax rejected"},
                },
            }
        )
    )
    formatter = Formatter(
        CatalogChain([catalog]), AsciiLocalization(), Locale.parse("en")
    )
    result = formatter.format(
        "layout.units.value_out_of_range",
        {
            "name": Argument.text("cells"),
            "value": Argument.number(9),
            "minimum": Argument.number(0),
            "maximum": Argument.number(8),
        },
    )
    assert result.ok
    assert result.text == "out of range [8, 0] is cells value 9"

    missing = formatter.format("layout.units.minmax_clamp")
    assert missing.ok
    assert missing.text == "clamped minmax rejected"


def test_domain_messages_stay_ascii_safe() -> None:
    catalog = _catalog()
    for prefix in MIGRATED_DOMAINS:
        for message_id, message in catalog.messages.items():
            if not message_id.startswith(prefix):
                continue
            texts = (
                [message.text, *message.plural_forms.values()]
                if message.plural
                else [message.text]
            )
            for text in texts:
                assert text.isascii(), message_id


def test_embedded_cpp_units_catalog_matches_canonical_entries() -> None:
    """Semantic-ID parity: the embedded C++ domain catalog must carry the
    same message IDs and English text as the canonical catalog."""

    header = _UNITS_CATALOG_HPP.read_text(encoding="utf-8")
    match = re.search(r'R"json\((.*)\)json"', header, re.DOTALL)
    assert match, "embedded catalog document not found"
    embedded = json.loads(match.group(1))
    assert embedded["schema"] == "avui.catalog/v1"
    canonical = _catalog()
    embedded_catalog = Catalog(embedded)
    assert embedded_catalog.language == "en"
    expected = {
        mid: body
        for mid, body in canonical.messages.items()
        if mid.startswith("layout.units.")
    }
    assert set(embedded_catalog.messages) == set(expected)
    for message_id, message in expected.items():
        assert embedded_catalog.messages[message_id] == message, message_id


def test_every_translate_marker_is_a_catalog_message_id() -> None:
    """The extract lint over the migrated sources must be clean."""

    proc = subprocess.run(
        [
            sys.executable,
            str(_REPO_ROOT / "scripts" / "i18n_lint.py"),
            "extract",
            str(_CANONICAL),
            "--markers",
            "translate",
            *[str(_REPO_ROOT / path) for path in MIGRATED_SOURCES],
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_migrated_sources_pass_composition_lint() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            str(_REPO_ROOT / "scripts" / "i18n_lint.py"),
            "composition",
            *[_REPO_ROOT / path for path in MIGRATED_SOURCES],
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_catalog_lint_is_clean_for_canonical_english() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            str(_REPO_ROOT / "scripts" / "i18n_lint.py"),
            "catalog",
            str(_CANONICAL),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_units_call_site_ids_exist_in_catalog() -> None:
    """Every message ID the C++ units seam requests must be a catalog
    message (the C++ equivalent of the extract lint)."""

    catalog = _catalog()
    cpp = _UNITS_CPP.read_text(encoding="utf-8")
    ids = set(re.findall(r'translate\("([a-z0-9_.]+)"', cpp))
    assert ids, "no catalog message IDs found in units.cpp"
    for message_id in ids:
        assert catalog.find(message_id) is not None, message_id
