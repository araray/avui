"""B06-S2 final hostile-input corpus driver (AVUI-SEC-001..025, TEST evidence).

This module indexes and executes the cross-domain hostile corpus at
``tests/security/hostile_corpus.json``. It does not duplicate the already-owned
suites (B04 adapter security, S1 secret sinks, config security, persistence
tamper, plugin discovery); it references them and adds executable probes for
the untrusted-input surfaces that were not previously driven end to end.

Evidence-only scope: these tests never modify production code. Three current
defects are pinned as ``xfail(strict=True)`` so the corpus stays green while
the defect is open and flips to a hard failure the moment a repair lands
without the corpus being updated.
"""

from __future__ import annotations

import csv
import inspect
import json
import re
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from avui.config import (
    SecurityValidationOptions,
    SourceLimits,
    TrustStance,
    classify_app_security,
    parse_app_source,
    validate_app_security,
)
from avui.control import (
    AuditClientIdentity,
    AuditCorrelation,
    AuditEntry,
    AuditLog,
)
from avui.data.parsers import ParserError, ParserSpec, parse_bytes
from avui.data.regex_lite import (
    MAX_REGEX_PATTERN_CODEPOINTS,
    BudgetRegex,
    RegexCompileError,
)
from avui.persistence import (
    AuditSegmentStore,
    AuditStorageConfig,
    AuditStorageError,
    ExportDataset,
    ExportFormat,
    ExportOperationResult,
    ExportRequest,
    ExportScope,
    ExportService,
)
from avui.secrets import SECRET_MASK, SecretValue
from avui.text.sanitize import sanitize

REPO_ROOT = Path(__file__).resolve().parents[2]
CORPUS_PATH = REPO_ROOT / "tests" / "security" / "hostile_corpus.json"
FIXTURES = REPO_ROOT / "tests" / "security" / "fixtures"
EXPECTED_REQUIREMENTS = tuple(f"AVUI-SEC-{index:03d}" for index in range(1, 26))
_EVIDENCE_KINDS = frozenset(
    {"probe", "existing-test", "known-defect", "review", "cpp-file"}
)

_CORPUS: dict[str, Any] = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
_CASES: list[dict[str, Any]] = list(_CORPUS["cases"])
PROBE_CASES: list[dict[str, Any]] = [
    case for case in _CASES if case["evidence"].get("kind") == "probe"
]
KNOWN_DEFECT_CASES: list[dict[str, Any]] = [
    case for case in _CASES if case["evidence"].get("kind") == "known-defect"
]


# --- probe implementations ---------------------------------------------------


def _diagnostic_codes(
    source: str, name: str = "hostile.yaml", limits: SourceLimits | None = None
) -> tuple[str, ...]:
    result = (
        parse_app_source(source, name, limits)
        if limits
        else parse_app_source(source, name)
    )
    return tuple(diagnostic.code for diagnostic in result.diagnostics)


def config_python_tag_rejected(_tmp: Path) -> None:
    text = (FIXTURES / "config_python_object_tag.yaml").read_text(encoding="utf-8")
    codes = _diagnostic_codes(text, "python_tag.yaml")
    assert "AVC-SYNTAX" in codes, codes
    result = parse_app_source(text, "python_tag.yaml")
    messages = " ".join(d.message for d in result.diagnostics)
    assert "python/object" in messages and "python/name" in messages, messages


def config_custom_tag_rejected(_tmp: Path) -> None:
    text = "schema: avui.app/v1\npayload: !evil do-something\n"
    result = parse_app_source(text, "custom_tag.yaml")
    assert any(d.code == "AVC-SYNTAX" for d in result.diagnostics)


def config_alias_bomb_bounded(_tmp: Path) -> None:
    text = (FIXTURES / "config_alias_bomb.yaml").read_text(encoding="utf-8")
    codes = _diagnostic_codes(text, "alias_bomb.yaml")
    assert "AVC-SOURCE-LIMIT" in codes, codes


def config_depth_ceiling(_tmp: Path) -> None:
    text = (FIXTURES / "config_deep_nesting.yaml").read_text(encoding="utf-8")
    codes = _diagnostic_codes(text, "deep.yaml")
    assert "AVC-SOURCE-LIMIT" in codes, codes


def config_node_ceiling(_tmp: Path) -> None:
    text = "schema: avui.app/v1\nx: [" + ",".join(str(i) for i in range(2000)) + "]\n"
    codes = _diagnostic_codes(text, "nodes.yaml", SourceLimits(max_nodes=1000))
    assert "AVC-SOURCE-LIMIT" in codes, codes


def config_byte_ceiling(_tmp: Path) -> None:
    text = "schema: avui.app/v1\nx: " + "a" * 4096
    codes = _diagnostic_codes(text, "bytes.yaml", SourceLimits(max_bytes=256))
    assert "AVC-SOURCE-LIMIT" in codes, codes


def config_duplicate_key_rejected(_tmp: Path) -> None:
    codes = _diagnostic_codes("schema: avui.app/v1\na: 1\na: 2\n")
    assert "AVC-SYNTAX" in codes, codes


def config_non_finite_rejected(_tmp: Path) -> None:
    assert "AVC-SYNTAX" in _diagnostic_codes("schema: avui.app/v1\nx: .nan\n")
    assert "AVC-SYNTAX" in _diagnostic_codes("schema: avui.app/v1\nx: .inf\n")


def config_int_overflow_rejected(_tmp: Path) -> None:
    codes = _diagnostic_codes("schema: avui.app/v1\nx: 99999999999999999999999999\n")
    assert "AVC-SYNTAX" in codes, codes


def config_executable_classification(_tmp: Path) -> None:
    text = (FIXTURES / "config_shell_and_inline_secret.yaml").read_text(
        encoding="utf-8"
    )
    result = parse_app_source(text, "shell.yaml")
    assert result.document is not None
    classification = classify_app_security(result.document)
    assert classification.executable_artifact
    assert "process.execute" in classification.required_capabilities
    assert "process.shell" in classification.required_capabilities
    # A core document declaring a shell provider is refused without a grant.
    guarded = validate_app_security(
        result.document,
        SecurityValidationOptions(trust=TrustStance.INSPECT_ONLY),
    )
    assert any(d.code == "AVC-SECURITY-SHELL" for d in guarded.diagnostics)


def sanitize_strips_terminal_sequences(_tmp: Path) -> None:
    hostile = (
        "\x1b[31mRED\x1b[0m"
        "\x1b]0;pwned-title\x07visible"
        "\x1b]8;;http://evil.example/x\x07click\x1b]8;;\x07"
        "\x1bPq#0;2;0;0;0\x1b\\after"
    )
    cleaned = sanitize(hostile)
    assert "\x1b" not in cleaned
    assert "]0;" not in cleaned and "pwned-title" not in cleaned
    assert "http://evil.example" not in cleaned
    for visible in ("RED", "visible", "click", "after"):
        assert visible in cleaned


def sanitize_replaces_control_codes(_tmp: Path) -> None:
    cleaned = sanitize("a\x00b\x07c\x9bd")
    assert "\x00" not in cleaned and "\x07" not in cleaned and "\x9b" not in cleaned
    assert cleaned.count("\ufffd") == 3


def sanitize_bidi_passthrough(_tmp: Path) -> None:
    hostile = "safe\u202eevil\u202d"
    cleaned = sanitize(hostile)
    # Documented non-protection: Unicode bidi/format controls are not C0/C1
    # controls, so sanitize leaves them. The corpus records this residual risk.
    assert "\u202e" in cleaned and "\u202d" in cleaned
    assert "\x1b" not in cleaned


def regex_budget_bounded(_tmp: Path) -> None:
    match = BudgetRegex(r"(a+)+$").search("a" * 40 + "b", budget=5000)
    assert match.budget_exceeded
    assert not match.matched


def regex_compile_bounds(_tmp: Path) -> None:
    with pytest.raises(RegexCompileError):
        BudgetRegex("x" * (MAX_REGEX_PATTERN_CODEPOINTS + 1))
    with pytest.raises(RegexCompileError):
        BudgetRegex("a{100000}")


def parser_byte_bound(_tmp: Path) -> None:
    outcome = parse_bytes(b"x" * 100, ParserSpec("lines"), max_bytes=10)
    assert outcome.run_error
    assert "10 bytes" in outcome.error
    assert outcome.records == ()
    with pytest.raises(ParserError):
        parse_bytes(b"x", ParserSpec("lines"), max_bytes=0)


def export_formula_injection_neutralized(tmp_path: Path) -> None:
    dataset = ExportDataset(
        (
            {"v": "=cmd|' /C calc'!A0"},
            {"v": "+1+1"},
            {"v": "-2+3"},
            {"v": "@SUM(A1)"},
            {"v": "\t=tab"},
        ),
        ("v",),
    )
    destination = tmp_path / "out.csv"
    terminal = _run_export(destination, ExportFormat.CSV, dataset)
    assert terminal.status == "completed"
    rows = list(csv.reader(destination.read_text(encoding="utf-8").splitlines()))
    values = [row[0] for row in rows[1:]]
    assert len(values) == 5
    assert all(value.startswith("'") for value in values), values


def audit_tamper_detected(tmp_path: Path) -> None:
    config = _audit_config(tmp_path)
    with AuditSegmentStore(config) as store:
        log = _audit_log(store)
        log.append(_audit_entry(1))
    path = next((tmp_path / "audit").glob("seg_*.jsonl"))
    path.write_text(
        path.read_text(encoding="utf-8").replace('"trace-1"', '"trace-tampered"'),
        encoding="utf-8",
    )
    with pytest.raises(AuditStorageError, match="digest mismatch"):
        AuditSegmentStore(_audit_config(tmp_path))


def sbom_present_and_canonical(_tmp: Path) -> None:
    sbom = json.loads((REPO_ROOT / "python" / "avui" / "avui.spdx.json").read_text())
    assert sbom["spdxVersion"] == "SPDX-2.3"
    assert sbom["packages"], "SBOM must enumerate the dependency closure"
    for package in sbom["packages"]:
        assert package.get("name")
        assert package.get("versionInfo")


def static_no_untrusted_deserialization(_tmp: Path) -> None:
    forbidden = (
        re.compile(r"\bpickle\.loads\s*\("),
        re.compile(r"\bmarshal\.loads\s*\("),
        re.compile(r"\bshelve\.open\s*\("),
        re.compile(r"\byaml\.load\s*\("),
        re.compile(r"\byaml\.unsafe_load\s*\("),
    )
    offenders: list[str] = []
    for source in (REPO_ROOT / "python" / "avui").rglob("*.py"):
        text = source.read_text(encoding="utf-8")
        for pattern in forbidden:
            if pattern.search(text):
                offenders.append(f"{source.relative_to(REPO_ROOT)}: {pattern.pattern}")
    assert not offenders, offenders


def headless_inspect_reachable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from avui import cli

    monkeypatch.setenv("TERM", "dumb")
    config = tmp_path / "app.yaml"
    config.write_text(
        "schema: avui.app/v1\napplication: {name: Demo, id: com.example.demo, profile: core}\n",
        encoding="utf-8",
    )
    assert cli.main(["inspect", str(config)]) == 0
    assert cli.main(["validate", str(config)]) == 0


PROBES: dict[str, Callable[..., None]] = {
    "config_python_tag_rejected": config_python_tag_rejected,
    "config_custom_tag_rejected": config_custom_tag_rejected,
    "config_alias_bomb_bounded": config_alias_bomb_bounded,
    "config_depth_ceiling": config_depth_ceiling,
    "config_node_ceiling": config_node_ceiling,
    "config_byte_ceiling": config_byte_ceiling,
    "config_duplicate_key_rejected": config_duplicate_key_rejected,
    "config_non_finite_rejected": config_non_finite_rejected,
    "config_int_overflow_rejected": config_int_overflow_rejected,
    "config_executable_classification": config_executable_classification,
    "sanitize_strips_terminal_sequences": sanitize_strips_terminal_sequences,
    "sanitize_replaces_control_codes": sanitize_replaces_control_codes,
    "sanitize_bidi_passthrough": sanitize_bidi_passthrough,
    "regex_budget_bounded": regex_budget_bounded,
    "regex_compile_bounds": regex_compile_bounds,
    "parser_byte_bound": parser_byte_bound,
    "export_formula_injection_neutralized": export_formula_injection_neutralized,
    "audit_tamper_detected": audit_tamper_detected,
    "sbom_present_and_canonical": sbom_present_and_canonical,
    "static_no_untrusted_deserialization": static_no_untrusted_deserialization,
    "headless_inspect_reachable": headless_inspect_reachable,
}


# --- helpers -----------------------------------------------------------------


def _run_export(
    destination: Path, fmt: ExportFormat, dataset: ExportDataset
) -> ExportOperationResult:
    completed = Event()
    terminals: list[ExportOperationResult] = []
    service = ExportService()
    try:

        def complete(result: ExportOperationResult) -> None:
            terminals.append(result)
            completed.set()

        start = service.start(
            ExportRequest(fmt, destination, ExportScope.ALL, False),
            dataset,
            "sec-export",
            complete,
        )
        if start.terminal is not None:
            return start.terminal
        assert completed.wait(5)
        return terminals[0]
    finally:
        service.close()


def _audit_config(directory: Path) -> AuditStorageConfig:
    return AuditStorageConfig(
        app="demo",
        state_directory=directory,
        max_records=10,
        max_bytes=16_384,
        max_segment_records=1,
        max_segment_bytes=8_192,
        clock=lambda: 1_788_258_443_512,
    )


def _audit_entry(
    index: int, *, timestamp: str = "2026-09-01T10:14:03.512Z"
) -> AuditEntry:
    return AuditEntry(
        "ses-1",
        "mcp",
        AuditClientIdentity("cli", "1", "stdio", "same-user"),
        f"trace-{index}",
        "operation.invoke",
        "pending",
        {"arguments": {"value": index}},
        operation="get",
        target="avui://app/demo/model/items",
        correlation=AuditCorrelation(tool_call_id=f"tool-{index}"),
    )


def _audit_log(store: AuditSegmentStore) -> AuditLog:
    return AuditLog(
        timestamp_factory=lambda: "2026-09-01T10:14:03.512Z",
        record_sink=store.append,
        max_records=10,
        max_bytes=16_384,
    )


def _secret_sinks_are_masked() -> None:
    value = SecretValue("hostile-plaintext-0123456789")
    rendered = " ".join(
        (str(value), repr(value), f"{value}", format(value), "%s" % value)
    )
    assert "hostile-plaintext" not in rendered
    assert SECRET_MASK in rendered


# --- corpus integrity --------------------------------------------------------


def test_corpus_schema_and_requirement_coverage() -> None:
    assert _CORPUS["schema"] == "avui.hostile-security-corpus/v1"
    assert tuple(_CORPUS["requirements"]) == EXPECTED_REQUIREMENTS
    ids: set[str] = set()
    covered: set[str] = set()
    for case in _CASES:
        case_id = case["id"]
        assert case_id not in ids, f"duplicate case id {case_id}"
        ids.add(case_id)
        assert case["requirement"] in EXPECTED_REQUIREMENTS
        covered.add(case["requirement"])
        for field in ("surface", "threat", "attack", "expected"):
            assert isinstance(case[field], str) and case[field]
        evidence = case["evidence"]
        assert evidence["kind"] in _EVIDENCE_KINDS, case_id
    missing = set(EXPECTED_REQUIREMENTS) - covered
    assert not missing, f"requirements without a corpus case: {sorted(missing)}"
    pinned = {
        case["evidence"]["probe"]
        for case in KNOWN_DEFECT_CASES
        if "probe" in case["evidence"]
    }
    assert pinned == set(KNOWN_DEFECTS), (pinned, set(KNOWN_DEFECTS))


def test_corpus_evidence_references_resolve() -> None:
    missing: list[str] = []
    for case in _CASES:
        evidence = case["evidence"]
        kind = evidence["kind"]
        if kind == "existing-test":
            source = REPO_ROOT / evidence["path"]
            if not source.is_file():
                missing.append(f"{case['id']}: {evidence['path']}")
                continue
            if evidence["test"] not in source.read_text(encoding="utf-8"):
                missing.append(f"{case['id']}: {evidence['path']}::{evidence['test']}")
        elif kind == "cpp-file":
            source = REPO_ROOT / evidence["path"]
            if not source.is_file():
                missing.append(f"{case['id']}: {evidence['path']}")
            elif evidence.get("token") and evidence["token"] not in source.read_text(
                encoding="utf-8"
            ):
                missing.append(
                    f"{case['id']}: {evidence['path']} missing {evidence['token']}"
                )
        elif kind == "probe":
            if evidence["probe"] not in PROBES:
                missing.append(f"{case['id']}: unknown probe {evidence['probe']}")
        elif kind == "known-defect":
            probe = evidence.get("probe")
            path = evidence.get("path")
            if probe is not None and probe not in KNOWN_DEFECTS:
                missing.append(f"{case['id']}: unknown defect probe {probe}")
            if path is not None and "#" not in path:
                missing.append(f"{case['id']}: defect path must carry a fragment")
        elif kind == "review":
            if "#" not in evidence["doc"]:
                missing.append(f"{case['id']}: review doc must carry a fragment")
    assert not missing, missing


@pytest.mark.parametrize(
    "case",
    PROBE_CASES,
    ids=[case["id"] for case in PROBE_CASES],
)
def test_security_probe(
    case: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = PROBES[case["evidence"]["probe"]]
    if len(inspect.signature(probe).parameters) == 1:
        probe(tmp_path)
    else:
        probe(tmp_path, monkeypatch)


def test_secret_sinks_are_masked() -> None:
    _secret_sinks_are_masked()


# --- known defects (strict xfail: flip to failure when repaired) -------------


def known_defect_empty_config_structured_error(_tmp: Path) -> None:
    # parse_app_source raises AttributeError on the synthetic empty root because
    # its ScalarNode has no start_mark. A structured validation diagnostic is
    # required instead.
    for blank in ("", "   \n", "# comment only\n"):
        result = parse_app_source(blank, "blank.yaml")
        assert result.diagnostics, repr(blank)


def known_defect_audit_clock_regression(_tmp: Path) -> None:
    # The store validates the clock's range but never that time moves forward.
    ticks = iter([1000, 900, 800, 700])

    def clock() -> int:
        return next(ticks)

    first = AuditStorageConfig(
        app="demo",
        state_directory=_tmp,
        max_records=10,
        max_bytes=16_384,
        max_segment_records=1,
        max_segment_bytes=8_192,
        clock=clock,
    )
    with AuditSegmentStore(first) as store:
        log = _audit_log(store)
        log.append(_audit_entry(1))
        log.append(_audit_entry(2))
    # Desired: a regressed clock is rejected or flagged. Actual: reopening
    # accepts a segment whose close precedes its open.
    with pytest.raises(AuditStorageError):
        AuditSegmentStore(_audit_config(_tmp))


def known_defect_audit_torn_final_line(_tmp: Path) -> None:
    with AuditSegmentStore(_audit_config(_tmp)) as store:
        _audit_log(store).append(_audit_entry(1))
    segment = next((_tmp / "audit").glob("seg_*.jsonl"))
    segment.write_bytes(segment.read_bytes().rstrip(b"\n"))
    # Desired: recover the valid prefix. Actual: the whole trail is unopenable.
    with AuditSegmentStore(_audit_config(_tmp)) as recovered:
        assert recovered.count >= 1


KNOWN_DEFECTS: dict[str, Callable[..., None]] = {
    "known_defect_empty_config_structured_error": known_defect_empty_config_structured_error,
    "known_defect_audit_clock_regression": known_defect_audit_clock_regression,
    "known_defect_audit_torn_final_line": known_defect_audit_torn_final_line,
}


def test_known_defect_empty_config_structured_error(tmp_path: Path) -> None:
    # Repaired 2026-09-29: synthetic empty-document nodes (no start_mark)
    # are guarded in _location and scalar(); blank documents now produce
    # the structured AVC-SCHEMA-MISSING diagnostic instead of AttributeError.
    known_defect_empty_config_structured_error(tmp_path)


def test_known_defect_audit_clock_regression(tmp_path: Path) -> None:
    # Repaired 2026-09-29: a segment whose close precedes its open is
    # rejected as an AuditStorageError on recovery.
    known_defect_audit_clock_regression(tmp_path)


def test_known_defect_audit_torn_final_line(tmp_path: Path) -> None:
    # Repaired 2026-09-29: a torn final RECORD line on the last segment
    # recovers the valid prefix; a torn close line stays fatal (data loss).
    known_defect_audit_torn_final_line(tmp_path)
