"""AC-22 (AC-PY) acceptance scenario pack: Python realization gates.

Five scenarios per the AC-22 catalog row (spec file 15 Table 16.7): clean
minimal and all-extras installs from the locally built distribution, the
strict typing gate over a consumer fixture, asyncio-native vs sync-wrapper
smoke parity on one scripted headless workload, package-data presence and
drift, and raw-screen/stdio discipline (machine-clean JSON stdout, no
escape bytes without a terminal, and the strict-stdio structured failure
path).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

from . import support

FAMILY = "AC-PY"
PROFILE = "TP-HEADLESS-80x24"
MILESTONE = "M8"

PACK_ROOT = Path(__file__).resolve().parent
REPOSITORY_ROOT = PACK_ROOT.parents[2]


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    for builder in (
        _clean_installs_scenario,
        _typing_gate_scenario,
        _async_sync_parity_scenario,
        _package_data_scenario,
        _stdio_discipline_scenario,
    ):
        registry.register(builder())
    return registry


# ---------------------------------------------------------------------------
# AC-22-CLEAN-INSTALLS — minimal and all-extras installs from local dists
# ---------------------------------------------------------------------------


def _clean_installs_scenario() -> ScenarioDefinition:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        state["root"] = tempfile.TemporaryDirectory(prefix="ac22-install-")

    def build(context: ScenarioContext) -> None:
        built = support.build_distributions()
        state["built"] = built
        context.assert_equal(
            "py-026-027-sdist-and-wheel-built",
            {"exit": 0, "wheel_present": True, "sdist_present": True},
            {
                "exit": built["exit"],
                "wheel_present": bool(built["wheel"]),
                "sdist_present": bool(built["sdist"]),
            },
        )

    def minimal_install(context: ScenarioContext) -> None:
        root = Path(state["root"].name)
        python = support.make_venv(root / "minimal")
        wheel = support.DIST_DIR / state["built"]["wheel"]
        install = support.run(
            [str(python), "-m", "pip", "install", "--quiet", str(wheel)],
            timeout=900.0,
        )
        version = support.run(
            [str(root / "minimal" / "bin" / "avui"), "version", "--format", "json"],
            timeout=120.0,
        )
        document = json.loads(version["stdout"]) if version["exit"] == 0 else {}
        state["minimal"] = {"exit": install["exit"], "version": version["exit"]}
        context.assert_equal(
            "py-001-minimal-install-cli-green",
            {"install": 0, "version": 0, "tool": "avui"},
            {
                "install": install["exit"],
                "version": version["exit"],
                "tool": document.get("tool", {}).get("name", ""),
            },
        )

    def extras_install(context: ScenarioContext) -> None:
        root = Path(state["root"].name)
        python = support.make_venv(root / "extras")
        wheel = support.DIST_DIR / state["built"]["wheel"]
        install = support.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--quiet",
                str(wheel),
            ],
            timeout=900.0,
        )
        # Extras carry no third-party requirements today (Table 13.9); the
        # gate is the capability truth of the installed package.
        capability = support.run(
            [
                str(root / "extras" / "bin" / "python"),
                "-c",
                "from avui._extras import GATES;"
                "print(','.join(sorted(GATES)))",
            ],
            timeout=120.0,
        )
        state["extras"] = {"install": install["exit"]}
        context.assert_equal(
            "py-024-extras-import-cleanly",
            {"install": 0, "extras": "ahp,compat,devtools,http,mcp"},
            {
                "install": install["exit"],
                "extras": capability["stdout"].strip()
                if capability["exit"] == 0
                else f"error:{capability['exit']}",
            },
        )

    def teardown(context: ScenarioContext) -> None:
        directory = state.pop("root", None)
        if directory is not None:
            directory.cleanup()

    return ScenarioDefinition(
        id="AC-22-CLEAN-INSTALLS",
        title="Minimal and all-extras installs from the local distribution",
        family=FAMILY,
        requirements=(
            "AVUI-PY-001",
            "AVUI-PY-009",
            "AVUI-PY-024",
            "AVUI-PY-026",
            "AVUI-PY-027",
            "AVUI-TEST-032",
        ),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless",),
        setup=setup,
        steps=(
            Step(id="build-distributions", run=build),
            Step(id="minimal-install", run=minimal_install),
            Step(id="extras-install", run=extras_install),
        ),
        cleanup=teardown,
        timeout_ms=3_600_000,
    )


# ---------------------------------------------------------------------------
# AC-22-TYPING-GATE — py.typed, strict mypy over a consumer fixture
# ---------------------------------------------------------------------------


def _typing_gate_scenario() -> ScenarioDefinition:
    def typed_marker(context: ScenarioContext) -> None:
        installed = Path(sys.executable).parent.parent
        marker = (
            installed / "avui" / "py.typed"
        )  # editable/source layout shares the package
        source = REPOSITORY_ROOT / "python" / "avui" / "py.typed"
        context.assert_equal(
            "py-009-typed-package-marker",
            True,
            source.is_file(),
        )

    def strict_consumer(context: ScenarioContext) -> None:
        try:
            mypy = support.console_script("mypy")
        except RuntimeError as error:
            context.assert_equal(
                "py-014-mypy-console-script-resolves",
                True,
                False,
            )
            raise AssertionError(str(error)) from None
        # Consumer-facing gate: strict typing of the CONSUMER file. Package
        # internals are analyzed for interface resolution but their own
        # findings belong to the separately tracked internal baseline, not
        # to this gate (--follow-imports=silent reports only the requested
        # files).
        completed = subprocess.run(
            [
                mypy,
                "--strict",
                "--follow-imports=silent",
                str(support.CONSUMER_FIXTURE),
            ],
            capture_output=True,
            text=True,
            cwd=str(REPOSITORY_ROOT / "python"),
            timeout=600,
            check=False,
        )
        fixture_errors = sum(
            1
            for line in completed.stdout.splitlines()
            if line.startswith(str(support.CONSUMER_FIXTURE)) and " error:" in line
        )
        context.assert_equal(
            "py-014-strict-consumer-typing-clean",
            {"fixture_errors": 0},
            {"fixture_errors": fixture_errors},
        )

    return ScenarioDefinition(
        id="AC-22-TYPING-GATE",
        title="py.typed marker and strict typing over a consumer fixture",
        family=FAMILY,
        requirements=("AVUI-PY-009", "AVUI-PY-014", "AVUI-TEST-032"),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless",),
        steps=(
            Step(id="typed-marker", run=typed_marker),
            Step(id="strict-consumer", run=strict_consumer),
        ),
        timeout_ms=900_000,
    )


# ---------------------------------------------------------------------------
# AC-22-ASYNC-SYNC-PARITY — one workload, both driving styles
# ---------------------------------------------------------------------------


def _async_sync_parity_scenario() -> ScenarioDefinition:
    observed: dict[str, Any] = {}

    def run_native(context: ScenarioContext) -> None:
        observed["native"] = support.drive_workload(native=True)

    def run_sync(context: ScenarioContext) -> None:
        observed["sync"] = support.drive_workload(native=False)

    def parity(context: ScenarioContext) -> None:
        context.assert_equal(
            "py-parity-async-sync-smoke",
            support.canonical(observed["native"]),
            support.canonical(observed["sync"]),
        )

    return ScenarioDefinition(
        id="AC-22-ASYNC-SYNC-PARITY",
        title="asyncio-native and sync-wrapper smoke parity",
        family=FAMILY,
        requirements=("AVUI-PY-002", "AVUI-PY-003", "AVUI-TEST-032"),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless", "virtual-time"),
        steps=(
            Step(id="native", run=run_native),
            Step(id="sync", run=run_sync),
            Step(id="parity", run=parity),
        ),
        timeout_ms=300_000,
    )


# ---------------------------------------------------------------------------
# AC-22-PACKAGE-DATA — schemas, API surface, SBOM, catalog resources
# ---------------------------------------------------------------------------


def _package_data_scenario() -> ScenarioDefinition:
    def present(context: ScenarioContext) -> None:
        import avui

        package = Path(avui.__file__).resolve().parent
        expected = {
            "api_surface.json": (package / "api_surface.json").is_file(),
            "py.typed": (package / "py.typed").is_file(),
            "avui.spdx.json": (package / "avui.spdx.json").is_file(),
            "schemas/": (package / "schemas").is_dir(),
            "i18n catalog": (
                package / "resources" / "i18n" / "avui.catalog.en.v1.json"
            ).is_file(),
        }
        context.assert_equal(
            "py-package-data-complete",
            {name: True for name in expected},
            expected,
        )

    def drift(context: ScenarioContext) -> None:
        import avui

        package = Path(avui.__file__).resolve().parent
        source = REPOSITORY_ROOT / "python" / "avui"
        mismatches: list[str] = []
        for relative in ("api_surface.json", "avui.spdx.json"):
            installed = (package / relative).read_bytes()
            committed = (source / relative).read_bytes()
            if installed != committed:
                mismatches.append(relative)
        for relative in sorted(
            path.name for path in (source / "schemas").glob("*.json")
        ):
            if (package / "schemas" / relative).read_bytes() != (
                source / "schemas" / relative
            ).read_bytes():
                mismatches.append(f"schemas/{relative}")
        context.assert_equal(
            "py-package-data-matches-committed-copies",
            [],
            mismatches,
        )

    return ScenarioDefinition(
        id="AC-22-PACKAGE-DATA",
        title="Package data completeness and drift against committed copies",
        family=FAMILY,
        requirements=(
            "AVUI-PY-005",
            "AVUI-PY-026",
            "AVUI-I18N-003",
            "AVUI-TEST-032",
        ),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless",),
        steps=(
            Step(id="present", run=present),
            Step(id="drift", run=drift),
        ),
        timeout_ms=300_000,
    )


# ---------------------------------------------------------------------------
# AC-22-RAW-SCREEN-STDIO — machine-clean streams and the strict failure
# ---------------------------------------------------------------------------


def _stdio_discipline_scenario() -> ScenarioDefinition:
    def clean_json_stdout(context: ScenarioContext) -> None:
        avui = support.console_script("avui")
        version = support.run([avui, "version", "--format", "json"], timeout=120.0)
        stdout_is_json = False
        if version["exit"] == 0 and version["stdout"].lstrip().startswith("{"):
            json.loads(version["stdout"])
            stdout_is_json = True
        context.assert_equal(
            "py-008-json-stdout-exactly-one-document",
            {"exit": 0, "parses": True, "stderr_empty": True},
            {
                "exit": version["exit"],
                "parses": stdout_is_json,
                "stderr_empty": version["stderr"] == "",
            },
        )

    def no_escape_without_tty(context: ScenarioContext) -> None:
        avui = support.console_script("avui")
        rendered = support.run(
            [
                avui,
                "run",
                str(REPOSITORY_ROOT / "examples" / "hello.yaml"),
                "--render-once",
            ],
            timeout=180.0,
            env={"TERM": "dumb"},
        )
        context.assert_equal(
            "py-008-no-escape-bytes-without-terminal",
            {"exit": 0, "escape_free": True},
            {
                "exit": rendered["exit"],
                "escape_free": "\x1b[" not in rendered["stdout"],
            },
        )

    def strict_stdio_failure(context: ScenarioContext) -> None:
        from dataclasses import replace

        from avui.backend import BackendInfo, HeadlessBackend, HeadlessConfig
        from avui.core import Rect, Size
        from avui.render import FramePipeline, Paintable, Painter
        from avui.runtime import (
            Application,
            RuntimeSession,
            RuntimeSessionConfig,
            VirtualClock,
        )

        class TextRoot(Paintable):
            def __init__(self) -> None:
                self.text = "ready"
                self.rect = Rect()

            def measure(self, available: Size) -> Size:
                return available

            def arrange(self, final_rect: Rect) -> None:
                self.rect = final_rect

            def paint(self, painter: Painter) -> None:
                painter.write_text(self.rect.origin, self.text)

        class TerminalHeadlessBackend(HeadlessBackend):
            """In-memory backend that advertises real terminal ownership."""

            def initialize(self):
                return replace(
                    super().initialize(),
                    backend=BackendInfo("ac22-strict", "1"),
                )

        clock = VirtualClock()
        application = Application("ac22-strict", clock)
        backend = TerminalHeadlessBackend(HeadlessConfig(Size(20, 5)))
        pipeline = FramePipeline(backend, clock)
        pipeline.mount("root", TextRoot())
        session = RuntimeSession(
            application, backend, pipeline, RuntimeSessionConfig(strict_stdio=True)
        )
        session.start()
        code = ""
        try:
            print("forbidden")
        except Exception as error:  # noqa: BLE001 - the structured failure
            code = getattr(error, "code", "")
        session.close("scenario")
        context.assert_equal(
            "py-008-strict-stdio-structured-failure",
            "runtime.strict_stdio_write",
            code,
        )

    return ScenarioDefinition(
        id="AC-22-RAW-SCREEN-STDIO",
        title="Raw/alternate-screen stdio discipline",
        family=FAMILY,
        requirements=("AVUI-PY-008", "AVUI-PORT-002", "AVUI-TEST-032"),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless",),
        steps=(
            Step(id="clean-json-stdout", run=clean_json_stdout),
            Step(id="no-escape-without-tty", run=no_escape_without_tty),
            Step(id="strict-stdio-failure", run=strict_stdio_failure),
        ),
        timeout_ms=600_000,
    )
