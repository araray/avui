"""Standalone record/replay CLI command adapters (AVUI-CLI-010, AVUI-CLI-003).

This module owns the CLI option models and command handlers for ``record``,
``replay``, and the ``run --record``/``run --replay`` spellings. It is
deliberately isolated from ``python/avui/cli.py`` and the central dispatcher:
the integrator registers ``configure_record_parser`` /
``configure_replay_parser`` / ``add_run_recording_flags`` on the shared
command surface and routes the commands to ``handle_record`` / ``handle_replay``
/ ``validate_run_recording``.

Contract anchors:

- Table 8.10/8.11 of ``docs/specs/07-declarative-cli.md`` §8.6.1/§8.6.2:
  ``avui record <config> PATH`` is exactly ``avui run <config> --record PATH``
  and ``avui replay PATH`` is exactly ``avui run --replay PATH``; mixing the
  positional and flag spellings in one invocation is a usage error (exit 2).
- ``docs/specs/13-persistence-plugins-observability.md`` §14.2.1: verification
  replay reports the closed outcome set with exit 0 for verified outcomes,
  1 for diverged / ``diverged-stored`` / ``reconstruction-unavailable``
  outcomes, and 2 for usage/environment faults; reconstruction executes the
  embedded document under the ``run`` trust pipeline (restricted default,
  explicit attributable ``--trust`` elevation); replay acquires a terminal
  only for the interactive scrub.
- Exit categories are the AVUI-CLI-003 contract: 0 success, 1 content
  failures, 2 usage and environment faults.

No ambient execution: the record path reaches the interactive runner only
through the explicitly installed recording-runner hook
(:func:`install_recording_runner`), and verification replay never touches the
terminal.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from .config import TrustStance
from .config.security import SecurityValidationOptions
from .errors import AvuiError
from .persistence.recording import (
    OUTCOME_VERIFIED,
    OUTCOME_VERIFIED_STORED,
    REPLAY_MODES,
    REPLAY_MODE_AUTO,
    REPLAY_MODE_STORED,
    LoadedRecording,
    RecordingError,
    RecordingIOError,
    RecordingMetadata,
    RecordingScrubber,
    ReplayConstruction,
    ReplayResult,
    load_recording,
    replay_recording,
)
from .render.pipeline import PipelineConfig

EXIT_SUCCESS = 0
EXIT_CONTENT_FAILURE = 1
EXIT_USAGE_FAILURE = 2

TRUST_STANCES = tuple(stance.value for stance in TrustStance)

VERIFIED_OUTCOMES = frozenset({OUTCOME_VERIFIED, OUTCOME_VERIFIED_STORED})

RecordingRunner = Callable[[argparse.Namespace], RecordingMetadata]


class RecordingRunnerNotInstalled(AvuiError):
    """No recording runner is installed for the record command adapter."""

    default_code = "cli.recording_runner_missing"
    default_remediation = (
        "Register the interactive recording runner with "
        "install_recording_runner() before dispatching record."
    )


class RecordingUsageFault(AvuiError):
    """The recording run failed with an already-reported usage fault.

    Table 8.10 makes the positional and flag spellings one contract, so the
    run flow owns usage validation for the record command: its exit-2
    refusals have already written the exact ``run <config> --record PATH``
    diagnostic, and the record command mirrors the exit category without
    adding a second line.
    """

    default_code = "cli.recording_run_usage_fault"


class RecordingContentFault(AvuiError):
    """The recording run failed with an already-reported content fault.

    The content-fault mirror of :class:`RecordingUsageFault` (Table 8.10
    parity): the run flow owns content validation and fault reporting for
    the record command, so its exit-1 failures have already written the
    exact ``run <config> --record PATH`` diagnostics — and, once the
    capture reached finalization, the metadata report — and the record
    command mirrors the exit category without adding a second line or
    suppressing the report.
    """

    default_code = "cli.recording_run_content_fault"


class RecordingRunnerHook:
    """Explicit installation seam for the interactive recording runner.

    The adapter never starts a terminal application itself: the integrator
    installs the runner that executes ``run`` with recording enabled, exactly
    like the native dispatcher's runner-entry hook.
    """

    def __init__(self) -> None:
        self._runner: RecordingRunner | None = None

    def install(self, runner: RecordingRunner) -> None:
        self._runner = runner

    def resolve(
        self, override: RecordingRunner | None
    ) -> RecordingRunner:
        runner = override if override is not None else self._runner
        if runner is None:
            raise RecordingRunnerNotInstalled(
                "no recording runner is installed for the record command"
            )
        return runner

    def clear(self) -> None:
        self._runner = None


_RECORDING_RUNNER = RecordingRunnerHook()


def install_recording_runner(runner: RecordingRunner) -> None:
    """Install the process-wide interactive recording runner (I02 seam)."""

    _RECORDING_RUNNER.install(runner)


class TerminalSession(Protocol):
    """A live-terminal acquisition context used only by interactive scrub."""

    def read_key(self) -> str:
        """Blocking one-key read; "" signals EOF."""

    def __enter__(self) -> "TerminalSession":
        ...

    def __exit__(self, *exc: object) -> None:
        ...


class LiveTerminalSession:
    """Default terminal acquisition: cbreak mode on a real TTY pair.

    Interactive scrub is the only code path that constructs this class;
    verification replay never acquires the terminal.
    """

    def __init__(self) -> None:
        self._saved: object | None = None
        self._fd: int | None = None

    def __enter__(self) -> "LiveTerminalSession":
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise OSError("interactive scrub requires a live terminal")
        import termios
        import tty

        self._fd = sys.stdin.fileno()
        self._saved = termios.tcgetattr(self._fd)
        tty.setcbreak(self._fd)
        return self

    def read_key(self) -> str:
        if self._fd is None:
            return ""
        return sys.stdin.read(1)

    def __exit__(self, *exc: object) -> None:
        if self._saved is not None and self._fd is not None:
            import termios

            termios.tcsetattr(
                self._fd,
                termios.TCSADRAIN,
                cast("list[Any]", self._saved),
            )
        self._saved = None
        self._fd = None


@dataclass(frozen=True, slots=True)
class ReplayOptions:
    """Option model of ``replay PATH`` / ``run --replay PATH``."""

    recording_path: Path | None = None
    mode: str = REPLAY_MODE_AUTO
    output_format: str = "text"
    trust: str | None = None
    interactive: bool = False
    force_ascii: bool = False


@dataclass(frozen=True, slots=True)
class RecordOptions:
    """Option model of ``record <config> PATH`` / ``run <config> --record PATH``."""

    config: Path | None = None
    recording_path: Path | None = None
    force: bool = False
    output_format: str = "text"


# ---------------------------------------------------------------------------
# Parser builders (registration seam for I02)
# ---------------------------------------------------------------------------


def add_run_recording_flags(
    parser: argparse.ArgumentParser, *, include_replay_options: bool = True
) -> None:
    """Attach ``--record``/``--replay`` (and replay options) to ``run``."""

    parser.add_argument("--record", type=Path, metavar="PATH")
    parser.add_argument("--replay", type=Path, metavar="PATH")
    parser.add_argument(
        "--force",
        action="store_true",
        help="confirm overwriting an existing recording target",
    )
    if include_replay_options:
        # `run --replay PATH` is exactly `replay PATH`, so it carries the
        # same mode selector and trust elevation spellings.
        _add_replay_mode_flag(parser)
        parser.add_argument(
            "--interactive",
            action="store_true",
            help="scrub recorded frames on the live terminal instead of "
            "verification replay",
        )


def _add_replay_mode_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--replay-mode",
        choices=list(REPLAY_MODES),
        default=REPLAY_MODE_AUTO,
        help="verification strategy: auto (default), stored, reconstruct",
    )


def configure_replay_parser(parser: argparse.ArgumentParser) -> None:
    """Option model of the ``replay`` command (Table 8.10/8.11)."""

    parser.add_argument("recording_path", type=Path, metavar="PATH")
    _add_replay_mode_flag(parser)
    parser.add_argument("--interactive", action="store_true")
    parser.add_argument(
        "--trust", choices=list(TRUST_STANCES), help="explicit trust grant"
    )
    parser.add_argument("--ascii", action="store_true")
    parser.add_argument(
        "--colors",
        choices=["auto", "truecolor", "256", "16", "8", "mono"],
    )
    parser.add_argument("--format", choices=["text", "json"], default="text")
    parser.set_defaults(handler=handle_replay)


def fps_value(text: str) -> int:
    """Argparse type for the ``--fps`` flag on both spellings.

    ``record`` is exactly ``run <config> --record PATH`` (Table 8.10), so
    both spellings share the 1..120 bounds and fault at the parser (exit 2,
    AVUI-CLI-003) on an out-of-range value — matching the native CLI's
    ``validated_fps`` surface check instead of failing late in the host.
    """

    value = int(text)
    if not PipelineConfig.MIN_TARGET_FPS <= value <= PipelineConfig.MAX_TARGET_FPS:
        raise argparse.ArgumentTypeError(
            "target fps must be in range "
            f"{PipelineConfig.MIN_TARGET_FPS}..{PipelineConfig.MAX_TARGET_FPS}"
        )
    return value


def configure_record_parser(parser: argparse.ArgumentParser) -> None:
    """Option model of the ``record`` command (Table 8.10/8.11).

    ``record`` is defined as exactly ``run <config> --record PATH``, so the
    command carries the full run flag surface itself: every flag that
    composes with capture is declared here with the same dest, type, and
    default as the integrator's run-flag helper, and the recording runner
    forwards the parsed namespace into the run flow untouched.
    ``--render-once``/``--safe-mode`` are recognized here and rejected by
    the run flow's shared recording check, so the refusal is identical
    across spellings, message for message. ``--record``/``--replay`` stay
    owned by the positional spelling (Table 8.11); ``--format`` feeds the
    record metadata report rather than the run report.
    """

    parser.add_argument("config", type=Path, metavar="CONFIG")
    parser.add_argument("record_path", type=Path, metavar="PATH")
    parser.add_argument(
        "--force",
        action="store_true",
        help="confirm overwriting an existing recording target",
    )
    parser.add_argument("--format", choices=["text", "json"], default="text")
    parser.add_argument(
        "--fps",
        type=fps_value,
        help="target frame rate for the capture (1..120, as run --fps)",
    )
    parser.add_argument(
        "--set",
        dest="assignments",
        metavar="KEY=VALUE",
        action="append",
        default=[],
    )
    parser.add_argument("--no-shell", action="store_true")
    parser.add_argument("--profile")
    parser.add_argument(
        "--trust",
        choices=[item.value for item in TrustStance],
        default=None,
    )
    parser.add_argument("--strict", action="store_true")
    parser.add_argument(
        "--strict-stdio",
        action="store_true",
        help="fail on stdout/stderr writes while the terminal is active",
    )
    parser.add_argument("--theme")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--no-persist", action="store_true")
    parser.add_argument(
        "--plugin-path",
        dest="plugin_paths",
        type=Path,
        action="append",
        default=[],
    )
    parser.add_argument("--hardened-plugins", action="store_true")
    parser.add_argument("--ascii", action="store_true")
    execution = parser.add_mutually_exclusive_group()
    execution.add_argument("--render-once", action="store_true")
    execution.add_argument("--safe-mode", action="store_true")
    parser.add_argument("--crash-report", type=Path)
    parser.add_argument("--export-diagnostics", type=Path)
    parser.add_argument(
        "--colors",
        choices=("auto", "truecolor", "256", "16", "8", "mono"),
        default="auto",
    )
    parser.set_defaults(
        handler=handle_record,
        record=None,
        replay=None,
        output_format="text",
    )


# ---------------------------------------------------------------------------
# Shared option-model validation
# ---------------------------------------------------------------------------


def validate_run_recording(args: argparse.Namespace) -> int | None:
    """Validate ``run`` recording/replay usage; None means continue.

    Returns an exit code for a usage fault, or ``EXIT_SUCCESS``-equivalent
    ``None`` when the invocation is well-formed. When ``--replay`` is present
    the caller hands the same namespace to :func:`handle_replay`.
    """

    replay_path: Path | None = getattr(args, "replay", None)
    record_path: Path | None = getattr(args, "record", None)
    if replay_path is not None and record_path is not None:
        return _usage_fault(
            args, "run --replay cannot be combined with --record"
        )
    if replay_path is not None:
        if getattr(args, "config", None) is not None:
            return _usage_fault(
                args, "run --replay does not load a configuration document"
            )
        for flag in (
            "assignments",
            "no_shell",
            "profile",
            "state",
            "no_persist",
            "plugin_paths",
            "fps",
            "theme",
            "strict",
            "render_once",
            "safe_mode",
            "crash_report",
            "export_diagnostics",
            "hardened_plugins",
            "strict_stdio",
        ):
            value = getattr(args, flag, None)
            if value is None or value is False or (
                isinstance(value, (list, tuple)) and not value
            ):
                continue
            return _usage_fault(
                args,
                "run --replay accepts only the replay PATH, --ascii, "
                "--colors, --format, --replay-mode, --trust, and "
                "--interactive flags",
            )
        if getattr(args, "recording_path", None) is not None:
            # The flag spelling of the replay command never carries the
            # `record` command's positional PATH.
            return _usage_fault(
                args, "replay cannot be combined with a configuration or --record"
            )
        return _validate_explicit_recording_path(args, replay_path)
    if record_path is not None:
        if getattr(args, "config", None) is None:
            return _usage_fault(args, "run requires CONFIG unless --replay is used")
        if getattr(args, "render_once", False) or getattr(args, "safe_mode", False):
            return _usage_fault(
                args,
                "recording cannot be combined with --render-once or --safe-mode",
            )
        return _validate_explicit_recording_path(args, record_path)
    return None


def _validate_explicit_recording_path(
    args: argparse.Namespace, path: Path
) -> int | None:
    if str(path) == "-":
        return _usage_fault(
            args,
            "recordings are filesystem artifacts; stdin/stdout streams are "
            "not recording targets",
        )
    return None


# ---------------------------------------------------------------------------
# record command
# ---------------------------------------------------------------------------


def handle_record(
    args: argparse.Namespace, *, runner: RecordingRunner | None = None
) -> int:
    """Implement ``record CONFIG PATH`` (== ``run CONFIG --record PATH``)."""

    config: Path | None = getattr(args, "config", None)
    recording_path: Path | None = getattr(
        args, "record_path", None
    ) or getattr(args, "record", None)
    if config is None:
        return _usage_fault(args, "record requires CONFIG")
    if recording_path is None:
        return _usage_fault(args, "record requires an explicit recording PATH")
    if _validate_explicit_recording_path(args, recording_path) is not None:
        return EXIT_USAGE_FAILURE
    force = bool(getattr(args, "force", False))
    overwrite_code = _confirm_overwrite(recording_path, force, args)
    if overwrite_code is not None:
        return overwrite_code
    try:
        metadata = _RECORDING_RUNNER.resolve(runner)(args)
    except RecordingUsageFault:
        # The run flow already reported its usage fault verbatim (Table 8.10
        # message parity with ``run <config> --record PATH``); the record
        # command mirrors only the exit category.
        return EXIT_USAGE_FAILURE
    except RecordingContentFault:
        # Content-fault mirror of the silent usage catch: the run flow
        # already reported the diagnostic — and, when the capture reached
        # finalization, the metadata report — so the record command
        # mirrors only the exit category (Table 8.10 content parity).
        return EXIT_CONTENT_FAILURE
    except RecordingIOError as error:
        return _fault(args, f"cannot write recording: {error}", EXIT_USAGE_FAILURE)
    except RecordingError as error:
        return _fault(args, f"cannot finalize recording: {error}", EXIT_CONTENT_FAILURE)
    except OSError as error:
        return _fault(args, f"cannot write recording: {error}", EXIT_USAGE_FAILURE)
    except RecordingRunnerNotInstalled as error:
        return _fault(args, str(error), EXIT_USAGE_FAILURE)
    write_recording_metadata(
        metadata, getattr(args, "format", "text") or "text"
    )
    return EXIT_SUCCESS


def _confirm_overwrite(
    recording_path: Path, force: bool, args: argparse.Namespace
) -> int | None:
    """Safe-overwrite gate: never silently replace an existing recording."""

    if not recording_path.exists():
        return None
    if force:
        sys.stderr.write(
            f"avui: recording {recording_path} overwritten (--force)\n"
        )
        return None
    if sys.stdin.isatty() and sys.stdout.isatty():
        sys.stdout.write(f"overwrite {recording_path}? [y/N] ")
        sys.stdout.flush()
        answer = sys.stdin.readline().strip().lower()
        if answer in {"y", "yes"}:
            return None
        return _stderr_fault(
            args, f"recording target exists: {recording_path}"
        )
    return _usage_fault(
        args,
        f"recording target exists: {recording_path} (pass --force to "
        "confirm the overwrite)",
    )


def write_recording_metadata(metadata: RecordingMetadata, output_format: str) -> None:
    """Emit record metadata as text or versioned JSON (SER-024)."""

    if output_format == "json":
        json.dump(
            metadata.to_json(),
            sys.stdout,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        sys.stdout.write("\n")
        return
    suffix = " (truncated at the configured size limit)" if metadata.truncated else ""
    sys.stdout.write(
        f"recording: {metadata.path}\n"
        f"frames: {metadata.frames}; input events: {metadata.input_events}; "
        f"provider samples: {metadata.provider_samples}{suffix}\n"
        f"redaction applied: {'yes' if metadata.redaction_applied else 'no'}\n"
        f"reconstructable: {'yes' if metadata.reconstructable else 'no'}\n"
    )


# ---------------------------------------------------------------------------
# replay command
# ---------------------------------------------------------------------------


def handle_replay(
    args: argparse.Namespace,
    *,
    terminal_factory: Callable[[], TerminalSession] | None = None,
    presenter: Callable[[RecordingScrubber, int], None] | None = None,
) -> int:
    """Implement ``replay PATH`` (== ``run --replay PATH``)."""

    recording_path: Path | None = (
        getattr(args, "recording_path", None) or getattr(args, "replay", None)
    )
    if recording_path is None:
        return _usage_fault(args, "replay requires an explicit recording PATH")
    if _validate_explicit_recording_path(args, recording_path) is not None:
        return EXIT_USAGE_FAILURE
    mode: str = getattr(args, "replay_mode", REPLAY_MODE_AUTO)
    if mode not in REPLAY_MODES:
        return _usage_fault(
            args,
            f"unknown --replay-mode {mode!r}; expected one of "
            f"{', '.join(REPLAY_MODES)}",
        )
    trust = getattr(args, "trust", None)
    if trust is not None and trust not in TRUST_STANCES:
        return _usage_fault(
            args,
            f"unknown --trust {trust!r}; expected one of "
            f"{', '.join(TRUST_STANCES)}",
        )
    if getattr(args, "interactive", False):
        return _interactive_scrub(
            recording_path,
            terminal_factory=terminal_factory,
            presenter=presenter,
            args=args,
        )
    try:
        recording = load_recording(recording_path)
    except RecordingIOError as error:
        return _fault(args, f"cannot read recording: {error}", EXIT_USAGE_FAILURE)
    except RecordingError as error:
        return _fault(args, f"invalid recording: {error}", EXIT_CONTENT_FAILURE)
    output_format = getattr(args, "format", "text") or "text"
    _write_classification(recording, mode, args, output_format)
    construction = _replay_construction(args)
    try:
        result = replay_recording(recording, mode=mode, construction=construction)
    except RecordingError as error:
        return _fault(args, f"replay failed: {error}", EXIT_CONTENT_FAILURE)
    write_replay_metadata(result, output_format)
    return (
        EXIT_SUCCESS
        if result.outcome in VERIFIED_OUTCOMES
        else EXIT_CONTENT_FAILURE
    )


def _replay_construction(args: argparse.Namespace) -> ReplayConstruction:
    trust = getattr(args, "trust", None)
    if trust is None:
        # Restricted default posture: the embedded document starts at the
        # restricted profile / inspect-only stance (ADR-0003 §6).
        return ReplayConstruction()
    return ReplayConstruction(
        security_options=SecurityValidationOptions(trust=TrustStance(trust))
    )


def _write_classification(
    recording: LoadedRecording,
    mode: str,
    args: argparse.Namespace,
    output_format: str,
) -> None:
    """Display the executable-artifact classification before execution.

    Reconstruction executes the embedded application document; like ``run``
    and ``validate`` (AVUI-CFG-026), the classification is displayed before
    execution on the human (text) surface. ``--format json`` leaves stdout as
    the single machine-readable document — there the replay metadata itself
    carries the classification facts (``reconstructable``/``strategy``).
    The recording's own header trust data is never a grant.
    """

    if output_format != "text":
        return
    reconstruction = recording.reconstruction
    will_execute = (
        reconstruction is not None
        and reconstruction.kind == "declarative"
        and mode != REPLAY_MODE_STORED
    )
    sys.stdout.write(
        f"classification: {'executable' if will_execute else 'inert'}\n"
    )
    trust = getattr(args, "trust", None)
    stance = (
        f"{trust} (--trust grant attributed to this invocation)"
        if trust is not None
        else "restricted (no --trust grant)"
    )
    sys.stdout.write(f"trust stance: {stance}\n")


def write_replay_metadata(result: ReplayResult, output_format: str) -> None:
    """Emit replay metadata as text or versioned JSON (SER-024)."""

    if output_format == "json":
        json.dump(
            result.to_json(),
            sys.stdout,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        sys.stdout.write("\n")
        return
    state = "verified" if result.outcome in VERIFIED_OUTCOMES else "diverged"
    sys.stdout.write(
        f"replay: {state}\n"
        f"recording: {result.recording.path}\n"
        f"frames verified: {result.frames_verified}\n"
        f"outcome: {result.outcome}\n"
    )
    if result.truncated:
        sys.stdout.write("recording truncated: yes\n")
    if result.reason is not None:
        sys.stdout.write(f"reason: {_safe_cli_text(result.reason)}\n")


# ---------------------------------------------------------------------------
# Interactive scrub (the only terminal-acquiring path)
# ---------------------------------------------------------------------------


def _default_presenter(scrubber: RecordingScrubber, index: int) -> None:
    sys.stdout.write(f"frame {index + 1}/{len(scrubber)}\n")
    sys.stdout.write(scrubber.plain_text(index))
    sys.stdout.write("\n---\n")
    sys.stdout.flush()


def _interactive_scrub(
    recording_path: Path,
    *,
    terminal_factory: Callable[[], TerminalSession] | None,
    presenter: Callable[[RecordingScrubber, int], None] | None,
    args: argparse.Namespace,
) -> int:
    try:
        recording = load_recording(recording_path)
    except RecordingIOError as error:
        return _stderr_fault(args, f"cannot read recording: {error}")
    except RecordingError as error:
        return _stderr_fault(args, f"invalid recording: {error}")
    scrubber = RecordingScrubber(recording)
    render = presenter if presenter is not None else _default_presenter
    factory = terminal_factory if terminal_factory is not None else LiveTerminalSession
    try:
        with factory() as terminal:
            for index in range(len(scrubber)):
                render(scrubber, index)
                key = terminal.read_key()
                if key == "" or key in {"q", "\x03", "\x04"}:
                    break
    except RecordingError as error:
        return _stderr_fault(args, f"cannot scrub recording: {error}")
    except OSError as error:
        return _usage_fault(
            args, f"interactive scrub requires a live terminal: {error}"
        )
    finally:
        scrubber.close()
    # Interactive replay produces no conformance verdict (§14.2.1).
    sys.stdout.write("scrub ended\n")
    return EXIT_SUCCESS


# ---------------------------------------------------------------------------
# Fault plumbing (stable exit categories, bounded sanitized text)
# ---------------------------------------------------------------------------


def _safe_cli_text(value: object) -> str:
    text = str(value)
    return "".join(
        character
        if character.isprintable() or character in "\n\t"
        else f"\\x{ord(character):02x}"
        for character in text
    )[:512]


def _fault(args: argparse.Namespace, message: str, code: int) -> int:
    router = getattr(args, "log_router", None)
    if router is not None and hasattr(router, "fault"):
        router.fault(message)
    sys.stderr.write(f"avui: {_safe_cli_text(message)}\n")
    return code


def _stderr_fault(args: argparse.Namespace, message: str) -> int:
    return _fault(args, message, EXIT_CONTENT_FAILURE)


def _usage_fault(args: argparse.Namespace, message: str) -> int:
    return _fault(args, message, EXIT_USAGE_FAILURE)


__all__ = [
    "EXIT_CONTENT_FAILURE",
    "EXIT_SUCCESS",
    "EXIT_USAGE_FAILURE",
    "LiveTerminalSession",
    "RecordOptions",
    "ReplayOptions",
    "RecordingContentFault",
    "RecordingRunner",
    "RecordingRunnerHook",
    "RecordingRunnerNotInstalled",
    "RecordingUsageFault",
    "TerminalSession",
    "TRUST_STANCES",
    "add_run_recording_flags",
    "configure_record_parser",
    "configure_replay_parser",
    "handle_record",
    "handle_replay",
    "install_recording_runner",
    "validate_run_recording",
    "write_recording_metadata",
    "write_replay_metadata",
]
