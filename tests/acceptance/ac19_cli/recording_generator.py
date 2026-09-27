"""Produce one real ``avui.record/v1`` recording through the Python runtime.

The recording is the runtime-neutral artifact the ``replay`` command of both
realizations verifies. It is generated headlessly with the public
declarative runtime host over a virtual clock (the same R2 pattern the
in-process record/replay matrix uses), so no terminal is ever attached and
no live data source runs. Executed in a dedicated interpreter (the venv
Python that provides ``avui``), never imported by the pack driver itself.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

RECORDING_APP = """\
schema: avui.app/v1
application:
  name: Recording Probe
  id: com.example.recording-probe
  profile: core
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: status, text: Idle}
          - {type: text-input, id: entry, placeholder: type here}
"""

GENERATOR_SOURCE = """\
import json
import sys
from pathlib import Path

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.config.construction import load_fully_validated_app
from avui.config.runtime_host import DeclarativeRuntimeHost, RuntimeHostConfig
from avui.geometry import Size
from avui.persistence import ApplicationRecorder
from avui.persistence.recording import (  # noqa: PLC2701 - public seam used
    _application_default_clock,                    # by the recording matrix
)
from avui.runtime.clock import VirtualClock
from avui.runtime.event import Event

app_path = Path(sys.argv[1])
recording_path = Path(sys.argv[2])
loaded = load_fully_validated_app(app_path)
assert loaded.ok and loaded.plan is not None
metadata = loaded.source.document.value.get("application")
metadata = metadata if isinstance(metadata, dict) else {}
recorder = ApplicationRecorder(
    application_id=str(metadata.get("id", "avui")),
    application_version=str(metadata.get("version", "0")),
    configuration={"kind": "acceptance-probe"},
)
clock = VirtualClock()
backend = HeadlessBackend(HeadlessConfig(Size(40, 8)))
with _application_default_clock(clock):
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        app_path,
        RuntimeHostConfig(
            activate_providers=True,
            force_ascii=True,
            persistence_enabled=False,
            recording=recorder,
        ),
        backend,
    )
    try:
        host.start()
        for text in ("x", "y"):
            clock.advance(40)
            backend.push_event(
                Event(
                    "input.text",
                    ts_ms=clock.now_ms,
                    source="backend:headless",
                    payload={"text": text},
                )
            )
            host.session.run_cycle()
    finally:
        host.close()
finalized = recorder.finalize(recording_path)
print(json.dumps({"frames": finalized.frames, "path": str(recording_path)}))
"""


def venv_python(cli_path: str) -> str:
    """Resolve the interpreter that owns the ``avui`` console script."""

    sibling = Path(cli_path).with_name("python")
    if sibling.is_file():
        return str(sibling)
    return sys.executable


def generate_recording(
    workspace: Path,
    *,
    app_document: str = RECORDING_APP,
    name: str = "probe.recording.json",
) -> Path:
    """Write the probe app and produce its recording inside ``workspace``."""

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    app_path = workspace / "probe-app.yaml"
    app_path.write_text(app_document, encoding="utf-8")
    os.chmod(app_path, 0o600)
    recording_path = workspace / name
    script = workspace / "generate_recording.py"
    script.write_text(GENERATOR_SOURCE, encoding="utf-8")
    import subprocess  # nosec - fixed interpreter, argv list, no shell

    child_env = dict(os.environ)
    # The venv interpreter's site-packages resolution is defeated by an
    # exported PYENV_ROOT on this host class; the child must not inherit it.
    child_env.pop("PYENV_ROOT", None)
    child_env["XDG_STATE_HOME"] = str(workspace)
    completed = subprocess.run(  # nosec - see above
        [
            venv_python(_python_cli()),
            str(script),
            str(app_path),
            str(recording_path),
        ],
        cwd=str(workspace),
        capture_output=True,
        timeout=120,
        check=False,
        env=child_env,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            "recording generation failed: "
            + completed.stderr.decode("utf-8", "replace")[-400:],
        )
    return recording_path


def _python_cli() -> str:
    from .runtime_invoker import python_cli

    return python_cli()


__all__ = ["RECORDING_APP", "generate_recording"]
