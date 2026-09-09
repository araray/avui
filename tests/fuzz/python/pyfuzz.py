#!/usr/bin/env python3
"""Deterministic seeded-loop fuzz runner for the AVUI Python surface.

B06 Q2 (AVUI-TEST-006 + security/parser robustness clauses). Pure runner
scripts over the ``avui`` package: no network, no terminal, no command
side effects; artifacts are written only under ``--out``.

The system g++ has no libFuzzer, so the C++ side uses the same
deterministic seeded-loop approach (see ../cpp/fuzz_harness.cpp). This
runner mirrors it: seed corpus replay, a reproducible mutation schedule,
expected-exception classification (AVUI-typed errors and YAML/JSON parse
failures are domain behavior; anything else is a finding), and
deterministic crash artifacts.

Usage:
    PYTHONPATH=<repo>/python python3 pyfuzz.py <target> <seed-dir> [options]
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import signal
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Targets import the avui package lazily so --help works without it.
# ---------------------------------------------------------------------------

Targets = Dict[str, Callable[[bytes, random.Random], None]]

_INTERESTING_BYTES = bytes(
    [0x00, 0x01, 0x09, 0x0A, 0x0D, 0x1B, 0x20, 0x22, 0x27, 0x5C, 0x5B, 0x5D,
     0x7B, 0x7D, 0x3A, 0x2C, 0x7F, 0x80, 0x9B, 0xC0, 0xC2, 0xE2, 0xED, 0xEF,
     0xF0, 0xF4, 0xFF]
)


def mutate(base: bytes, other: bytes, rng: random.Random,
           max_bytes: int) -> bytes:
    """One deterministic mutation schedule shared by every target."""
    out = bytearray(base)
    if not out:
        out.extend(rng.choice(_INTERESTING_BYTES)
                   for _ in range(1 + rng.randrange(16)))
        return bytes(out[:max_bytes])
    for _ in range(1 + rng.randrange(4)):
        if not out:
            break
        choice = rng.randrange(8)
        if choice == 0:  # flip a bit
            i = rng.randrange(len(out))
            out[i] ^= 1 << rng.randrange(8)
        elif choice == 1:  # interesting byte
            i = rng.randrange(len(out))
            out[i] = rng.choice(_INTERESTING_BYTES)
        elif choice == 2:  # insert bytes
            i = rng.randrange(len(out) + 1)
            n = min(1 + rng.randrange(8), max_bytes - len(out))
            if n > 0:
                out[i:i] = bytes(rng.choice(_INTERESTING_BYTES)
                                 for _ in range(n))
        elif choice == 3:  # erase a slice
            i = rng.randrange(len(out))
            del out[i:i + 1 + rng.randrange(16)]
        elif choice == 4:  # duplicate a slice
            i = rng.randrange(len(out))
            j = min(len(out), i + min(1 + rng.randrange(64), 512))
            slice_ = bytes(out[i:j])
            for _ in range(1 + rng.randrange(4)):
                if len(out) + len(slice_) > max_bytes:
                    break
                out[i:i] = slice_
        elif choice == 5:  # splice from another seed
            if other and len(out) < max_bytes:
                i = rng.randrange(len(out) + 1)
                j = rng.randrange(len(other))
                n = min(1 + rng.randrange(64), len(other) - j,
                        max_bytes - len(out))
                if n > 0:
                    out[i:i] = other[j:j + n]
        elif choice == 6:  # truncate
            del out[rng.randrange(len(out)):]
        else:  # overwrite a run
            i = rng.randrange(len(out))
            n = min(1 + rng.randrange(32), len(out) - i)
            out[i:i + n] = bytes([rng.choice(_INTERESTING_BYTES)]) * n
    return bytes(out[:max_bytes])


# ---------------------------------------------------------------------------
# Target implementations
# ---------------------------------------------------------------------------

def build_targets() -> Targets:
    import yaml

    from avui import ahp as avui_ahp
    from avui.config import composition, source as config_source
    from avui.config.transform_syntax import validate_transform_syntax
    from avui.control import capabilities as control_caps
    from avui.control import envelope as control_envelope
    from avui.data import parsers as data_parsers
    from avui.data import regex_lite as data_regex
    from avui.data import redaction as data_redaction
    from avui.data.transform_expression import (
        TransformGrammarLimits,
        eval_transform_expression,
    )
    from avui.mcp import protocol as mcp_protocol
    from avui.persistence import recording as persistence_recording
    from avui.persistence import snapshot as persistence_snapshot

    def target_config_source(payload: bytes, rng: random.Random) -> None:
        text = payload.decode("utf-8", errors="replace")
        if rng.random() < 0.5:
            config_source.parse_app_source(text, "<fuzz>")
        else:
            config_source.parse_data_source(text, "<fuzz>")

    def target_composition(payload: bytes, rng: random.Random) -> None:
        del rng
        text = payload.decode("utf-8", errors="replace")
        with tempfile.TemporaryDirectory(prefix="avui-fuzz-") as tmp:
            root = Path(tmp) / "app.yaml"
            root.write_text(text, encoding="utf-8")
            composition.load_composed_app(root)

    _PARSER_KINDS = ("raw", "lines", "columns", "csv", "tsv", "json",
                     "jsonl", "regex", "kv", "proc", "passthrough")
    _PARSER_OPTIONS = {
        "csv": {"delimiter": ",", "header": False},
        "regex": {"pattern": r"^\[(?P<level>\w+)\] (?P<msg>.*)$",
                  "multiline": False},
        "kv": {"sep": "=", "names": ["a", "b"]},
        "jsonl": {"strict": False},
        "proc": {"format": "stat"},
    }

    def target_data_parsers(payload: bytes, rng: random.Random) -> None:
        kind = rng.choice(_PARSER_KINDS)
        spec = data_parsers.ParserSpec(kind=kind,
                                       options=dict(_PARSER_OPTIONS.get(kind, {})))
        data_parsers.parse_bytes(payload, spec)

    def target_regex(payload: bytes, rng: random.Random) -> None:
        del rng
        pattern, _, subject = payload.partition(b"\n")
        regex = data_regex.BudgetRegex(
            pattern.decode("utf-8", errors="replace"))
        regex.search(subject.decode("utf-8", errors="replace"))

    def target_transforms(payload: bytes, rng: random.Random) -> None:
        source, _, rest = payload.partition(b"\n")
        source_text = source.decode("utf-8", errors="replace")
        limits = TransformGrammarLimits(max_source_chars=512)
        if rng.random() < 0.5:
            validate_transform_syntax(source_text)
        else:
            try:
                value = json.loads(rest.decode("utf-8", errors="replace"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                value = {}
            eval_transform_expression(source_text, value, limits)

    def target_text_unicode(payload: bytes, rng: random.Random) -> None:
        # Python-side Unicode/codec surface: the sanitizer pipeline is the
        # fixed decode -> strip -> expand stage shared with the C++ target.
        data_parsers.sanitize_for_parsing(payload)
        text = payload.decode("utf-8", errors="replace")
        sanitizer = data_parsers.IncrementalParserSanitizer()
        phase = 1 + rng.randrange(5)
        out = []
        for i in range(0, len(text), phase):
            out.append(sanitizer.feed(text[i:i + phase]))
        out.append(sanitizer.finish())
        "".join(out).encode("utf-8", errors="replace")

    def target_redaction(payload: bytes, rng: random.Random) -> None:
        text = payload.decode("utf-8", errors="replace")
        policy = data_redaction.RedactionPolicy(
            secret_values=(text[:32] or "x", "hunter2"),
            extra_keys=("password",),
        )
        redactor = data_redaction.Redactor(policy)
        try:
            value = json.loads(text)
        except (json.JSONDecodeError, UnicodeDecodeError):
            value = {"secret": text[:64]}
        redactor.redact(value)
        redactor.redact_text(text)

    def target_control_envelope(payload: bytes, rng: random.Random) -> None:
        del rng
        control_envelope.decode_control_envelope(payload)

    def target_capability_profile(payload: bytes, rng: random.Random) -> None:
        del rng
        control_caps.ImplementationCapabilityProfile.from_json(
            json.loads(payload.decode("utf-8", errors="strict")))

    def target_ahp_frame(payload: bytes, rng: random.Random) -> None:
        document = json.loads(payload.decode("utf-8", errors="strict"))
        pick = rng.randrange(3)
        if pick == 0:
            avui_ahp.ChannelSnapshot.from_json(document)
        elif pick == 1:
            avui_ahp.AcceptedAction.from_json(document)
        else:
            avui_ahp.PeerMessage.from_json(document)

    def target_mcp_frame(payload: bytes, rng: random.Random) -> None:
        del rng
        mcp_protocol.decode_message(
            json.loads(payload.decode("utf-8", errors="strict")),
            mcp_protocol.McpLimits())

    def target_snapshot(payload: bytes, rng: random.Random) -> None:
        del rng
        persistence_snapshot.decode_snapshot(payload, expected_app="avui-fuzz")

    def target_recording(payload: bytes, rng: random.Random) -> None:
        del rng
        persistence_recording.decode_recording(payload)

    return {
        "config-source": target_config_source,
        "composition": target_composition,
        "data-parsers": target_data_parsers,
        "regex": target_regex,
        "transforms": target_transforms,
        "text-unicode": target_text_unicode,
        "redaction": target_redaction,
        "control-envelope": target_control_envelope,
        "capability-profile": target_capability_profile,
        "ahp-frame": target_ahp_frame,
        "mcp-frame": target_mcp_frame,
        "snapshot": target_snapshot,
        "recording": target_recording,
    }


# ---------------------------------------------------------------------------
# Runner core
# ---------------------------------------------------------------------------

def load_corpus(seed_dir: Path, max_bytes: int) -> List[bytes]:
    corpus = []
    for path in sorted(seed_dir.iterdir()):
        if not path.is_file():
            continue
        corpus.append(path.read_bytes()[:max_bytes])
    if not corpus:
        raise SystemExit(f"corpus dir '{seed_dir}' has no files")
    return corpus


def write_artifact(out_dir: Path, target: str, iteration: int, kind: str,
                   type_name: str, message: str, payload: bytes,
                   seed: int) -> Path:
    artifact = out_dir / target / f"crash-{iteration}"
    artifact.mkdir(parents=True, exist_ok=True)
    (artifact / "input.bin").write_bytes(payload)
    info = {
        "target": target,
        "iteration": iteration,
        "seed": seed,
        "kind": kind,
        "exception_type": type_name,
        "message": message[:2000],
        "input_bytes": len(payload),
        "traceback": traceback.format_exc(limit=8),
    }
    (artifact / "finding.json").write_text(
        json.dumps(info, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8")
    return artifact


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target")
    parser.add_argument("seed_dir", type=Path)
    parser.add_argument("--out", default="tests/fuzz/artifacts",
                        dest="out")
    parser.add_argument("--iterations", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=20260909)
    parser.add_argument("--max-input-bytes", type=int, default=64 * 1024)
    parser.add_argument("--time-budget", type=float, default=300.0)
    parser.add_argument("--keep-going", action="store_true")
    options = parser.parse_args()

    targets = build_targets()
    if options.target not in targets:
        parser.error("unknown target '%s'; available: %s"
                     % (options.target, " ".join(sorted(targets))))
    run_target = targets[options.target]

    corpus = load_corpus(options.seed_dir, options.max_input_bytes)
    out_dir = Path(options.out)

    # RecursionError is a genuine finding (bounded-compiler clauses require
    # it never escape as one), so sys.setrecursionlimit stays at default.
    import yaml  # noqa: F401  (verified importable before the loop)

    rng = random.Random(options.seed)
    for iteration, payload in enumerate(corpus):
        try:
            run_target(payload, rng)
        except RecursionError:
            artifact = write_artifact(out_dir, options.target, 0,
                                      "recursion", "RecursionError",
                                      "seed triggered unbounded recursion",
                                      payload, options.seed)
            print(f"[crash] seed recursion: {artifact}", file=sys.stderr)
            return 2
        except Exception as error:  # noqa: BLE001  (finding classifier)
            type_name = type(error).__qualname__
            if _is_expected(error, type_name):
                continue
            artifact = write_artifact(out_dir, options.target, 0,
                                      "exception", type_name, str(error),
                                      payload, options.seed)
            print(f"[crash] seed {type_name}: {error}\n  artifact: {artifact}",
                  file=sys.stderr)
            return 2

    start = time.monotonic()
    status = 0
    for iteration in range(1, options.iterations + 1):
        if time.monotonic() - start > options.time_budget:
            print("wall-clock budget reached at iteration %d" % iteration,
                  file=sys.stderr)
            break
        rng = random.Random(options.seed * 6364136223846793005 + iteration)
        base = corpus[rng.randrange(len(corpus))]
        other = corpus[rng.randrange(len(corpus))]
        payload = mutate(base, other, rng, options.max_input_bytes)
        try:
            run_target(payload, rng)
        except RecursionError:
            artifact = write_artifact(out_dir, options.target, iteration,
                                      "recursion", "RecursionError",
                                      "unbounded recursion", payload,
                                      options.seed)
            print(f"[crash] recursion at {iteration}\n  artifact: {artifact}",
                  file=sys.stderr)
            status = 2
            if not options.keep_going:
                break
        except Exception as error:  # noqa: BLE001  (finding classifier)
            type_name = type(error).__qualname__
            if _is_expected(error, type_name):
                continue
            artifact = write_artifact(out_dir, options.target, iteration,
                                      "exception", type_name, str(error),
                                      payload, options.seed)
            print(f"[crash] {type_name} at iteration {iteration}: {error}"
                  f"\n  artifact: {artifact}", file=sys.stderr)
            status = 2
            if not options.keep_going:
                break

    if status == 0:
        print("%s: ok (%d seeds, %d iterations)"
              % (options.target, len(corpus), options.iterations))
    return status


_EXPECTED_BASES: Tuple[type, ...] = ()
_expected_loaded = False


def _is_expected(error: BaseException, type_name: str) -> bool:
    """True when ``error`` is documented domain behavior for hostile input.

    Only typed failures count as expected: avui.errors.AvuiError subclasses,
    YAML parser errors, JSON decode errors, and UTF-8 decode failures
    (replace-mode text targets may still hit undecodable bytes). Plain
    TypeError/KeyError/AttributeError/IndexError/RecursionError and every
    other escape is a finding.
    """
    global _EXPECTED_BASES, _expected_loaded
    if not _expected_loaded:
        from avui.errors import AvuiError
        _EXPECTED_BASES = (AvuiError,)
        _expected_loaded = True
    import json as _json

    import yaml as _yaml
    del type_name
    if isinstance(error, RecursionError):
        return False
    return isinstance(error, _EXPECTED_BASES + (
        _yaml.YAMLError, _json.JSONDecodeError, UnicodeDecodeError,
    ))


if __name__ == "__main__":
    signal.signal(signal.SIGXCPU, signal.default_int_handler)
    sys.exit(main())
