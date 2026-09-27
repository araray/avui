"""AC-10 capability-degradation acceptance scenarios (B07-S2, file 15 Table 16.7).

Every scenario runs through the B06 F0 framework runner with deterministic
virtual time, exact requirement IDs per assertion, ordered-teardown cleanup
assertions, and one canonical ``avui.acceptance-result/v1`` record per run.
The color ladder is consumed from the shared B06 degraded-profile corpus;
environment-variable profiles run the real ``avui`` console script in
subprocesses whose exact environment is recorded in the result evidence.

One scenario (AC-10-CLICOLOR-FORCE) is committed as *failing* evidence:
AVUI-STY-004 requires ``CLICOLOR_FORCE`` to force color and the discovery
layer does not read it. The pack reports the failure honestly instead of
hiding or weakening it; see the B07-S2 handoff.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from avui.backend.capabilities import ColorLevel
from avui.backend.discovery import (
    ActiveProbeResults,
    DiscoveryOptions,
    TerminfoHints,
    discover_profile,
)
from avui.core import Size
from avui.render.display_list import DisplayList, color_to_json
from avui.render.style import Attr, Color, Style, degrade_color, degrade_style
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

from .degradation_corpus import (
    TEARDOWN_ORDER,
    doctor_capabilities,
    dumb_rung,
    fixture_path,
    render_probe,
    renderable_rungs,
    run_cli,
)

FAMILY = "AC-PORT"
PACK_PROFILE = "TP-HEADLESS-80x24"
VIRTUAL_STEP_MS = 16

# Deterministic inputs: the ladder colors are exactly the inline-theme tokens
# of fixtures/color-ladder.yaml, so the pure degrade assertions and the
# rendered display-list observations cover the same corpus.
LADDER_COLORS: tuple[tuple[int, int, int], ...] = (
    (255, 140, 0),
    (72, 219, 143),
    (248, 62, 52),
    (204, 204, 204),
    (12, 12, 20),
)

# Presentation-state pairs of fixtures/state-pairs.yaml: (widget A, widget B,
# state). Config-level state pairs also carry semantic evidence; focus is a
# runtime interaction state and is asserted visually only.
STATE_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("btn-focus", "btn-plain", "focus"),
    ("btn-go", "btn-halt", "disabled"),
    ("chk-on", "chk-off", "checked"),
    ("bar-low", "bar-high", "value"),
)
SEMANTIC_STATE_PAIRS = ("disabled", "checked", "value")


def _sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stable_json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )


def _subprocess_env(home: str, extra: dict[str, str]) -> dict[str, str]:
    return {"HOME": home, "PATH": "/usr/bin:/bin", **extra}


# ---------------------------------------------------------------------------
# AC-10-COLOR-LADDER: the fixed degradation ladder (AVUI-STY-004)
# ---------------------------------------------------------------------------

_RGB_LEVEL_KINDS: dict[ColorLevel, str] = {
    ColorLevel.TRUECOLOR: "rgb",
    ColorLevel.COLORS_256: "indexed",
    ColorLevel.COLORS_16: "named",
    ColorLevel.COLORS_8: "named",
    ColorLevel.MONO: "default",
}

_RGB_LEVEL_BOUNDS: dict[ColorLevel, tuple[int, int]] = {
    ColorLevel.COLORS_256: (0, 255),
    ColorLevel.COLORS_16: (0, 15),
    ColorLevel.COLORS_8: (0, 7),
}

_LEVEL_STEP_IDS = {
    ColorLevel.TRUECOLOR: "ladder-rgb-truecolor",
    ColorLevel.COLORS_256: "ladder-rgb-256",
    ColorLevel.COLORS_16: "ladder-rgb-16",
    ColorLevel.COLORS_8: "ladder-rgb-8",
    ColorLevel.MONO: "ladder-rgb-mono",
}


def _encoded_kind(encoded: dict[str, int] | None) -> str:
    if not encoded:
        return "default"
    if "r" in encoded:
        return "rgb"
    if "i" in encoded:
        return "indexed"
    return "named"


def _encoded_index(encoded: dict[str, int] | None) -> int | None:
    if not encoded:
        return None
    return encoded.get("i", encoded.get("n"))


def _color_ladder_scenario() -> ScenarioDefinition:
    """RGB and named colors degrade along the fixed ladder; mono keeps attrs."""

    rung_evidence: dict[str, Any] = {}

    def _rgb_step(level: ColorLevel) -> Callable[[ScenarioContext], None]:
        def run(context: ScenarioContext) -> None:
            context.advance(VIRTUAL_STEP_MS)
            spelling = level.value
            degraded = {
                str(rgb): color_to_json(
                    degrade_color(Color.rgb(*rgb), level)
                )
                for rgb in LADDER_COLORS
            }
            context.assert_equal(
                f"ladder.rgb.{spelling}.kinds",
                {key: _RGB_LEVEL_KINDS[level] for key in degraded},
                {key: _encoded_kind(value) for key, value in degraded.items()},
            )
            if level is ColorLevel.TRUECOLOR:
                context.assert_equal(
                    "ladder.rgb.truecolor.identity",
                    {
                        str(rgb): {"r": rgb[0], "g": rgb[1], "b": rgb[2]}
                        for rgb in LADDER_COLORS
                    },
                    degraded,
                )
            if level in _RGB_LEVEL_BOUNDS:
                low, high = _RGB_LEVEL_BOUNDS[level]
                indexes = {
                    key: _encoded_index(value)
                    for key, value in degraded.items()
                }
                context.assert_equal(
                    f"ladder.rgb.{spelling}.index-bounds",
                    {"in_bounds": True, "indexes": indexes},
                    {
                        "in_bounds": all(
                            index is not None and low <= index <= high
                            for index in indexes.values()
                        ),
                        "indexes": indexes,
                    },
                )

        return run

    def _named_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        context.assert_equal(
            "ladder.named.system",
            {
                "named-1@16": {"n": 1},
                "named-9@16": {"n": 9},
                "named-1@8": {"n": 1},
                # Bright system colors fold onto their dark pair at 8.
                "named-9@8": {"n": 1},
                "named-12@8": {"n": 4},
                "named-0@mono": None,
                "indexed-70@256": {"i": 70},
            },
            {
                "named-1@16": color_to_json(
                    degrade_color(Color.named(1), ColorLevel.COLORS_16)
                ),
                "named-9@16": color_to_json(
                    degrade_color(Color.named(9), ColorLevel.COLORS_16)
                ),
                "named-1@8": color_to_json(
                    degrade_color(Color.named(1), ColorLevel.COLORS_8)
                ),
                "named-9@8": color_to_json(
                    degrade_color(Color.named(9), ColorLevel.COLORS_8)
                ),
                "named-12@8": color_to_json(
                    degrade_color(Color.named(12), ColorLevel.COLORS_8)
                ),
                "named-0@mono": color_to_json(
                    degrade_color(Color.named(0), ColorLevel.MONO)
                ),
                "indexed-70@256": color_to_json(
                    degrade_color(Color.indexed(70), ColorLevel.COLORS_256)
                ),
            },
        )

    def _mono_attrs_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        style = Style(
            fg=Color.rgb(255, 140, 0),
            bg=Color.rgb(12, 12, 20),
            attrs=Attr.BOLD | Attr.UNDERLINE,
        )
        degraded = degrade_style(style, ColorLevel.MONO)
        context.assert_equal(
            "ladder.style.mono-attributes-only",
            {"fg": None, "bg": None, "bold": True, "underline": True},
            {
                "fg": color_to_json(degraded.fg) if degraded.fg else None,
                "bg": color_to_json(degraded.bg) if degraded.bg else None,
                "bold": bool(degraded.attrs & Attr.BOLD),
                "underline": bool(degraded.attrs & Attr.UNDERLINE),
            },
        )

    def _rung_shape(name: str, kinds: dict[str, Any]) -> dict[str, Any]:
        """The ladder contract each rendered rung must satisfy."""

        color_count = kinds["color_count"]
        max_index = kinds["max_index"]
        kinds_only = sorted(kinds["kinds"])
        if name == "truecolor":
            return {
                "degrades": kinds_only == ["rgb"] and color_count >= 1,
                "observation": {"kinds": kinds_only, "color_count": color_count},
            }
        if name == "256":
            return {
                "degrades": (
                    kinds_only == ["indexed"]
                    and color_count >= 1
                    and max_index is not None
                    and 0 <= max_index <= 255
                ),
                "observation": {
                    "kinds": kinds_only,
                    "color_count": color_count,
                    "max_index": max_index,
                },
            }
        if name in ("16", "8"):
            bound = 16 if name == "16" else 8
            return {
                "degrades": (
                    kinds_only == ["named"]
                    and color_count >= 1
                    and max_index is not None
                    and 0 <= max_index < bound
                ),
                "observation": {
                    "kinds": kinds_only,
                    "color_count": color_count,
                    "max_index": max_index,
                },
            }
        return {
            "degrades": color_count == 0 and kinds["distinct_colors"] == 0,
            "observation": {
                "kinds": kinds_only,
                "color_count": color_count,
                "distinct_colors": kinds["distinct_colors"],
            },
        }

    def _rung_step(rung: Any) -> Callable[[ScenarioContext], None]:
        def run(context: ScenarioContext) -> None:
            context.advance(VIRTUAL_STEP_MS)
            evidence = render_probe(
                fixture_path("color-ladder.yaml"),
                rung,
                theme_name="ladder-truecolor",
            )
            rung_evidence[rung.name] = evidence
            observed = _rung_shape(rung.name, evidence.color_kinds)
            context.assert_equal(
                f"ladder.render.{rung.name}",
                {"degrades": True, "observation": observed["observation"]},
                observed,
            )

        return run

    color_rungs = tuple(
        rung for rung in renderable_rungs() if rung.name != "ascii"
    )

    def cleanup(context: ScenarioContext) -> None:
        del context
        if not rung_evidence:
            raise AssertionError("color-ladder cleanup: no rung rendered")
        rung_evidence.clear()

    return ScenarioDefinition(
        id="AC-10-COLOR-LADDER",
        title="Colors degrade along the fixed ladder; mono keeps attributes only",
        family=FAMILY,
        requirements=("AVUI-STY-004",),
        profile=PACK_PROFILE,
        implementation="python",
        capabilities=("headless", "virtual-time"),
        steps=(
            *(
                Step(id=_LEVEL_STEP_IDS[level], run=_rgb_step(level))
                for level in (
                    ColorLevel.TRUECOLOR,
                    ColorLevel.COLORS_256,
                    ColorLevel.COLORS_16,
                    ColorLevel.COLORS_8,
                    ColorLevel.MONO,
                )
            ),
            Step(id="ladder-named-system", run=_named_step),
            Step(id="ladder-mono-attributes", run=_mono_attrs_step),
            *(
                Step(id=f"ladder-render-{rung.name}", run=_rung_step(rung))
                for rung in color_rungs
            ),
        ),
        cleanup=cleanup,
    )


# ---------------------------------------------------------------------------
# AC-10-PROFILE-SWEEP: display lists and semantics across every rung
# ---------------------------------------------------------------------------


def _profile_sweep_scenario() -> ScenarioDefinition:
    """Every ladder rung renders valid, backend-neutral, semantically equal."""

    evidence: dict[str, Any] = {}
    renderable = renderable_rungs()

    def setup(context: ScenarioContext) -> None:
        for rung in renderable:
            evidence[rung.name] = render_probe(
                fixture_path("color-ladder.yaml"),
                rung,
                theme_name="ladder-truecolor",
            )
        context.advance(VIRTUAL_STEP_MS)

    def _roundtrip_step(rung: Any) -> Callable[[ScenarioContext], None]:
        def run(context: ScenarioContext) -> None:
            context.advance(VIRTUAL_STEP_MS)
            probe = evidence[rung.name]
            canonical = probe.display_canonical
            context.assert_equal(
                f"sweep.{rung.name}.display-schema",
                "avui.display/v1",
                json.loads(canonical)["schema"],
            )
            context.assert_equal(
                f"sweep.{rung.name}.display-roundtrip",
                _sha256_text(canonical),
                _sha256_text(DisplayList.deserialize(canonical).serialize()),
            )
            context.assert_equal(
                f"sweep.{rung.name}.render-teardown-order",
                list(TEARDOWN_ORDER),
                list(probe.closed_steps),
            )

        return run

    def _glyph_step(rung: Any) -> Callable[[ScenarioContext], None]:
        def run(context: ScenarioContext) -> None:
            context.advance(VIRTUAL_STEP_MS)
            text = evidence[rung.name].plain_text
            non_ascii = sum(1 for character in text if ord(character) > 127)
            context.assert_equal(
                f"sweep.glyph.{rung.name}",
                {
                    "ascii_only": rung.ascii_glyphs,
                    "non_ascii": 0 if rung.ascii_glyphs else non_ascii,
                },
                {
                    "ascii_only": text.isascii(),
                    "non_ascii": non_ascii,
                },
            )

        return run

    def _semantic_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        reference = _sha256_text(evidence["truecolor"].semantic)
        context.assert_equal(
            "sweep.semantic-invariance",
            {rung.name: reference for rung in renderable},
            {
                rung.name: _sha256_text(evidence[rung.name].semantic)
                for rung in renderable
            },
        )

    def _repeat_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        observed = {}
        for name in ("truecolor", "mono"):
            repeat = render_probe(
                fixture_path("color-ladder.yaml"),
                next(r for r in renderable if r.name == name),
                theme_name="ladder-truecolor",
            )
            observed[name] = _sha256_text(repeat.display_canonical)
        context.assert_equal(
            "sweep.repeated-render-identity",
            {
                name: _sha256_text(evidence[name].display_canonical)
                for name in observed
            },
            observed,
        )

    def cleanup(context: ScenarioContext) -> None:
        del context
        if set(evidence) != {rung.name for rung in renderable}:
            raise AssertionError(
                f"profile-sweep cleanup: rungs rendered {sorted(evidence)}"
            )
        evidence.clear()

    return ScenarioDefinition(
        id="AC-10-PROFILE-SWEEP",
        title="Display lists stay backend-neutral and semantics invariant per rung",
        family=FAMILY,
        requirements=("AVUI-STY-004", "AVUI-A11Y-007"),
        profile=PACK_PROFILE,
        implementation="python",
        capabilities=("display-list-golden", "headless", "virtual-time"),
        setup=setup,
        steps=(
            Step(id="sweep-semantic-invariance", run=_semantic_step),
            Step(id="sweep-repeated-render-identity", run=_repeat_step),
            *(
                Step(id=f"sweep-{rung.name}", run=_roundtrip_step(rung))
                for rung in renderable
            ),
            *(
                Step(id=f"sweep-glyph-{rung.name}", run=_glyph_step(rung))
                for rung in renderable
            ),
        ),
        cleanup=cleanup,
    )


# ---------------------------------------------------------------------------
# AC-10-NONCOLOR-DISTINGUISHABILITY (AVUI-STY-005 / AVUI-A11Y-007)
# ---------------------------------------------------------------------------


def _noncolor_scenario() -> ScenarioDefinition:
    """Color-distinguished state pairs stay distinct under every rung."""

    evidence: dict[str, Any] = {}
    renderable = renderable_rungs()

    def setup(context: ScenarioContext) -> None:
        for rung in renderable:
            evidence[rung.name] = render_probe(
                fixture_path("state-pairs.yaml"),
                rung,
                theme_name="states-truecolor",
                # checkbox is a trusted-profile widget; the fixture uses it
                # with an explicit profile override.
                profile_override="trusted",
            )
        context.advance(VIRTUAL_STEP_MS)

    def _pair_step(rung: Any) -> Callable[[ScenarioContext], None]:
        def run(context: ScenarioContext) -> None:
            context.advance(VIRTUAL_STEP_MS)
            probe = evidence[rung.name]
            rows = probe.widget_rows
            context.assert_equal(
                f"pairs.{rung.name}.paint-distinguishable",
                {state: True for _a, _b, state in STATE_PAIRS},
                {
                    state: _stable_json(rows[a]) != _stable_json(rows[b])
                    for a, b, state in STATE_PAIRS
                },
            )
            semantics = probe.widget_semantics
            context.assert_equal(
                f"pairs.{rung.name}.semantic-distinguishable",
                {
                    state: True
                    for _a, _b, state in STATE_PAIRS
                    if state in SEMANTIC_STATE_PAIRS
                },
                {
                    state: semantics[a] != semantics[b]
                    for a, b, state in STATE_PAIRS
                    if state in SEMANTIC_STATE_PAIRS
                },
            )

        return run

    def cleanup(context: ScenarioContext) -> None:
        del context
        if set(evidence) != {rung.name for rung in renderable}:
            raise AssertionError(
                f"state-pairs cleanup: rungs rendered {sorted(evidence)}"
            )
        evidence.clear()

    return ScenarioDefinition(
        id="AC-10-NONCOLOR-DISTINGUISHABILITY",
        title="State pairs stay visually and semantically distinct without color",
        family=FAMILY,
        requirements=("AVUI-STY-005", "AVUI-A11Y-007"),
        profile=PACK_PROFILE,
        implementation="python",
        capabilities=("display-list-golden", "headless", "virtual-time"),
        setup=setup,
        steps=tuple(
            Step(id=f"pairs-{rung.name}", run=_pair_step(rung))
            for rung in renderable
        ),
        cleanup=cleanup,
    )


# ---------------------------------------------------------------------------
# AC-10-TERM-DUMB-RENDER-ONCE (AVUI-PORT-005)
# ---------------------------------------------------------------------------


def _term_dumb_scenario() -> ScenarioDefinition:
    """TERM=dumb renders once as plain ASCII and refuses interactive paths."""

    panel = str(fixture_path("degradation-panel.yaml"))
    # The dumb rung of the shared B06 ladder drives the subprocess env.
    dumb = dumb_rung()
    scratch: dict[str, Any] = {}
    home_holder: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        home_holder["dir"] = tempfile.TemporaryDirectory(prefix="ac10-dumb-")
        context.advance(VIRTUAL_STEP_MS)

    def _render_once_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        env = _subprocess_env(home_holder["dir"].name, dict(dumb.env))
        outcome = run_cli(("run", panel), env)
        scratch["render_once"] = outcome
        lines = outcome.stdout_bytes.decode("ascii", errors="replace").splitlines()
        context.assert_equal(
            "dumb.render-once.ascii-frame",
            {
                "env": env,
                "exit": 0,
                "stdout_ascii": True,
                "stdout_lines": 24,
                "render_once_notice": True,
            },
            {
                "env": outcome.env,
                "exit": outcome.returncode,
                "stdout_ascii": outcome.stdout_ascii,
                "stdout_lines": len(lines),
                "render_once_notice": "render-once" in outcome.stderr_text(),
            },
        )

    def _ascii_locale_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        env = _subprocess_env(
            home_holder["dir"].name,
            {"TERM": "dumb", "LC_ALL": "C", "NO_COLOR": "1"},
        )
        outcome = run_cli(("run", panel), env)
        context.assert_equal(
            "dumb.lc-all-c.ascii-frame",
            {
                "env": env,
                "exit": 0,
                "stdout_ascii": True,
                "stdout_empty": False,
            },
            {
                "env": outcome.env,
                "exit": outcome.returncode,
                "stdout_ascii": outcome.stdout_ascii,
                "stdout_empty": len(outcome.stdout_bytes) == 0,
            },
        )

    def _record_refused_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        home = home_holder["dir"].name
        env = _subprocess_env(home, dict(dumb.env))
        recording = str(Path(home) / "recording.json")
        outcome = run_cli(("run", panel, "--record", recording), env)
        context.assert_equal(
            "dumb.record-refused",
            {
                "env": env,
                "exit": 2,
                "refusal_notice": True,
                "recording_created": False,
            },
            {
                "env": outcome.env,
                "exit": outcome.returncode,
                "refusal_notice": "interactive" in outcome.stderr_text(),
                "recording_created": Path(recording).exists(),
            },
        )

    def _interactive_refused_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        env = _subprocess_env(home_holder["dir"].name, {"TERM": "xterm-256color"})
        outcome = run_cli(("run", panel), env)
        context.assert_equal(
            "dumb.interactive-refused-without-tty",
            {
                "env": env,
                "refused": True,
                "escape_sequences_on_stdout": False,
            },
            {
                "env": outcome.env,
                "refused": outcome.returncode != 0,
                "escape_sequences_on_stdout": b"\x1b[" in outcome.stdout_bytes,
            },
        )

    def cleanup(context: ScenarioContext) -> None:
        del context
        directory = home_holder.get("dir")
        if directory is None:
            raise AssertionError("term-dumb cleanup: no isolated home was created")
        if "render_once" not in scratch:
            directory.cleanup()
            raise AssertionError("term-dumb cleanup: the render-once probe never ran")
        directory.cleanup()
        home_holder.clear()
        scratch.clear()

    return ScenarioDefinition(
        id="AC-10-TERM-DUMB-RENDER-ONCE",
        title="TERM=dumb renders once as ASCII and refuses interactive mode",
        family=FAMILY,
        requirements=("AVUI-PORT-005",),
        profile="TP-DUMB",
        implementation="python",
        capabilities=("headless", "virtual-time"),
        setup=setup,
        steps=(
            Step(id="dumb-render-once", run=_render_once_step),
            Step(id="dumb-ascii-locale", run=_ascii_locale_step),
            Step(id="dumb-record-refused", run=_record_refused_step),
            Step(id="dumb-interactive-refused", run=_interactive_refused_step),
        ),
        cleanup=cleanup,
    )


# ---------------------------------------------------------------------------
# AC-10-ENV-PROFILE-DISCOVERY (AVUI-STY-004)
# ---------------------------------------------------------------------------

# (environment variables beyond the isolated base, expected color level,
# expected no_color flag). TERM names come from the bundled profile database.
_ENV_COLOR_PROFILES: tuple[tuple[dict[str, str], str, bool], ...] = (
    ({"TERM": "xterm-256color"}, "256", False),
    ({"TERM": "xterm-256color", "COLORTERM": "truecolor"}, "truecolor", False),
    ({"TERM": "xterm"}, "8", False),
    ({"TERM": "dumb"}, "mono", False),
    ({"TERM": "xterm-256color", "NO_COLOR": "1"}, "mono", True),
)


def _env_discovery_scenario() -> ScenarioDefinition:
    """Environment profiles discover the declared ladder level per subprocess."""

    home_holder: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        home_holder["dir"] = tempfile.TemporaryDirectory(prefix="ac10-env-")
        context.advance(VIRTUAL_STEP_MS)

    def _color_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        home = home_holder["dir"].name
        for index, (profile_env, level, no_color) in enumerate(
            _ENV_COLOR_PROFILES
        ):
            env = _subprocess_env(home, dict(profile_env))
            caps = doctor_capabilities(env)
            context.assert_equal(
                f"env.color.{index}-{sorted(profile_env)}",
                {"env": env, "level": level, "no_color": no_color},
                {
                    "env": env,
                    "level": caps["color"]["level"],
                    "no_color": caps["color"]["no_color"],
                },
            )

    def _locale_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        home = home_holder["dir"].name
        for locale, utf8 in (("C", False), ("C.UTF-8", True)):
            env = _subprocess_env(
                home,
                {"TERM": "xterm-256color", "LC_ALL": locale},
            )
            caps = doctor_capabilities(env)
            context.assert_equal(
                f"env.locale.{locale}.utf8",
                {"env": env, "utf8": utf8},
                {"env": env, "utf8": caps["unicode"]["utf8"]},
            )

    def _terminfo_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        profile = discover_profile(
            environment={"TERM": "xterm-256color"},
            terminfo=TerminfoHints(available=True, colors=16),
            probes=ActiveProbeResults(),
            size=Size(80, 24),
            backend_name="ansi-vt",
            backend_version="1.0",
        )
        context.assert_equal(
            "env.terminfo.colors-16",
            "16",
            profile.color.level.value,
        )

    def _colors_flag_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        profile = discover_profile(
            environment={"TERM": "xterm", "NO_COLOR": "1"},
            terminfo=TerminfoHints(),
            probes=ActiveProbeResults(),
            size=Size(80, 24),
            backend_name="headless",
            backend_version="1.0",
            options=DiscoveryOptions(
                color_level_override=ColorLevel.TRUECOLOR
            ),
        )
        context.assert_equal(
            "env.colors-flag.overrides-no-color",
            {"level": "truecolor", "no_color": False},
            {
                "level": profile.color.level.value,
                "no_color": profile.color.no_color,
            },
        )

    def cleanup(context: ScenarioContext) -> None:
        del context
        directory = home_holder.get("dir")
        if directory is None:
            raise AssertionError("env-discovery cleanup: no isolated home")
        directory.cleanup()
        home_holder.clear()

    return ScenarioDefinition(
        id="AC-10-ENV-PROFILE-DISCOVERY",
        title="TERM/COLORTERM/NO_COLOR/LC_ALL profiles discover the ladder level",
        family=FAMILY,
        requirements=("AVUI-STY-004",),
        profile=PACK_PROFILE,
        implementation="python",
        capabilities=("headless", "virtual-time"),
        setup=setup,
        steps=(
            Step(id="env-color-levels", run=_color_step),
            Step(id="env-locale-utf8", run=_locale_step),
            Step(id="env-terminfo-16", run=_terminfo_step),
            Step(id="env-colors-flag-override", run=_colors_flag_step),
        ),
        cleanup=cleanup,
    )


# ---------------------------------------------------------------------------
# AC-10-CLICOLOR-FORCE (AVUI-STY-004) — committed failing defect evidence
# ---------------------------------------------------------------------------


def _clicolor_force_scenario() -> ScenarioDefinition:
    """CLICOLOR_FORCE must force color past NO_COLOR (AVUI-STY-004).

    The discovery layer does not read CLICOLOR_FORCE, so this scenario fails
    today; it is committed as honest failing evidence for the tracked defect
    rather than being skipped or weakened.
    """

    home_holder: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        home_holder["dir"] = tempfile.TemporaryDirectory(prefix="ac10-force-")
        context.advance(VIRTUAL_STEP_MS)

    def _force_step(context: ScenarioContext) -> None:
        context.advance(VIRTUAL_STEP_MS)
        env = _subprocess_env(
            home_holder["dir"].name,
            {
                "TERM": "xterm-256color",
                "NO_COLOR": "1",
                "CLICOLOR_FORCE": "1",
            },
        )
        caps = doctor_capabilities(env)
        context.assert_equal(
            "env.clicolor-force.forces-color",
            {"env": env, "level": "256", "no_color": False},
            {
                "env": env,
                "level": caps["color"]["level"],
                "no_color": caps["color"]["no_color"],
            },
        )

    def cleanup(context: ScenarioContext) -> None:
        del context
        directory = home_holder.get("dir")
        if directory is None:
            raise AssertionError("clicolor-force cleanup: no isolated home")
        directory.cleanup()
        home_holder.clear()

    return ScenarioDefinition(
        id="AC-10-CLICOLOR-FORCE",
        title="CLICOLOR_FORCE forces color past NO_COLOR (failing: unimplemented)",
        family=FAMILY,
        requirements=("AVUI-STY-004",),
        profile=PACK_PROFILE,
        implementation="python",
        capabilities=("headless", "virtual-time"),
        setup=setup,
        steps=(Step(id="clicolor-force", run=_force_step),),
        cleanup=cleanup,
    )


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    for definition in (
        _color_ladder_scenario(),
        _profile_sweep_scenario(),
        _noncolor_scenario(),
        _term_dumb_scenario(),
        _env_discovery_scenario(),
        _clicolor_force_scenario(),
    ):
        registry.register(definition)
    return registry


__all__ = [
    "FAMILY",
    "LADDER_COLORS",
    "PACK_PROFILE",
    "STATE_PAIRS",
    "build_registry",
]
