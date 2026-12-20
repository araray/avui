# Portability and degraded environments (user guide)

[![Select the least demanding output](assets/diagrams/backend.svg)](assets/diagrams/backend.png)

This document describes how AVUI behaves in degraded, constrained, or
minimal environments, what you will see when a capability is missing, and
which platform combinations are verified locally versus deferred to hosted
platform runs. It is user documentation for the degradation contracts of
AVUI-PORT-003 through AVUI-PORT-008 (see `docs/specs/14-quality-security-
portability.md`, Table 15.17); the probe corpus that produced the local
evidence lives in `tests/portability/` and is summarized at the end.

The rule across every row is: **degrade, never hang, never crash.**

## Terminal capability degradation

Every frame renders against an immutable capability profile
(`avui.caps/v1`) discovered at startup from the environment, the bundled
terminal profile database, terminfo (on POSIX), and bounded active probes.
Environment variables inform discovery but never prove a capability.

| Environment | Behavior |
| --- | --- |
| `TERM=dumb` | The runtime refuses interactive mode and runs render-once/plain-text mode: exactly one plain frame is printed to stdout, no alternate screen, no mouse/keyboard capture, exit 0. This is a valid non-interactive target, not an error. |
| `NO_COLOR` set | Color collapses to monochrome (`color.level: mono`, `color.no_color: true`); all states remain distinguishable through attributes and layout. |
| `--colors {truecolor,256,16,8,mono}` | Explicit override wins over discovery. `mono` never emits color SGR sequences. |
| TERM ladder | Discovery maps `xterm-256color` → 256 (or truecolor where reported), `xterm` → 8, `vt100` → mono. Unknown TERM degrades to a functional conservative profile rather than failing. |
| Missing/unusable terminfo (`TERMINFO`/`TERMINFO_DIRS` point nowhere) | Discovery proceeds from environment hints and the profile database; a usable profile is produced. The runner links libtinfo for terminfo reads but does not require a terminal database to start. |
| ncurses absent | The default build does not link or require libncurses (the optional ncurses backend is off; verify with `ldd $(which avui-run)`). Render-once and headless paths work without it. |
| Non-UTF-8 locale (`LC_ALL=C`, `LANG=C`) | Glyph sets degrade to ASCII-safe rendering and width calculations stay consistent between measure and paint; render-once frames honor the terminal width. |
| Bidirectional text | **Not supported in this release.** The portability matrix and this document record that explicitly; cursor/selection APIs keep grapheme-domain positions so future support is not foreclosed. Mixed-direction text renders in logical order without reordering. |

## Geometry limits

| Size | Behavior |
| --- | --- |
| Below minimum size (e.g. 2x10) | The runner paints a truncated "terminal too small" indicator, stays responsive, and honors the quit key. |
| Zero rows/columns (0x0, 24x0) | The run fails bounded with a diagnostic (`fatal error` plus a crash report path); the alternate screen is exited and the terminal restored. It never hangs. |

## Pipes and non-terminal contexts

- With stdin/stdout attached to pipes, interactive acquisition is refused
  with a bounded diagnostic ("input and output must both be terminals",
  exit 2, crash report path printed). Use `--render-once` for plain text.
- `TERM=dumb` and `--render-once` never import plugins and never acquire a
  terminal.
- CLI subcommands that do not need a terminal (`validate`, `check`,
  `doctor`, `config normalize`, `inspect`, `record`, `replay`) work fully
  on pipes.

## Missing infrastructure

| Degradation | Behavior |
| --- | --- |
| Read-only or unusable state/cache directories (`XDG_STATE_HOME`, `XDG_CACHE_HOME`) | `avui-run doctor` flags the path as unhealthy under `paths.permissions` with remediation advice; applications continue to run. |
| Unavailable state root | Reported by `doctor`; runs stay usable. |
| No process-spawn available (`PATH` empty, denied by profile) | Command providers are refused at validation under the default restricted profile with structured `AVC-SECURITY-CAPABILITY` / `AVC-REGISTRY-PROFILE-DENIED` errors; under an explicitly trusted profile the app starts, the provider surface reports unavailability, and the UI remains responsive to the quit key. Nothing blocks. |
| No network | Network-dependent providers fail with provider-unavailable diagnostics; static/command providers and the UI continue. |
| Missing ICU | The bundled Unicode data tables (`generated-ucd-tables`) are the default; no ICU runtime is required. Building with `AVUI_UNICODE=icu` requires ICU 74+ headers for the InCB (GB9c) properties; older system ICU fails to compile (see compile probes below). |
| No terminfo database | Capability discovery falls back to environment hints and the bundled profile database; a functional profile is always produced. |

`avui-run doctor` reports the actual environment (terminal capabilities,
backends, state-path health, locale) and is the quickest way to see what the
runtime will do in a given environment.

## Platform capability deviations (truthful posture)

- **Linux (x86_64, this repo's verification host):** first-class. All
  degraded-profile probes in `tests/portability/` were executed and pass on
  Linux with the native `avui-run` runner.
- **Windows:** the tiering contract is VT-preferred, ConPTY for hosted
  sessions, legacy console API fallback, and console-event or polled resize
  with no fake `SIGWINCH` assumptions (AVUI-PORT-009). The implementation
  ships Windows backend sources (`windows_conpty`, `windows_legacy`,
  `windows_input`, `windows_tiered`) and tests, but **no Windows execution
  evidence exists in this repository's local runs — DEFERRED-OWNER: hosted
  Windows backend conformance**.
- **macOS:** same posture — code is present, hosted conformance execution is
  **DEFERRED-OWNER**.
- **Other platforms / cross-compilation targets:** no local cross toolchains
  are exercised; any cross-target claims are **DEFERRED-OWNER**.
- **Bidirectional text:** unsupported in this release (see table above).
- **ICU build variant:** compiles only with ICU ≥ 74 (InCB properties);
  against ICU 74+ the runner reports `unicode_data_source: icu` from
  `doctor`. Older distributions (e.g. ICU 70) fail at compile time with
  `UCHAR_INCB` undefined — a build-time incompatibility, not a runtime
  degradation.

## Local verification corpus

Reproduce the evidence with:

```sh
scripts/configure.sh && cmake --build build --target avui_cli -j
python3 tests/portability/portability_probes.py --runner build/cpp/avui-run \
    --out tests/portability/results/local.json
tests/portability/compile_probes.sh . tests/portability/results/compile.json
```

The behavioral corpus (`portability_probes.py`) is stdlib-only, runs each
probe on a private PTY or with pipes, and enforces a wall-clock budget per
probe: a probe that exceeds its budget is recorded as `hang` and fails the
corpus, so the "never hang" contract is measured. The compile probes
(`compile_probes.sh`) exercise core-only and ICU build variants that are
locally feasible.

Latest local run: 18/18 behavioral probes pass, 0 hung (see
`tests/portability/results/` for the machine-readable records).
