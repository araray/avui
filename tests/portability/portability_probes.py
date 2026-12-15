#!/usr/bin/env python3
"""Local portability / degraded-profile probe corpus (swarm B06-P1).

Exercises the native runner (``avui-run``) under the degraded environments of
AVUI-PORT-003..008 with strictly bounded runtimes: every probe has a wall-clock
budget and classifies a breach as a ``hang`` failure, so "degrade-never-hang,
never-crash" is measured, not assumed. The probe corpus is deliberately
stdlib-only and runs only on POSIX hosts with a usable ``pty`` module; the
BCK-022 performance stage is the one exception — it lazily imports
``backend_performance`` (same directory), which loads the repository's Python
``avui`` package.

Probe classes:
- capability-profile probes: run ``avui-run doctor`` on a PTY (or with pipes)
  and assert the reported ``avui.caps/v1`` profile against the environment
  actually presented (TERM ladder, NO_COLOR, locale, missing terminfo);
- behavioral probes: run ``avui-run run`` on a PTY, drive it with the fixture
  quit key (Ctrl+X), and assert bounded startup/teardown plus the render-once
  refusal for TERM=dumb;
- degraded-infrastructure probes: read-only/unavailable state directories,
  denied process spawn, zero/narrow geometry, non-TTY stdin/stdout.

Usage:
    python3 tests/portability/portability_probes.py \
        --runner /path/to/avui-run [--out results/local.json]

Exit code 0 iff every applicable probe passed. A ``skip`` (host lacks a
prerequisite) is recorded and does not fail the run.
"""

from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import platform
import re
import select
import struct
import subprocess
import sys
import termios
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, cast

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"

# Every probe stage gets this budget; a probe that exceeds it fails with
# status "hang" rather than blocking the corpus.
DEFAULT_TIMEOUT_S = 25.0


@dataclass
class Outcome:
    name: str
    status: str  # pass | fail | skip | hang
    requirements: tuple[str, ...]
    detail: str = ""
    observed: dict[str, Any] | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "requirements": list(self.requirements),
            "detail": self.detail,
            "observed": self.observed or {},
        }


class Runner:
    """Bounded native-runner invocation helpers (PTY and pipe modes)."""

    def __init__(self, binary: Path, workdir: Path, home: Path) -> None:
        self.binary = binary
        self.workdir = workdir
        self.home = home
        self.stderr_log = workdir / "probe-stderr.log"

    def env(self, **overrides: str) -> dict[str, str]:
        # Deliberately minimal: PATH plus explicit terminal/locale variables,
        # so ambient session state cannot mask a degradation.
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.home),
            "TMPDIR": str(self.workdir),
        }
        env.update(overrides)
        return env

    def run_piped(
        self, args: list[str], env: dict[str, str], timeout: float
    ) -> tuple[Any, str, str]:
        """Run with pipes on stdin/stdout/stderr. Returns (status, out, err)."""
        try:
            proc = subprocess.run(
                [str(self.binary), *args],
                input=b"",
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=str(self.workdir),
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return "timeout", "", ""
        return (
            proc.returncode,
            proc.stdout.decode("utf-8", "replace"),
            proc.stderr.decode("utf-8", "replace"),
        )

    def run_pty(
        self,
        args: list[str],
        env: dict[str, str],
        timeout: float,
        *,
        rows: int = 24,
        cols: int = 80,
        quit_key: bytes = b"\x18",
        quit_delay: float = 1.5,
    ) -> tuple[Any, str, str]:
        """Run on a private PTY, send the quit key, collect all output.

        Returns (status, combined-output, stderr-only). Status is the exit
        code, ``timeout`` when the budget was breached, or a negative int when
        the child died from a signal (crash).
        """
        import pty

        master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            proc = subprocess.Popen(
                [str(self.binary), *args],
                stdin=slave,
                stdout=slave,
                stderr=self.stderr_log.open("wb"),
                env=env,
                cwd=str(self.workdir),
            )
            os.close(slave)
            output = b""
            if quit_key:
                time.sleep(quit_delay)
                os.write(master, quit_key)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and proc.poll() is None:
                ready, _, _ = select.select([master], [], [], 0.2)
                if ready:
                    try:
                        output += os.read(master, 65536)
                    except OSError:
                        break
            try:
                code: Any = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                code = "timeout"
            # Final drain: output written between the last select and exit.
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.1)
                if not ready:
                    break
                try:
                    output += os.read(master, 65536)
                except OSError:
                    break
            stderr = self.stderr_log.read_bytes().decode("utf-8", "replace")
            combined = output.decode("utf-8", "replace") + stderr
            return code, combined, stderr
        finally:
            os.close(master)


def caps_json(output: str) -> dict[str, Any] | None:
    """Extract the doctor report's embedded avui.caps/v1 profile."""
    start = output.find('"capabilities":{"$schema"')
    if start < 0:
        return None
    brace = output.find("{", start)
    depth = 0
    for index in range(brace, len(output)):
        if output[index] == "{":
            depth += 1
        elif output[index] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(output[brace : index + 1])
                except json.JSONDecodeError:
                    return None
    return None


HELLO = str(FIXTURES / "portability-hello.yaml")
SPAWN = str(FIXTURES / "spawn-denied.yaml")


def probe_term_dumb_refuses_interactive(runner: Runner) -> Outcome:
    """AVUI-PORT-002/005: TERM=dumb never enters interactive acquisition."""
    name = "profile.term-dumb-refuses-interactive"
    code, output, _ = runner.run_pty(
        ["run", HELLO], runner.env(TERM="dumb"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-002", "AVUI-PORT-005"))
    ok = (
        code == 0
        and "render-once/plain-text mode" in output
        and "?1049h" not in output  # no alternate-screen acquisition
        and "AVUI is running" in output
    )
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-002", "AVUI-PORT-005"),
        f"exit={code}",
        {"render_once_notice": "render-once/plain-text mode" in output},
    )


def probe_term_dumb_render_once(runner: Runner) -> Outcome:
    """AVUI-PORT-005: TERM=dumb pipes render exactly one plain-text frame."""
    name = "profile.term-dumb-render-once"
    code, stdout, stderr = runner.run_piped(
        ["run", HELLO], runner.env(TERM="dumb"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-005",))
    plain = "AVUI is running" in stdout and "\x1b" not in stdout
    return Outcome(
        name,
        "pass" if code == 0 and plain else "fail",
        ("AVUI-PORT-005",),
        f"exit={code}",
        {"plain_text": plain, "notice": "render-once" in stderr},
    )


def probe_no_color(runner: Runner) -> Outcome:
    """AVUI-PORT-003: NO_COLOR forces monochrome capability truth."""
    name = "profile.no-color"
    code, output, _ = runner.run_pty(
        ["doctor"], runner.env(TERM="xterm-256color", NO_COLOR="1"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-003",))
    color = (caps_json(output) or {}).get("color", {})
    ok = code == 0 and color.get("no_color") is True
    return Outcome(name, "pass" if ok else "fail", ("AVUI-PORT-003",), f"exit={code}", {"color": color})


def probe_color_ladder(runner: Runner) -> Outcome:
    """AVUI-PORT-003: the color ladder tracks TERM truthfully."""
    name = "profile.color-ladder"
    ladder = {
        "xterm-256color": ("256", "truecolor"),
        "xterm": ("8", "16"),
        "vt100": ("mono", "8"),
    }
    observed: dict[str, Any] = {}
    ok = True
    for term, allowed in ladder.items():
        code, output, _ = runner.run_pty(
            ["doctor"], runner.env(TERM=term), DEFAULT_TIMEOUT_S
        )
        if code == "timeout":
            return Outcome(name, "hang", ("AVUI-PORT-003",))
        color = (caps_json(output) or {}).get("color", {})
        observed[term] = {"exit": code, "level": color.get("level")}
        if code != 0 or color.get("level") not in allowed:
            ok = False
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-003",),
        "TERM ladder levels must be within the documented set",
        observed,
    )


def probe_color_override(runner: Runner) -> Outcome:
    """AVUI-PORT-003/004: explicit --colors overrides are honored."""
    name = "profile.color-override"
    observed: dict[str, Any] = {}
    ok = True
    for level in ("16", "mono", "truecolor"):
        code, output, stderr = runner.run_pty(
            ["run", HELLO, "--colors", level],
            runner.env(TERM="xterm-256color"),
            DEFAULT_TIMEOUT_S,
        )
        if code == "timeout":
            return Outcome(name, "hang", ("AVUI-PORT-003", "AVUI-PORT-004"))
        observed[level] = {
            "exit": code,
            "emitted_fg_color": bool(re.search(r"\x1b\[3[0-7]m", output)),
        }
        if code != 0:
            ok = False
        if level == "mono" and re.search(r"\x1b\[3[0-7]m", output):
            ok = False  # mono must not emit foreground-color SGR codes
        del stderr
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-003", "AVUI-PORT-004"),
        "--colors overrides accepted; mono emits no color SGR",
        observed,
    )


def probe_c_locale_ascii(runner: Runner) -> Outcome:
    """AVUI-PORT-006: LC_ALL=C render-once frames stay byte-safe."""
    name = "locale.c-ascii"
    code, stdout, _ = runner.run_piped(
        ["run", HELLO, "--render-once"],
        runner.env(TERM="dumb", LC_ALL="C", LANG="C"),
        DEFAULT_TIMEOUT_S,
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-006",))
    body = stdout.split("\n", 2)[-1] if stdout.count("\n") >= 2 else stdout
    # The contract requires ASCII-safe degradation of the frame the runner
    # composes and no crash/hang; provider text is user data, not chrome.
    ascii_safe = all(ord(ch) < 128 for ch in body)
    return Outcome(
        name,
        "pass" if code == 0 and ascii_safe else "fail",
        ("AVUI-PORT-006",),
        f"exit={code}",
        {"ascii_only_frame": ascii_safe},
    )


def probe_c_locale_width_invariant(runner: Runner) -> Outcome:
    """AVUI-PORT-006: measure/paint width consistency under LC_ALL=C."""
    name = "locale.width-invariant"
    widths: dict[str, Any] = {}
    ok = True
    for cols in (40, 80):
        code, stdout, _ = runner.run_piped(
            ["run", HELLO, "--render-once"],
            runner.env(TERM="dumb", LC_ALL="C", LANG="C", COLUMNS=str(cols)),
            DEFAULT_TIMEOUT_S,
        )
        if code == "timeout":
            return Outcome(name, "hang", ("AVUI-PORT-006",))
        lines = [line for line in stdout.splitlines() if line.strip()]
        longest = max((len(line) for line in lines), default=0)
        widths[f"cols-{cols}"] = {"exit": code, "longest_line": longest}
        if code != 0 or longest > cols:
            ok = False
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-006",),
        "render-once frames honor the terminal width under LC_ALL=C",
        widths,
    )


def probe_non_tty_render_once(runner: Runner) -> Outcome:
    """AVUI-PORT-002/003: interactive acquisition without a TTY refuses.

    With TERM not dumb, a pipe-attached stdin/stdout must not hang: the
    runner refuses interactive acquisition with a bounded diagnostic (exit 2,
    "input and output must both be terminals") and restores the screen.
    """
    name = "non-tty.render-once"
    code, stdout, stderr = runner.run_piped(
        ["run", HELLO], runner.env(TERM="xterm-256color"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-002", "AVUI-PORT-003"))
    fatal = "fatal error" in (stdout + stderr)
    detail = ""
    match = re.search(r"crash report: (\S+)", stdout + stderr)
    if match and Path(match.group(1)).exists():
        try:
            report = json.loads(Path(match.group(1)).read_text(encoding="utf-8"))
            detail = report["exceptionChain"][0]["summary"]
        except (OSError, ValueError, KeyError, IndexError):
            detail = ""
    refusal = "must both be terminals" in detail
    ok = code != 0 and fatal and refusal
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-002", "AVUI-PORT-003"),
        "non-TTY interactive acquisition refuses bounded (AVUI-PORT-002)",
        {"exit": code, "crash_detail": detail},
    )


def probe_non_tty_interactive_refusal(runner: Runner) -> Outcome:
    """AVUI-PORT-002/003: the CLI stays healthy on pipes (usage errors close)."""
    name = "non-tty.interactive-refusal"
    code, _, stderr = runner.run_piped(
        ["run", HELLO, "--no-such-flag"],
        runner.env(TERM="xterm-256color"),
        DEFAULT_TIMEOUT_S,
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-002", "AVUI-PORT-003"))
    ok = code == 2 and "unknown option" in stderr.lower()
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-002", "AVUI-PORT-003"),
        "invalid flag on pipes yields bounded usage error, not a hang",
        {"exit": code},
    )


def probe_missing_terminfo(runner: Runner) -> Outcome:
    """AVUI-PORT-003: discovery survives an unusable terminfo database."""
    name = "env.missing-terminfo"
    code, output, _ = runner.run_pty(
        ["doctor"],
        runner.env(TERM="xterm-256color", TERMINFO="/nonexistent", TERMINFO_DIRS=""),
        DEFAULT_TIMEOUT_S,
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-003",))
    color = (caps_json(output) or {}).get("color", {})
    ok = code == 0 and color.get("level") in ("256", "truecolor", "8", "16", "mono")
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-003",),
        "discovery produced a profile without terminfo access",
        {"exit": code, "level": color.get("level")},
    )


def probe_missing_ncurses(runner: Runner) -> Outcome:
    """AVUI-PORT-008: the runner runs without ncurses linkage (compile probe).

    The default build excludes the optional ncurses backend; this probe
    verifies the produced runner does not link ncurses and still serves
    render-once paths.
    """
    name = "env.missing-ncurses"
    if sys.platform != "linux":
        return Outcome(name, "skip", ("AVUI-PORT-008",), "ldd unavailable off-linux")
    try:
        ldd = subprocess.run(
            ["ldd", str(runner.binary)],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return Outcome(name, "skip", ("AVUI-PORT-008",), "ldd failed")
    linked = ldd.stdout.decode("utf-8", "replace")
    # The ANSI/VT backend reads terminfo through libtinfo; the optional
    # ncurses backend (AVUI_BACKEND_NCURSES, off by default) must not be
    # linked into the default runner.
    ncurses_free = "libncurses" not in linked
    code, stdout, _ = runner.run_piped(
        ["run", HELLO, "--render-once"], runner.env(TERM="dumb"), DEFAULT_TIMEOUT_S
    )
    ok = ncurses_free and code == 0 and "AVUI is running" in stdout
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-008",),
        "no libncurses linkage in the default runner; render-once still works",
        {"ncurses_linked": not ncurses_free, "exit": code},
    )


def probe_narrow_geometry(runner: Runner) -> Outcome:
    """AVUI-PORT-004: minimum-size (2x10) sessions stay usable and bounded.

    Below the minimum size the runner paints a truncated "terminal too
    small" indicator instead of crashing or hanging, and still honors the
    quit key.
    """
    name = "geometry.narrow"
    code, output, _ = runner.run_pty(
        ["run", HELLO], runner.env(TERM="xterm-256color"), DEFAULT_TIMEOUT_S, rows=2, cols=10
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-004",))
    indicator = "terminal t" in output  # truncated "terminal too small"
    return Outcome(
        name,
        "pass" if code == 0 and indicator else "fail",
        ("AVUI-PORT-004",),
        "2x10 shows the too-small indicator and quits cleanly",
        {"exit": code, "indicator": indicator},
    )


def probe_zero_geometry(runner: Runner) -> Outcome:
    """AVUI-PORT-004: zero-sized terminals fail bounded with a diagnostic."""
    name = "geometry.zero"
    code, output, stderr = runner.run_pty(
        ["run", HELLO], runner.env(TERM="xterm-256color"), DEFAULT_TIMEOUT_S, rows=0, cols=0
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-004",))
    ok = code in (1, 2) and "fatal error" in (stderr + output) and "?1049l" in output
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-004",),
        f"exit={code}",
        {"screen_restored": "?1049l" in output},
    )


def probe_readonly_state(runner: Runner) -> Outcome:
    """AVUI-PORT-003/008: read-only state/cache directories degrade clearly."""
    name = "state.readonly"
    readonly = runner.workdir / "readonly-state"
    readonly.mkdir(exist_ok=True)
    os.chmod(readonly, 0o500)
    try:
        code, output, _ = runner.run_piped(
            ["doctor"],
            runner.env(XDG_STATE_HOME=str(readonly), XDG_CACHE_HOME=str(readonly)),
            DEFAULT_TIMEOUT_S,
        )
        if code == "timeout":
            return Outcome(name, "hang", ("AVUI-PORT-003", "AVUI-PORT-008"))
        flagged = code == 0 and '"healthy":false' in output and "paths.permissions" in output
        run_code, run_out, _ = runner.run_pty(
            ["run", HELLO],
            runner.env(TERM="xterm-256color", XDG_STATE_HOME=str(readonly)),
            DEFAULT_TIMEOUT_S,
        )
        ok = flagged and run_code == 0 and "AVUI is running" in run_out
        return Outcome(
            name,
            "pass" if ok else "fail",
            ("AVUI-PORT-003", "AVUI-PORT-008"),
            "doctor flags the path; an interactive run stays usable and bounded",
            {"doctor_exit": code, "run_exit": run_code},
        )
    finally:
        os.chmod(readonly, 0o700)


def probe_unavailable_state(runner: Runner) -> Outcome:
    """AVUI-PORT-008: an unusable state root is reported, not fatal."""
    name = "state.unavailable"
    code, output, _ = runner.run_piped(
        ["doctor"], runner.env(XDG_STATE_HOME="/proc/avui-probe-nonexistent"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-008",))
    ok = code == 0 and '"name":"state"' in output and '"healthy":false' in output
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-008",),
        f"exit={code}",
        {"flagged": '"healthy":false' in output},
    )


def probe_spawn_denied_validation(runner: Runner) -> Outcome:
    """AVUI-PORT-008: denied command providers fail closed at admission.

    Validation of the declaration is trust-neutral and passes; the runtime
    admission under the default restricted profile must reject the command
    provider with structured AVC-SECURITY-CAPABILITY diagnostics (exit 1)
    instead of attempting a spawn.
    """
    name = "spawn.denied-validation"
    name = "spawn.denied-validation"
    vcode, _, _ = runner.run_piped(
        ["validate", SPAWN], runner.env(TERM="dumb"), DEFAULT_TIMEOUT_S
    )
    if vcode == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-008",))
    code, _, stderr = runner.run_piped(
        ["run", SPAWN], runner.env(TERM="dumb"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-008",))
    ok = (
        vcode == 0
        and code == 1
        and "AVC-SECURITY-CAPABILITY" in stderr
        and "process.execute" in stderr
    )
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-008",),
        "validate passes; restricted-trust run fails closed with AVC-SECURITY-CAPABILITY",
        {"validate_exit": vcode, "run_exit": code},
    )


def probe_spawn_denied_runtime(runner: Runner) -> Outcome:
    """AVUI-PORT-003/004: denied/missing process spawn degrades, never hangs."""
    name = "spawn.denied-runtime"
    code, output, _ = runner.run_pty(
        ["run", SPAWN, "--trust", "trusted"],
        runner.env(TERM="xterm-256color", PATH=""),
        DEFAULT_TIMEOUT_S,
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-003", "AVUI-PORT-004"))
    ok = code == 0 and "Loading…" in output and "?1049l" in output
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-003", "AVUI-PORT-004"),
        "app starts, provider stays unavailable, quit key works",
        {"exit": code},
    )


def probe_doctor_environment_truth(runner: Runner) -> Outcome:
    """AVUI-PORT-008: doctor reports the actual platform truthfully."""
    name = "capability.environment-truth"
    code, output, _ = runner.run_piped(
        ["doctor"], runner.env(TERM="dumb"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("AVUI-PORT-008",))
    caps = caps_json(output) or {}
    ok = (
        code == 0
        and caps.get("backend", {}).get("name") == "ansi-vt"
        and caps.get("unicode", {}).get("utf8") is False  # no UTF-8 locale in env
        and '"interactive":false' in output
    )
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("AVUI-PORT-008",),
        "caps/v1 profile matches the presented environment",
        {"backend": caps.get("backend", {}), "unicode": caps.get("unicode", {})},
    )


def probe_degradation_mouse_motion(runner: Runner) -> Outcome:
    """PORT-010/D19.1: motion enables stay inert on a non-affirming PTY."""
    name = "degradation.mouse-motion"
    code, output, _ = runner.run_pty(
        ["run", HELLO], runner.env(TERM="xterm-256color"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("PORT-010",))
    ok = (
        code == 0
        and "AVUI is running" in output
        and "?1002h" not in output
        and "?1003h" not in output
    )
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("PORT-010",),
        "no ?1002h/?1003h enable on a plain PTY within budget",
    )


def probe_degradation_kitty_flags(runner: Runner) -> Outcome:
    """PORT-010/D19.2: the kitty flag push stays inert without affirmation."""
    name = "degradation.kitty-flags"
    code, output, _ = runner.run_pty(
        ["run", HELLO], runner.env(TERM="xterm-256color"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("PORT-010",))
    # The only ESC[> emitters are the flag push (>N u) and the XTVERSION
    # query (>q); a digit before 'u' can only be the push.
    pushed = re.search(r"\x1b\[>[0-9]+u", output) is not None
    ok = code == 0 and "AVUI is running" in output and not pushed
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("PORT-010",),
        "no CSI > flag push on a plain PTY within budget",
    )


def probe_degradation_in_band_resize(runner: Runner) -> Outcome:
    """PORT-010/D19.4: the ?2048 enable stays off inside a multiplexer."""
    name = "degradation.in-band-resize"
    code, output, _ = runner.run_pty(
        ["run", HELLO], runner.env(TERM="screen-256color"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("PORT-010",))
    ok = (
        code == 0
        and "AVUI is running" in output
        and "?2048h" not in output
    )
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("PORT-010",),
        "no ?2048h enable under TERM=screen-256color within budget",
    )


def probe_degradation_pixel_mouse(runner: Runner) -> Outcome:
    """PORT-010/D19.5: the pixel-mouse enable stays inert unaffirmed."""
    name = "degradation.pixel-mouse"
    code, output, _ = runner.run_pty(
        ["run", HELLO], runner.env(TERM="xterm-256color"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("PORT-010",))
    ok = (
        code == 0
        and "AVUI is running" in output
        and "?1016h" not in output
    )
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("PORT-010",),
        "no ?1016h enable on a plain PTY within budget",
    )


def probe_degradation_clipboard_write(runner: Runner) -> Outcome:
    """PORT-010/D19.6: OSC52 never reaches a default-off session."""
    name = "degradation.clipboard-write"
    code, output, _ = runner.run_pty(
        ["run", HELLO], runner.env(TERM="xterm-256color"), DEFAULT_TIMEOUT_S
    )
    if code == "timeout":
        return Outcome(name, "hang", ("PORT-010",))
    ok = (
        code == 0
        and "AVUI is running" in output
        and "]52;" not in output
    )
    return Outcome(
        name,
        "pass" if ok else "fail",
        ("PORT-010",),
        "no OSC 52 sequence on a default-off PTY within budget",
    )


PROBES: tuple[tuple[str, Callable[[Runner], Outcome]], ...] = (
    ("profile.term-dumb-refuses-interactive", probe_term_dumb_refuses_interactive),
    ("profile.term-dumb-render-once", probe_term_dumb_render_once),
    ("profile.no-color", probe_no_color),
    ("profile.color-ladder", probe_color_ladder),
    ("profile.color-override", probe_color_override),
    ("locale.c-ascii", probe_c_locale_ascii),
    ("locale.width-invariant", probe_c_locale_width_invariant),
    ("non-tty.render-once", probe_non_tty_render_once),
    ("non-tty.interactive-refusal", probe_non_tty_interactive_refusal),
    ("env.missing-terminfo", probe_missing_terminfo),
    ("env.missing-ncurses", probe_missing_ncurses),
    ("geometry.narrow", probe_narrow_geometry),
    ("geometry.zero", probe_zero_geometry),
    ("state.readonly", probe_readonly_state),
    ("state.unavailable", probe_unavailable_state),
    ("spawn.denied-validation", probe_spawn_denied_validation),
    ("spawn.denied-runtime", probe_spawn_denied_runtime),
    ("capability.environment-truth", probe_doctor_environment_truth),
    ("degradation.mouse-motion", probe_degradation_mouse_motion),
    ("degradation.kitty-flags", probe_degradation_kitty_flags),
    ("degradation.in-band-resize", probe_degradation_in_band_resize),
    ("degradation.pixel-mouse", probe_degradation_pixel_mouse),
    ("degradation.clipboard-write", probe_degradation_clipboard_write),
)


def environment_record(runner_path: Path) -> dict[str, Any]:
    return {
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "runner": str(runner_path),
        "host_locale": os.environ.get("LANG", ""),
    }


def _load_performance_harness() -> Any:
    """Lazily load the BCK-022 harness (it imports the avui package)."""
    spec = importlib.util.spec_from_file_location(
        "avui_backend_performance", HERE / "backend_performance.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def run_performance_stage(
    probe_path: Path,
) -> tuple[list[Outcome], dict[str, Any] | None]:
    """Per-backend performance rows for every compiled backend (AVUI-BCK-022).

    Collects both runtimes' rows — Python in-process, C++ through the
    native probe subprocess — evaluates the wall-clock ceiling gate, proves
    it trips via the deterministic seeded regression, and publishes the
    ``performance`` section for the results record. The probe subprocess
    carries its own never-hang budget; a budget breach is a ``hang``.
    """
    perf = _load_performance_harness()
    commits = int(perf.DEFAULT_COMMITS)
    try:
        rows = cast("list[dict[str, Any]]", perf.collect_python_rows(commits))
    except RuntimeError as error:
        return (
            [
                Outcome(
                    "performance.per-backend-rows",
                    "fail",
                    ("AVUI-BCK-022",),
                    f"python measurement failed: {error}",
                )
            ],
            None,
        )

    try:
        rows += cast(
            "list[dict[str, Any]]", perf.collect_cpp_rows(probe_path, commits)
        )
    except RuntimeError as error:
        status = "hang" if "(hang)" in str(error) else "fail"
        return (
            [
                Outcome(
                    "performance.per-backend-rows",
                    status,
                    ("AVUI-BCK-022",),
                    f"native performance probe failed: {error}",
                )
            ],
            None,
        )

    section = cast("dict[str, Any]", perf.build_performance_section(rows, commits))
    gate = section["gate"]
    seeded = section["seeded_regression"]
    untripped = ", ".join(
        f'{proof["runtime"]}/{proof["backend"]}/{proof["seeded_field"]}'
        for proof in seeded["proofs"]
        if not proof["tripped"]
    )
    return (
        [
            Outcome(
                "performance.per-backend-rows",
                "pass" if gate["status"] == "pass" else "fail",
                ("AVUI-BCK-022",),
                "; ".join(gate["violations"]),
            ),
            Outcome(
                "performance.seeded-regression",
                "pass" if seeded["status"] == "pass" else "fail",
                ("AVUI-BCK-022",),
                untripped or "every seeded ceiling breach tripped the gate",
            ),
        ],
        section,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="AVUI portability probe corpus")
    parser.add_argument("--runner", default=None, help="path to avui-run")
    parser.add_argument("--out", default=None, help="write a JSON record here")
    parser.add_argument(
        "--perf-probe",
        default=None,
        help="path to the native avui_backend_perf_probe binary",
    )
    args = parser.parse_args()

    worktree = Path(__file__).resolve().parents[2]
    default_runner = worktree / "build" / "cpp" / "avui-run"
    runner_path = Path(args.runner) if args.runner else default_runner
    if not runner_path.exists():
        # Fall back to a read-only prebuilt runner from the B05 worktree.
        b05 = Path("/av/data/swarm/avui/B05/int/build/cpp/avui-run")
        if b05.exists():
            runner_path = b05
    if not runner_path.exists():
        print(f"avui-run not found at {runner_path}", file=sys.stderr)
        return 2

    workdir = HERE / "scratch"
    workdir.mkdir(parents=True, exist_ok=True)
    home = workdir / "home"
    home.mkdir(parents=True, exist_ok=True)
    scratch_gitignore = HERE / ".gitignore"
    if not scratch_gitignore.exists():
        scratch_gitignore.write_text("scratch/\n", encoding="utf-8")
    runner = Runner(runner_path.resolve(), workdir, home)

    outcomes: list[Outcome] = []
    for name, probe in PROBES:
        outcomes.append(probe(runner))

    # BCK-022 stage: per-backend performance rows + the ceiling gate.
    default_perf_probe = (
        worktree / "build" / "cpp" / "avui_backend_perf_probe"
    )
    perf_probe = (
        Path(args.perf_probe)
        if args.perf_probe
        else default_perf_probe
    )
    performance_section: dict[str, Any] | None = None
    if perf_probe.exists():
        perf_outcomes, performance_section = run_performance_stage(
            perf_probe.resolve()
        )
        outcomes.extend(perf_outcomes)
    else:
        outcomes.append(
            Outcome(
                "performance.per-backend-rows",
                "skip",
                ("AVUI-BCK-022",),
                f"native performance probe not built ({perf_probe})",
            )
        )

    record = {
        "schema": "avui.portability-probe-results/v1",
        "runner": str(runner_path),
        "environment": environment_record(runner_path),
        "outcomes": [o.as_json() for o in outcomes],
    }
    if performance_section is not None:
        record["performance"] = performance_section
    text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
    else:
        print(text)
    failed = [o.name for o in outcomes if o.status == "fail"]
    hung = [o.name for o in outcomes if o.status == "hang"]
    print(
        f"portability probes: {len(outcomes)} run, {len(failed)} failed, {len(hung)} hung",
        file=sys.stderr,
    )
    for o in outcomes:
        if o.status != "pass":
            print(f"  {o.status}: {o.name} — {o.detail}", file=sys.stderr)
    return 1 if failed or hung else 0


if __name__ == "__main__":
    sys.exit(main())