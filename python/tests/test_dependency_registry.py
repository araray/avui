"""Dependency registry, local SBOM, and registry inspection projection.

Covers the artifact foundations of AVUI-SEC-020/022 and AVUI-PLG-015/016
(ADR-0007): registry validation with structured failures, deterministic SPDX
2.3 SBOM generation, drift diagnostics against the realized dependency
declarations, and the deterministic `avui.registry-inspection/v1` projection
of `avui.registry-entry/v1` documents with dependency cross-links.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TOOL_PATH = ROOT / "scripts" / "dependency_registry.py"
REGISTRY_PATH = ROOT / "dependencies.toml"
CORPUS = ROOT / "tests" / "plugins" / "cases" / "valid"


def _load_tool() -> ModuleType:
    specification = importlib.util.spec_from_file_location(
        "_avui_dependency_registry_tool",
        TOOL_PATH,
    )
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


TOOL = _load_tool()

VALID_DEPENDENCY = """
schema = "avui.dependency-registry/v1"

[[dependency]]
name = "example-pkg"
ecosystem = "python-runtime"
purpose = "Example dependency used by focused tests."
owner = "avui-core"
versionRange = ">=1.0.0 <2.0.0"
license = "MIT"
licenseReview = { status = "approved", note = "Reviewed by the focused test." }
securityUpdate = { policy = "track-releases", note = "Track upstream releases." }
origin = { uri = "https://example.invalid/example-pkg" }
"""

VALID_ENTRY = {
    "schema": "avui.registry-entry/v1",
    "kind": "providers",
    "name": "provider:example-bridge",
    "version": "1.2.3",
    "framework": ">=1.0.0 <2.0.0",
    "capabilities": ["network.http", "data.export"],
    "origin": {
        "package": "example-pkg",
        "publisher": "Example Corp",
        "uri": "https://example.invalid/example-pkg.whl",
    },
    "configSchema": "avui:empty",
    "factoryStatus": "in-process",
    "apiStability": "provisional",
    "trustIsolation": "in-process-trusted",
    "priority": 7,
    "summary": "Example provider entry for the focused tests.",
    "status": "active",
}

ISOLATED_ENTRY = dict(VALID_ENTRY)
ISOLATED_ENTRY = {
    **VALID_ENTRY,
    "name": "provider:com.example.isolated",
    "trustIsolation": "out-of-process-isolated",
    "apiStability": "stable",
    "priority": 0,
}

UNLINKED_ENTRY = {
    **VALID_ENTRY,
    "name": "provider:orphan",
    "origin": {
        "package": "org.unknown.package",
        "publisher": "Nobody",
        "path": "/opt/orphan",
    },
    "priority": 3,
}


def _write_registry(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "dependencies.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _write_entry(tmp_path: Path, document: dict[str, Any], name: str) -> Path:
    path = tmp_path / name
    path.write_text(
        json.dumps(document, sort_keys=True) + "\n", encoding="utf-8"
    )
    return path


# --- registry validation ----------------------------------------------------


def test_repository_registry_is_valid_and_drift_free() -> None:
    registry = TOOL.load_registry(REGISTRY_PATH)
    assert len(registry.dependencies) >= 10
    assert TOOL.drift_issues(registry) == []
    ecosystems = {dependency.ecosystem for dependency in registry.dependencies}
    assert ecosystems == {
        "cpp-build",
        "cpp-test",
        "python-runtime",
        "python-dev",
    }
    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL_PATH),
            "validate",
            "--registry",
            str(REGISTRY_PATH),
        ],
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    assert f"{len(registry.dependencies)} dependencies" in completed.stdout


def test_dependency_registry_rejects_malformed_metadata(tmp_path: Path) -> None:
    cases = [
        (
            VALID_DEPENDENCY.replace(
                'licenseReview = { status = "approved", note = "Reviewed by the focused test." }',
                "",
            ),
            "members differ",
        ),
        (
            VALID_DEPENDENCY.replace('license = "MIT"', ""),
            "members differ",
        ),
        (
            VALID_DEPENDENCY.replace('versionRange = ">=1.0.0 <2.0.0"', ""),
            "members differ",
        ),
        (
            VALID_DEPENDENCY.replace('purpose = "Example dependency used by focused tests."', ""),
            "members differ",
        ),
        (
            VALID_DEPENDENCY.replace(
                'licenseReview = { status = "approved", note = "Reviewed by the focused test." }',
                'licenseReview = { status = "approved" }',
            ),
            "members differ",
        ),
        (
            VALID_DEPENDENCY.replace(
                'securityUpdate = { policy = "track-releases", note = "Track upstream releases." }',
                'securityUpdate = { policy = "wing-it", note = "x" }',
            ),
            "securityUpdate.policy",
        ),
        (
            VALID_DEPENDENCY.replace(
                'licenseReview = { status = "approved", note = "Reviewed by the focused test." }',
                'licenseReview = { status = "pending", note = "x" }',
            ),
            "licenseReview.status",
        ),
        (
            VALID_DEPENDENCY.replace('ecosystem = "python-runtime"', 'ecosystem = "ruby"'),
            "ecosystem",
        ),
        (
            VALID_DEPENDENCY.replace('versionRange = ">=1.0.0 <2.0.0"', 'versionRange = "latest and greatest"'),
            "version range",
        ),
        (
            VALID_DEPENDENCY.replace('license = "MIT"', 'license = "MIT OR OR Apache-2.0"'),
            "SPDX",
        ),
        (
            VALID_DEPENDENCY.replace(
                'origin = { uri = "https://example.invalid/example-pkg" }',
                'origin = { uri = "https://example.invalid", hash = "md5:abc" }',
            ),
            "sha256",
        ),
        ("schema = \"avui.dependency-registry/v1\"\n", "members differ"),
        (
            VALID_DEPENDENCY.replace('schema = "avui.dependency-registry/v1"', 'schema = "avui.other/v1"'),
            "schema",
        ),
        (
            VALID_DEPENDENCY
            + VALID_DEPENDENCY.replace(
                'schema = "avui.dependency-registry/v1"\n\n', ""
            ),
            "duplicate",
        ),
    ]
    for index, (text, expected) in enumerate(cases):
        directory = tmp_path / f"case{index}"
        directory.mkdir(parents=True, exist_ok=True)
        path = _write_registry(directory, text)
        try:
            TOOL.load_registry(path)
        except TOOL.DependencyRegistryError as error:
            assert expected in str(error), f"case {index}: {error}"
        else:
            raise AssertionError(f"case {index} unexpectedly validated: {expected}")


def test_dependency_registry_accepts_optional_origin(tmp_path: Path) -> None:
    without_origin = VALID_DEPENDENCY.replace(
        'origin = { uri = "https://example.invalid/example-pkg" }', ""
    )
    path = _write_registry(tmp_path, without_origin)
    registry = TOOL.load_registry(path)
    assert registry.dependencies[0].origin_uri is None


def test_drift_covers_all_ecosystems_and_both_directions(
    monkeypatch: Any, tmp_path: Path
) -> None:
    # drift_issues consumes PEP 508-extracted names (the real readers do the
    # extraction); the fakes feed pre-extracted names directly.
    monkeypatch.setattr(TOOL, "_pyproject_requirements", lambda: ("jsonschema",))
    monkeypatch.setattr(TOOL, "_cpp_find_packages", lambda: ("nlohmann_json",))

    registry_path = _write_registry(tmp_path, VALID_DEPENDENCY)
    joined = "\n".join(TOOL.drift_issues(TOOL.load_registry(registry_path)))
    # example-pkg (registry) is not declared; jsonschema (pyproject) is not
    # registered.
    assert "python runtime dependency 'jsonschema' is declared in" in joined
    assert "registry python-runtime dependency 'example-pkg' is not declared" in joined
    assert "C++ find_package dependency 'nlohmann-json' is declared in" in joined


def test_drift_covers_python_dev_extras(monkeypatch: Any) -> None:
    # The real registry's dev entries match the real pyproject dev extras;
    # dropping one from the fake declaration list must name the missing side.
    monkeypatch.setattr(
        TOOL,
        "_pyproject_dev_requirements",
        lambda: (
            "pytest",
            "ruff",
            "mypy",
            "types-jsonschema",
            "types-PyYAML",
            "hypothesis",
        ),
    )
    joined = "\n".join(TOOL.drift_issues(TOOL.load_registry(REGISTRY_PATH)))
    assert (
        "python dev dependency 'hypothesis' is declared in "
        "python/pyproject.toml [project.optional-dependencies].dev but absent "
        "from the dependency registry"
    ) in joined


def test_drift_is_quiet_when_registry_matches_declarations(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        TOOL,
        "_pyproject_requirements",
        lambda: ("jsonschema", "PyYAML", "unicodedataplus"),
    )
    monkeypatch.setattr(
        TOOL,
        "_pyproject_dev_requirements",
        lambda: (
            "pytest",
            "pytest-asyncio",
            "ruff",
            "mypy",
            "types-jsonschema",
            "types-PyYAML",
        ),
    )
    monkeypatch.setattr(
        TOOL,
        "_cpp_find_packages",
        lambda: (
            "nlohmann_json",
            "yaml-cpp",
            "Curses",
            "GTest",
            "icu",
            "pkgconfig",
            "python3",
        ),
    )
    assert TOOL.drift_issues(TOOL.load_registry(REGISTRY_PATH)) == []


# --- SBOM generation (SPDX 2.3 JSON, ADR-0007 D1) ---------------------------


def _sbom(tmp_path: Path) -> dict[str, Any]:
    registry = TOOL.load_registry(_write_registry(tmp_path, VALID_DEPENDENCY))
    document = TOOL.generate_sbom(
        registry,
        "python",
        resolver=lambda name: "1.4.1" if name == "example-pkg" else None,
    )
    assert document["spdxVersion"] == "SPDX-2.3"
    assert document["dataLicense"] == "CC0-1.0"
    return document


def test_sbom_is_deterministic_and_canonical(tmp_path: Path) -> None:
    first = TOOL.encoded(_sbom(tmp_path))
    second = TOOL.encoded(_sbom(tmp_path))
    assert first == second
    import os

    environment = dict(os.environ, PYTHONHASHSEED="12345")
    scratch = tmp_path / "seeded.py"
    scratch.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
        "import importlib.util\n"
        "spec = importlib.util.spec_from_file_location('t', "
        f"{str(TOOL_PATH)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "sys.modules[spec.name] = module\n"
        "spec.loader.exec_module(module)\n"
        f"registry = module.load_registry(Path({str(_write_registry(tmp_path, VALID_DEPENDENCY))!r}))\n"
        "print(module.encoded(module.generate_sbom(registry, 'python', "
        "resolver=lambda name: '1.4.1' if name == 'example-pkg' else None)), end='')\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [sys.executable, str(scratch)],
        capture_output=True,
        text=True,
        env=environment,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == first


def test_sbom_python_artifact_structure_and_cross_links(tmp_path: Path) -> None:
    document = _sbom(tmp_path)
    assert document["creationInfo"]["created"] == TOOL.DEFAULT_CREATED
    assert document["creationInfo"]["creators"] == [
        TOOL.CREATOR_ORGANIZATION,
        TOOL.CREATOR_TOOL,
    ]
    assert document["documentNamespace"].startswith("https://spdx.org/spdxdocs/avui/")
    packages = {package["name"]: package for package in document["packages"]}
    assert packages["example-pkg"]["versionInfo"] == "1.4.1"
    assert packages["example-pkg"]["licenseDeclared"] == "MIT"
    assert packages["example-pkg"]["supplier"] == "Organization: avui-core"
    assert "Example dependency used by focused tests." in packages["example-pkg"]["comment"]
    external = packages["example-pkg"]["externalRefs"]
    assert external[0]["referenceType"] == "purl"
    assert external[0]["referenceLocator"] == "pkg:pypi/example-pkg@1.4.1"
    dependency_refs = {
        relationship["relationshipType"]: relationship
        for relationship in document["relationships"]
        if relationship["relatedSpdxElement"] == "SPDXRef-Package-python-runtime-example-pkg"
    }
    assert dependency_refs["DEPENDS_ON"]["spdxElementId"] == "SPDXRef-Package-avui"
    described = [
        relationship
        for relationship in document["relationships"]
        if relationship["relationshipType"] == "DESCRIBES"
    ]
    assert described[0]["relatedSpdxElement"] == "SPDXRef-Package-avui"
    identifiers = [package["SPDXID"] for package in document["packages"]]
    assert identifiers == sorted(identifiers)


def test_sbom_cpp_artifact_records_no_asserted_versions(tmp_path: Path) -> None:
    registry = TOOL.load_registry(REGISTRY_PATH)
    document = TOOL.generate_sbom(
        registry, "cpp", resolver=lambda _name: None
    )
    packages = {package["name"] for package in document["packages"]}
    assert packages == {
        "avui-cpp",
        "Curses",
        "nlohmann_json",
        "yaml-cpp",
        "GTest",
        "icu",
        "pkgconfig",
        "python3",
    }
    for package in document["packages"]:
        if package["name"] != "avui-cpp":
            assert package["versionInfo"] == TOOL.SPDX_NO_ASSERTION
            assert package["licenseDeclared"] != TOOL.SPDX_NO_ASSERTION
            assert "externalRefs" not in package
    assert document["name"] == "avui-cpp-0.0.0"


def test_sbom_cli_fails_on_unresolved_versions_without_override(
    tmp_path: Path, monkeypatch: Any
) -> None:
    registry_path = _write_registry(tmp_path, VALID_DEPENDENCY)
    monkeypatch.setattr(TOOL, "_metadata_version", lambda _name: None)
    failed = TOOL.main(
        ["sbom", "--artifact", "python", "--registry", str(registry_path)]
    )
    assert failed == 2
    allowed = TOOL.main(
        [
            "sbom",
            "--artifact",
            "python",
            "--registry",
            str(registry_path),
            "--allow-unresolved",
            "--output",
            str(tmp_path / "sbom.json"),
        ]
    )
    assert allowed == 0
    document = json.loads((tmp_path / "sbom.json").read_text(encoding="utf-8"))
    unresolved = [
        package
        for package in document["packages"]
        if package["name"] == "example-pkg"
    ]
    assert unresolved[0]["versionInfo"] == TOOL.SPDX_NO_ASSERTION


def test_sbom_rejects_unknown_artifact_and_bad_timestamp(tmp_path: Path) -> None:
    registry = TOOL.load_registry(_write_registry(tmp_path, VALID_DEPENDENCY))
    for artifact in ("go", "rust", ""):
        try:
            TOOL.generate_sbom(registry, artifact)
        except TOOL.DependencyRegistryError as error:
            assert "artifact" in str(error)
        else:
            raise AssertionError(f"artifact {artifact!r} unexpectedly accepted")
    try:
        TOOL.generate_sbom(registry, "python", created="2026-09-06 noon")
    except TOOL.DependencyRegistryError as error:
        assert "created" in str(error)
    else:
        raise AssertionError("non-UTC timestamp unexpectedly accepted")


# --- registry inspection projection (AVUI-PLG-015) --------------------------


def test_inspection_projection_is_deterministic_and_cross_linked(
    tmp_path: Path,
) -> None:
    registry_path = _write_registry(tmp_path, VALID_DEPENDENCY)
    entries_dir = tmp_path / "entries"
    entries_dir.mkdir()
    _write_entry(entries_dir, UNLINKED_ENTRY, "orphan.json")
    _write_entry(entries_dir, ISOLATED_ENTRY, "isolated.json")
    _write_entry(entries_dir, VALID_ENTRY, "bridge.json")
    registry = TOOL.load_registry(registry_path)
    documents = TOOL.load_entry_documents((entries_dir,), )
    projection = TOOL.project_entries(documents, registry)
    first = TOOL.encoded(projection)
    second = TOOL.encoded(
        TOOL.project_entries(
            TOOL.load_entry_documents((entries_dir,)), registry
        )
    )
    assert first == second
    assert projection["$schema"] == "avui.registry-inspection/v1"
    names = [entry["name"] for entry in projection["entries"]]
    # Listing order is the frozen priority-then-name rule.
    assert names == [
        "provider:com.example.isolated",
        "provider:orphan",
        "provider:example-bridge",
    ]
    bridge = projection["entries"][2]
    assert bridge["capabilities"] == sorted(bridge["capabilities"])
    assert bridge["dependencyLink"] == {
        "dependency": "example-pkg",
        "ecosystem": "python-runtime",
        "license": "MIT",
        "sbomRef": "SPDXRef-Package-python-runtime-example-pkg",
        "versionRange": ">=1.0.0 <2.0.0",
    }
    isolated = projection["entries"][0]
    assert isolated["registrationNote"] == TOOL.OUT_OF_PROCESS_NOTE
    # An out-of-process claim is still a listed, cross-linked metadata entry;
    # only registration is refused (ADR-0006 D1).
    assert isolated["dependencyLink"] is not None
    orphan = projection["entries"][1]
    assert orphan["dependencyLink"] is None
    assert isolated["registrationNote"] != ""
    summary = projection["summary"]
    assert summary["entries"] == 3
    assert summary["unlinkedOriginPackages"] == ["org.unknown.package"]
    assert summary["byKind"] == {"providers": 3}
    assert summary["byTrustIsolation"] == {
        "in-process-trusted": 2,
        "out-of-process-isolated": 1,
    }


def test_inspection_lists_corpus_without_ambient_execution(tmp_path: Path) -> None:
    registry = TOOL.load_registry(REGISTRY_PATH)
    documents = TOOL.load_entry_documents((CORPUS,))
    projection = TOOL.project_entries(documents, registry)
    assert projection["summary"]["entries"] == 14
    assert set(projection["summary"]["byKind"]) == {
        "widgets",
        "providers",
        "commands",
        "transforms",
        "themes",
        "backends",
        "serializers",
        "config-extensions",
        "dev-tools",
    }
    isolated = [
        entry
        for entry in projection["entries"]
        if entry["trustIsolation"] == "out-of-process-isolated"
    ]
    assert len(isolated) == 1
    assert TOOL.OUT_OF_PROCESS_NOTE in isolated[0]["registrationNote"]
    artifact = TOOL.encoded(projection)
    path = tmp_path / "inspection.json"
    path.write_text(artifact, encoding="utf-8")
    assert artifact.endswith("\n")
    assert json.loads(artifact)["$schema"] == "avui.registry-inspection/v1"


def test_inspection_rejects_malformed_entries(tmp_path: Path) -> None:
    malformed = {**VALID_ENTRY, "kind": "parsers"}
    path = _write_entry(tmp_path, malformed, "malformed.json")
    try:
        TOOL.load_entry_documents((path,))
    except TOOL.DependencyRegistryError as error:
        assert "malformed.json" in str(error)
    else:
        raise AssertionError("malformed entry unexpectedly accepted")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    try:
        TOOL.load_entry_documents((broken,))
    except TOOL.DependencyRegistryError as error:
        assert "broken.json" in str(error)
    else:
        raise AssertionError("non-JSON document unexpectedly accepted")
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    try:
        TOOL.load_entry_documents((empty_dir,))
    except TOOL.DependencyRegistryError as error:
        assert "no registry-entry documents" in str(error)
    else:
        raise AssertionError("empty input unexpectedly accepted")


def test_inspection_cli_writes_canonical_artifact(tmp_path: Path) -> None:
    output = tmp_path / "inspection.json"
    completed = TOOL.main(
        [
            "inspect",
            str(CORPUS),
            "--no-dependencies",
            "--output",
            str(output),
        ]
    )
    assert completed == 0
    first = output.read_text(encoding="utf-8")
    assert TOOL.main(
        [
            "inspect",
            str(CORPUS),
            "--no-dependencies",
            "--output",
            str(output),
        ]
    ) == 0
    assert output.read_text(encoding="utf-8") == first
    document = json.loads(first)
    assert document["generated_by"] == TOOL.GENERATOR
    for entry in document["entries"]:
        assert "dependencyLink" in entry
