"""Standalone ``config migrate`` CLI command adapter (AVUI-CLI-005, AC-21).

This module owns the option model, the command handler, and the
validate-and-publish pipeline for ``avui config migrate``. It is
deliberately isolated from ``python/avui/cli.py`` and the central
dispatcher: the integrator registers :func:`configure_migrate_parser` on
the shared ``config`` subcommand surface and routes the command to
:func:`handle_migrate` (or drives :func:`run_config_migrate_command`
directly from a scenario runner).

Contract anchors:

- Table 8.10 of ``docs/specs/07-declarative-cli.md`` §8.6.1: ``config
  migrate <config> --to <version>`` applies the versioned migrations of
  §8.2.4, writes a new file, never mutates its input, and reports the
  applied migration chain (``--format json`` is required).
- ``docs/config_migration.md``: the default destination is
  ``<stem>.avui.yaml`` beside the input (``<stem>.avui.json`` for JSON
  sources); ``--out PATH`` selects another new file; an existing
  destination is refused; a ``.json`` destination selects JSON, every
  other suffix selects YAML; the generated document passes the current
  ten-stage v1 validation pipeline before it is published.
- Exit categories are the AVUI-CLI-003 contract: 0 success, 1 content
  failures (migration and validation failures), 2 usage and environment
  faults (unknown options, unreadable input, destination collisions).

Input/output/stdin rules (pinned by
``tests/cli/avui_cli_migrate_matrix_v1.json``):

- ``-`` as the input reads the legacy document from stdin; its
  provenance label is ``<stdin>``.
- With stdin input and no ``--out``, the migrated document is written to
  stdout (canonical YAML) and the report is written to stderr, so the
  document stream stays clean for piping.
- With a file input, the document only ever reaches the destination
  file; the report goes to stdout, or to ``--report PATH`` when given.
- ``--report PATH`` writes the stable machine report to PATH under the
  same no-clobber rule as the document; ``--force`` relaxes the
  no-clobber guard for the document and report destinations but never
  for the input file (overwriting the input is always refused).
- ``--dry-run`` runs the whole pipeline including validation and
  publishes nothing.

No ambient execution: the transformation is pure (AVUI-CFG-012), the
validation pipeline is inert, and no command, plugin, or module of the
migrated document is ever executed, imported, or evaluated.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

import yaml

from .config import (
    ConstructionPlanOptions,
    SemanticValidationOptions,
    StructuralValidationOptions,
    TrustStance,
    load_fully_validated_app,
    normalize_app_document,
    parse_data_source,
)
from .config.migration import (
    MIGRATION_REPORT_SCHEMA,
    ConfigMigrationError,
    migrate_legacy_document,
)
from .config.security import SecurityValidationOptions

EXIT_SUCCESS = 0
EXIT_CONTENT_FAILURE = 1
EXIT_USAGE_FAILURE = 2

USAGE = (
    "usage: avui config migrate <config> --to <version> [--out PATH] "
    "[--dry-run] [--report PATH] [--force] [--format text|json]"
)


@dataclass(frozen=True, slots=True)
class MigrateCommandOptions:
    """Resolved option set of one ``config migrate`` invocation."""

    config: str
    target: str
    out: str | None = None
    dry_run: bool = False
    report: str | None = None
    force: bool = False
    json_format: bool = False


@dataclass(frozen=True, slots=True)
class MigrateCommandParse:
    """Result of parsing raw ``config migrate`` argv."""

    ok: bool
    options: MigrateCommandOptions | None
    diagnostic: str | None
    usage: str = USAGE


@dataclass(frozen=True, slots=True)
class MigrateCommandReport:
    """Everything one invocation produces, surfaced by the caller.

    ``machine`` is the stable versioned JSON payload (the migration
    report on success, a structured error record otherwise).
    ``document_text`` is the canonical document text when the document's
    destination is stdout (stdin input without ``--out``); it is ``None``
    whenever the document went to a file or nothing was produced.
    ``report_to_stderr`` is set when the document occupies stdout so the
    caller routes the report away from the document stream.
    """

    exit_code: int
    machine: dict[str, object] | None
    human: str
    document_text: str | None = None
    report_to_stderr: bool = False


def parse_config_migrate_command(argv: Sequence[str]) -> MigrateCommandParse:
    """Parse raw ``config migrate`` argv (command words already stripped)."""

    target: str | None = None
    out: str | None = None
    report: str | None = None
    dry_run = False
    force = False
    json_format = False
    positionals: list[str] = []
    index = 0
    while index < len(argv):
        argument = argv[index]
        if argument == "--to":
            if index + 1 >= len(argv):
                return _parse_fault("--to requires a target version")
            target = argv[index + 1]
            index += 2
        elif argument == "--out":
            if index + 1 >= len(argv):
                return _parse_fault("--out requires a destination path")
            out = argv[index + 1]
            index += 2
        elif argument == "--report":
            if index + 1 >= len(argv):
                return _parse_fault("--report requires a report path")
            report = argv[index + 1]
            index += 2
        elif argument == "--format":
            if index + 1 >= len(argv):
                return _parse_fault("--format requires text or json")
            spelling = argv[index + 1]
            if spelling == "json":
                json_format = True
            elif spelling == "text":
                json_format = False
            else:
                return _parse_fault("--format accepts exactly text or json")
            index += 2
        elif argument == "--dry-run":
            dry_run = True
            index += 1
        elif argument == "--force":
            force = True
            index += 1
        elif argument.startswith("-") and argument != "-":
            return _parse_fault(f"unknown option {argument!r}")
        else:
            positionals.append(argument)
            index += 1
    if not positionals:
        return _parse_fault("config migrate requires a configuration path")
    if len(positionals) > 1:
        return _parse_fault(f"unexpected extra argument {positionals[1]!r}")
    if target is None:
        return _parse_fault("--to is required")
    return MigrateCommandParse(
        True,
        MigrateCommandOptions(
            config=positionals[0],
            target=target,
            out=out,
            dry_run=dry_run,
            report=report,
            force=force,
            json_format=json_format,
        ),
        None,
    )


def _parse_fault(diagnostic: str) -> MigrateCommandParse:
    return MigrateCommandParse(False, None, diagnostic)


def _refusal(
    reason: str, message: str, remediation: str, destination: str,
    options: MigrateCommandOptions,
) -> MigrateCommandReport:
    payload: dict[str, object] = {
        "schema": MIGRATION_REPORT_SCHEMA,
        "ok": False,
        "source": options.config,
        "target": options.target,
        "error": {
            "code": "config.migration_failed",
            "message": message,
            "context": {"reason": reason, "destination": destination},
            "remediation": remediation,
        },
    }
    return MigrateCommandReport(EXIT_USAGE_FAILURE, payload, f"{message}\n")


def _error_failure(
    error: ConfigMigrationError, source: str, target: str
) -> MigrateCommandReport:
    payload: dict[str, object] = {
        "schema": MIGRATION_REPORT_SCHEMA,
        "ok": False,
        "source": source,
        "target": target,
        "error": {
            "code": error.code,
            "message": error.summary,
            "context": dict(error.context),
            "remediation": error.remediation,
        },
    }
    human = f"config migrate: {error.summary}\n  remediation: {error.remediation}\n"
    return MigrateCommandReport(EXIT_CONTENT_FAILURE, payload, human)


def _validation_failure_payload(
    options: MigrateCommandOptions,
) -> dict[str, object]:
    return {
        "schema": MIGRATION_REPORT_SCHEMA,
        "ok": False,
        "source": options.config,
        "target": options.target,
        "error": {
            "code": "config.migration_failed",
            "message": "migrated output failed current v1 validation",
            "context": {},
            "remediation": (
                "Review the reported diagnostics; the destination was not "
                "modified."
            ),
        },
    }


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.resolve(strict=False) == right.resolve(strict=False)
    except OSError:
        return str(left) == str(right)


def _canonical_document_text(document: object, destination: Path) -> str:
    if destination.suffix.lower() == ".json":
        return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return str(
        yaml.safe_dump(
            document,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=True,
        )
    )


def _atomic_write_new(path: Path, contents: str) -> None:
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary_name = stream.name
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary_name, path)
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except OSError:
                pass


def _migration_output(
    source: Path, selected: str | None, *, from_stdin: bool
) -> Path | None:
    if selected is not None:
        return Path(selected)
    if from_stdin:
        return None
    suffix = ".json" if source.suffix.lower() == ".json" else ".yaml"
    return source.with_name(f"{source.stem}.avui{suffix}")


def _render_human_report(payload: dict[str, Any]) -> str:
    summary = payload["summary"]
    assert isinstance(summary, dict)
    lines = [
        f"migrated: {payload['source']} -> {payload.get('output') or '-'}",
        f"dialect: {payload['dialect']}",
        f"target: {payload['target']}",
        "validation: valid",
        f"actions: {summary['automatic']} automatic, {summary['manual']} manual",
    ]
    for action in payload["actions"]:
        assert isinstance(action, dict)
        if action["manual"]:
            lines.append(
                f"manual [{action['confidence']}] "
                f"{action['object_path'] or '/'}: {action['message']}"
            )
    return "\n".join(lines) + "\n"


def _load_source(
    options: MigrateCommandOptions, stdin_text: str | None
) -> tuple[dict[str, object] | None, str, tuple[str, int] | None]:
    """Return (document, source_label, (human_text, exit_code) on failure)."""

    if options.config == "-":
        text = stdin_text if stdin_text is not None else sys.stdin.read()
        result = parse_data_source(text, "<stdin>")
        label = "<stdin>"
    else:
        try:
            raw = Path(options.config).read_bytes()
        except OSError:
            return (
                None,
                options.config,
                (
                    "config migrate: cannot open source for reading: "
                    f"{options.config}\n",
                    EXIT_USAGE_FAILURE,
                ),
            )
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return (
                None,
                options.config,
                (
                    f"config migrate: source is not valid UTF-8: {options.config}\n",
                    EXIT_CONTENT_FAILURE,
                ),
            )
        result = parse_data_source(text, options.config)
        label = options.config
    if result.document is None or result.has_errors:
        lines = [
            f"{diagnostic.location.file}:{diagnostic.location.line}:"
            f"{diagnostic.location.column}: {diagnostic.severity.value} "
            f"{diagnostic.code}: {diagnostic.message}"
            for diagnostic in result.diagnostics
        ]
        environment = options.config != "-" and result.environment_error
        exit_code = EXIT_USAGE_FAILURE if environment else EXIT_CONTENT_FAILURE
        return None, label, ("\n".join(lines) + "\n", exit_code)
    return result.document.value, label, None


def run_config_migrate_command(
    options: MigrateCommandOptions, *, stdin_text: str | None = None
) -> MigrateCommandReport:
    """Execute one ``config migrate`` invocation with stable exit codes."""

    from_stdin = options.config == "-"
    if from_stdin and options.out == "-":
        return MigrateCommandReport(
            EXIT_USAGE_FAILURE,
            {
                "schema": MIGRATION_REPORT_SCHEMA,
                "ok": False,
                "error": {
                    "code": "cli.usage",
                    "message": "--out - is refused; choose a real destination path",
                    "context": {},
                    "remediation": USAGE,
                },
            },
            f"--out - is refused; choose a real destination path\n{USAGE}\n",
        )

    source_path = Path(options.config)
    destination = _migration_output(source_path, options.out, from_stdin=from_stdin)
    if not from_stdin:
        if destination is not None and _same_path(destination, source_path):
            return _refusal(
                "output-equals-input",
                "config migrate refuses to overwrite its input",
                "Choose a destination path that differs from the input.",
                str(destination),
                options,
            )
        if options.report is not None and _same_path(Path(options.report), source_path):
            return _refusal(
                "output-equals-input",
                "config migrate refuses to overwrite its input",
                "Choose a destination path that differs from the input.",
                options.report,
                options,
            )
        if options.report is not None:
            report_path = Path(options.report)
            if report_path.exists() and not options.force:
                return _refusal(
                    "report-exists",
                    "config migrate refuses to overwrite existing report: "
                    f"{report_path}",
                    "Choose a fresh report path.",
                    str(report_path),
                    options,
                )

    document, source_label, load_failure = _load_source(options, stdin_text)
    if load_failure is not None:
        text, exit_code = load_failure
        return MigrateCommandReport(exit_code, None, text)

    # Pure transformation (never mutates the input, never executes
    # document content).
    try:
        migrated = migrate_legacy_document(
            document,
            source=source_label,
            target=options.target,
        )
    except ConfigMigrationError as error:
        return _error_failure(error, source_label, options.target)

    destination_is_stdout = destination is None
    serialization_destination = destination if destination is not None else Path(
        "published.avui.yaml"
    )
    final_contents = _canonical_document_text(
        migrated.document, serialization_destination
    )

    # Full inert ten-stage validation of the migrated document before
    # anything is published; nothing is left beside the destination.
    with tempfile.TemporaryDirectory(prefix="avui-migrate-") as scratch:
        validation_path = Path(scratch) / "staged.avui.json"
        validation_path.write_text(
            json.dumps(migrated.document, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        try:
            validation = load_fully_validated_app(
                validation_path,
                structural_options=StructuralValidationOptions(
                    strict_unknown_keys=True
                ),
                semantic_options=SemanticValidationOptions(strict=False),
                security_options=SecurityValidationOptions(
                    trust=TrustStance.INSPECT_ONLY,
                    no_shell=True,
                ),
                construction_options=ConstructionPlanOptions(
                    strict_unknown_keys=True
                ),
            )
        except (OSError, ValueError) as error:
            return MigrateCommandReport(
                EXIT_CONTENT_FAILURE,
                _validation_failure_payload(options),
                "config migrate: migrated output failed current v1 validation: "
                f"{error}\n",
            )
        if not validation.ok:
            return MigrateCommandReport(
                EXIT_CONTENT_FAILURE,
                _validation_failure_payload(options),
                "config migrate: migrated output failed current v1 validation\n",
            )
        final_document = normalize_app_document(validation)
    final_contents = _canonical_document_text(
        final_document, serialization_destination
    )

    output_value: str | None = None
    if not options.dry_run:
        if destination is not None:
            # No-clobber publication: the destination must be fresh
            # unless --force relaxes it; the input file is never written.
            if destination.exists() and not options.force:
                return _refusal(
                    "output-exists",
                    "config migrate refuses to overwrite existing output: "
                    f"{destination}",
                    "Choose a fresh destination path.",
                    str(destination),
                    options,
                )
            if destination.exists():
                destination.unlink()
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                _atomic_write_new(destination, final_contents)
            except OSError as error:
                return MigrateCommandReport(
                    EXIT_USAGE_FAILURE,
                    None,
                    f"config migrate: cannot write migrated configuration: "
                    f"{error}\n",
                )
            output_value = str(destination)

    payload = migrated.report.to_json(
        output=None if destination_is_stdout else output_value
    )
    payload["ok"] = True
    payload["validation"] = {"schema": migrated.document["schema"], "ok": True}
    if options.dry_run:
        payload["dry_run"] = True

    if options.report is not None:
        report_path = Path(options.report)
        if options.force and report_path.exists():
            report_path.unlink()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _atomic_write_new(
                report_path,
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
                + "\n",
            )
        except OSError as error:
            return MigrateCommandReport(
                EXIT_USAGE_FAILURE,
                None,
                f"config migrate: cannot write migration report: {error}\n",
            )

    report_to_stderr = destination_is_stdout and options.report is None
    human = _render_human_report(payload)
    document_text = final_contents if destination_is_stdout else None
    return MigrateCommandReport(
        EXIT_SUCCESS, payload, human, document_text, report_to_stderr
    )


def dispatch_config_migrate_command(
    argv: Sequence[str], *, stdin_text: str | None = None
) -> MigrateCommandReport:
    """Parse and run one raw ``config migrate`` argv (command words allowed)."""

    arguments = list(argv)
    while arguments and arguments[0] in {"config", "migrate"}:
        arguments.pop(0)
    parse = parse_config_migrate_command(arguments)
    if not parse.ok or parse.options is None:
        assert parse.diagnostic is not None
        payload: dict[str, object] = {
            "schema": MIGRATION_REPORT_SCHEMA,
            "ok": False,
            "error": {
                "code": "cli.usage",
                "message": parse.diagnostic,
                "context": {},
                "remediation": USAGE,
            },
        }
        return MigrateCommandReport(
            EXIT_USAGE_FAILURE, payload, f"{parse.diagnostic}\n{USAGE}\n"
        )
    return run_config_migrate_command(parse.options, stdin_text=stdin_text)


def configure_migrate_parser(parser: argparse.ArgumentParser) -> None:
    """Register the ``config migrate`` options on an argparse parser."""

    parser.add_argument("config", type=str, help="legacy configuration path, or -")
    parser.add_argument("--to", dest="target", required=True)
    parser.add_argument("--out", type=str)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", type=str)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--format", choices=["text", "json"], default="text")


def surface_report(
    report: MigrateCommandReport,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    json_format: bool,
) -> int:
    """Write the report (and any stdout document) to the caller's streams."""

    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    if report.document_text is not None:
        out.write(report.document_text)
    target_stream = err if report.report_to_stderr else out
    if json_format and report.machine is not None:
        json.dump(
            report.machine, target_stream, ensure_ascii=False, indent=2, sort_keys=True
        )
        target_stream.write("\n")
    elif not json_format:
        target_stream.write(report.human)
    return report.exit_code


def handle_migrate(args: argparse.Namespace) -> int:
    """argparse entry point for the central dispatcher's wiring (I02)."""

    report = dispatch_config_migrate_command(
        [
            "migrate",
            str(args.config),
            "--to",
            str(args.target),
            *(["--out", str(args.out)] if getattr(args, "out", None) else []),
            *(["--dry-run"] if getattr(args, "dry_run", False) else []),
            *(["--report", str(args.report)] if getattr(args, "report", None) else []),
            *(["--force"] if getattr(args, "force", False) else []),
            *(["--format", str(args.format)] if getattr(args, "format", None) else []),
        ]
    )
    return surface_report(report, json_format=getattr(args, "format", "text") == "json")


__all__ = [
    "EXIT_CONTENT_FAILURE",
    "EXIT_SUCCESS",
    "EXIT_USAGE_FAILURE",
    "MigrateCommandOptions",
    "MigrateCommandParse",
    "MigrateCommandReport",
    "USAGE",
    "configure_migrate_parser",
    "dispatch_config_migrate_command",
    "handle_migrate",
    "parse_config_migrate_command",
    "run_config_migrate_command",
    "surface_report",
]
