"""Deterministic classified C++ public-surface manifest (AVUI-API-003/004,
AVUI-PLG-022; ADR-0007 D4).

Covers the committed `cpp/api_surface.json` artifact (drift, install-set
coverage, hidden/internal exclusion, classification parity with the policy)
and the fail-closed scanner behaviors against synthetic fixture trees
(missing classification, unclassified statements, curated namespace roots,
internal detail namespaces, reachability violations, unused overrides).
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
GENERATOR_PATH = ROOT / "scripts" / "generate_cpp_api_surface.py"
MANIFEST_PATH = ROOT / "cpp" / "api_surface.json"
POLICY_PATH = ROOT / "cpp" / "api_surface_policy.toml"


def _load_generator() -> ModuleType:
    specification = importlib.util.spec_from_file_location(
        "_avui_cpp_api_surface_generator",
        GENERATOR_PATH,
    )
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


GENERATOR = _load_generator()
POLICY = GENERATOR.load_policy(POLICY_PATH)


def _manifest() -> dict[str, Any]:
    value = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


# --- committed artifact -----------------------------------------------------


def test_manifest_has_no_drift_and_is_deterministic() -> None:
    completed = subprocess.run(
        [sys.executable, str(GENERATOR_PATH), "--check"],
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    stdout = subprocess.run(
        [sys.executable, str(GENERATOR_PATH), "--stdout"],
        capture_output=True,
        text=True,
    )
    assert stdout.returncode == 0, stdout.stderr
    environment = dict(os.environ, PYTHONHASHSEED="31337")
    seeded = subprocess.run(
        [sys.executable, str(GENERATOR_PATH), "--stdout"],
        capture_output=True,
        text=True,
        env=environment,
    )
    assert seeded.stdout == stdout.stdout
    assert stdout.stdout == MANIFEST_PATH.read_text(encoding="utf-8")


def test_manifest_covers_exactly_the_cmake_install_set() -> None:
    document = _manifest()
    inventory = GENERATOR.install_set(
        ROOT / POLICY.project_file,
        POLICY.install_roots,
        POLICY.header_namespace,
    )
    assert inventory
    assert [header["path"] for header in document["headers"]] == [
        installed for installed, _source in inventory
    ]
    source_by_installed = dict(inventory)
    for header in document["headers"]:
        assert source_by_installed[header["path"]].is_file()
        assert header["tier"] == "public-cpp-api"
        assert header["apiStability"] in {"stable", "provisional"}


def test_manifest_excludes_hidden_and_internal_headers() -> None:
    document = _manifest()
    paths = [header["path"] for header in document["headers"]]
    assert paths == sorted(paths)
    for path in paths:
        assert not path.startswith("avui/detail/")
        assert "/src/" not in path
    # Real backends sources are private implementation files and must never
    # appear even though their directory tree sits beside an install root.
    installed_paths = set(paths)
    assert "avui/backend/ansi_vt.hpp" in installed_paths
    backend_sources = [
        path.name
        for path in (ROOT / "cpp" / "backends" / "ansi_vt" / "src").glob("*.hpp")
    ]
    assert backend_sources, "expected private backend sources to exist"
    for name in backend_sources:
        assert all(not path.endswith(name) for path in installed_paths)


def test_manifest_symbols_are_sorted_unique_and_classified() -> None:
    document = _manifest()
    symbols = document["symbols"]
    keys = [(symbol["name"], symbol["header"]) for symbol in symbols]
    assert keys == sorted(keys)
    assert len(keys) == len(set(keys))
    for symbol in symbols:
        assert symbol["apiStability"] in {"stable", "provisional", "internal"}
        assert symbol["kind"] in GENERATOR.KINDS
    summary = document["summary"]
    assert summary["symbols"] == len(symbols)
    assert summary["headers"] == len(document["headers"])
    counts = {"stable": 0, "provisional": 0, "internal": 0}
    for symbol in symbols:
        counts[symbol["apiStability"]] += 1
    assert summary["apiStability"] == counts
    assert counts["internal"] >= 1  # the explicit …::detail namespaces
    assert not GENERATOR.validate_manifest(document)


def test_manifest_classification_matches_surface_policy_boundaries() -> None:
    classifications = {
        symbol["name"]: symbol["apiStability"] for symbol in _manifest()["symbols"]
    }
    assert classifications["avui::Application"] == "stable"
    assert classifications["avui::Error"] == "stable"
    assert classifications["avui::widgets::Stack"] == "stable"
    assert classifications["avui::widgets::Dock"] == "stable"
    assert classifications["avui::widgets::TreeView"] == "provisional"
    assert classifications["avui::widgets::AgentComposer"] == "provisional"
    assert classifications["avui::widgets::Flex"] == "provisional"
    internal = [
        name for name, value in classifications.items() if value == "internal"
    ]
    assert internal
    assert all("::detail::" in name for name in internal)


# --- fail-closed scanner behaviors (fixture trees) --------------------------


FIXTURE_CMAKE = """project(avui-cpp VERSION 0.0.0 LANGUAGES CXX)
install(DIRECTORY include/avui
    DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}"
    __EXCLUSION__)
"""


FIXTURE_POLICY = """schema = "avui.cpp-api-policy/v1"
project_file = "cpp/CMakeLists.txt"
install_roots = ["cpp/include"]
header_namespace = "avui"
namespace_roots = ["avui"]
internal_namespace_segments = ["detail"]
declaration_macros = []

[symbol_overrides]

[[header_rules]]
path_prefix = "avui/fix.hpp"
tier = "public-cpp-api"
classification = "stable"
"""


def _fixture(
    tmp_path: Path,
    headers: dict[str, str],
    exclusion: str = "",
    policy: str | None = None,
) -> Path:
    (tmp_path / "cpp" / "include" / "avui").mkdir(parents=True)
    (tmp_path / "cpp" / "CMakeLists.txt").write_text(
        FIXTURE_CMAKE.replace("__EXCLUSION__", exclusion), encoding="utf-8"
    )
    for name, text in headers.items():
        path = tmp_path / "cpp" / "include" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    policy_path = tmp_path / "policy.toml"
    policy_path.write_text(policy or FIXTURE_POLICY, encoding="utf-8")
    return policy_path


FIX_HEADER = """#pragma once
namespace avui {

class Fix {
 public:
    int value() const;
};

const char* fix_name(Fix fix);
inline bool operator==(const Fix& a, const Fix& b) { return a.value() == b.value(); }
using FixAlias = Fix;
inline constexpr int kFixLimit = 3;

}  // namespace avui
"""


def test_fixture_manifest_generation_happy_path(tmp_path: Path) -> None:
    policy_path = _fixture(tmp_path, {"avui/fix.hpp": FIX_HEADER})
    policy = GENERATOR.load_policy(policy_path)
    document = GENERATOR.generate_manifest(policy, tmp_path)
    names = {symbol["name"]: symbol for symbol in document["symbols"]}
    assert set(names) == {
        "avui::Fix",
        "avui::fix_name",
        "avui::operator==",
        "avui::FixAlias",
        "avui::kFixLimit",
    }
    assert all(symbol["apiStability"] == "stable" for symbol in names.values())
    assert document["version"] == "0.0.0"
    assert document["summary"]["tier"]["public-cpp-api"] == 1


def test_missing_header_classification_fails(tmp_path: Path) -> None:
    header = FIX_HEADER.replace("avui {", "avui {")
    policy_path = _fixture(tmp_path, {"avui/other.hpp": header})
    text = policy_path.read_text(encoding="utf-8").replace(
        'path_prefix = "avui/fix.hpp"', 'path_prefix = "avui/unrelated.hpp"'
    )
    policy_path.write_text(text, encoding="utf-8")
    with pytest.raises(GENERATOR.SurfaceError, match="missing-classification"):
        GENERATOR.generate_manifest(GENERATOR.load_policy(policy_path), tmp_path)


def test_unrecognized_statement_fails(tmp_path: Path) -> None:
    header = FIX_HEADER.replace(
        "using FixAlias = Fix;", "frobnicate the widget completely;"
    )
    policy_path = _fixture(tmp_path, {"avui/fix.hpp": header})
    with pytest.raises(GENERATOR.SurfaceError, match="unrecognized"):
        GENERATOR.generate_manifest(GENERATOR.load_policy(policy_path), tmp_path)


def test_declaration_outside_curated_namespace_fails(tmp_path: Path) -> None:
    header = FIX_HEADER.replace("namespace avui {", "namespace other {")
    policy_path = _fixture(tmp_path, {"avui/fix.hpp": header})
    with pytest.raises(GENERATOR.SurfaceError, match="curated namespace roots"):
        GENERATOR.generate_manifest(GENERATOR.load_policy(policy_path), tmp_path)


def test_detail_namespace_symbols_are_internal(tmp_path: Path) -> None:
    header = FIX_HEADER.replace(
        "}  // namespace avui",
        """namespace detail {

struct FixSecret {
    int seed;
};

}  // namespace detail
}  // namespace avui""",
    )
    policy_path = _fixture(tmp_path, {"avui/fix.hpp": header})
    document = GENERATOR.generate_manifest(
        GENERATOR.load_policy(policy_path), tmp_path
    )
    classifications = {
        symbol["name"]: symbol["apiStability"] for symbol in document["symbols"]
    }
    assert classifications["avui::detail::FixSecret"] == "internal"
    assert classifications["avui::Fix"] == "stable"


def test_installed_internal_header_fails(tmp_path: Path) -> None:
    policy_path = _fixture(
        tmp_path,
        {
            "avui/fix.hpp": FIX_HEADER,
            "avui/detail/secret.hpp": "#pragma once\nnamespace avui::detail {\nstruct Hidden;\n}  // namespace avui::detail\n",
        },
    )
    with pytest.raises(GENERATOR.SurfaceError, match="internal header installed"):
        GENERATOR.generate_manifest(
            GENERATOR.load_policy(policy_path), tmp_path
        )


def test_reachability_of_non_installed_header_fails(tmp_path: Path) -> None:
    header = FIX_HEADER.replace(
        "#pragma once\n",
        '#pragma once\n#include <avui/secret_detail/hidden.hpp>\n',
    )
    policy_path = _fixture(
        tmp_path,
        {
            "avui/fix.hpp": header,
            "avui/secret_detail/hidden.hpp": "#pragma once\nnamespace avui::detail {\nstruct Hidden;\n}  // namespace avui::detail\n",
        },
        exclusion='PATTERN "secret_detail" EXCLUDE',
    )
    with pytest.raises(GENERATOR.SurfaceError, match="reachability violation"):
        GENERATOR.generate_manifest(
            GENERATOR.load_policy(policy_path), tmp_path
        )


def test_unresolved_avui_include_fails(tmp_path: Path) -> None:
    header = FIX_HEADER.replace(
        "#pragma once\n", "#pragma once\n#include <avui/does_not_exist.hpp>\n"
    )
    policy_path = _fixture(tmp_path, {"avui/fix.hpp": header})
    with pytest.raises(GENERATOR.SurfaceError, match="resolves to no header"):
        GENERATOR.generate_manifest(
            GENERATOR.load_policy(policy_path), tmp_path
        )


def test_unused_symbol_override_fails(tmp_path: Path) -> None:
    policy_path = _fixture(
        tmp_path,
        {"avui/fix.hpp": FIX_HEADER},
        policy=FIXTURE_POLICY.replace(
            "[symbol_overrides]\n",
            '[symbol_overrides]\n"avui::Missing" = "provisional"\n',
        ),
    )
    with pytest.raises(GENERATOR.SurfaceError, match="unused symbol overrides"):
        GENERATOR.generate_manifest(
            GENERATOR.load_policy(policy_path), tmp_path
        )


def test_symbol_override_applies_and_determinism_holds(tmp_path: Path) -> None:
    policy_path = _fixture(
        tmp_path,
        {"avui/fix.hpp": FIX_HEADER},
        policy=FIXTURE_POLICY.replace(
            "[symbol_overrides]\n",
            '[symbol_overrides]\n"avui::FixAlias" = "provisional"\n',
        ),
    )
    policy = GENERATOR.load_policy(policy_path)
    first = GENERATOR.encoded(GENERATOR.generate_manifest(policy, tmp_path))
    second = GENERATOR.encoded(GENERATOR.generate_manifest(policy, tmp_path))
    assert first == second
    assert '"apiStability": "provisional"' in first
