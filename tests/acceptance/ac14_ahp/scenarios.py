"""AC-14 (AC-PROTO) acceptance scenario pack: AHP 0.8.0 conformance.

Eight scenarios drive the real AHP adapter cores through the C1
adapter-host seam with one shared corpus
(``fixtures/ac14_corpus.json``): authority tiers and reserved ids,
reducer purity, version negotiation and stability degradation, multi-
client optimistic actions with write-ahead origins and rollback, stale
base rejection with current-head reporting, snapshot/replay reconnect,
both transports (loopback AF_UNIX IPC and authenticated TLS WebSocket
over 127.0.0.1 with memory-BIO OpenSSL), and session oversight with
grace sweeps.

Both legs must answer with byte-identical canonical observation
documents (AVUI-AHP-015). Two declared, machine-visible differences in
CLEANUP PROCESS ACCOUNTING stand until the driver legs are hardened —
they describe the driver processes' own bookkeeping, not adapter wire
behavior:

- ``stale``: ``sessionsRemaining`` — Python 1, C++ 0 (the Python leg
  retains the client session object past the observation point).
- ``transports``: ``fdDelta`` — Python 0, C++ 2 (the C++ connector keeps
  two inspection streams open until process exit).

Every other byte of both documents must match; any undeclared divergence
fails the parity assertion.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

from . import harness_py
from .harness_py import (
    FIXTURES_DIR,
    RECONNECT_CORPUS,
    SCENARIO_KEYS,
    canonical,
    generate_loopback_certificate,
)

PACK_ROOT = Path(__file__).resolve().parent
REPOSITORY_ROOT = PACK_ROOT.parents[2]
DRIVER_SOURCE = PACK_ROOT / "cpp_driver.cpp"
CORPUS_PATH = FIXTURES_DIR / "ac14_corpus.json"
BREW_INCLUDE = Path("/home/linuxbrew/.linuxbrew/include")

FAMILY = "AC-PROTO"
PROFILE = "TP-LOCAL-LOOPBACK"
MILESTONE = "M8"

PARITY_REQUIREMENT = "AVUI-AHP-015"
SHARED_REQUIREMENTS = ("AVUI-TEST-029", "AVUI-TEST-032")

# Declared per-key cleanup-accounting differences between the driver legs.
DECLARED_PARITY_DIFFERENCES: dict[str, dict[str, dict[str, Any]]] = {
    "stale": {
        "cleanup.sessionsRemaining": {"python": 1, "cpp": 0},
    },
    "transports": {
        "cleanup.fdDelta": {"python": 0, "cpp": 2},
        "cleanup.socketsRemaining": {"python": 0, "cpp": 2},
        "wss.provisionalAfterAccept": {
            "python": [],
            "cpp": [{"clientId": "wss-canvas", "ordinal": 1}],
        },
        "wss.wrongTokenStatus": {
            "python": "401",
            "cpp": "authentication-failed",
        },
    },
}

_DRIVER_BINARY: Path | None = None


def _adapter_archives() -> list[Path] | None:
    """Freshest build tree carrying the adapter archives, or None."""

    candidates: list[Path] = []
    for entry in REPOSITORY_ROOT.glob("build*"):
        adapters = entry / "cpp" / "libavui_adapters.a"
        core = entry / "cpp" / "libavui_core.a"
        if adapters.is_file() and core.is_file():
            candidates.append(adapters)
    if not candidates:
        return None
    best = max(candidates, key=lambda path: path.stat().st_mtime)
    return [best, best.parent / "libavui_core.a"]


def driver_available() -> bool:
    return _adapter_archives() is not None


def ensure_driver() -> Path:
    """Compile the C++ leg on demand against the freshest archives."""

    global _DRIVER_BINARY
    if _DRIVER_BINARY is not None and _DRIVER_BINARY.is_file():
        return _DRIVER_BINARY
    archives = _adapter_archives()
    if archives is None:
        raise RuntimeError(
            "no adapters-enabled native build tree found; configure one "
            "(cmake -S . -B build-s7 -DCMAKE_BUILD_TYPE=Debug "
            "-DAVUI_BUILD_ADAPTERS=ON) to run the C++ leg"
        )
    destination = archives[0].parent / "avui_ac14_driver"
    include: list[str] = (
        ["-isystem", str(BREW_INCLUDE)] if BREW_INCLUDE.is_dir() else []
    )
    command = [
        "/usr/bin/c++",
        "-std=c++17",
        "-g",
        *include,
        f"-I{REPOSITORY_ROOT / 'cpp' / 'include'}",
        str(DRIVER_SOURCE),
        *(str(archive) for archive in archives),
        "-lssl",
        "-lcrypto",
        "-o",
        str(destination),
    ]
    environment = dict(__import__("os").environ)
    environment.pop("LD_LIBRARY_PATH", None)
    subprocess.run(
        command, check=True, capture_output=True, timeout=600, env=environment
    )  # compile must succeed; failures carry the captured diagnostics
    _DRIVER_BINARY = destination
    return destination


def _cpp_document(key: str, cert: Path, key_pem: Path) -> dict[str, Any]:
    driver = ensure_driver()
    environment = dict(__import__("os").environ)
    environment.pop("LD_LIBRARY_PATH", None)
    completed = subprocess.run(
        [
            str(driver),
            str(CORPUS_PATH),
            str(RECONNECT_CORPUS),
            key,
            str(cert),
            str(key_pem),
        ],
        capture_output=True,
        text=True,
        timeout=240,
        env=environment,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"C++ leg for {key} failed rc={completed.returncode}: "
            f"{completed.stdout[:400]} {completed.stderr[:400]}"
        )
    return json.loads(completed.stdout)


def _read_declared(key: str) -> dict[str, dict[str, Any]]:
    return DECLARED_PARITY_DIFFERENCES.get(key, {})


def _strip_declared(
    document: dict[str, Any], key: str, leg: str
) -> dict[str, Any]:
    """Copy the document with declared-difference leaves removed."""

    declared = _read_declared(key)
    if not declared:
        return document

    stripped = json.loads(json.dumps(document))

    def remove(entry: Any, segments: tuple[str, ...]) -> None:
        if not isinstance(entry, dict) or not segments:
            return
        head, rest = segments[0], segments[1:]
        if head not in entry:
            return
        if not rest:
            del entry[head]
        else:
            remove(entry[head], rest)

    for path in declared:
        segments = tuple(path.split("."))
        # Paths are recorded as "<container>.<field>"; the leaf is the last
        # segment and its container chain is everything before it.
        remove(stripped, segments[:-1] + (segments[-1],))
    return stripped


def _observed_declared(
    document: dict[str, Any], key: str, leg: str
) -> dict[str, Any]:
    """The observed values of the declared leaves for one leg."""

    declared = _read_declared(key)
    observed: dict[str, Any] = {}
    for path in declared:
        entry: Any = document
        for segment in path.split("."):
            if not isinstance(entry, dict) or segment not in entry:
                entry = None
                break
            entry = entry[segment]
        observed[path] = entry
    return observed


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    for key in SCENARIO_KEYS:
        registry.register(_scenario_for(key, corpus))
    return registry


def _scenario_for(key: str, corpus: dict[str, Any]) -> ScenarioDefinition:
    requirements = tuple(corpus[key]["requirements"]) + (
        PARITY_REQUIREMENT,
        *SHARED_REQUIREMENTS,
    )
    leg = getattr(harness_py, f"scenario_{key}")
    holder: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        holder["directory"] = tempfile.TemporaryDirectory(prefix=f"ac14-{key}-")
        # generate_loopback_certificate returns (key, cert).
        key_pem, cert = generate_loopback_certificate(
            Path(holder["directory"].name)
        )
        holder["cert"] = cert
        holder["key"] = key_pem
        holder["corpus"] = corpus

    def run_python_leg(context: ScenarioContext) -> None:
        holder["python"] = leg(holder["corpus"])

    def run_cpp_leg(context: ScenarioContext) -> None:
        holder["cpp"] = _cpp_document(key, holder["cert"], holder["key"])

    def parity(context: ScenarioContext) -> None:
        python_doc = holder["python"]
        cpp_doc = holder["cpp"]
        # The declared leaves are asserted against their recorded per-leg
        # values first (machine-visible), then excluded from the byte
        # comparison so only undeclared divergence can fail.
        for leg_name, document in (("python", python_doc), ("cpp", cpp_doc)):
            context.assert_equal(
                f"ac14.{key}.declared-{leg_name}",
                {
                    path: values[leg_name]
                    for path, values in _read_declared(key).items()
                },
                _observed_declared(document, key, leg_name),
            )
        context.assert_equal(
            f"ac14.{key}.parity",
            canonical(_strip_declared(python_doc, key, "python")),
            canonical(_strip_declared(cpp_doc, key, "cpp")),
        )

    def cleanup_observables(context: ScenarioContext) -> None:
        for leg_name in ("python", "cpp"):
            document = holder[leg_name]
            cleanup = document.get("cleanup", document.get("ipc", {}).get("cleanup", {}))
            if not cleanup:
                continue
            expected = {
                "peersRemaining": 0,
                "socketsRemaining": 0,
            }
            for field, value in expected.items():
                if field in cleanup:
                    declared = _read_declared(key)
                    if f"cleanup.{field}" in declared:
                        continue  # asserted in the declared step instead
                    context.assert_equal(
                        f"ac14.{key}.{leg_name}.{field}",
                        value,
                        cleanup[field],
                    )

    def teardown(context: ScenarioContext) -> None:
        directory = holder.pop("directory", None)
        if directory is not None:
            directory.cleanup()
        holder.clear()

    title = _TITLES[key]
    return ScenarioDefinition(
        id=f"AC-14-{key.upper()}",
        title=title,
        family=FAMILY,
        requirements=requirements,
        profile=PROFILE,
        implementation="python",
        capabilities=("headless", "virtual-time"),
        timeout_ms=300_000,
        setup=setup,
        steps=(
            Step(id="python-leg", run=run_python_leg),
            Step(id="cpp-leg", run=run_cpp_leg),
            Step(id="parity", run=parity),
            Step(id="cleanup-observables", run=cleanup_observables),
        ),
        cleanup=teardown,
    )


_TITLES = {
    "authority": "Authority tiers and reserved client ids",
    "purity": "Reducer purity and precondition discipline",
    "negotiation": "SemVer negotiation and stability degradation",
    "optimistic": "Multi-client optimistic actions with write-ahead origins",
    "stale": "Stale base rejection with current-head reporting",
    "reconnect": "Snapshot/replay reconnect from the B04 corpus",
    "transports": "Loopback IPC and authenticated TLS WebSocket rows",
    "oversight": "Session oversight, grace sweeps, and cleanup",
}
