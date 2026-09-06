"""Python executor of the shared `config migrate` CLI command matrix.

Runs every case of tests/cli/avui_cli_migrate_matrix_v1.json against the
isolated migrate adapter (python/avui/cli_migration.py) exactly as I02
will register it on the central command surface. The native executor of
the same matrix lives at cpp/tests/cli/test_cli_migrate_adapter.cpp.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any


import yaml

from avui.cli_migration import dispatch_config_migrate_command, surface_report

MATRIX_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "cli" /
    "avui_cli_migrate_matrix_v1.json"
)


def _load_matrix() -> dict[str, Any]:
    document = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    assert document["schema"] == "avui.cli-migrate-matrix/v1"
    return document


def _model(text: str) -> Any:
    # JSON is a YAML 1.2 subset, so one parser reads both serializations.
    return yaml.safe_load(text)


def _expand(spelling: str, paths: dict[str, str]) -> str:
    for name, value in paths.items():
        spelling = spelling.replace(name, value)
    return spelling


def _reset_derived(matrix: dict[str, Any], paths: dict[str, str]) -> None:
    for placeholder, relative in matrix["derived_paths"].items():
        target = Path(paths[placeholder])
        if target.exists():
            target.unlink()


def _run_case(
    matrix: dict[str, Any],
    case: dict[str, Any],
    paths: dict[str, str],
    fixtures_dir: Path,
) -> None:
    _reset_derived(matrix, paths)
    for spelling in case.get("precreate", []):
        Path(_expand(spelling, paths)).write_text("keep me\n", encoding="utf-8")

    watched = set()
    for group in ("created", "absent", "unchanged"):
        for entry in case.get("files", {}).get(group, []):
            path = entry["path"] if isinstance(entry, dict) else entry
            watched.add(_expand(path, paths))
    for name in matrix["fixtures"]:
        if not name.startswith("preexisting."):
            watched.add(paths[f"{{{name}}}"])
    before = {path: Path(path).read_bytes() for path in watched if Path(path).exists()}

    argv = [_expand(spelling, paths) for spelling in case["argv"]]
    stdin_text = matrix["stdin_content"] if case.get("stdin") else None

    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        report = dispatch_config_migrate_command(argv, stdin_text=stdin_text)
        code = surface_report(
            report,
            stdout=stdout,
            stderr=stderr,
            json_format=any(
                spelling == "--format" and index + 1 < len(argv)
                and argv[index + 1] == "json"
                for index, spelling in enumerate(argv)
            ),
        )
    produced_stdout = stdout.getvalue()
    produced_stderr = stderr.getvalue()

    assert code == case["exit"], f"{case['id']}: exit {code} != {case['exit']}"
    expected_stdout = case["stdout"]
    if expected_stdout["kind"] == "json":
        payload = json.loads(produced_stdout)
        assert payload.get("schema") == expected_stdout["schema"], case["id"]
        for key, value in expected_stdout.get("fields", {}).items():
            assert payload.get(key) == value, f"{case['id']}: {key}"
        expected_error = expected_stdout.get("error")
        if expected_error is not None:
            error = payload["error"]
            assert error.get("code") == expected_error["code"], case["id"]
            if "reason" in expected_error:
                assert (
                    error["context"]["reason"] == expected_error["reason"]
                ), case["id"]
        for needle in expected_stdout.get("actions_include", []):
            codes = [action["code"] for action in payload["actions"]]
            assert needle in codes, f"{case['id']}: missing {needle}"
        for needle in expected_stdout.get("actions_exclude", []):
            codes = [action["code"] for action in payload["actions"]]
            assert needle not in codes, f"{case['id']}: forbidden {needle}"
    elif expected_stdout["kind"] == "document-model":
        model = _model(produced_stdout)
        assert isinstance(model, dict), case["id"]
        assert model.get("schema") == expected_stdout["schema"], case["id"]
    else:
        for needle in expected_stdout.get("contains", []):
            assert needle in produced_stdout, f"{case['id']}: {needle!r}"

    expected_stderr = case["stderr"]
    if expected_stderr == "empty":
        assert produced_stderr == "", f"{case['id']}: stderr not empty"
    elif isinstance(expected_stderr, dict):
        for needle in expected_stderr.get("contains", []):
            assert needle in produced_stderr, f"{case['id']}: stderr {needle!r}"

    files = case.get("files", {})
    for entry in files.get("created", []):
        path = Path(_expand(entry["path"], paths))
        assert path.exists(), f"{case['id']}: {entry['path']} not created"
        content = path.read_text(encoding="utf-8")
        if "schema" in entry:
            model = (
                json.loads(content)
                if entry.get("canonical_json")
                else _model(content)
            )
            assert isinstance(model, dict) and model.get("schema") == entry["schema"], (
                case["id"]
            )
        if "not_equal_to" in entry:
            assert content != entry["not_equal_to"], case["id"]
    for spelling in files.get("absent", []):
        path = Path(_expand(spelling, paths))
        assert not path.exists(), f"{case['id']}: {spelling} exists"
    for spelling in files.get("unchanged", []):
        path = _expand(spelling, paths)
        assert Path(path).read_bytes() == before[path], (
            f"{case['id']}: {spelling} changed"
        )
    for name in matrix["fixtures"]:
        if name.startswith("preexisting."):
            continue
        path = paths[f"{{{name}}}"]
        if path in before:
            assert Path(path).read_bytes() == before[path], (
                f"{case['id']}: fixture {name} mutated"
            )
    leftovers = [
        entry.name
        for entry in fixtures_dir.iterdir()
        if entry.name.startswith(".") and entry.name.endswith(".tmp")
    ]
    assert leftovers == [], f"{case['id']}: temporary artifacts {leftovers}"


def test_every_shared_migrate_case(tmp_path: Path) -> None:
    matrix = _load_matrix()
    root = tmp_path / "fixtures"
    root.mkdir()
    paths: dict[str, str] = {}
    for name, content in matrix["fixtures"].items():
        target = root / name
        target.write_text(content, encoding="utf-8")
        paths[f"{{{name}}}"] = str(target)
    for placeholder, relative in matrix["derived_paths"].items():
        paths[placeholder] = str(root / relative.removeprefix("{").removesuffix("}"))
    paths["{missing}"] = str(root / "absent.yaml")
    for case in matrix["cases"]:
        _run_case(matrix, case, paths, root)


def test_matrix_covers_no_clobber_and_stdin_rules() -> None:
    matrix = _load_matrix()
    ids = [case["id"] for case in matrix["cases"]]
    assert "migrate-no-clobber-default-destination" in ids
    assert "migrate-refuses-out-equals-input" in ids
    assert "migrate-stdin-writes-document-to-stdout-and-report-to-stderr" in ids
    assert "migrate-dry-run-publishes-nothing" in ids
    assert "migrate-system-monitor-quarantines-shell-and-converts-safe" in ids
