#!/usr/bin/env python3
"""AVUI dependency registry, local SBOM, and registry inspection projection.

Implements the artifact foundations of AVUI-SEC-020/022 and AVUI-PLG-015/016
(format and layout selected by docs/decisions/ADR-0007-sbom-and-dependency-
metadata-format.md):

- ``validate`` — audit the dependency registry (``dependencies.toml``, schema
  ``avui.dependency-registry/v1``): closed field set, uniqueness, version-range
  and SPDX license-expression grammar, license-review/security-update records,
  plus drift diagnostics against the realized dependency declarations
  (``python/pyproject.toml`` runtime dependencies and dev extras, and
  ``cpp/CMakeLists.txt`` ``find_package`` names).
- ``sbom`` — emit the deterministic local SPDX 2.3 JSON SBOM for the Python
  distribution or the C++ source package (AVUI-SEC-020 / AVUI-PLG-016).
  Determinism rules are frozen by ADR-0007 D1: fixed creators, fixed default
  ``created`` timestamp, deterministic document namespace, sorted packages and
  relationships, injectable version resolution (absent versions fail rather
  than being silently asserted; ``--allow-unresolved`` records NOASSERTION).
- ``inspect`` — project ``avui.registry-entry/v1`` documents (the shared
  nine-kind registry contract) onto the deterministic inspection surface of
  AVUI-PLG-015: origin/version/trust/capability per entry, ordered by the
  frozen ``priority``-then-``name`` listing rule, with ``dependencyLink``
  cross-references into the dependency registry and SBOM identifiers.
  ``out-of-process-isolated`` entries are listed with an explicit note that a
  conformant 1.0 build refuses to register them (ADR-0006 D1); they are never
  advertised as loadable.

The tool is an artifact generator: it never publishes anything, never imports
plugins, starts providers, or touches a terminal.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
import tomllib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jsonschema.protocols import Validator

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "dependencies.toml"
PYPROJECT_PATH = ROOT / "python" / "pyproject.toml"
CPP_CMAKE_PATH = ROOT / "cpp" / "CMakeLists.txt"
REGISTRY_ENTRY_SCHEMA_PATH = ROOT / "schemas" / "avui.registry-entry.v1.schema.json"

REGISTRY_SCHEMA = "avui.dependency-registry/v1"
INSPECTION_SCHEMA = "avui.registry-inspection/v1"
GENERATOR = "scripts/dependency_registry.py"

SPDX_VERSION = "SPDX-2.3"
SPDX_DATA_LICENSE = "CC0-1.0"
SPDX_NO_ASSERTION = "NOASSERTION"
DEFAULT_CREATED = "1970-01-01T00:00:00Z"
CREATOR_ORGANIZATION = "Organization: AVUI project"
CREATOR_TOOL = "Tool: avui-dependency-registry-1"

ECOSYSTEMS = frozenset({"cpp-build", "cpp-test", "python-runtime", "python-dev"})
ARTIFACT_ECOSYSTEMS = {
    "python": ("python-runtime",),
    "cpp": ("cpp-build", "cpp-test"),
}
ARTIFACT_PRIMARY = {"python": "avui", "cpp": "avui-cpp"}
LICENSE_REVIEW_STATUSES = frozenset({"approved", "approved-with-notes"})
SECURITY_POLICIES = frozenset({"track-releases", "pinned-review", "vendored-frozen"})

# Frozen `framework` range grammar of avui.registry-entry/v1 (spec file 13,
# section 14.3.1) — reused verbatim so dependency ranges cannot drift from the
# registry-entry contract they are audited against.
FRAMEWORK_RANGE_PATTERN = re.compile(
    r"^(?:\^|~|>=|<=|>|<|=)?(?:0|[1-9][0-9]*|\*|x|X)"
    r"(?:\.(?:0|[1-9][0-9]*|\*|x|X))?"
    r"(?:\.(?:0|[1-9][0-9]*|\*|x|X))?"
    r"(?:-[0-9A-Za-z.-]+)?"
    r"(?: +(?:\^|~|>=|<=|>|<|=)?(?:0|[1-9][0-9]*|\*|x|X)"
    r"(?:\.(?:0|[1-9][0-9]*|\*|x|X))?"
    r"(?:\.(?:0|[1-9][0-9]*|\*|x|X))?"
    r"(?:-[0-9A-Za-z.-]+)?)*"
    r"(?: *\|\| *(?:\^|~|>=|<=|>|<|=)?(?:0|[1-9][0-9]*|\*|x|X)"
    r"(?:\.(?:0|[1-9][0-9]*|\*|x|X))?"
    r"(?:\.(?:0|[1-9][0-9]*|\*|x|X))?"
    r"(?:-[0-9A-Za-z.-]+)?)*$"
)
SPDX_TOKEN_PATTERN = re.compile(
    r"\s*(\(|\)|AND\b|OR\b|WITH\b|[A-Za-z0-9][A-Za-z0-9.+-]*)"
)
HASH_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
CREATED_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
CPP_PROJECT_PATTERN = re.compile(
    r"^project\(avui-cpp\s+VERSION\s+(\d+\.\d+\.\d+)", re.MULTILINE
)
FIND_PACKAGE_PATTERN = re.compile(r"find_package\(([A-Za-z_][\w-]*)\b")
PEP508_NAME_PATTERN = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

DEPENDENCY_FIELDS = frozenset(
    {
        "name",
        "ecosystem",
        "purpose",
        "owner",
        "versionRange",
        "license",
        "licenseReview",
        "securityUpdate",
        "origin",
    }
)
REVIEW_FIELDS = frozenset({"status", "note"})
SECURITY_FIELDS = frozenset({"policy", "note"})
ORIGIN_FIELDS = frozenset({"uri", "hash"})

Json = dict[str, Any]


class DependencyRegistryError(ValueError):
    """The registry, its drift sources, or an entry document is invalid."""


@dataclass(frozen=True, slots=True)
class Dependency:
    name: str
    ecosystem: str
    purpose: str
    owner: str
    version_range: str
    license: str
    review_status: str
    review_note: str
    security_policy: str
    security_note: str
    origin_uri: str | None = None
    origin_hash: str | None = None

    @property
    def sbom_ref(self) -> str:
        return f"SPDXRef-Package-{self.ecosystem}-{self.name}"


@dataclass(frozen=True, slots=True)
class Registry:
    dependencies: tuple[Dependency, ...]

    def by_ecosystems(self, ecosystems: tuple[str, ...]) -> tuple[Dependency, ...]:
        return tuple(
            dependency
            for dependency in self.dependencies
            if dependency.ecosystem in ecosystems
        )

    def by_package(self, package: str) -> Dependency | None:
        for dependency in self.dependencies:
            if _normalized(dependency.name) == _normalized(package):
                return dependency
        return None


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _text(value: object, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise DependencyRegistryError(
            f"{label} must be non-empty text of at most {limit} characters"
        )
    return value


def _mapping(value: object, label: str) -> Json:
    if not isinstance(value, dict) or any(
        not isinstance(key, str) for key in value
    ):
        raise DependencyRegistryError(f"{label} must be a string-keyed table")
    return value


def _closed_members(item: Json, allowed: frozenset[str], label: str) -> None:
    unknown = set(item) - allowed
    missing = allowed - set(item)
    if unknown or missing:
        raise DependencyRegistryError(
            f"{label} members differ: missing={sorted(missing)!r}, "
            f"unknown={sorted(unknown)!r}"
        )


def _range(value: object, label: str) -> str:
    text = _text(value, label, 256)
    if FRAMEWORK_RANGE_PATTERN.fullmatch(text) is None:
        raise DependencyRegistryError(
            f"{label} is not a valid framework version range: {text!r}"
        )
    return text


def _spdx_tokens(text: str) -> tuple[str, ...]:
    tokens: list[str] = []
    position = 0
    while position < len(text):
        match = SPDX_TOKEN_PATTERN.match(text, position)
        if match is None:
            return ()
        tokens.append(match.group(1))
        position = match.end()
    trailing = text[position:]
    if trailing.strip():
        return ()
    return tuple(tokens)


def _is_spdx_expression(text: str) -> bool:
    tokens = _spdx_tokens(text)
    if not tokens:
        return False
    index = 0

    def atom() -> bool:
        nonlocal index
        if index < len(tokens) and tokens[index] == "(":
            index += 1
            if not expression():
                return False
            if index < len(tokens) and tokens[index] == ")":
                index += 1
                return True
            return False
        if index < len(tokens) and tokens[index] not in {"(", ")", "AND", "OR", "WITH"}:
            index += 1
            if index < len(tokens) and tokens[index] == "WITH":
                index += 1
                if index < len(tokens) and tokens[index] not in {
                    "(",
                    ")",
                    "AND",
                    "OR",
                    "WITH",
                }:
                    index += 1
                    return True
                return False
            return True
        return False

    def and_set() -> bool:
        nonlocal index
        if not atom():
            return False
        while index < len(tokens) and tokens[index] == "AND":
            index += 1
            if not atom():
                return False
        return True

    def expression() -> bool:
        nonlocal index
        if not and_set():
            return False
        while index < len(tokens) and tokens[index] == "OR":
            index += 1
            if not and_set():
                return False
        return True

    return expression() and index == len(tokens)


def _spdx_license(value: object, label: str) -> str:
    text = _text(value, label, 256)
    if not _is_spdx_expression(text):
        raise DependencyRegistryError(
            f"{label} is not a valid SPDX license expression: {text!r}"
        )
    return text


def load_registry(path: Path = REGISTRY_PATH) -> Registry:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise DependencyRegistryError(
            f"cannot read dependency registry {path}: {error}"
        ) from error
    document = _mapping(raw, "dependency registry")
    _closed_members(document, frozenset({"schema", "dependency"}), "registry")
    if document["schema"] != REGISTRY_SCHEMA:
        raise DependencyRegistryError(
            f"unsupported dependency registry schema {document['schema']!r}"
        )
    entries = document["dependency"]
    if not isinstance(entries, list) or not entries:
        raise DependencyRegistryError("dependency must be a non-empty array")
    dependencies: list[Dependency] = []
    seen: set[tuple[str, str]] = set()
    for index, value in enumerate(entries):
        item = _mapping(value, f"dependency[{index}]")
        unknown = set(item) - DEPENDENCY_FIELDS
        required = DEPENDENCY_FIELDS - {"origin"} - set(item)
        if unknown or required:
            raise DependencyRegistryError(
                f"dependency[{index}] members differ: "
                f"missing={sorted(required)!r}, unknown={sorted(unknown)!r}"
            )
        name = _text(item["name"], f"dependency[{index}].name", 256)
        ecosystem = _text(item["ecosystem"], f"dependency[{index}].ecosystem", 64)
        if ecosystem not in ECOSYSTEMS:
            raise DependencyRegistryError(
                f"dependency[{index}].ecosystem must be one of {sorted(ECOSYSTEMS)!r}"
            )
        key = (ecosystem, _normalized(name))
        if key in seen:
            raise DependencyRegistryError(
                f"duplicate dependency {name!r} in ecosystem {ecosystem!r}"
            )
        seen.add(key)
        review = _mapping(item["licenseReview"], f"dependency[{index}].licenseReview")
        _closed_members(review, REVIEW_FIELDS, f"dependency[{index}].licenseReview")
        status = _text(
            review["status"], f"dependency[{index}].licenseReview.status", 64
        )
        if status not in LICENSE_REVIEW_STATUSES:
            raise DependencyRegistryError(
                f"dependency[{index}].licenseReview.status must be one of "
                f"{sorted(LICENSE_REVIEW_STATUSES)!r}"
            )
        security = _mapping(item["securityUpdate"], f"dependency[{index}].securityUpdate")
        _closed_members(security, SECURITY_FIELDS, f"dependency[{index}].securityUpdate")
        policy = _text(
            security["policy"], f"dependency[{index}].securityUpdate.policy", 64
        )
        if policy not in SECURITY_POLICIES:
            raise DependencyRegistryError(
                f"dependency[{index}].securityUpdate.policy must be one of "
                f"{sorted(SECURITY_POLICIES)!r}"
            )
        origin: Json | None = None
        origin_uri: str | None = None
        origin_hash: str | None = None
        if item.get("origin") is not None:
            origin = _mapping(item["origin"], f"dependency[{index}].origin")
            unknown = set(origin) - ORIGIN_FIELDS
            if unknown:
                raise DependencyRegistryError(
                    f"dependency[{index}].origin has unknown members: "
                    f"{sorted(unknown)!r}"
                )
            if "uri" not in origin:
                raise DependencyRegistryError(
                    f"dependency[{index}].origin.uri is required when origin is present"
                )
            origin_uri = _text(origin["uri"], f"dependency[{index}].origin.uri", 2048)
            if "hash" in origin:
                origin_hash = _text(origin["hash"], f"dependency[{index}].origin.hash", 71)
                if HASH_PATTERN.fullmatch(origin_hash) is None:
                    raise DependencyRegistryError(
                        f"dependency[{index}].origin.hash must be sha256:<64 hex>"
                    )
        dependencies.append(
            Dependency(
                name=name,
                ecosystem=ecosystem,
                purpose=_text(item["purpose"], f"dependency[{index}].purpose", 512),
                owner=_text(item["owner"], f"dependency[{index}].owner", 128),
                version_range=_range(
                    item["versionRange"], f"dependency[{index}].versionRange"
                ),
                license=_spdx_license(item["license"], f"dependency[{index}].license"),
                review_status=status,
                review_note=_text(
                    review["note"], f"dependency[{index}].licenseReview.note", 512
                ),
                security_policy=policy,
                security_note=_text(
                    security["note"], f"dependency[{index}].securityUpdate.note", 512
                ),
                origin_uri=origin_uri,
                origin_hash=origin_hash,
            )
        )
    return Registry(tuple(dependencies))


# --- drift: realized dependency declarations -------------------------------


def _pyproject_requirements(path: Path = PYPROJECT_PATH) -> tuple[str, ...]:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise DependencyRegistryError(
            f"cannot read python project metadata {path}: {error}"
        ) from error
    project = _mapping(raw.get("project"), "pyproject project table")
    requirements = project.get("dependencies")
    if not isinstance(requirements, list):
        raise DependencyRegistryError("pyproject project.dependencies must be an array")
    names: list[str] = []
    for requirement in requirements:
        if not isinstance(requirement, str):
            raise DependencyRegistryError(
                "pyproject project.dependencies entries must be strings"
            )
        match = PEP508_NAME_PATTERN.match(requirement)
        if match is None:
            raise DependencyRegistryError(
                f"pyproject requirement is not PEP 508: {requirement!r}"
            )
        names.append(match.group(1))
    return tuple(names)


def _pyproject_dev_requirements(path: Path = PYPROJECT_PATH) -> tuple[str, ...]:
    """Dev-extra requirement names from ``project.optional-dependencies.dev``."""

    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise DependencyRegistryError(
            f"cannot read python project metadata {path}: {error}"
        ) from error
    project = _mapping(raw.get("project"), "pyproject project table")
    extras = _mapping(
        project.get("optional-dependencies"),
        "pyproject project.optional-dependencies table",
    )
    requirements = extras.get("dev")
    if requirements is None:
        return ()
    if not isinstance(requirements, list):
        raise DependencyRegistryError(
            "pyproject project.optional-dependencies.dev must be an array"
        )
    names: list[str] = []
    for requirement in requirements:
        if not isinstance(requirement, str):
            raise DependencyRegistryError(
                "pyproject dev extra entries must be strings"
            )
        match = PEP508_NAME_PATTERN.match(requirement)
        if match is None:
            raise DependencyRegistryError(
                f"pyproject requirement is not PEP 508: {requirement!r}"
            )
        names.append(match.group(1))
    return tuple(names)


def _cpp_find_packages(path: Path = CPP_CMAKE_PATH) -> tuple[str, ...]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise DependencyRegistryError(
            f"cannot read C++ project file {path}: {error}"
        ) from error
    return tuple(FIND_PACKAGE_PATTERN.findall(text))


def drift_issues(registry: Registry) -> list[str]:
    issues: list[str] = []
    runtime = {
        _normalized(dependency.name)
        for dependency in registry.by_ecosystems(("python-runtime",))
    }
    declared = {_normalized(name) for name in _pyproject_requirements()}
    for missing in sorted(declared - runtime):
        issues.append(
            f"python runtime dependency {missing!r} is declared in "
            "python/pyproject.toml but absent from the dependency registry"
        )
    for extra in sorted(runtime - declared):
        issues.append(
            f"registry python-runtime dependency {extra!r} is not declared in "
            "python/pyproject.toml"
        )
    dev = {
        _normalized(dependency.name)
        for dependency in registry.by_ecosystems(("python-dev",))
    }
    dev_declared = {_normalized(name) for name in _pyproject_dev_requirements()}
    for missing in sorted(dev_declared - dev):
        issues.append(
            f"python dev dependency {missing!r} is declared in "
            "python/pyproject.toml [project.optional-dependencies].dev but "
            "absent from the dependency registry"
        )
    for extra in sorted(dev - dev_declared):
        issues.append(
            f"registry python-dev dependency {extra!r} is not declared in "
            "python/pyproject.toml [project.optional-dependencies].dev"
        )
    cpp_registered = {
        _normalized(dependency.name)
        for dependency in registry.by_ecosystems(("cpp-build", "cpp-test"))
    }
    cpp_declared = {_normalized(name) for name in _cpp_find_packages()}
    for missing in sorted(cpp_declared - cpp_registered):
        issues.append(
            f"C++ find_package dependency {missing!r} is declared in "
            "cpp/CMakeLists.txt but absent from the dependency registry"
        )
    for extra in sorted(cpp_registered - cpp_declared):
        issues.append(
            f"registry C++ dependency {extra!r} is not find_package'd in "
            "cpp/CMakeLists.txt"
        )
    return issues


# --- SBOM generation (SPDX 2.3 JSON, ADR-0007 D1) ---------------------------


def _python_distribution_version(path: Path = PYPROJECT_PATH) -> str:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise DependencyRegistryError(
            f"cannot read python project version {path}: {error}"
        ) from error
    project = _mapping(raw.get("project"), "pyproject project table")
    version = project.get("version")
    if not isinstance(version, str) or not version:
        raise DependencyRegistryError("pyproject project.version must be text")
    return version


def _cpp_distribution_version(path: Path = CPP_CMAKE_PATH) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise DependencyRegistryError(
            f"cannot read C++ project version {path}: {error}"
        ) from error
    match = CPP_PROJECT_PATTERN.search(text)
    if match is None:
        raise DependencyRegistryError(
            "cpp/CMakeLists.txt has no project(avui-cpp VERSION x.y.z) declaration"
        )
    return match.group(1)


def _metadata_version(name: str) -> str | None:
    from importlib import metadata

    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _package(
    spdx_id: str,
    name: str,
    version: str,
    supplier: str,
    license_text: str,
    comment: str,
    purl: str | None,
) -> Json:
    package: Json = {
        "SPDXID": spdx_id,
        "comment": comment,
        "copyrightText": SPDX_NO_ASSERTION,
        "downloadLocation": SPDX_NO_ASSERTION,
        "filesAnalyzed": False,
        "licenseConcluded": license_text,
        "licenseDeclared": license_text,
        "name": name,
        "supplier": supplier,
        "versionInfo": version,
    }
    if purl is not None:
        package["externalRefs"] = [
            {
                "referenceCategory": "PACKAGE-MANAGER",
                "referenceLocator": purl,
                "referenceType": "purl",
            }
        ]
    return package


def generate_sbom(
    registry: Registry,
    artifact: str,
    created: str = DEFAULT_CREATED,
    resolver: Any = _metadata_version,
) -> Json:
    """Emit the SPDX 2.3 JSON document for one AVUI artifact.

    ``resolver(name) -> str | None`` resolves the realized version of a
    dependency; ``None`` means unresolved (NOASSERTION, or a failure unless
    ``allow_unresolved`` generation is requested by the caller). The default
    resolver reads installed distribution metadata for Python ecosystem names
    and resolves nothing for C++ build/test ecosystems.
    """

    if artifact not in ARTIFACT_ECOSYSTEMS:
        raise DependencyRegistryError(
            f"artifact must be one of {sorted(ARTIFACT_ECOSYSTEMS)!r}"
        )
    if CREATED_PATTERN.fullmatch(created) is None:
        raise DependencyRegistryError(
            f"created must be an ISO-8601 UTC timestamp: {created!r}"
        )
    primary = ARTIFACT_PRIMARY[artifact]
    version = (
        _python_distribution_version()
        if artifact == "python"
        else _cpp_distribution_version()
    )
    packages: list[Json] = [
        _package(
            f"SPDXRef-Package-{primary}",
            primary,
            version,
            CREATOR_ORGANIZATION,
            SPDX_NO_ASSERTION,
            f"AVUI {'Python distribution' if artifact == 'python' else 'C++ source package'} "
            "(artifact version 0.0.0 until release qualification, ADR-0005).",
            None,
        )
    ]
    relationships: list[Json] = [
        {
            "relatedSpdxElement": f"SPDXRef-Package-{primary}",
            "relationshipType": "DESCRIBES",
            "spdxElementId": "SPDXRef-DOCUMENT",
        }
    ]
    dependencies = registry.by_ecosystems(ARTIFACT_ECOSYSTEMS[artifact])
    for dependency in sorted(dependencies, key=lambda item: item.sbom_ref):
        resolved = resolver(dependency.name)
        if resolved is None:
            resolved = SPDX_NO_ASSERTION
        purl = None
        if (
            dependency.ecosystem == "python-runtime"
            and resolved != SPDX_NO_ASSERTION
        ):
            purl = f"pkg:pypi/{_normalized(dependency.name)}@{resolved}"
        packages.append(
            _package(
                dependency.sbom_ref,
                dependency.name,
                resolved,
                f"Organization: {dependency.owner}",
                dependency.license,
                (
                    f"{dependency.purpose} Supported range: {dependency.version_range}. "
                    f"Security updates: {dependency.security_policy} — "
                    f"{dependency.security_note} Registry: dependencies.toml#"
                    f"{_normalized(dependency.name)} ({dependency.ecosystem})."
                ),
                purl,
            )
        )
        relationships.append(
            {
                "relatedSpdxElement": dependency.sbom_ref,
                "relationshipType": "DEPENDS_ON",
                "spdxElementId": f"SPDXRef-Package-{primary}",
            }
        )
    document: Json = {
        "SPDXID": "SPDXRef-DOCUMENT",
        "creationInfo": {
            "created": created,
            "creators": [CREATOR_ORGANIZATION, CREATOR_TOOL],
        },
        "dataLicense": SPDX_DATA_LICENSE,
        "documentNamespace": f"https://spdx.org/spdxdocs/{primary}/{version}",
        "name": f"{primary}-{version}",
        "packages": sorted(packages, key=lambda package: package["SPDXID"]),
        "relationships": sorted(
            relationships,
            key=lambda relationship: (
                relationship["spdxElementId"],
                relationship["relationshipType"],
                relationship["relatedSpdxElement"],
            ),
        ),
        "spdxVersion": SPDX_VERSION,
    }
    return document


# --- registry inspection projection (AVUI-PLG-015) --------------------------


def _validator(schema_path: Path) -> Validator:
    try:
        from jsonschema import Draft202012Validator
    except ImportError as error:  # pragma: no cover - environment guard
        raise DependencyRegistryError(
            "registry inspection requires jsonschema (a registered "
            "python-runtime dependency); install the project environment"
        ) from error
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise DependencyRegistryError(
            f"cannot read registry-entry schema {schema_path}: {error}"
        ) from error
    return Draft202012Validator(schema)


def _iter_entry_files(paths: tuple[Path, ...]) -> tuple[Path, ...]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("*.json")))
        else:
            files.append(path)
    if not files:
        raise DependencyRegistryError("no registry-entry documents were provided")
    return tuple(files)


def load_entry_documents(
    paths: tuple[Path, ...],
    schema_path: Path = REGISTRY_ENTRY_SCHEMA_PATH,
) -> tuple[tuple[Path, Json], ...]:
    validator = _validator(schema_path)
    loaded: list[tuple[Path, Json]] = []
    for path in _iter_entry_files(paths):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise DependencyRegistryError(
                f"cannot read registry entry {path}: {error}"
            ) from error
        errors = sorted(validator.iter_errors(document), key=lambda error: error.path)
        if errors:
            first = errors[0]
            location = "/".join(str(part) for part in first.path) or "<root>"
            raise DependencyRegistryError(
                f"registry entry {path} is invalid at {location}: "
                f"{first.message.splitlines()[0]}"
            )
        loaded.append((path, document))
    return tuple(loaded)


OUT_OF_PROCESS_NOTE = (
    "qualification claim only: a conformant 1.0 build refuses to register "
    "this entry (ADR-0006 D1); listed for inspection, never loadable"
)


def project_entries(
    documents: tuple[tuple[Path, Json], ...],
    registry: Registry | None,
) -> Json:
    entries: list[Json] = []
    kind_counts: dict[str, int] = {}
    trust_counts: dict[str, int] = {}
    unlinked: set[str] = set()
    for _path, document in documents:
        projected: Json = {
            "apiStability": document["apiStability"],
            "capabilities": sorted(document["capabilities"]),
            "configSchema": document["configSchema"],
            "factoryStatus": document["factoryStatus"],
            "framework": document["framework"],
            "kind": document["kind"],
            "name": document["name"],
            "origin": {
                key: document["origin"][key] for key in sorted(document["origin"])
            },
            "priority": document["priority"],
            "schema": document["schema"],
            "status": document["status"],
            "summary": document["summary"],
            "trustIsolation": document["trustIsolation"],
            "version": document["version"],
        }
        if "deprecation" in document:
            projected["deprecation"] = {
                key: document["deprecation"][key]
                for key in sorted(document["deprecation"])
            }
        if document["trustIsolation"] == "out-of-process-isolated":
            projected["registrationNote"] = OUT_OF_PROCESS_NOTE
        dependency_link: Json | None = None
        package = document["origin"].get("package")
        if isinstance(package, str) and registry is not None:
            dependency = registry.by_package(package)
            if dependency is None:
                unlinked.add(package)
            else:
                dependency_link = {
                    "dependency": dependency.name,
                    "ecosystem": dependency.ecosystem,
                    "license": dependency.license,
                    "sbomRef": dependency.sbom_ref,
                    "versionRange": dependency.version_range,
                }
        projected["dependencyLink"] = dependency_link
        kind_counts[document["kind"]] = kind_counts.get(document["kind"], 0) + 1
        trust = document["trustIsolation"]
        trust_counts[trust] = trust_counts.get(trust, 0) + 1
        entries.append(projected)
    entries.sort(key=lambda entry: (entry["priority"], entry["name"]))
    return {
        "$schema": INSPECTION_SCHEMA,
        "entries": entries,
        "generated_by": GENERATOR,
        "summary": {
            "byKind": {kind: kind_counts[kind] for kind in sorted(kind_counts)},
            "byTrustIsolation": {
                trust: trust_counts[trust] for trust in sorted(trust_counts)
            },
            "entries": len(entries),
            "unlinkedOriginPackages": sorted(unlinked),
        },
    }


# --- canonical encoding and CLI ---------------------------------------------


def encoded(document: Json) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _write(path: Path | None, text: str) -> None:
    if path is None:
        sys.stdout.write(text)
        return
    path.write_text(text, encoding="utf-8")


def main(argv: tuple[str, ...] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate = subparsers.add_parser(
        "validate", help="audit the dependency registry and its drift"
    )
    validate.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    validate.add_argument("--no-drift", action="store_true")

    sbom = subparsers.add_parser("sbom", help="generate the deterministic SPDX SBOM")
    sbom.add_argument("--artifact", choices=sorted(ARTIFACT_ECOSYSTEMS), required=True)
    sbom.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    sbom.add_argument("--created", default=DEFAULT_CREATED)
    sbom.add_argument("--allow-unresolved", action="store_true")
    sbom.add_argument("--output", type=Path, default=None)

    inspect = subparsers.add_parser(
        "inspect", help="project registry-entry documents for inspection output"
    )
    inspect.add_argument("entries", type=Path, nargs="+")
    inspect.add_argument("--schema", type=Path, default=REGISTRY_ENTRY_SCHEMA_PATH)
    inspect.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    inspect.add_argument("--no-dependencies", action="store_true")
    inspect.add_argument("--output", type=Path, default=None)

    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            registry = load_registry(args.registry)
            issues = [] if args.no_drift else drift_issues(registry)
            for issue in issues:
                print(f"dependency drift: {issue}", file=sys.stderr)
            if issues:
                return 2
            print(
                f"dependency registry valid: {len(registry.dependencies)} "
                "dependencies"
            )
            return 0
        if args.command == "sbom":
            registry = load_registry(args.registry)
            document = generate_sbom(registry, args.artifact, args.created)
            artifact_ecosystems = ARTIFACT_ECOSYSTEMS[args.artifact]
            if not args.allow_unresolved:
                unresolved = [
                    dependency.name
                    for dependency in registry.by_ecosystems(artifact_ecosystems)
                    if _metadata_version(dependency.name) is None
                    and dependency.ecosystem == "python-runtime"
                ]
                if unresolved:
                    raise DependencyRegistryError(
                        "unresolved dependency versions (use --allow-unresolved "
                        f"to record NOASSERTION): {sorted(unresolved)!r}"
                    )
            _write(args.output, encoded(document))
            return 0
        inspection_registry: Registry | None = (
            None if args.no_dependencies else load_registry(args.registry)
        )
        documents = load_entry_documents(tuple(args.entries), args.schema)
        _write(
            args.output,
            encoded(project_entries(documents, inspection_registry)),
        )
        return 0
    except DependencyRegistryError as error:
        print(f"invalid dependency registry artifact: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
