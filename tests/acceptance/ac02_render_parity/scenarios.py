"""AC-02 render-parity acceptance scenarios (B07-S2, file 15 Table 16.7).

Every scenario runs through the B06 F0 framework runner with deterministic
virtual time, headless output, exact requirement IDs per assertion, cleanup
assertions over the ordered render-session teardown, and one canonical
``avui.acceptance-result/v1`` record per run. The corpus, goldens, and profile
declarations live implementation-neutral under ``fixtures/`` and ``goldens/``
(AVUI-TEST-031 shared-corpus artifacts; the native realization consumes the
same documents and goldens at corpus consolidation time).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

from .render_corpus import (
    FRAMES_PER_RENDER,
    TEARDOWN_ORDER,
    CorpusPair,
    FrameEvidence,
    capability_profile,
    corpus_pairs,
    golden_path,
    load_corpus,
    render_pair,
    semantic_golden_path,
)

FAMILY = "AC-RENDER"
PACK_PROFILE = "TP-HEADLESS-80x24"

# Deterministic inputs recorded into the result envelope: fixed viewport,
# fixed virtual-time step, and the corpus pairs enumerated in the recording
# configuration (inputs are part of the evidence, never ambient).
VIRTUAL_STEP_MS = 16


def _sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stable_json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )


def _digest_map(mapping: dict[str, Any]) -> dict[str, str]:
    return {
        key: (
            _sha256_text(value)
            if isinstance(value, str)
            else _sha256_text(_stable_json(value))
        )
        for key, value in sorted(mapping.items())
    }


def _golden_text(pair: CorpusPair) -> str:
    return golden_path(pair.composition_id, pair.profile_id).read_text(
        encoding="utf-8"
    ).rstrip("\n")


def _frame_identity(frame: Any) -> str:
    """Frame content with the per-commit sequence number normalized away."""

    document = frame.to_json()
    document["seq"] = 0
    return _stable_json(document)


def _golden_corpus_scenario() -> ScenarioDefinition:
    """Live headless renders byte-match the committed corpus goldens."""

    pairs = corpus_pairs(load_corpus())
    evidence_by_step: dict[str, FrameEvidence] = {}

    def setup(context: ScenarioContext) -> None:
        recorder = context.adapters("recorder")
        for pair in pairs:
            evidence = render_pair(pair)
            evidence_by_step[f"{pair.composition_id}:{pair.profile_id}"] = evidence
        # The B02 recording envelope carries one deterministic corpus pair's
        # full frame sequence (strictly increasing per-application sequence
        # domain) so the golden is replayable through the real record path.
        recorded_pair = pairs[0]
        recorded = evidence_by_step[
            f"{recorded_pair.composition_id}:{recorded_pair.profile_id}"
        ]
        recorder.capture_capabilities(0, capability_profile(recorded_pair))
        for index, frame in enumerate(recorded.frames):
            recorder.capture_frame(index * VIRTUAL_STEP_MS, frame)
        context.advance(VIRTUAL_STEP_MS)

    def _pair_step(pair: CorpusPair) -> Callable[[ScenarioContext], None]:
        def run(context: ScenarioContext) -> None:
            context.advance(VIRTUAL_STEP_MS)
            evidence = evidence_by_step[f"{pair.composition_id}:{pair.profile_id}"]
            expected = _golden_text(pair)
            context.assert_equal(
                f"{pair.composition_id}.{pair.profile_id}.display-golden-bytes",
                {"sha256": _sha256_text(expected), "bytes": len(expected)},
                {
                    "sha256": _sha256_text(evidence.display_canonical),
                    "bytes": len(evidence.display_canonical),
                },
            )
            context.assert_equal(
                f"{pair.composition_id}.{pair.profile_id}.display-roundtrip",
                _sha256_text(evidence.display_canonical),
                _sha256_text(evidence.display.serialize()),
            )
            identities = [_frame_identity(frame) for frame in evidence.frames]
            context.assert_equal(
                f"{pair.composition_id}.{pair.profile_id}.frame-count",
                FRAMES_PER_RENDER,
                len(evidence.frames),
            )
            context.assert_equal(
                f"{pair.composition_id}.{pair.profile_id}.frame-repaint-identity",
                [identities[0]] * len(identities),
                identities,
            )
            context.assert_equal(
                f"{pair.composition_id}.{pair.profile_id}.render-teardown-order",
                list(TEARDOWN_ORDER),
                list(evidence.closed_steps),
            )

        return run

    def cleanup(context: ScenarioContext) -> None:
        del context
        if len(evidence_by_step) != len(pairs):
            raise AssertionError(
                "golden-corpus cleanup: not every corpus pair rendered "
                f"({len(evidence_by_step)}/{len(pairs)})"
            )
        evidence_by_step.clear()

    return ScenarioDefinition(
        id="AC-02-GOLDEN-CORPUS",
        title="Committed display-list goldens byte-match live headless renders",
        family=FAMILY,
        requirements=("AVUI-TEST-031", "AVUI-REN-003", "AVUI-REN-005"),
        profile=PACK_PROFILE,
        implementation="python",
        capabilities=("display-list-golden", "headless", "recording", "virtual-time"),
        setup=setup,
        steps=tuple(
            Step(
                id=f"golden-{pair.composition_id}-{pair.profile_id}",
                run=_pair_step(pair),
            )
            for pair in pairs
        ),
        cleanup=cleanup,
    )


def _repeated_run_scenario() -> ScenarioDefinition:
    """Two independent runs, paint-twice, and state digests are identical."""

    pairs = corpus_pairs(load_corpus())
    runs: dict[str, dict[str, tuple[FrameEvidence, FrameEvidence]]] = {}

    def setup(context: ScenarioContext) -> None:
        for pair in pairs:
            first = render_pair(pair)
            second = render_pair(pair)
            runs.setdefault(pair.composition_id, {})[pair.profile_id] = (
                first,
                second,
            )
        context.advance(VIRTUAL_STEP_MS)

    composition_ids = sorted({pair.composition_id for pair in pairs})

    def _composition_step(
        composition_id: str,
    ) -> Callable[[ScenarioContext], None]:
        def run(context: ScenarioContext) -> None:
            context.advance(VIRTUAL_STEP_MS)
            composition_runs = runs[composition_id]
            context.assert_equal(
                f"{composition_id}.repeated-run-display-identity",
                _digest_map(
                    {
                        profile: first.display_canonical
                        for profile, (first, _second) in composition_runs.items()
                    }
                ),
                _digest_map(
                    {
                        profile: second.display_canonical
                        for profile, (_first, second) in composition_runs.items()
                    }
                ),
            )
            context.assert_equal(
                f"{composition_id}.repeated-run-state-digests",
                _digest_map(
                    {
                        profile: first.widget_digests
                        for profile, (first, _second) in composition_runs.items()
                    }
                ),
                _digest_map(
                    {
                        profile: second.widget_digests
                        for profile, (_first, second) in composition_runs.items()
                    }
                ),
            )
            observed_purity = {
                profile: {
                    address: all(flags.values())
                    for address, flags in first.widget_purity.items()
                }
                for profile, (first, _second) in composition_runs.items()
            }
            context.assert_equal(
                f"{composition_id}.paint-twice-measure-twice-state-stable",
                {
                    profile: {address: True for address in flags}
                    for profile, flags in observed_purity.items()
                },
                observed_purity,
            )

        return run

    def cleanup(context: ScenarioContext) -> None:
        del context
        if not runs:
            raise AssertionError("repeated-run cleanup: no runs were recorded")
        runs.clear()

    return ScenarioDefinition(
        id="AC-02-REPEATED-RUN-IDENTITY",
        title="Repeated independent runs, paint-twice, and state digests match",
        family=FAMILY,
        requirements=("AVUI-TEST-031", "AVUI-REN-005", "AVUI-REN-006"),
        profile=PACK_PROFILE,
        implementation="python",
        capabilities=("display-list-golden", "headless", "virtual-time"),
        setup=setup,
        steps=tuple(
            Step(
                id=f"identity-{composition_id}",
                run=_composition_step(composition_id),
            )
            for composition_id in composition_ids
        ),
        cleanup=cleanup,
    )


def _semantic_invariance_scenario() -> ScenarioDefinition:
    """State/semantic digests do not depend on the capability profile."""

    pairs = corpus_pairs(load_corpus())
    renders: dict[str, dict[str, FrameEvidence]] = {}

    def setup(context: ScenarioContext) -> None:
        for pair in pairs:
            renders.setdefault(pair.composition_id, {})[pair.profile_id] = (
                render_pair(pair)
            )
        context.advance(VIRTUAL_STEP_MS)

    composition_ids = sorted({pair.composition_id for pair in pairs})

    def _composition_step(
        composition_id: str,
    ) -> Callable[[ScenarioContext], None]:
        def run(context: ScenarioContext) -> None:
            context.advance(VIRTUAL_STEP_MS)
            composition_renders = renders[composition_id]
            golden = semantic_golden_path(composition_id).read_text(
                encoding="utf-8"
            ).rstrip("\n")
            context.assert_equal(
                f"{composition_id}.semantic-digest-profile-invariant",
                _digest_map(
                    {
                        profile: evidence.semantic
                        for profile, evidence in composition_renders.items()
                    }
                ),
                _digest_map(
                    {
                        profile: golden
                        for profile in composition_renders
                    }
                ),
            )

        return run

    def cleanup(context: ScenarioContext) -> None:
        del context
        if not renders:
            raise AssertionError("semantic cleanup: no renders were recorded")
        renders.clear()

    return ScenarioDefinition(
        id="AC-02-SEMANTIC-INVARIANCE",
        title="State and semantic digests are capability-profile invariant",
        family=FAMILY,
        requirements=("AVUI-TEST-031", "AVUI-REN-005"),
        profile=PACK_PROFILE,
        implementation="python",
        capabilities=("headless", "virtual-time"),
        setup=setup,
        steps=tuple(
            Step(
                id=f"semantic-{composition_id}",
                run=_composition_step(composition_id),
            )
            for composition_id in composition_ids
        ),
        cleanup=cleanup,
    )


def _caps_neutrality_scenario() -> ScenarioDefinition:
    """Every declared profile serializes byte-stably as avui.caps/v1."""

    pairs = corpus_pairs(load_corpus())
    profiles = {pair.profile_id: capability_profile(pair) for pair in pairs}

    def _profile_step(profile_id: str) -> Callable[[ScenarioContext], None]:
        def run(context: ScenarioContext) -> None:
            context.advance(VIRTUAL_STEP_MS)
            profile = profiles[profile_id]
            encoded = profile.serialize()
            decoded = type(profile).deserialize(encoded)
            context.assert_equal(
                f"{profile_id}.caps-json-roundtrip",
                {"schema": profile.SCHEMA, "sha256": _sha256_text(encoded)},
                {
                    "schema": decoded.SCHEMA,
                    "sha256": _sha256_text(decoded.serialize()),
                },
            )
            context.assert_equal(
                f"{profile_id}.caps-language-neutral-keys",
                True,
                all(
                    isinstance(key, str) and key.isascii()
                    for key in profile.to_json()
                ),
            )

        return run

    return ScenarioDefinition(
        id="AC-02-CAPS-NEUTRALITY",
        title="Capability profiles serialize byte-stably as avui.caps/v1",
        family=FAMILY,
        requirements=("AVUI-BCK-006", "AVUI-REN-003"),
        profile=PACK_PROFILE,
        implementation="python",
        capabilities=("headless",),
        steps=tuple(
            Step(id=f"caps-{profile_id}", run=_profile_step(profile_id))
            for profile_id in sorted(profiles)
        ),
    )


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    for definition in (
        _golden_corpus_scenario(),
        _repeated_run_scenario(),
        _semantic_invariance_scenario(),
        _caps_neutrality_scenario(),
    ):
        registry.register(definition)
    return registry


__all__ = ["FAMILY", "PACK_PROFILE", "build_registry"]
