"""Neutral AC-21 migration scenario runner entry (B02-M3).

Runs the migration corpus frozen in ``tests/migration/`` (M0) through a
supplied ``config migrate`` executor and produces the machine-readable
AC-21 qualification document (``avui.ac21-migration-results/v1``) with
per-fixture expected-vs-actual records and the five M0 no-clobber cases
executed verbatim.

The runner is executor-agnostic (implementation-neutral): an executor is
any callable ``(argv, stdin_text) -> ExecutorRun``. The Python executor
wraps :func:`avui.cli_migration.dispatch_config_migrate_command`; the
native executor wraps ``avui::cli::dispatch_config_migrate_command``
(see ``cpp/tests/config/test_migration_qualification.cpp``). The runner
itself performs all filesystem setup and invariant checks so both
executors are exercised identically; it never executes fixture content
(no fixture input is executable — corpus safety contract).

Frozen qualification results live at
``tests/migration/qualification/avui.ac21-results-python.v1.json`` and
``avui.ac21-results-native.v1.json``; the focused tests re-run the
runner and compare against the frozen documents byte-for-byte.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import yaml

CORPUS_MANIFEST = "avui.migration-corpus.v1.json"
CORPUS_SCHEMA = "avui.migration-corpus/v1"
RESULTS_SCHEMA = "avui.ac21-migration-results/v1"
TARGET_SCHEMA = "avui.app/v1"

KEEP_CONTENT = "keep me\n"


@dataclass(frozen=True, slots=True)
class ExecutorRun:
    """The observable outcome of one executor invocation."""

    exit_code: int
    stdout: str
    stderr: str


Executor = Callable[[Sequence[str], str | None], ExecutorRun]
RenderChecker = Callable[[Path], dict[str, object] | None]


def _read_bytes(path: Path) -> bytes:
    return path.read_bytes()


def _load_model(path: Path) -> dict[str, Any]:
    # JSON is a YAML 1.2 subset, so one safe parser reads both
    # serializations (the native adapter publishes canonical JSON).
    model = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(model, dict)
    return model


def _default_destination(source: Path) -> Path:
    suffix = ".json" if source.suffix.lower() == ".json" else ".yaml"
    return source.with_name(f"{source.stem}.avui{suffix}")


def _payload(run: ExecutorRun) -> dict[str, Any]:
    payload = json.loads(run.stdout)
    assert isinstance(payload, dict)
    return payload


def _no_temporary_artifacts(directory: Path) -> bool:
    return not [
        entry.name
        for entry in directory.iterdir()
        if entry.name.startswith(".") and entry.name.endswith(".tmp")
    ]


def _run_fixture(
    executor: Executor,
    corpus_dir: Path,
    entry: dict[str, Any],
    render_checker: RenderChecker | None,
    workdir: Path,
) -> dict[str, Any]:
    expected = entry["expected"]
    source = corpus_dir / entry["path"]
    staged_source = workdir / source.name
    staged_source.write_bytes(_read_bytes(source))

    run = executor(
        [
            "config",
            "migrate",
            str(staged_source),
            "--to",
            "v1",
            "--format",
            "json",
        ],
        None,
    )
    payload = _payload(run)
    actual: dict[str, object] = {
        "exit": run.exit_code,
        "source_preserved": staged_source.read_bytes() == _read_bytes(source),
        "no_temporary_artifacts": _no_temporary_artifacts(workdir),
    }

    if expected["outcome"] == "migrate":
        codes = [action["code"] for action in payload["actions"]]
        expectations = expected.get("action_code_expectations", {})
        actual["exit_ok"] = run.exit_code == 0
        actual["dialect"] = payload.get("dialect")
        actual["action_codes"] = codes
        actual["manual_actions"] = payload["summary"]["manual"]
        actual["must_include_ok"] = all(
            code in codes for code in expectations.get("must_include", [])
        )
        actual["must_exclude_ok"] = all(
            code not in codes for code in expectations.get("must_exclude", [])
        )
        output_path = Path(str(payload.get("output")))
        actual["published"] = output_path.exists()
        if output_path.exists():
            model = _load_model(output_path)
            actual["schema"] = model.get("schema")
            actual["schema_ok"] = model.get("schema") == TARGET_SCHEMA
            frozen = json.loads(
                (corpus_dir / expected["canonical_output"]).read_text(
                    encoding="utf-8"
                )
            )
            # The only intended difference from the frozen canonical
            # artifact is the input-path provenance label
            # (application.metadata.legacy_source); normalize it before
            # the comparison.
            metadata = model.get("application", {}).get("metadata", {})
            assert isinstance(metadata, dict)
            metadata["legacy_source"] = frozen["application"]["metadata"][
                "legacy_source"
            ]
            actual["canonical_matches_frozen"] = model == frozen
            report_matches = None
            if expected.get("report") is not None:
                frozen_report = json.loads(
                    (corpus_dir / expected["report"]).read_text(encoding="utf-8")
                )
                normalized = dict(payload)
                for key in ("output", "ok", "validation", "dry_run"):
                    normalized.pop(key, None)
                normalized["source"] = frozen_report["source"]
                report_matches = normalized == frozen_report
            actual["report_matches_frozen"] = report_matches
            if render_checker is not None:
                actual["render"] = render_checker(output_path)
        else:
            actual["schema_ok"] = False
            actual["canonical_matches_frozen"] = False
            actual["report_matches_frozen"] = None
    else:
        destination = _default_destination(staged_source)
        error = payload.get("error", {})
        assert isinstance(error, dict)
        context = error.get("context", {})
        assert isinstance(context, dict)
        actual["exit_rejected"] = run.exit_code == 1
        actual["error_code"] = error.get("code")
        actual["error_code_ok"] = error.get("code") == expected.get("error_code")
        actual["context_ok"] = all(
            context.get(key) == value
            for key, value in expected.get("context_expectations", {}).items()
        )
        actual["no_output_published"] = not destination.exists()

    match = _fixture_match(expected, actual)
    return {
        "fixture": entry["id"],
        "expected": {
            "outcome": expected["outcome"],
            "dialect": expected.get("dialect"),
            "exit": 0 if expected["outcome"] == "migrate" else 1,
        },
        "actual": actual,
        "match": match,
    }


def _fixture_match(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    if expected["outcome"] == "migrate":
        return bool(
            actual["exit_ok"]
            and actual["source_preserved"]
            and actual["no_temporary_artifacts"]
            and actual["must_include_ok"]
            and actual["must_exclude_ok"]
            and actual["published"]
            and actual["schema_ok"]
            and actual["canonical_matches_frozen"]
            and actual["report_matches_frozen"]
            and actual.get("dialect") == expected.get("dialect")
            and (
                actual.get("render") is None
                or isinstance(actual.get("render"), dict)
                and actual["render"].get("match") is True
            )
        )
    return bool(
        actual["exit_rejected"]
        and actual["source_preserved"]
        and actual["no_temporary_artifacts"]
        and actual["error_code_ok"]
        and actual["context_ok"]
        and actual["no_output_published"]
    )


def _run_no_clobber_cases(
    executor: Executor, corpus_dir: Path, manifest: dict[str, Any]
) -> list[dict[str, object]]:
    by_id = {entry["id"]: entry for entry in manifest["fixtures"]}
    migrate_fixture = by_id["avui2-window-layout"]
    reject_fixture = by_id["avui2-mixed-versions"]
    results: list[dict[str, object]] = []

    with TemporaryDirectory(prefix="avui-ac21-nc-") as scratch:
        root = Path(scratch)
        source = corpus_dir / migrate_fixture["path"]
        staged = root / source.name
        staged.write_bytes(_read_bytes(source))
        default_destination = _default_destination(staged)
        keep = root / "preexisting.out.yaml"
        keep.write_text(KEEP_CONTENT, encoding="utf-8")
        fresh = root / "nc5-fresh"
        fresh.mkdir()

        def argv(*extra: str, target: Path = staged, out: str | None = None) -> list[str]:
            command = ["config", "migrate", str(target), "--to", "v1"]
            if out is not None:
                command += ["--out", out]
            command += list(extra)
            return command

        # nc1 — default destination already exists.
        default_destination.write_text(KEEP_CONTENT, encoding="utf-8")
        before_default = default_destination.read_bytes()
        run = executor(argv("--format", "json"), None)
        payload = _payload(run)
        results.append(
            {
                "id": "nc1-default-output-collision",
                "expected_exit": 2,
                "actual_exit": run.exit_code,
                "checks": {
                    "structured_refusal": payload.get("error", {}).get("context", {})
                    .get("reason")
                    == "output-exists",
                    "destination_unchanged": default_destination.read_bytes()
                    == before_default,
                    "source_preserved": staged.read_bytes() == _read_bytes(source),
                    "no_artifacts": _no_temporary_artifacts(root),
                },
            }
        )
        default_destination.unlink()

        # nc2 — selected destination is the input file.
        run = executor(argv(out=str(staged)), None)
        payload = _payload(run)
        results.append(
            {
                "id": "nc2-output-equals-input",
                "expected_exit": 2,
                "actual_exit": run.exit_code,
                "checks": {
                    "structured_refusal": payload.get("error", {}).get("context", {})
                    .get("reason")
                    == "output-equals-input",
                    "source_preserved": staged.read_bytes() == _read_bytes(source),
                },
            }
        )

        # nc3 — explicit --out destination already exists.
        before_keep = keep.read_bytes()
        run = executor(argv(out=str(keep)), None)
        payload = _payload(run)
        results.append(
            {
                "id": "nc3-explicit-output-collision",
                "expected_exit": 2,
                "actual_exit": run.exit_code,
                "checks": {
                    "structured_refusal": payload.get("error", {}).get("context", {})
                    .get("reason")
                    == "output-exists",
                    "preexisting_unchanged": keep.read_bytes() == before_keep,
                    "source_preserved": staged.read_bytes() == _read_bytes(source),
                },
            }
        )

        # nc4 — rejected migration preserves the input byte-for-byte.
        reject_source = corpus_dir / reject_fixture["path"]
        staged_reject = root / reject_source.name
        staged_reject.write_bytes(_read_bytes(reject_source))
        reject_destination = _default_destination(staged_reject)
        run = executor(argv(target=staged_reject, out=str(root / "nc4.out.yaml")), None)
        payload = _payload(run)
        results.append(
            {
                "id": "nc4-failure-preserves-input",
                "expected_exit": 1,
                "actual_exit": run.exit_code,
                "checks": {
                    "structured_error_code": payload.get("error", {}).get("code")
                    == reject_fixture["expected"]["error_code"],
                    "no_destination_created": not (root / "nc4.out.yaml").exists()
                    and not reject_destination.exists(),
                    "source_preserved": staged_reject.read_bytes()
                    == _read_bytes(reject_source),
                },
            }
        )

        # nc5 — successful migration publishes atomically.
        run = executor(argv(out=str(fresh / "published.avui.yaml")), None)
        published = fresh / "published.avui.yaml"
        frozen = json.loads(
            (
                corpus_dir / migrate_fixture["expected"]["canonical_output"]
            ).read_text(encoding="utf-8")
        )
        matches = False
        if published.exists():
            model = _load_model(published)
            metadata = model.get("application", {}).get("metadata", {})
            assert isinstance(metadata, dict)
            metadata["legacy_source"] = frozen["application"]["metadata"][
                "legacy_source"
            ]
            matches = model == frozen
        results.append(
            {
                "id": "nc5-atomic-publication",
                "expected_exit": 0,
                "actual_exit": run.exit_code,
                "checks": {
                    "published_validated_v1": published.exists()
                    and _load_model(published).get("schema") == TARGET_SCHEMA,
                    "output_matches_frozen_modulo_serialization": matches,
                    "no_artifacts_beside_destination": _no_temporary_artifacts(fresh),
                    "source_preserved": staged.read_bytes() == _read_bytes(source),
                },
            }
        )

    for record in results:
        checks = record["checks"]
        assert isinstance(checks, dict)
        record["match"] = (
            record["actual_exit"] == record["expected_exit"] and all(checks.values())
        )
    return results


def run_ac21_qualification(
    executor: Executor,
    *,
    corpus_dir: Path,
    executor_name: str,
    render_checker: RenderChecker | None = None,
) -> dict[str, object]:
    """Run the full AC-21 migration qualification and return its document."""

    manifest = json.loads(
        (corpus_dir / CORPUS_MANIFEST).read_text(encoding="utf-8")
    )
    assert manifest["schema"] == CORPUS_SCHEMA
    with TemporaryDirectory(prefix="avui-ac21-") as scratch:
        root = Path(scratch)
        fixture_results = []
        for entry in manifest["fixtures"]:
            fixture_workdir = root / entry["id"]
            fixture_workdir.mkdir()
            fixture_results.append(
                _run_fixture(
                    executor, corpus_dir, entry, render_checker, fixture_workdir
                )
            )
    no_clobber_results = _run_no_clobber_cases(executor, corpus_dir, manifest)
    qualified = all(record["match"] for record in fixture_results) and all(
        record["match"] for record in no_clobber_results
    )
    return {
        "schema": RESULTS_SCHEMA,
        "executor": executor_name,
        "corpus": CORPUS_MANIFEST,
        "fixture_results": fixture_results,
        "no_clobber_results": no_clobber_results,
        "qualified": qualified,
    }


def python_executor(argv: Sequence[str], stdin_text: str | None) -> ExecutorRun:
    """In-process Python adapter executor."""

    import contextlib
    import io

    from .cli_migration import dispatch_config_migrate_command, surface_report

    report = dispatch_config_migrate_command(argv, stdin_text=stdin_text)
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = surface_report(report, stdout=stdout, stderr=stderr, json_format=True)
    return ExecutorRun(code, stdout.getvalue(), stderr.getvalue())


__all__ = [
    "CORPUS_MANIFEST",
    "RESULTS_SCHEMA",
    "Executor",
    "ExecutorRun",
    "RenderChecker",
    "python_executor",
    "run_ac21_qualification",
]
