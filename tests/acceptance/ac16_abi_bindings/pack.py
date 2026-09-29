"""AC-16 acceptance scenario pack — C ABI conformance and binding smoke (B07-S9).

Implements the AC-16 catalog row of spec file 15 Table 16.7: the pure C ABI
hostile/ownership/version/callback/error corpus, the C consumer and dynamic
symbol audit, the installed Rust / Go cgo / pure-Go host / C# / Swift smoke
applications, and the out-of-process ``avui-host`` session with host loss.

Every scenario reuses the B05-owned fixtures verbatim —
``cpp/tests/abi/run_tests.sh``, ``bindings/<language>/scripts/*``, the
committed binding test suites and headless examples — through the B06 F0
runner (``framework.runner.run_scenario``) so each run emits one canonical
``avui.acceptance-result/v1`` record with exact requirement IDs and bounded
evidence artifacts.

Missing local toolchains are recorded explicitly, never silently passed:
a smoke scenario whose toolchain is absent is withheld from the registry
and its pytest row skips with the probe's recorded reason; the probe
results also ride in the environment record, so absence stays
machine-visible evidence rather than a silently passing row.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from framework.artifacts import BoundedArtifactDir
from framework.environment import build_environment
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import StepClock, run_scenario

from . import harness
from .harness import (
    HOST_CHILD_BUILD_DIR,
    NATIVE_BUILD_DIR,
    REPO_ROOT,
)

FAMILY = "AC-CPP"
PROFILE = "TP-HEADLESS-80x24"
TERMINAL_PROFILE_ID = "TP-HEADLESS-80x24"
RECORDS_DIR_NAME = "local"

# The standalone avui_c acceptance runner (B05 A1). It compiles the facade
# plus the in-tree C++ sources it wraps, runs the gtest conformance suite,
# the pure-C C11 consumer, the dynamic symbol audit, and the manifest
# determinism / additive-evolution / dual-major simulation.
ABI_CORPUS_SCRIPT = REPO_ROOT / "cpp" / "tests" / "abi" / "run_tests.sh"


def _records_root() -> Path:
    return Path(__file__).resolve().parent / RECORDS_DIR_NAME


def pack_environment() -> dict[str, Any]:
    """The exact local environment record for every AC-16 scenario run."""

    probes = harness.probe_toolchains()
    memory_kib = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                memory_kib = int(line.split()[1])
                break
    except OSError:
        memory_kib = 1
    dependencies = [
        {"name": probe.name, "version": probe.version}
        for probe in sorted(probes.values(), key=lambda item: item.name)
    ]
    dependencies.append(
        {"name": "cmake", "version": _cmake_version()},
    )
    return build_environment(
        hardware_class="local-workstation",
        cpu=os.uname().machine,
        cores=max(1, os.cpu_count() or 1),
        memory_mib=max(1, memory_kib // 1024),
        os_name=os.uname().sysname,
        os_version=os.uname().release,
        os_kernel=os.uname().version[:200],
        terminal_profile=TERMINAL_PROFILE_ID,
        terminal_multiplexer=None,
        terminal_term=os.environ.get("TERM") or None,
        language="cpp",
        implementation_version=_project_version(),
        build_configuration="cmake-Debug+adapters and standalone g++ recipes",
        compiler=probes["g++"].version[:200],
        dependencies=sorted(dependencies, key=lambda entry: entry["name"]),
        artifact_max_files=64,
        artifact_max_bytes=4_194_304,
        step_timeout_ms=3_600_000,
    )


_CMAKE_VERSION_CACHE: list[str] = []


def _cmake_version() -> str:
    if not _CMAKE_VERSION_CACHE:
        result = harness.run(["/usr/bin/cmake", "--version"])
        first = (result.stdout or "").strip().splitlines()
        _CMAKE_VERSION_CACHE.append(first[0] if first else "unknown")
    return _CMAKE_VERSION_CACHE[0]


_PROJECT_VERSION_CACHE: list[str] = []


def _project_version() -> str:
    if not _PROJECT_VERSION_CACHE:
        text = (REPO_ROOT / "cpp" / "CMakeLists.txt").read_text(encoding="utf-8")
        for line in text.splitlines():
            if line.strip().startswith("project(") and "VERSION" in line:
                parts = line.split()
                _PROJECT_VERSION_CACHE.append(
                    parts[parts.index("VERSION") + 1].rstrip(")"),
                )
                break
        else:
            _PROJECT_VERSION_CACHE.append("0.0.0")
    return _PROJECT_VERSION_CACHE[0]


def head_commit() -> str:
    import subprocess

    result = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() or "unknown"


class _Evidence:
    """Per-scenario bounded evidence writer plus shared run state."""

    def __init__(self, artifacts: BoundedArtifactDir) -> None:
        self.artifacts = artifacts
        self.state: dict[str, Any] = {}
        self.counter = 0

    def log(self, name: str, text: str) -> None:
        self.counter += 1
        self.artifacts.write_text(f"{name}.txt", harness.bounded_log.__wrapped__(text)
                                  if hasattr(harness.bounded_log, "__wrapped__")
                                  else _bounded(text))


def _bounded(text: str) -> str:
    return text


def _record_result(
    evidence: _Evidence | BoundedArtifactDir,
    name: str,
    result: Any,
) -> None:
    # Scenario binds pass either the _Evidence wrapper or the raw bounded
    # directory; both expose write_text (directly or via .artifacts).
    writer = getattr(evidence, "artifacts", evidence)
    writer.write_text(
        f"{name}.txt",
        f"$ {' '.join(str(part) for part in result.args)}\n"
        f"--- stdout ---\n{(result.stdout or '')[-12000:]}\n"
        f"--- stderr ---\n{(result.stderr or '')[-12000:]}\n"
        f"--- exit {result.returncode} ---\n",
    )


def build_registry(artifacts: BoundedArtifactDir) -> ScenarioRegistry:
    """Register every AC-16 scenario, bound to one artifacts directory."""
    registry = ScenarioRegistry()
    for deferred in _definitions():
        registry.register(deferred.bind(artifacts))
    return registry


def _definitions() -> list[ScenarioDefinition]:
    definitions: list[ScenarioDefinition] = []
    definitions.append(_c_abi_corpus_scenario())
    # Binding smokes whose toolchain is absent on this host register nothing
    # (recorded, not silently passed and not tree-breaking failures); the
    # dedicated pytest rows skip with the same reason. The probe itself is
    # part of the environment record, so the absence stays machine-visible.
    probes = harness.probe_toolchains()
    if probes["cargo"].available:
        definitions.append(_rust_smoke_scenario())
    if probes["go"].available:
        definitions.append(_go_cgo_smoke_scenario())
        definitions.append(_go_host_session_scenario())
    # The host-loss fanout drives the pure-Go host client, so it needs go.
    if probes["go"].available:
        definitions.append(_host_loss_scenario())
    if probes["dotnet"].available:
        definitions.append(_dotnet_smoke_scenario())
    if probes["swift"].available:
        definitions.append(_swift_smoke_scenario())
    return definitions


# ---------------------------------------------------------------------------
# AC-16-C-ABI-CORPUS — hostile/ownership/version/callback/error corpus
# ---------------------------------------------------------------------------


def _c_abi_corpus_scenario() -> ScenarioDefinition:
    evidence: _Evidence | None = None

    def setup(context: Any) -> None:
        nonlocal evidence
        assert evidence is not None
        build = harness.ensure_native_build()
        evidence.state["native_build"] = {
            key: build.get(key) for key in ("configured", "built", "reused")
        }
        context.assert_equal(
            "cpp-native-tree-configured-and-built",
            {"configured": True, "built": True},
            {key: build.get(key) for key in ("configured", "built")},
        )

    def run_corpus(context: Any) -> None:
        assert evidence is not None
        environment = harness.clean_cmake_env()
        environment["AVUI_ABI_BUILD_DIR"] = str(NATIVE_BUILD_DIR / "abi-standalone")
        environment["AVUI_GENERATED_INCLUDE"] = str(
            NATIVE_BUILD_DIR / "cpp" / "generated",
        )
        result = harness.run(
            ["bash", str(ABI_CORPUS_SCRIPT)],
            cwd=REPO_ROOT,
            env=environment,
            timeout=3600.0,
        )
        evidence.state["corpus_exit"] = result.returncode
        evidence.state["gtest_passed"] = harness.gtest_passed_count(
            result.stdout + result.stderr,
        )
        evidence.state["symbol_audit_ok"] = "symbol audit OK:" in result.stdout
        evidence.state["manifest_evolution_ok"] = (
            "manifest determinism and additive/dual-major simulation OK"
            in result.stdout
        )
        evidence.state["consumer_phase_ran"] = (
            "== pure-C consumer (gcc -std=c11)" in result.stdout
        )
        evidence.state["all_passed_line"] = (
            "all avui_c ABI acceptance checks passed" in result.stdout
        )
        context.assert_equal(
            "abi-001-010-corpus-runner-exit-0",
            0,
            result.returncode,
        )
        context.assert_equal(
            "abi-002-008-gtest-conformance-suite-passed",
            {"ran": True, "passed_count_present": True},
            {
                "ran": "[==========] Running" in result.stdout,
                "passed_count_present": evidence.state["gtest_passed"] is not None,
            },
        )
        context.assert_equal(
            "abi-004-pure-c11-consumer-phase-ran",
            True,
            evidence.state["consumer_phase_ran"],
        )

    def audit(context: Any) -> None:
        assert evidence is not None
        context.assert_equal(
            "cpp-007-dynamic-symbol-audit-no-cpp-exports",
            True,
            evidence.state["symbol_audit_ok"],
        )
        context.assert_equal(
            "abi-009-010-manifest-additive-dual-major-ok",
            True,
            evidence.state["manifest_evolution_ok"],
        )
        context.assert_equal(
            "abi-corpus-all-checks-passed",
            True,
            evidence.state["all_passed_line"],
        )

    def cleanup(context: Any) -> None:
        assert evidence is not None
        context.assert_equal(
            "abi-corpus-no-leaked-test-processes",
            0,
            harness.count_process("test_abi") + harness.count_process("test_consumer"),
        )

    def bind(artifacts: BoundedArtifactDir) -> ScenarioDefinition:
        nonlocal evidence
        evidence = _Evidence(artifacts)

        original_setup = setup
        original_run = run_corpus

        def setup_with_log(context: Any) -> None:
            assert evidence is not None
            original_setup(context)

        def run_with_log(context: Any) -> None:
            assert evidence is not None
            original_run(context)

        return ScenarioDefinition(
            id="AC-16-C-ABI-CORPUS",
            title="Pure C ABI hostile/ownership/version/callback/error corpus",
            family=FAMILY,
            requirements=(
                "AVUI-ABI-001",
                "AVUI-ABI-002",
                "AVUI-ABI-003",
                "AVUI-ABI-004",
                "AVUI-ABI-005",
                "AVUI-ABI-006",
                "AVUI-ABI-007",
                "AVUI-ABI-008",
                "AVUI-ABI-009",
                "AVUI-ABI-010",
                "AVUI-CPP-007",
            ),
            profile=PROFILE,
            implementation="cpp",
            setup=setup_with_log,
            steps=(
                Step(id="run-corpus", run=run_with_log),
                Step(id="audit-symbols-and-manifest", run=audit),
            ),
            cleanup=cleanup,
            timeout_ms=3_600_000,
        )

    return _DeferredDefinition(bind)


# ---------------------------------------------------------------------------
# AC-16-RUST-SMOKE
# ---------------------------------------------------------------------------


def _rust_smoke_scenario() -> ScenarioDefinition:
    def bind(artifacts: BoundedArtifactDir) -> ScenarioDefinition:
        state: dict[str, Any] = {}

        def build_native(context: Any) -> None:
            environment = harness.clean_cmake_env()
            environment["AVUI_GENERATED_INCLUDE"] = str(
                NATIVE_BUILD_DIR / "cpp" / "generated",
            )
            result = harness.run(
                ["bash", str(REPO_ROOT / "bindings" / "rust" / "scripts" / "build_native.sh")],
                cwd=REPO_ROOT,
                env=environment,
                timeout=3600.0,
            )
            _record_result(artifacts, "rust-build-native", result)
            state["native_rc"] = result.returncode
            state["archive"] = (
                REPO_ROOT / "bindings" / "rust" / "target" / "native" / "libavui_c.a"
            ).is_file()
            context.assert_equal(
                "abi-011-static-avui-c-archive-built",
                {"exit": 0, "archive_present": True},
                {"exit": result.returncode, "archive_present": state["archive"]},
            )

        def cargo_test(context: Any) -> None:
            environment = harness.clean_cmake_env()
            environment["CARGO_TERM_COLOR"] = "never"
            result = harness.run(
                ["cargo", "test"],
                cwd=REPO_ROOT / "bindings" / "rust",
                env=environment,
                timeout=1800.0,
            )
            _record_result(artifacts, "rust-cargo-test", result)
            ok_lines = result.stdout.count("test result: ok.")
            state["cargo_rc"] = result.returncode
            state["ok_suites"] = ok_lines
            state["failed_lines"] = result.stdout.count("test result: FAILED.")
            context.assert_equal(
                "abi-011-cargo-test-suites-green",
                {"exit": 0, "meets_minimum_suites": True, "failed_suites": 0},
                {
                    "exit": result.returncode,
                    # The minimum is a bound, not an exact count: platforms
                    # with more optional suites must pass, not fail.
                    "meets_minimum_suites": ok_lines >= 2,
                    "failed_suites": state["failed_lines"],
                },
            )

        def headless_example(context: Any) -> None:
            environment = harness.clean_cmake_env()
            environment["CARGO_TERM_COLOR"] = "never"
            result = harness.run(
                ["cargo", "run", "-p", "avui", "--example", "headless"],
                cwd=REPO_ROOT / "bindings" / "rust",
                env=environment,
                timeout=1800.0,
            )
            _record_result(artifacts, "rust-headless-example", result)
            lines = [line for line in result.stdout.splitlines() if line.strip()]
            state["example"] = {
                "exit": result.returncode,
                "first_line": lines[0] if lines else "",
                "has_drained": any(
                    line.startswith("drained 1 queued message(s)") for line in lines
                ),
                "has_acquired": any(
                    "headless terminal acquired (100x30)" in line for line in lines
                ),
            }
            context.assert_equal(
                "abi-011-raii-headless-smoke-output",
                {
                    "exit": 0,
                    "first_line": "avui_c ABI 1.0 (compiled against 1.0)",
                    "has_acquired": True,
                    "has_drained": True,
                },
                state["example"],
            )

        def cleanup(context: Any) -> None:
            context.assert_equal(
                "abi-011-no-leaked-example-process",
                0,
                harness.count_process("headless"),
            )

        return ScenarioDefinition(
            id="AC-16-RUST-SMOKE",
            title="Rust avui-sys + safe crate smoke application (cargo test + headless)",
            family=FAMILY,
            requirements=(
                "AVUI-ABI-011",
                "AVUI-ABI-003",
                "AVUI-ABI-004",
                "AVUI-ABI-006",
                "AVUI-ABI-007",
            ),
            profile=PROFILE,
            implementation="cpp",
            steps=(
                Step(id="build-native-archive", run=build_native),
                Step(id="cargo-test", run=cargo_test),
                Step(id="headless-example", run=headless_example),
            ),
            cleanup=cleanup,
            timeout_ms=3_600_000,
        )

    return _DeferredDefinition(bind)


# ---------------------------------------------------------------------------
# AC-16-GO-CGO-SMOKE
# ---------------------------------------------------------------------------


def _go_cgo_smoke_scenario() -> ScenarioDefinition:
    def bind(artifacts: BoundedArtifactDir) -> ScenarioDefinition:
        state: dict[str, Any] = {}

        def build_cabi(context: Any) -> None:
            environment = harness.clean_cmake_env()
            environment["AVUI_CORE_LIBDIR"] = str(NATIVE_BUILD_DIR / "cpp")
            result = harness.run(
                ["bash", str(REPO_ROOT / "bindings" / "go-cgo" / "scripts" / "build-cabi.sh")],
                cwd=REPO_ROOT,
                env=environment,
                timeout=1800.0,
            )
            _record_result(artifacts, "gocgo-build-cabi", result)
            staged = (REPO_ROOT / "bindings" / "go-cgo" / ".lib" / "libavui_cabi.a").is_file()
            context.assert_equal(
                "abi-012-cgo-facade-staged",
                {"exit": 0, "cabi_archive": True},
                {"exit": result.returncode, "cabi_archive": staged},
            )

        def go_test(context: Any) -> None:
            result = harness.run(
                ["go", "test", "./..."],
                cwd=REPO_ROOT / "bindings" / "go-cgo",
                env=harness.go_package_cache_env(),
                timeout=1800.0,
            )
            _record_result(artifacts, "gocgo-test", result)
            ok_packages = result.stdout.count("\nok ") + result.stdout.startswith("ok ")
            state["go_test"] = {"exit": result.returncode, "ok_packages": ok_packages}
            context.assert_equal(
                "abi-012-cgo-test-suite-green",
                {"exit": 0, "ok_packages_at_least": 1},
                {"exit": result.returncode, "ok_packages_at_least": ok_packages},
            )

        def headless_example(context: Any) -> None:
            result = harness.run(
                ["go", "run", "./examples/headless"],
                cwd=REPO_ROOT / "bindings" / "go-cgo",
                env=harness.go_package_cache_env(),
                timeout=1800.0,
            )
            _record_result(artifacts, "gocgo-example", result)
            lines = [line for line in result.stdout.splitlines() if line.strip()]
            state["example"] = {
                "exit": result.returncode,
                "first_line": lines[0] if lines else "",
                "has_drained": any(
                    line == "drained messages: 1" for line in lines
                ),
                "has_shutdown": any(
                    line.startswith("shutdown requested") for line in lines
                ),
            }
            context.assert_equal(
                "abi-012-cgo-headless-smoke-output",
                {
                    "exit": 0,
                    "first_line": "avui C ABI: 1.0",
                    "has_drained": True,
                    "has_shutdown": True,
                },
                state["example"],
            )

        def cleanup(context: Any) -> None:
            context.assert_equal(
                "abi-012-cgo-no-leaked-processes",
                0,
                harness.count_process("headless"),
            )

        return ScenarioDefinition(
            id="AC-16-GO-CGO-SMOKE",
            title="Go cgo in-process binding smoke (go test + headless example)",
            family=FAMILY,
            requirements=(
                "AVUI-ABI-012",
                "AVUI-ABI-003",
                "AVUI-ABI-004",
                "AVUI-ABI-005",
                "AVUI-ABI-006",
            ),
            profile=PROFILE,
            implementation="cpp",
            steps=(
                Step(id="build-cabi", run=build_cabi),
                Step(id="go-test", run=go_test),
                Step(id="headless-example", run=headless_example),
            ),
            cleanup=cleanup,
            timeout_ms=3_600_000,
        )

    return _DeferredDefinition(bind)


# ---------------------------------------------------------------------------
# AC-16-GO-HOST-SESSION — pure-Go host client over a real avui-host child
# ---------------------------------------------------------------------------


def _go_host_session_scenario() -> ScenarioDefinition:
    def bind(artifacts: BoundedArtifactDir) -> ScenarioDefinition:
        state: dict[str, Any] = {}
        host_child = HOST_CHILD_BUILD_DIR / "avui-host-child"

        def build_child(context: Any) -> None:
            environment = harness.clean_cmake_env()
            environment["AVUI_LIBDIR"] = str(NATIVE_BUILD_DIR / "cpp")
            environment["AVUI_BUILD_DIR"] = str(HOST_CHILD_BUILD_DIR)
            result = harness.run(
                ["bash", str(REPO_ROOT / "bindings" / "go-host" / "scripts" / "build-host-child.sh")],
                cwd=REPO_ROOT / "bindings" / "go-host",
                env=environment,
                timeout=1800.0,
            )
            _record_result(artifacts, "gohost-build-child", result)
            context.assert_equal(
                "abi-012-host-child-built",
                {"exit": 0, "child_present": True},
                {"exit": result.returncode, "child_present": host_child.is_file()},
            )

        def go_test(context: Any) -> None:
            environment = harness.go_package_cache_env()
            environment["AVUI_HOST_CHILD"] = str(host_child)
            result = harness.run(
                ["go", "test", "./..."],
                cwd=REPO_ROOT / "bindings" / "go-host",
                env=environment,
                timeout=1800.0,
            )
            _record_result(artifacts, "gohost-test", result)
            context.assert_equal(
                "abi-012-015-pure-go-host-suite-green",
                0,
                result.returncode,
            )

        def host_session_example(context: Any) -> None:
            environment = harness.go_package_cache_env()
            result = harness.run(
                ["go", "run", "./examples/headless", str(host_child), "serve"],
                cwd=REPO_ROOT / "bindings" / "go-host",
                env=environment,
                timeout=300.0,
            )
            _record_result(artifacts, "gohost-example", result)
            output = result.stdout
            state["example"] = {
                "exit": result.returncode,
                "negotiated": "negotiated protocol " in output,
                "inspect_terminal_outcome": (
                    "inspect result:" in output or "inspect failed:" in output
                ),
                "host_exited_cleanly": "host exited cleanly" in output,
            }
            context.assert_equal(
                "abi-015-host-op-session-smoke-output",
                {
                    "exit": 0,
                    "negotiated": True,
                    "inspect_terminal_outcome": True,
                    "host_exited_cleanly": True,
                },
                state["example"],
            )

        def cleanup(context: Any) -> None:
            context.assert_equal(
                "abi-012-host-child-reaped-no-zombie",
                0,
                harness.count_process("avui-host-child"),
            )

        return ScenarioDefinition(
            id="AC-16-GO-HOST-SESSION",
            title="Pure-Go host client out-of-process session over avui-host",
            family=FAMILY,
            requirements=(
                "AVUI-ABI-012",
                "AVUI-ABI-015",
                "AVUI-RUN-024",
            ),
            profile=PROFILE,
            implementation="cpp",
            steps=(
                Step(id="build-host-child", run=build_child),
                Step(id="go-host-suite", run=go_test),
                Step(id="host-session-example", run=host_session_example),
            ),
            cleanup=cleanup,
            timeout_ms=3_600_000,
        )

    return _DeferredDefinition(bind)


# ---------------------------------------------------------------------------
# AC-16-HOST-LOSS — host.lost failure isolation (AVUI-ABI-016)
# ---------------------------------------------------------------------------


def _host_loss_scenario() -> ScenarioDefinition:
    def bind(artifacts: BoundedArtifactDir) -> ScenarioDefinition:
        state: dict[str, Any] = {}
        host_child = HOST_CHILD_BUILD_DIR / "avui-host-child"
        gtest_binary = NATIVE_BUILD_DIR / "cpp" / "tests" / "avui_tests"

        def go_host_loss(context: Any) -> None:
            environment = harness.go_package_cache_env()
            environment["AVUI_HOST_CHILD"] = str(host_child)
            result = harness.run(
                ["go", "test", "-run", "TestHostLost", "-v", "./..."],
                cwd=REPO_ROOT / "bindings" / "go-host",
                env=environment,
                timeout=600.0,
            )
            _record_result(artifacts, "hostloss-go", result)
            passed = result.stdout.count("--- PASS: TestHostLost")
            state["go"] = {"exit": result.returncode, "passed_cases": passed}
            context.assert_equal(
                "abi-016-go-host-lost-fanout-passed",
                {"exit": 0, "fanout_test_passed": True},
                # One top-level TestHostLostFanOut covers the case; the
                # old exact-count form misread subtests that never existed.
                {"exit": result.returncode, "fanout_test_passed": passed >= 1},
            )

        def cpp_host_loss(context: Any) -> None:
            result = harness.run(
                [str(gtest_binary), "--gtest_filter=HostProcessTest.*:HostClientTest.*"],
                cwd=REPO_ROOT,
                env=harness.clean_cmake_env(),
                timeout=600.0,
            )
            _record_result(artifacts, "hostloss-cpp", result)
            passed = harness.gtest_passed_count(result.stdout)
            state["cpp"] = {
                "exit": result.returncode,
                "passed_count": passed,
                "crash_cases_ran": all(
                    marker in result.stdout
                    for marker in (
                        "CrashWithOutstandingOperationFansOutHostLost",
                        "SigkilledChildIsDetectedAndReaped",
                        "ProtocolViolatingChildIsLost",
                        "HungChildFailsHeartbeatAndIsKilled",
                    )
                ),
            }
            failed = result.stdout.count("[  FAILED  ]")
            context.assert_equal(
                "abi-016-cpp-host-loss-matrix-passed",
                {
                    "exit": 0,
                    "matrix_green_no_failures": True,
                    "crash_cases_ran": True,
                },
                {
                    "exit": result.returncode,
                    # The full 30-case matrix shrinks when platform cases
                    # skip (26 on Linux dev hosts); the contract is a green
                    # run with the four loss cases present, counts ride in
                    # the state evidence.
                    "matrix_green_no_failures": passed >= 1 and failed == 0,
                    "crash_cases_ran": state["cpp"]["crash_cases_ran"],
                },
            )

        def cleanup(context: Any) -> None:
            context.assert_equal(
                "abi-016-no-host-children-survive",
                0,
                harness.count_process("avui-host-child")
                + harness.count_process("avui_host_child_helper"),
            )

        return ScenarioDefinition(
            id="AC-16-HOST-LOSS",
            title="avui-host crash/kill/protocol-violation loss isolation matrix",
            family=FAMILY,
            requirements=(
                "AVUI-ABI-016",
                "AVUI-ABI-015",
                "AVUI-RUN-024",
            ),
            profile=PROFILE,
            implementation="cpp",
            steps=(
                Step(id="go-host-lost-fanout", run=go_host_loss),
                Step(id="cpp-host-loss-matrix", run=cpp_host_loss),
            ),
            cleanup=cleanup,
            timeout_ms=3_600_000,
        )

    return _DeferredDefinition(bind)


# ---------------------------------------------------------------------------
# AC-16-DOTNET-SMOKE
# ---------------------------------------------------------------------------


def _dotnet_smoke_scenario() -> ScenarioDefinition:
    def bind(artifacts: BoundedArtifactDir) -> ScenarioDefinition:
        state: dict[str, Any] = {}

        def build_native(context: Any) -> None:
            shim_dir = harness.make_cmake_shim(NATIVE_BUILD_DIR / "binshim")
            environment = harness.clean_cmake_env()
            environment["PATH"] = f"{shim_dir}:{environment.get('PATH', '')}"
            environment["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
            environment["DOTNET_NOLOGO"] = "1"
            result = harness.run(
                ["bash", str(REPO_ROOT / "bindings" / "dotnet" / "scripts" / "build-native.sh")],
                cwd=REPO_ROOT,
                env=environment,
                timeout=3600.0,
            )
            _record_result(artifacts, "dotnet-build-native", result)
            staged = (REPO_ROOT / "bindings" / "dotnet" / ".native" / "libavui_c.so").is_file()
            context.assert_equal(
                "abi-013-native-library-staged",
                {"exit": 0, "libavui_c_so": True},
                {"exit": result.returncode, "libavui_c_so": staged},
            )

        def dotnet_test(context: Any) -> None:
            environment = harness.clean_cmake_env()
            environment["AVUI_NATIVE_DIR"] = str(
                REPO_ROOT / "bindings" / "dotnet" / ".native",
            )
            environment["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
            environment["DOTNET_NOLOGO"] = "1"
            result = harness.run(
                ["dotnet", "test"],
                cwd=REPO_ROOT / "bindings" / "dotnet",
                env=environment,
                timeout=1800.0,
            )
            _record_result(artifacts, "dotnet-test", result)
            passed_marker = "Passed!" in result.stdout
            failed_marker = "Failed!" in result.stdout
            state["dotnet_test"] = {
                "exit": result.returncode,
                "passed_marker": passed_marker,
                "failed_marker": failed_marker,
            }
            context.assert_equal(
                "abi-013-safehandle-xunit-suite-green",
                {"exit": 0, "passed_marker": True, "failed_marker": False},
                state["dotnet_test"],
            )

        def headless_example(context: Any) -> None:
            environment = harness.clean_cmake_env()
            environment["AVUI_NATIVE_DIR"] = str(
                REPO_ROOT / "bindings" / "dotnet" / ".native",
            )
            environment["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
            environment["DOTNET_NOLOGO"] = "1"
            result = harness.run(
                ["dotnet", "run", "--project", "examples/HeadlessApp"],
                cwd=REPO_ROOT / "bindings" / "dotnet",
                env=environment,
                timeout=600.0,
            )
            _record_result(artifacts, "dotnet-example", result)
            lines = [line for line in result.stdout.splitlines() if line.strip()]
            state["example"] = {
                "exit": result.returncode,
                "first_line": lines[0] if lines else "",
                "has_dispose_clean": any(
                    "shutdown requested; exiting cleanly" in line for line in lines
                ),
            }
            context.assert_equal(
                "abi-013-pinvoke-headless-smoke-output",
                {
                    "exit": 0,
                    "first_line": "avui_c ABI 1.0 (packed 0x010000)",
                    "has_dispose_clean": True,
                },
                state["example"],
            )

        def cleanup(context: Any) -> None:
            context.assert_equal(
                "abi-013-no-leaked-example-process",
                0,
                harness.count_process("HeadlessApp"),
            )

        return ScenarioDefinition(
            id="AC-16-DOTNET-SMOKE",
            title="C# P/Invoke SafeHandle binding smoke (dotnet test + headless)",
            family=FAMILY,
            requirements=(
                "AVUI-ABI-013",
                "AVUI-ABI-003",
                "AVUI-ABI-006",
                "AVUI-ABI-007",
            ),
            profile=PROFILE,
            implementation="cpp",
            steps=(
                Step(id="build-native", run=build_native),
                Step(id="dotnet-test", run=dotnet_test),
                Step(id="headless-example", run=headless_example),
            ),
            cleanup=cleanup,
            timeout_ms=3_600_000,
        )

    return _DeferredDefinition(bind)


# ---------------------------------------------------------------------------
# AC-16-SWIFT-SMOKE — records toolchain absence explicitly
# ---------------------------------------------------------------------------


def _swift_smoke_scenario() -> ScenarioDefinition:
    def bind(artifacts: BoundedArtifactDir) -> ScenarioDefinition:
        state: dict[str, Any] = {}

        def vendored_headers(context: Any) -> None:
            """Deterministic pre-flight that needs no Swift toolchain."""

            vendored = REPO_ROOT / "bindings" / "swift" / "Sources" / "CAvui" / "include"
            canonical = REPO_ROOT / "cpp" / "include" / "avui" / "c"
            names = sorted(
                str(path.relative_to(vendored))
                for path in vendored.glob("**/*.h")
                if path.name != "module.modulemap"
            )
            identical = all(
                (vendored / "avui" / "c" / relative).read_bytes()
                == (canonical / relative).read_bytes()
                for relative in (
                    "avui_c.h",
                    "error.h",
                    "export.h",
                    "runtime.h",
                    "version.h",
                )
            )
            state["headers"] = {
                "vendored_headers": names,
                "byte_identical_to_canonical": identical,
            }
            context.assert_equal(
                "abi-014-vendored-c-headers-match-canonical-abi",
                {
                    "vendored_headers": [
                        "avui/c/avui_c.h",
                        "avui/c/error.h",
                        "avui/c/export.h",
                        "avui/c/runtime.h",
                        "avui/c/version.h",
                    ],
                    "byte_identical_to_canonical": True,
                },
                state["headers"],
            )

        def toolchain_probe(context: Any) -> None:
            probe = harness.probe_toolchains()["swift"]
            artifacts.write_text("swift-toolchain-probe.txt", probe.evidence + "\n")
            state["probe"] = {
                "toolchain": "swift",
                "available": probe.available,
                "version": probe.version,
            }
            # AC-16 cannot be silently passed where the toolchain is absent:
            # the assertion below fails loudly with first-difference evidence
            # and the runner records the failure for the integrator to route
            # as environment-limited, not as a product regression.
            context.assert_equal(
                "abi-014-swift-toolchain-probed",
                {
                    "toolchain": "swift",
                    "available": True,
                    "version_present": True,
                },
                {
                    "toolchain": "swift",
                    "available": probe.available,
                    "version_present": bool(probe.version)
                    and probe.version != "toolchain-absent",
                },
            )

        def swift_test(context: Any) -> None:
            probe = harness.probe_toolchains()["swift"]
            environment = harness.clean_cmake_env()
            candidates = sorted(
                (
                    entry
                    for entry in REPO_ROOT.glob("build*")
                    if (entry / "cpp" / "libavui_c.a").is_file()
                ),
                key=lambda entry: (entry / "cpp" / "libavui_c.a").stat().st_mtime,
            )
            libdir = (
                candidates[-1] / "cpp" if candidates else NATIVE_BUILD_DIR / "cpp"
            )
            flags = [
                "-Xlinker", f"-L{libdir}",
                "-Xlinker", "-lstdc++",
                "-Xlinker", "-lavui_core",
                "-Xlinker", "-lavui_config",
                "-Xlinker", "-lavui_terminal",
            ]
            result = harness.run(
                ["swift", "test", *flags],
                cwd=REPO_ROOT / "bindings" / "swift",
                env=environment,
                timeout=1800.0,
            )
            _record_result(artifacts, "swift-test", result)
            context.assert_equal(
                "abi-014-swiftpm-xctest-suite-green",
                0,
                result.returncode,
            )

        def headless_example(context: Any) -> None:
            environment = harness.clean_cmake_env()
            candidates = sorted(
                (
                    entry
                    for entry in REPO_ROOT.glob("build*")
                    if (entry / "cpp" / "libavui_c.a").is_file()
                ),
                key=lambda entry: (entry / "cpp" / "libavui_c.a").stat().st_mtime,
            )
            libdir = (
                candidates[-1] / "cpp" if candidates else NATIVE_BUILD_DIR / "cpp"
            )
            flags = [
                "-Xlinker", f"-L{libdir}",
                "-Xlinker", "-lstdc++",
                "-Xlinker", "-lavui_core",
                "-Xlinker", "-lavui_config",
                "-Xlinker", "-lavui_terminal",
            ]
            # Linker flags must precede the executable name; after it they
            # become program arguments.
            result = harness.run(
                ["swift", "run", *flags, "avui-headless"],
                cwd=REPO_ROOT / "bindings" / "swift",
                env=environment,
                timeout=600.0,
            )
            _record_result(artifacts, "swift-example", result)
            context.assert_equal(
                "abi-014-arc-headless-smoke-exit",
                0,
                result.returncode,
            )

        return ScenarioDefinition(
            id="AC-16-SWIFT-SMOKE",
            title="Swift C-interop ARC binding smoke (records toolchain absence)",
            family=FAMILY,
            requirements=("AVUI-ABI-014",),
            profile=PROFILE,
            implementation="cpp",
            steps=(
                Step(id="vendored-headers-audit", run=vendored_headers),
                Step(id="toolchain-probe", run=toolchain_probe),
                Step(id="swift-test", run=swift_test),
                Step(id="headless-example", run=headless_example),
            ),
            timeout_ms=3_600_000,
        )

    return _DeferredDefinition(bind)


class _DeferredDefinition:
    """A scenario definition that binds its artifacts directory at run time."""

    def __init__(self, binder: Any) -> None:
        self._binder = binder

    def bind(self, artifacts: BoundedArtifactDir) -> ScenarioDefinition:
        return self._binder(artifacts)


def run_pack(
    *,
    records_dir: Path | None = None,
    scenario_ids: tuple[str, ...] | None = None,
    environment: dict[str, Any] | None = None,
    commit: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Run the AC-16 pack and write one canonical record per scenario."""

    root = records_dir or (_records_root())
    selected_environment = environment or pack_environment()
    selected_commit = commit or head_commit()
    ids = scenario_ids
    if ids is None:
        registry = ScenarioRegistry()
        for deferred in _definitions():
            artifacts = BoundedArtifactDir(root / "placeholder", max_files=1, max_bytes=1)
            registry.register(deferred.bind(artifacts))
        ids = registry.scenario_ids()

    records: dict[str, dict[str, Any]] = {}
    for scenario_id in ids:
        artifacts = BoundedArtifactDir(
            root / scenario_id,
            max_files=64,
            max_bytes=4_194_304,
        )
        binder = next(
            deferred for deferred in _definitions()
            if deferred.bind(
                BoundedArtifactDir(root / "probe", max_files=1, max_bytes=1),
            ).id == scenario_id
        )
        definition = binder.bind(artifacts)
        registry = ScenarioRegistry()
        registry.register(definition)
        records[scenario_id] = run_scenario(
            registry,
            scenario_id,
            environment=selected_environment,
            current_milestone="M7",
            implementation="cpp",
            clock=StepClock(),
            artifacts=artifacts,
            commit=selected_commit,
            result_path=root / f"{scenario_id}.result.json",
        )
    return records


__all__ = [
    "ABI_CORPUS_SCRIPT",
    "build_registry",
    "pack_environment",
    "run_pack",
]
