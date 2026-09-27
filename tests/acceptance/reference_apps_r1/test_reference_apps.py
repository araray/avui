"""B07-R1 acceptance: the four data/dashboard reference applications.

Covers the "Reference-app acceptance for R1–R3" contract for the R1 set:
one obvious run command per language, one headless test per app, visible
combination of capability families, empty/loading/stale/degraded/error/
too-small handling, public installed APIs only, resource cleanup, and
scenario-family declaration (AVUI-DOC-012/013, OBS-021, MAINT-003 local
portion; Table 16.14 rows System dashboard / Log viewer / Process viewer
/ Declarative dashboard).
"""

from __future__ import annotations

import json
from typing import ClassVar

from . import (
    REFERENCE,
    load_app_module,
    load_fixture,
    native_binary,
    run_native,
)


def _tour_report(module, argv_extra: list[str] | None = None) -> dict:
    capture: list[str] = []

    class _Writer:
        def write(self, text: str) -> None:
            capture.append(text)

        def flush(self) -> None:
            return None

    import sys

    stdout = sys.stdout
    sys.stdout = _Writer()  # type: ignore[assignment]
    try:
        exit_code = module.main(["--format", "json", *(argv_extra or [])])
    finally:
        sys.stdout = stdout  # type: ignore[assignment]
    assert exit_code == 0
    return json.loads("".join(capture))


class TestSystemDashboard:
    """System dashboard (AC-RENDER/AC-DATA/AC-PERF; Table 7.20 walk)."""

    def test_python_tour_matches_shared_fixture(self) -> None:
        module = load_app_module("system_dashboard", "system_dashboard.py")
        report = _tour_report(module)
        assert report["families"] == ["AC-RENDER", "AC-DATA", "AC-PERF"]
        assert report == load_fixture(
            "system_dashboard", "system-dashboard-tour-stages.json"
        )

    def test_tour_walks_the_full_freshness_set(self) -> None:
        module = load_app_module("system_dashboard", "system_dashboard.py")
        stages = {stage["name"]: stage for stage in _tour_report(module)["stages"]}
        assert stages["loading"]["cpu"] == "loading"
        assert stages["good"]["cpu"] == "normal"
        assert stages["degraded"]["cpu"] == "degraded"
        assert stages["error-backoff"]["cpu"] == "degraded"
        assert stages["recovered"]["cpu"] == "normal"
        assert stages["memory-error"]["memory"] == "error"
        assert stages["stale"]["cpu"] == "stale"
        # Bounded retention with visible, counted overflow (AC-PERF).
        last = stages["recovered-size"]
        assert last["history"] == 8 and last["dropped"] > 0

    def test_native_tour_byte_identical(self) -> None:
        binary = native_binary("app", "system_dashboard")
        if binary is None:
            import pytest

            pytest.skip("native system_dashboard consumer not built locally")
        result = run_native(binary, "--format", "json")
        assert result.returncode == 0, result.stderr
        expected = load_fixture("system_dashboard", "system-dashboard-tour-stages.json")
        assert json.loads(result.stdout) == expected

    def test_recording_fixture_is_deterministic_and_schema_valid(
        self, tmp_path
    ) -> None:
        module = load_app_module("system_dashboard", "system_dashboard.py")
        first = tmp_path / "one.json"
        second = tmp_path / "two.json"
        assert module.main(["--record", str(first), "--format", "json"]) == 0
        assert module.main(["--record", str(second), "--format", "json"]) == 0
        assert first.read_bytes() == second.read_bytes()
        committed = (
            REFERENCE / "system_dashboard" / "recording" / "system-dashboard-tour.json"
        ).read_bytes()
        assert first.read_bytes() == committed
        document = json.loads(first.read_text())
        assert document["$schema"] == "avui.record/v1"


class TestLogViewer:
    """Log viewer (AC-DATA/AC-SEC; regex budgets, virtualization, export)."""

    def test_python_tour_matches_shared_fixture(self) -> None:
        module = load_app_module("log_viewer", "log_viewer.py")
        report = _tour_report(module)
        assert report["families"] == ["AC-DATA", "AC-SEC"]
        assert report == load_fixture("log_viewer", "log-viewer-tour-stages.json")

    def test_budget_exceeded_and_overflow_are_visible(self) -> None:
        module = load_app_module("log_viewer", "log_viewer.py")
        stages = {stage["name"]: stage for stage in _tour_report(module)["stages"]}
        # Regex budget: the catastrophic pattern aborts with the bounded
        # engine's run-level error, never a hang (AVUI-DAT-022).
        assert "budget" in stages["budget-exceeded"]["filter_error"].lower()
        # Bounded stream overflow: drops counted, retention pinned.
        flood = stages["flood"]
        assert flood["retained"] == 24 and flood["dropped"] > 0
        # Export excluded the secret-bearing column (AVUI-SER-016).
        export = self._export_summary(module)
        assert export["status"] == "completed"
        assert export["rows"] == 24
        assert export["excluded"] > 0

    def _export_summary(self, module) -> dict:
        viewer = module.LogViewer()
        try:
            viewer.providers.start("feed")
            viewer.providers.start("health")
            viewer.advance(260)
            return viewer.export()
        finally:
            viewer.shutdown()

    def test_export_writes_redacted_csv(self, tmp_path, capsys) -> None:
        module = load_app_module("log_viewer", "log_viewer.py")
        target = tmp_path / "events.csv"
        assert module.main(["--export", str(target), "--format", "json"]) == 0
        text = target.read_text()
        assert "secret-" not in text
        assert "token" not in text.splitlines()[0]
        assert len(text.strip().splitlines()) == 25  # header + 24 rows

    def test_native_tour_byte_identical(self) -> None:
        binary = native_binary("app", "log_viewer")
        if binary is None:
            import pytest

            pytest.skip("native log_viewer consumer not built locally")
        result = run_native(binary, "--format", "json")
        assert result.returncode == 0, result.stderr
        expected = load_fixture("log_viewer", "log-viewer-tour-stages.json")
        assert json.loads(result.stdout) == expected


class TestProcessViewer:
    """Process viewer (AC-DATA/AC-INPUT; selection stability, cancellation)."""

    def test_python_tour_matches_shared_fixture(self) -> None:
        module = load_app_module("process_viewer", "process_viewer.py")
        report = _tour_report(module)
        assert report["families"] == ["AC-DATA", "AC-INPUT"]
        assert report == load_fixture(
            "process_viewer", "process-viewer-tour-stages.json"
        )

    def test_selection_and_cursor_survive_sort_filter_and_failure(self) -> None:
        module = load_app_module("process_viewer", "process_viewer.py")
        stages = {stage["name"]: stage for stage in _tour_report(module)["stages"]}
        selected = stages["selected"]
        assert selected["selection"] == [1005, 1006]
        for later in (
            stages["re-sorted"],
            stages["filtered"],
            stages["probe-timeout"],
            stages["cancelled"],
        ):
            assert later["selection"] == [1005, 1006]
            assert later["cursor"] == 1005
        assert stages["filtered"]["visible"] == 3
        # Slow-probe cancellation: timeout keeps last-good rows, the
        # explicit stop leaves the provider STOPPED with rows retained.
        assert stages["probe-timeout"]["provider"] == "DEGRADED"
        assert stages["stale"]["provider"] == "STALE"
        assert stages["cancelled"]["provider"] == "STOPPED"
        assert stages["cancelled"]["rows"] == 8

    def test_native_tour_byte_identical(self) -> None:
        binary = native_binary("app", "process_viewer")
        if binary is None:
            import pytest

            pytest.skip("native process_viewer consumer not built locally")
        result = run_native(binary, "--format", "json")
        assert result.returncode == 0, result.stderr
        expected = load_fixture("process_viewer", "process-viewer-tour-stages.json")
        assert json.loads(result.stdout) == expected

    def test_record_fixture_deterministic(self, tmp_path) -> None:
        module = load_app_module("process_viewer", "process_viewer.py")
        first = tmp_path / "one.json"
        second = tmp_path / "two.json"
        assert module.main(["--record", str(first), "--format", "json"]) == 0
        assert module.main(["--record", str(second), "--format", "json"]) == 0
        committed = (
            REFERENCE / "process_viewer" / "recording" / "process-viewer-tour.json"
        ).read_bytes()
        assert first.read_bytes() == second.read_bytes() == committed


class TestDeclarativeDashboard:
    """Declarative dashboard (AC-CONFIG; one document, both runners)."""

    DOCUMENT = REFERENCE / "declarative_dashboard" / "dashboard.yaml"
    TRUST_PROBE = (
        REFERENCE / "declarative_dashboard" / "fixtures" / "trust-command.yaml"
    )

    def _cli(self, argv: list[str]) -> tuple[int, str, str]:
        import contextlib
        import io

        from avui.cli import main as cli_main

        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_document_validates_under_python_runner(self) -> None:
        code, out, err = self._cli(["validate", str(self.DOCUMENT)])
        assert code == 0, err
        assert "valid" in out

    def test_render_once_frame_matches_canonical_fixture(self, tmp_path) -> None:
        # The file provider path is document-relative: run from the
        # document's directory like the README documents.
        import contextlib
        import io
        import os

        from avui.cli import main as cli_main

        out = io.StringIO()
        err = io.StringIO()
        cwd = os.getcwd()
        os.chdir(self.DOCUMENT.parent)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli_main(
                    [
                        "run",
                        "dashboard.yaml",
                        "--render-once",
                        "--profile",
                        "dashboard",
                        "--trust",
                        "trusted",
                    ]
                )
        finally:
            os.chdir(cwd)
        assert code == 0, err.getvalue()
        frame = "\n".join(
            line for line in out.getvalue().splitlines() if "avui:" not in line
        )
        expected = (
            (
                REFERENCE
                / "declarative_dashboard"
                / "fixtures"
                / "dashboard-render-once.txt"
            )
            .read_text()
            .rstrip("\n")
        )
        assert frame.rstrip("\n") == expected

    def test_restricted_trust_refuses_executable_document(self) -> None:
        code, _stdout, err = self._cli(["run", str(self.TRUST_PROBE), "--render-once"])
        assert code == 1
        assert "AVC-REGISTRY-PROFILE-DENIED" in err

    def test_inspection_never_requires_trust(self) -> None:
        code, _out, err = self._cli(["inspect", str(self.TRUST_PROBE)])
        assert code == 0, err
        code, _out, err = self._cli(["explain-layout", str(self.TRUST_PROBE)])
        assert code == 0, err

    def test_native_runner_parity(self) -> None:
        runner = native_binary("runner", "avui-run")
        if runner is None:
            import pytest

            pytest.skip("native avui-run runner not built locally")
        validate = run_native(runner, "validate", str(self.DOCUMENT))
        assert validate.returncode == 0, validate.stderr
        native = run_native(
            runner,
            "run",
            str(self.DOCUMENT),
            "--render-once",
            "--profile",
            "dashboard",
            "--trust",
            "trusted",
        )
        assert native.returncode == 0, native.stderr
        expected = (
            (
                REFERENCE
                / "declarative_dashboard"
                / "fixtures"
                / "dashboard-render-once.txt"
            )
            .read_text()
            .rstrip("\n")
        )
        frame = "\n".join(
            line for line in native.stdout.splitlines() if "avui:" not in line
        )
        assert frame.rstrip("\n") == expected
        # The trust gate behaves identically on the native runner.
        refused = run_native(runner, "run", str(self.TRUST_PROBE), "--render-once")
        assert refused.returncode == 1
        assert "AVC-REGISTRY-PROFILE-DENIED" in refused.stdout + refused.stderr

    def test_native_tour_fixture(self) -> None:
        binary = native_binary("app", "record_tour")
        if binary is None:
            import pytest

            pytest.skip("native record_tour consumer not built locally")
        result = run_native(binary, str(self.DOCUMENT), "--format", "json")
        assert result.returncode == 0, result.stderr
        expected = load_fixture("declarative_dashboard", "declarative-tour-stages.json")
        assert json.loads(result.stdout) == expected


class TestReferenceAppContract:
    """The R1 acceptance contract that spans all four apps."""

    APPS: ClassVar[dict[str, tuple[str, str]]] = {
        "system_dashboard": ("system_dashboard.py", "system_dashboard"),
        "log_viewer": ("log_viewer.py", "log_viewer"),
        "process_viewer": ("process_viewer.py", "process_viewer"),
    }

    def test_every_app_declares_scenario_families(self) -> None:
        for app, (program, _) in self.APPS.items():
            text = (REFERENCE / app / "python" / program).read_text()
            assert "Scenario families" in text, app
            assert "AVUI-DOC-013" in text, app
        text = (REFERENCE / "declarative_dashboard" / "README.md").read_text()
        assert "AVUI-DOC-013" in text

    def test_every_app_has_readme_fixture_and_recording(self) -> None:
        for app in (*self.APPS, "declarative_dashboard"):
            directory = REFERENCE / app
            assert (directory / "README.md").is_file(), app
            assert any((directory / "fixtures").iterdir()), app
            assert any((directory / "recording").iterdir()), app

    def test_apps_use_only_public_imports(self) -> None:
        for app, (program, _) in self.APPS.items():
            text = (REFERENCE / app / "python" / program).read_text()
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith(("from avui", "import avui")):
                    assert "python.avui" not in stripped
                    assert ".." not in stripped
