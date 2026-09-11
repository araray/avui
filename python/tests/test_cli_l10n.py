"""I1D CLI/doctor localization contract tests.

The canonical English catalog must render the migrated CLI, doctor, and
inspector human text byte-stably (machine JSON channels never pass through
the marker), a synthetic reordered-placeholder catalog must drive word
order, and degradation must stay ASCII-safe.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from avui.cli_l10n import catalog_path, format_message, translate, translate_plural
from avui.i18n import (
    Argument,
    AsciiLocalization,
    Catalog,
    CatalogChain,
    Formatter,
    Locale,
    Placeholder,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_RESOURCES_DIR = _REPO_ROOT / "resources" / "i18n"
_DATA_DIR = _REPO_ROOT / "tests" / "i18n"
_CANONICAL_ENGLISH = _RESOURCES_DIR / "avui.catalog.en.v1.json"


def test_english_cli_renderings_are_byte_stable() -> None:
    assert translate("doctor.report.header", status="degraded") == (
        "AVUI doctor: degraded"
    )
    assert translate("doctor.report.remediation", detail="attach a terminal") == (
        "  remediation: attach a terminal"
    )
    assert translate("doctor.report.check", status="ok", id="x.y", summary="fine") == (
        "[ok] x.y: fine"
    )
    assert translate("cli.version.abi", status="not-published") == "ABI: not-published"
    assert translate("cli.validation.classification", artifact="executable") == (
        "classification: executable"
    )
    assert translate("cli.validation.required_capabilities_none") == (
        "required capabilities: none"
    )
    assert translate(
        "cli.validation.verdict", verdict="valid", config="hello.yaml"
    ) == "valid: hello.yaml"
    assert translate("cli.inspection.sections", count=7) == "sections (7):"
    assert translate(
        "cli.inspection.section", name="views", kind="mapping", size="1"
    ) == "  views: mapping (1)"
    assert translate(
        "cli.inspection.graph",
        providers=1,
        provider_edges=0,
        models=0,
        model_edges=0,
        bindings=1,
    ) == "graph: 1 providers / 0 dependencies, 0 models / 0 host edges, 1 bindings"
    assert translate("cli.inspection.provenance", nodes=44, files=1) == (
        "provenance: 44 nodes across 1 files"
    )
    assert translate("cli.safe_mode.header") == "AVUI safe mode"
    assert translate("cli.safe_mode.providers", count=1) == (
        "providers: disabled (1 declared)"
    )
    assert translate("cli.safe_mode.crash_report_absent") == "crash report: none"
    assert translate(
        "cli.safe_mode.crash_summary", kind="RuntimeHostError", summary="boom"
    ) == "crash summary: RuntimeHostError: boom"
    assert translate(
        "cli.recording.counts",
        frames=3,
        events=10,
        samples=5,
        truncated=" (truncated at the configured size limit)",
    ) == (
        "frames: 3; input events: 10; provider samples: 5"
        " (truncated at the configured size limit)"
    )
    assert translate("cli.plugin_path.not_directory", path="/no/such/dir") == (
        "--plugin-path '/no/such/dir' is not a directory"
    )
    assert translate("cli.run.render_once_notice_dumb") == (
        "TERM=dumb; using render-once/plain-text mode"
    )


def test_english_plural_rendering() -> None:
    assert translate_plural("core.files.found", 1) == "Found 1 file."
    assert translate_plural("core.files.found", 3) == "Found 3 files."


def test_reordered_placeholder_catalog_drives_word_order() -> None:
    # Synthetic catalog mirroring the fr fixture's reordered placeholder
    # contract: a translation may reorder typed placeholders freely.
    synthetic = Catalog(
        {
            "schema": "avui.catalog/v1",
            "catalog_id": "avui.test.cli-reordered",
            "language": "fr",
            "version": "1.0.0",
            "fallback": ["en"],
            "messages": {
                "cli.validation.verdict": {
                    "text": "{config:text} : verdict {verdict:text}"
                },
                "cli.inspection.graph": {
                    "text": "graphe : {bindings:number} liaisons, "
                    "{providers:number} fournisseurs"
                },
            },
        }
    )
    formatter = Formatter(
        CatalogChain([synthetic, Catalog.from_path(_CANONICAL_ENGLISH)]),
        AsciiLocalization(),
        Locale.parse("fr"),
    )
    verdict = formatter.format(
        "cli.validation.verdict",
        {"verdict": Argument.text("valid"), "config": Argument.text("hello.yaml")},
    )
    assert verdict.ok
    assert verdict.text == "hello.yaml : verdict valid"
    graph = formatter.format(
        "cli.inspection.graph",
        {
            "providers": Argument.number(1),
            "provider_edges": Argument.number(0),
            "models": Argument.number(0),
            "model_edges": Argument.number(0),
            "bindings": Argument.number(1),
        },
    )
    # The reordering translation may legitimately use fewer placeholders than
    # the English signature; the extras are reported, never rendered wrong.
    assert graph.text == "graphe : 1 liaisons, 1 fournisseurs"
    assert all(
        diagnostic.kind.value == "extra_argument" for diagnostic in graph.diagnostics
    )


def test_reordering_placeholders_across_languages_keeps_signature() -> None:
    # The fr fixture reorders cli.help.usage; the lint contract requires the
    # placeholder signature (names and types) to match English exactly.
    french = Catalog.from_path(_DATA_DIR / "catalogs" / "fr.json")
    english = Catalog.from_path(_CANONICAL_ENGLISH)
    french_usage = french.find("cli.help.usage")
    english_usage = english.find("cli.help.usage")
    assert french_usage is not None and english_usage is not None
    assert sorted((p.name, p.type.value) for p in french_usage.placeholders) == sorted(
        (p.name, p.type.value) for p in english_usage.placeholders
    )
    assert [p.name for p in french_usage.placeholders] != [
        p.name for p in english_usage.placeholders
    ]


def test_ascii_safe_degradation_for_missing_arguments() -> None:
    formatter = Formatter(
        CatalogChain([Catalog.from_path(_CANONICAL_ENGLISH)]),
        AsciiLocalization(),
        Locale.c(),
    )
    result = formatter.format("cli.validation.verdict", {})
    assert result.text == "{verdict}: {config}"
    assert not result.ok
    assert all(ch.isascii() for ch in result.text)

    missing = formatter.format("cli.absolutely.absent")
    assert missing.text == "{cli.absolutely.absent}"
    assert all(ch.isascii() for ch in missing.text)


def test_format_message_coerces_counts_to_declared_types() -> None:
    # int counts render through the declared {name:number} placeholder.
    rendered = format_message("cli.inspection.references", {"count": 6})
    assert rendered.ok
    assert rendered.text == "references (6):"


def test_translate_plural_unknown_id_degrades_to_sentinel() -> None:
    assert translate_plural("cli.absolutely.absent", 2) == "{cli.absolutely.absent}"


def test_catalog_path_env_override(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AVUI_I18N_CATALOG", str(tmp_path / "custom.json"))
    assert catalog_path() == str(tmp_path / "custom.json")
    monkeypatch.delenv("AVUI_I18N_CATALOG")
    # Without the override the shipped catalog resolves package-first (so an
    # installed distribution works); it must be the canonical English
    # document byte-for-byte.
    resolved = Path(catalog_path())
    assert resolved.name == _CANONICAL_ENGLISH.name
    assert resolved.read_bytes() == _CANONICAL_ENGLISH.read_bytes()
    assert os.environ.get("AVUI_I18N_CATALOG") is None


def test_canonical_catalog_contains_the_cli_doctor_domain() -> None:
    catalog = Catalog.from_path(_CANONICAL_ENGLISH)
    domain_ids = [
        message_id
        for message_id in catalog.messages
        if message_id.startswith(("cli.", "doctor."))
    ]
    assert len(domain_ids) >= 60
    formatter = Formatter(
        CatalogChain([catalog]), AsciiLocalization(), Locale.parse("en")
    )
    for message_id in (
        "cli.safe_mode.crash_summary",
        "cli.inspection.graph",
        "cli.recording.counts",
        "doctor.report.check",
    ):
        message = catalog.find(message_id)
        assert message is not None
        arguments = {
            placeholder.name: _sample_argument(placeholder)
            for placeholder in message.placeholders
        }
        rendered = formatter.format(message_id, arguments)
        assert rendered.ok, (message_id, rendered.diagnostics)


def _sample_argument(placeholder: Placeholder) -> Argument:
    if placeholder.type.value == "number":
        return Argument.number(1)
    return Argument.text("x")


def test_machine_channel_not_localized() -> None:
    # The doctor JSON report channel never flows through the marker: its
    # summaries stay raw report data (byte-stable machine channels).
    from avui.tools.doctor import build_doctor_report

    report = build_doctor_report()
    checks = {check["id"]: check for check in report["checks"]}
    assert checks["terminal.capabilities"]["status"] in {"ok", "warning"}
    assert isinstance(checks["terminal.capabilities"]["summary"], str)
    assert isinstance(json.dumps(report), str)
