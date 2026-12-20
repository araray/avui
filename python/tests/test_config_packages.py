"""Run the same pinned package and failure cases through both hosts."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from avui.config import load_composed_app

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/config/locked"


@pytest.fixture
def garden(tmp_path: Path) -> Path:
    shutil.copytree(FIXTURE, tmp_path / "example")
    return tmp_path / "example/app.yaml"


def test_pin_rebuild_is_deterministic_and_namespaces_the_slot(garden: Path) -> None:
    command = [
        sys.executable,
        str(ROOT / "scripts/lock_packages.py"),
        str(garden),
        str(garden.parent / "flowers"),
    ]
    lock = garden.parent / "avui.lock.json"
    expected = lock.read_bytes()
    subprocess.run([*command, "--check"], check=True)
    subprocess.run(command, check=True)
    assert lock.read_bytes() == expected
    result = load_composed_app(garden)
    assert result.ok and result.document is not None
    frame = result.document.value["views"]["field/main"]["children"][0]
    assert frame["title"] == "Jardim do Sul"
    assert frame["children"][0]["id"] == "field/flower"


@pytest.mark.parametrize("native", (False, True), ids=["python", "native"])
def test_locked_package_is_checked_before_render(garden: Path, native: bool) -> None:
    binary = ROOT / "build/cpp/avui-run"
    if native and not binary.is_file():
        pytest.skip("native declarative runner was not built")
    command = [str(binary)] if native else [sys.executable, "-m", "avui"]

    def render(valid: bool = False) -> str:
        result = subprocess.run(
            [*command, "run", str(garden), "--trust", "trusted", "--render-once"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == (0 if valid else 1), result.stderr
        if not valid:
            assert "AVC-IMPORT-PACKAGE" in result.stderr
            assert "pkg:flowers@" in result.stderr
            assert "Traceback" not in result.stderr
            assert not result.stdout
        return result.stdout

    original = garden.read_text()
    assert "Flor de maio" in render(True)
    garden.write_text(original.replace('    with: {title: "Jardim do Sul"}', ""))
    assert "Jardim" in render(True)
    for old, new in (("^1.4", "^2"), ("flowers:", "other:"), ('"Jardim do Sul"', "42")):
        garden.write_text(original.replace(old, new))
        render()
    garden.write_text(original)
    entry = garden.parent / "flowers/garden.yaml"
    entry.write_text(entry.read_text() + "\n# change\n")
    render()
    lock = garden.parent / "avui.lock.json"
    data = json.loads(lock.read_bytes())
    data["packages"]["flowers"]["path"] = "../outside"
    lock.write_text(json.dumps(data))
    render()
    lock.unlink()
    render()


def _set_version(directory: Path, version: str) -> None:
    path = directory / "avui.pkg.json"
    manifest = json.loads(path.read_bytes())
    manifest["version"] = version
    path.write_text(json.dumps(manifest))


def _lock(app: Path, *candidates: str, ok: bool = True) -> str:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/lock_packages.py"), str(app), *candidates],
        cwd=app.parent,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == (0 if ok else 2), result.stderr
    assert "Traceback" not in result.stderr
    return result.stderr


def test_highest_compatible_version_and_transitive_backtracking(garden: Path) -> None:
    root = garden.parent
    latest = shutil.copytree(root / "flowers", root / "latest")
    _set_version(latest, "1.8.0")
    vendor = root / "leaves"
    vendor.mkdir()
    (vendor / "avui.pkg.json").write_text(
        json.dumps(
            {
                "schema": "avui.pkg/v1",
                "name": "leaves",
                "version": "1.2.0",
                "entry": "leaf.yaml",
            }
        )
    )
    leaf = vendor / "leaf.yaml"
    leaf.write_text("schema: avui.app/v1\n")
    lock = root / "avui.lock.json"
    _lock(garden, "flowers", "leaves", "latest")
    before = lock.read_bytes()
    selected = json.loads(before)["packages"]
    assert list(selected) == ["flowers"]
    assert selected["flowers"]["version"] == "1.8.0"
    _lock(garden, "latest", "leaves", "flowers")
    assert lock.read_bytes() == before

    for directory, version in (("latest", "^2"), ("flowers", "^1")):
        entry = root / directory / "garden.yaml"
        entry.write_text(
            entry.read_text() + f'imports: [{{from: "pkg:leaves@{version}"}}]\n'
        )
    _lock(garden, "latest", "leaves", "flowers")
    valid = lock.read_bytes()
    chosen = json.loads(valid)["packages"]
    assert chosen["flowers"]["version"] == "1.4.2"
    assert chosen["leaves"]["version"] == "1.2.0"
    assert load_composed_app(garden).ok

    # A second edge must agree with the transitive constraint on leaves.
    original = garden.read_text()
    garden.write_text(original + '  - {from: "pkg:leaves@^2", as: stems}\n')
    failure = _lock(garden, "flowers", "leaves", ok=False)
    assert "app.yaml" in failure and "leaves@^2" in failure
    assert lock.read_bytes() == valid
    garden.write_text(original)
    failure = _lock(garden, "latest", "leaves", ok=False)
    assert "garden.yaml" in failure and "leaves@^2" in failure
    assert lock.read_bytes() == valid
    leaf.write_text('schema: avui.app/v1\nimports: [{from: "pkg:flowers@^1"}]\n')
    failure = _lock(garden, "flowers", "leaves", ok=False)
    assert "AVC-IMPORT-CYCLE" in failure
    assert lock.read_bytes() == valid
