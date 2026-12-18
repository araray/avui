"""AHP pure-core tests: SemVer negotiation, the shared reducer corpus
(determinism and expected states), host-side preconditions, channel-log
bounds/compaction/idempotency, stale rejection with the current head, and
peer-message documents (AVUI-AHP-002/003/008/011). Shares the exact corpus
of tests/ahp with the AVUI/C++ suite (AVUI-AHP-015).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from avui.ahp import (
    ActionOrigin,
    AhpError,
    ChannelAction,
    ChannelLog,
    PeerMessage,
    ReducerBounds,
    SemanticVersion,
    VersionRange,
    negotiate_version,
    stale_action_error,
    validate_channel_uri,
)
from avui.control import ControlErrorCode

CORPUS_DIR = Path(__file__).resolve().parents[2] / "tests" / "ahp"


def load_corpus(name: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(
        (CORPUS_DIR / name).read_text(encoding="utf-8")
    )
    return document


def transcript_reducer(
    state: Mapping[str, Any], action: ChannelAction
) -> dict[str, Any]:
    """Canonical transcript reducer shared with AVUI/C++ (tests/ahp corpus)."""
    messages = [dict(message) for message in state.get("messages", [])]
    system = [dict(note) for note in state.get("system", [])]
    if action.kind == "message.append":
        messages.append(
            {
                "id": action.payload["id"],
                "text": action.payload["text"],
                "origin": action.origin.to_json(),
            }
        )
    elif action.kind == "message.retract":
        messages = [
            message for message in messages if message["id"] != action.payload["id"]
        ]
    elif action.kind == "system.note":
        system.append(dict(action.payload))
    return {"messages": messages, "system": system}


def transcript_precondition(state: Mapping[str, Any], action: ChannelAction) -> bool:
    """Host-side precondition: a retract is lawful only while the target
    message exists and is not pinned."""
    if action.kind != "message.retract":
        return True
    for message in state.get("messages", []):
        if message["id"] == action.payload["id"]:
            return not message.get("pinned", False)
    return False


def make_log(bounds: ReducerBounds | None = None) -> ChannelLog:
    return ChannelLog(
        "ahp://session/s1/channel/transcript",
        1,
        transcript_reducer,
        transcript_precondition,
        {"messages": [], "system": []},
        bounds,
    )


def action(
    client: str, ordinal: int, base: int, kind: str, payload: dict[str, Any]
) -> ChannelAction:
    return ChannelAction(ActionOrigin(client, ordinal), base, kind, payload)


class TestVersion:
    def test_strict_parsing(self) -> None:
        version = SemanticVersion.parse("0.8.0")
        assert (version.major, version.minor, version.patch) == (0, 8, 0)
        assert str(version) == "0.8.0"
        assert version.to_json() == "0.8.0"
        for bad in (
            "",
            "0.8",
            "0.8.0.1",
            "v0.8.0",
            "0.8.x",
            "0.08.0",
            "0.8.-1",
            "10000.0.0",
            "0.8.0 ",
            " 0.8.0",
            "9" * 64,
        ):
            with pytest.raises(AhpError):
                SemanticVersion.parse(bad)

    def test_negotiation_matrix(self) -> None:
        # Covers AVUI-AHP-008: negotiation proceeds at the highest
        # mutually supported version; an empty intersection fails.
        pinned = VersionRange.pinned(SemanticVersion(0, 8, 0))
        highest = negotiate_version(
            VersionRange(SemanticVersion(0, 8, 0), SemanticVersion(0, 9, 2)),
            VersionRange(SemanticVersion(0, 7, 0), SemanticVersion(0, 8, 5)),
        )
        assert highest == SemanticVersion(0, 8, 5)
        assert negotiate_version(pinned, pinned) == SemanticVersion(0, 8, 0)
        # Empty intersection fails negotiation.
        assert (
            negotiate_version(VersionRange.pinned(SemanticVersion(0, 9, 0)), pinned)
            is None
        )
        assert (
            negotiate_version(
                VersionRange(SemanticVersion(0, 6, 0), SemanticVersion(0, 7, 4)),
                pinned,
            )
            is None
        )
        # Client wider than host proceeds at the host maximum.
        assert negotiate_version(
            VersionRange(SemanticVersion(0, 1, 0), SemanticVersion(0, 99, 0)), pinned
        ) == SemanticVersion(0, 8, 0)
        with pytest.raises(AhpError):
            VersionRange(SemanticVersion(0, 9, 0), SemanticVersion(0, 8, 0))


class TestReducerCorpus:
    def test_cases_match_exactly(self) -> None:
        # Covers AVUI-AHP-003: pure reducers, no hidden state; identical
        # (state, action) inputs produce identical next state.
        corpus = load_corpus("reducer_corpus.json")
        for entry in corpus["cases"]:
            act = ChannelAction.from_json(entry["action"])
            initial = entry["initial"]
            # Determinism: identical inputs reduce identically, repeatedly.
            first = transcript_reducer(initial, act)
            for _ in range(8):
                assert transcript_reducer(initial, act) == first, entry["name"]
            assert first == entry["expected"], entry["name"]

    def test_preconditions(self) -> None:
        corpus = load_corpus("reducer_corpus.json")
        for entry in corpus["preconditions"]:
            act = ChannelAction.from_json(entry["action"])
            assert transcript_precondition(entry["state"], act) == entry["allowed"], (
                entry["name"]
            )


class TestChannelLog:
    def test_snapshot_then_ordered_stream_reconstructs(self) -> None:
        log = make_log()
        first = log.apply(
            action("C", 1, 0, "message.append", {"id": "c1", "text": "hello"})
        )
        assert first.accepted and not first.duplicate
        assert first.action is not None and first.action.sequence == 1
        second = log.apply(
            action("D", 1, 1, "message.append", {"id": "d1", "text": "hi"})
        )
        assert second.accepted
        assert log.head == 2

        fresh = log.catch_up(0)
        assert fresh.snapshot.sequence == 2
        rebuilt: dict[str, Any] = {"messages": [], "system": []}
        for accepted in fresh.actions:
            rebuilt = transcript_reducer(rebuilt, accepted.action)
        assert rebuilt == log.state
        assert log.catch_up(2).actions == ()
        assert len(log.catch_up(1).actions) == 1

    def test_stale_base_carries_current_head_and_precondition_invalidation(
        self,
    ) -> None:
        # Covers AVUI-AHP-011: a stale base or an invalidated
        # precondition is rejected with the current head in context.
        # AVUI-SEC-026: stale generations fail typed, never resurrect.
        log = make_log()
        assert log.apply(
            action("C", 1, 0, "message.append", {"id": "m1", "text": "draft"})
        ).accepted
        stale = log.apply(
            action("C", 2, 0, "message.append", {"id": "c2", "text": "late"})
        )
        assert not stale.accepted
        assert stale.error is not None
        assert stale.error.code is ControlErrorCode.ACTION_STALE
        assert stale.error.retryable
        assert stale.error.context == {"currentHead": 1}
        assert log.head == 1
        # Precondition invalidation at a matching base is also stale.
        missing = log.apply(action("D", 1, 1, "message.retract", {"id": "ghost"}))
        assert not missing.accepted
        assert missing.error is not None
        assert missing.error.code is ControlErrorCode.ACTION_STALE
        assert missing.error.context == {"currentHead": 1}

    def test_degraded_channel_is_read_only(self) -> None:
        log = make_log()
        log.set_degraded(True, "stability index advanced incompatibly")
        outcome = log.apply(
            action("C", 1, 0, "message.append", {"id": "c1", "text": "x"})
        )
        assert not outcome.accepted
        assert outcome.error is not None
        assert outcome.error.code is ControlErrorCode.VALIDATION_FAILED
        assert "degraded" in outcome.error.message
        assert log.head == 0
        log.set_degraded(False)
        assert log.apply(
            action("C", 1, 0, "message.append", {"id": "c1", "text": "x"})
        ).accepted

    def test_state_byte_bound_rejects_without_mutation(self) -> None:
        log = make_log(ReducerBounds(max_state_bytes=256))
        outcome = log.apply(
            action("C", 1, 0, "message.append", {"id": "big", "text": "x" * 4096})
        )
        assert not outcome.accepted
        assert outcome.error is not None
        assert outcome.error.code is ControlErrorCode.VALIDATION_FAILED
        assert log.head == 0
        assert log.state["messages"] == []

    def test_compaction_retains_bounded_origins_for_idempotent_resubmission(
        self,
    ) -> None:
        log = make_log(ReducerBounds(max_log_actions=2, max_compacted_origins=4))
        for index in range(1, 6):
            outcome = log.apply(
                action(
                    "C",
                    index,
                    index - 1,
                    "message.append",
                    {"id": f"m{index}", "text": "x"},
                )
            )
            assert outcome.accepted, index
        assert log.head == 5
        catch_up = log.catch_up(0)
        assert catch_up.snapshot.sequence == 5
        assert catch_up.snapshot.state == dict(log.state)
        # Resubmitting a compacted origin is an idempotent duplicate:
        # accepted without re-applying or advancing the head.
        duplicate = log.apply(
            action("C", 1, 0, "message.append", {"id": "m1", "text": "x"})
        )
        assert duplicate.accepted and duplicate.duplicate
        assert log.head == 5
        assert len(log.state["messages"]) == 5
        # A retained (uncompacted) origin reports its original sequence.
        retained = log.apply(
            action("C", 5, 4, "message.append", {"id": "m5", "text": "x"})
        )
        assert retained.duplicate
        assert retained.action is not None and retained.action.sequence == 5

    def test_peer_message_round_trip_and_malformed_rejection(self) -> None:
        log = make_log()
        assert log.apply(
            action("C", 9, 0, "message.append", {"id": "c9", "text": "hello"})
        ).accepted

        action_message = PeerMessage(
            PeerMessage.TYPE_ACTION,
            log.uri,
            action=log.catch_up(0).actions[0],
        )
        parsed_action = PeerMessage.from_json(action_message.to_json())
        assert parsed_action.action is not None
        assert parsed_action.action.sequence == 1
        assert parsed_action.action.action.origin == ActionOrigin("C", 9)

        rejected_message = PeerMessage(
            PeerMessage.TYPE_REJECTED,
            log.uri,
            "trace-reject",
            origin=ActionOrigin("C", 10),
            error=stale_action_error(1),
        )
        parsed_rejected = PeerMessage.from_json(rejected_message.to_json())
        assert parsed_rejected.trace_id == "trace-reject"
        assert parsed_rejected.error is not None
        assert parsed_rejected.error.code is ControlErrorCode.ACTION_STALE
        assert parsed_rejected.error.context == {"currentHead": 1}

        catchup_message = PeerMessage(
            PeerMessage.TYPE_CATCH_UP, log.uri, catch_up=log.catch_up(0)
        )
        parsed_catchup = PeerMessage.from_json(catchup_message.to_json())
        assert parsed_catchup.catch_up is not None
        assert parsed_catchup.catch_up.snapshot.sequence == 1
        assert len(parsed_catchup.catch_up.actions) == 1

        with pytest.raises(AhpError):
            PeerMessage.from_json({"type": "ahp.bogus", "channel": "ahp://x"})
        not_an_object: Any = ["not", "an", "object"]
        with pytest.raises(AhpError):
            PeerMessage.from_json(not_an_object)
        with pytest.raises(AhpError):
            PeerMessage.from_json({"type": "ahp.action", "channel": "ahp://x"})
        with pytest.raises(AhpError):
            ChannelAction.from_json({"kind": "k"})

    def test_uri_and_action_validation_bounds(self) -> None:
        with pytest.raises(AhpError):
            action("c" * 65, 1, 0, "k", {})
        with pytest.raises(AhpError):
            ChannelLog("not-ahp", 1, transcript_reducer)
        with pytest.raises(AhpError):
            validate_channel_uri("ahp://")
        with pytest.raises(AhpError):
            action("C", 1, 0, "k" * 65, {})
        with pytest.raises(AhpError):
            action(
                "C",
                1,
                0,
                "message.append",
                {"id": "x", "text": "y" * (70 * 1024)},
            )
