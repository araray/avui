# Portability and degradation guide

[![Select the least demanding output](../assets/diagrams/backend.svg)](../assets/diagrams/backend.png)

AVUI is built to remain usable across terminal and platform variance: every
enhanced behavior is capability-gated against an immutable per-frame
capability profile with a functional fallback, and the rule across every row
is **degrade, never hang, never crash**. This guide is the command-level
companion to `docs/portability.md` (the detailed degradation contract and
local probe corpus).

Companion guides: [observability.md](observability.md) for `doctor`,
[security.md](security.md) for why degraded paths never widen trust,
[persistence.md](persistence.md) for state-directory behavior on read-only
media.

## Backends

The verified backend surface (as reported by `doctor` on a headless host):

| Backend | Runtime | Availability |
| --- | --- | --- |
| `headless` | both | always; deterministic in-memory backend, no terminal acquisition |
| `ansi-vt` | both | interactive POSIX terminal backend; requires stdin **and** stdout to be terminals |
| `windows-terminal` | native | Windows tiered backend (VT preferred, ConPTY for hosted sessions, legacy console API fallback, console-event or polled resize) |
| render-once | both | plain-text mode over any stdout — also the automatic `TERM=dumb` path |
| curses | Python | stdlib-curses boundary module (`avui.backend.curses_backend`) — the sole curses touch point; the default build does not require it |

The Python tree additionally carries the Windows backend family
(`windows_conpty`, `windows_legacy`, `windows_input`, `windows_tiered`).
`doctor`'s `backend.availability` check reports exactly which backends are
usable in the current environment and why the others are not (verified:
`"only the headless backend is currently usable"` with per-backend reasons
such as "interactive POSIX terminal backend requires terminal input/output"
and "Windows terminal backend is unavailable on this platform").

## Capability discovery

Each frame renders against an immutable `avui.caps/v1` profile discovered at
startup from the environment, the bundled terminal profile database, terminfo
(on POSIX), and bounded active probes (100 ms default timeout). Verified
profile fields from `doctor --format json` / details: color level and
`no_color` flag, attributes (bold/italic/underline/…), input capabilities
(mouse mode, bracketed paste, focus events, keyboard protocol), output
capabilities (cursor control/shape, synchronized output, clipboard,
hyperlinks, title), size, ambiguous-width policy, and the resolved terminal
profile/cache key. Environment variables inform discovery but never prove a
capability. Explicit `--colors {auto,truecolor,256,16,8,mono}` overrides
discovery; `--ascii` forces ASCII-safe glyph output.

## Degradation matrix

| Axis | Preferred | Mandated fallback | Verified command |
| --- | --- | --- | --- |
| Color | Direct SGR truecolor | 256 → 16 → 8 → mono ladder with non-color state indicators; `NO_COLOR` respected | `NO_COLOR=1 avui run --render-once app.yaml`; `avui run --render-once --colors mono app.yaml` |
| Interactive terminal | Alternate-screen interactive mode | Refuse bounded or render one plain frame | `TERM=dumb avui run app.yaml` → `avui: TERM=dumb; using render-once/plain-text mode`, one frame, exit 0 |
| Non-terminal stdin/stdout | — | Interactive acquisition refused with a bounded diagnostic (exit 2, crash-report path, terminal restored) | piping stdin/stdout into `avui run` without `--render-once` |
| Unicode | UTF-8, UAX #29 graphemes, UAX #11 widths, emoji-aware | ASCII glyph-set degradation; measure/paint widths stay consistent | `LC_ALL=C avui run --render-once app.yaml` |
| Mouse | Full reporting with capture | Pointer features inert; complete keyboard operability is the fallback, not an alternative | capability-gated; no behavior depends on mouse |
| Focus events | Terminal focus in/out | Polling/stateless operation; absence never corrupts state | capability-gated |
| Bracketed paste | Delimited multi-line paste with size limits | Plain input stream with paste sanitization; limits enforced either way | capability-gated |
| Terminal size | Full layout at declared geometry | Below the 20×5 degraded floor, a minimal "terminal too small" surface renders and recovers on resize; zero-size fails bounded with restoration | native probe corpus |
| Terminal identity | Full capability discovery | `TERM=dumb` → render-once/plain text; unknown TERM → conservative functional profile; SSH/tmux/screen → bounded probe timeouts with multiplexer profile entries | `TERM=dumb` row above |
| OS integration | POSIX signals/self-pipe | Windows console events/ConPTY, legacy console API with polled resize where signals are absent; no fake `SIGWINCH` assumptions | native Windows family (execution deferred, below) |

Notes on two rows:

- `--render-once` and `TERM=dumb` never import plugins and never acquire a
  terminal; CLI subcommands that do not need a terminal (`validate`,
  `check`, `doctor`, `config normalize`, `config migrate`, `inspect`,
  `explain-layout`, `schema`, `version`, `replay`) work fully on pipes.
- **Bidirectional text is not supported in this release.** Mixed-direction
  text renders in logical order without reordering; cursor/selection APIs
  keep grapheme-domain positions so future support is not foreclosed.

## Degraded infrastructure

Verified by `doctor` (the `paths.permissions` check) and the probe corpus:

| Degradation | Behavior |
| --- | --- |
| Read-only or unusable state/cache directories | `doctor` flags the path as unhealthy with remediation advice; applications continue to run |
| No process spawn (empty `PATH`, denied by profile) | Command providers are refused at validation under restricted with structured `AVC-SECURITY-CAPABILITY` / `AVC-REGISTRY-PROFILE-DENIED` errors; under an explicitly trusted profile the app starts, the provider surface reports unavailability, and the UI stays responsive |
| No network | Network-dependent providers fail with provider-unavailable diagnostics; static/command providers and the UI continue |
| No terminfo database | Discovery falls back to environment hints and the bundled profile database; a functional profile is always produced |
| No ICU | The bundled Unicode data tables are the default in both runtimes (native `doctor` reports `unicode_data_source: "bundled"`; Python uses `unicodedataplus` 15.1); no ICU runtime is required |

## Platform tiers and honest execution evidence

- **Linux (x86_64)** is the first-class verification host of this
  repository; the degraded-profile probes in `tests/portability/` all pass
  on Linux with the native runner (18/18 behavioral probes, 0 hung, wall-
  clock budgets enforced per probe so the "never hang" contract is measured).
- **Windows (x86_64)** — hosted execution is now verified: the full tree
  builds on MSVC (VS 2026) and clang-cl against vcpkg, with the native
  suite at 2222/2226 (the four remaining failures are one ConPTY family
  with a documented environmental suspect) and the Python suite at
  3164 passed on CPython 3.13. The [Windows development
  guide](windows-development.md) records the verified setup, the porting
  rules the tree follows (flock-faithful locks, Everyone-write DACL
  audits, LF-locked artifacts), and the honest remainder.
- **macOS** — out of V1 scope per ADR-0012 (owner decision): the POSIX
  paths and tiered backend code remain, hosted conformance execution is
  post-v1.

`avui-run reset-terminal` (native) is the explicit terminal-reset tool for a
terminal left corrupted when even in-process restoration failed; run from a
real terminal it restores canonical mode and emits the reset sequence, and on
pipes it reports bounded inaction (verified: `avui: terminal reset failed:
descriptors are not a terminal; nothing to reset`, exit 0). `doctor` on both
runtimes is the quickest environment probe before filing portability issues.

## Reproducing the evidence

```sh
# native probes (private PTY or pipes per probe, wall-clock budgets)
env -u LD_LIBRARY_PATH /usr/bin/cmake -S . -B build -DAVUI_BUILD_TESTS=ON
env -u LD_LIBRARY_PATH /usr/bin/cmake --build build -j
python3 tests/portability/portability_probes.py --runner build/cpp/avui-run \
    --out tests/portability/results/local.json
tests/portability/compile_probes.sh . tests/portability/results/compile.json
```

The behavioral corpus is stdlib-only and records `hang` for any probe that
exceeds its budget, so the never-hang contract is enforced, not assumed.

## Where the code lives

| Area | Python | C++ |
| --- | --- | --- |
| Backend core / headless | `python/avui/backend/{base,headless}.py` | `cpp/include/avui/backend/`, `cpp/src/backend/headless.cpp` |
| POSIX interactive | `python/avui/backend/{ansi_vt,posix_terminal}.py` | same tree |
| Windows family | `python/avui/backend/windows_{conpty,legacy,input,tiered}.py` | same tree |
| Capability discovery | `python/avui/backend/{capabilities,discovery}.py` | `cpp/src/backend/capabilities.cpp` |
| Curses boundary | `python/avui/backend/curses_backend.py` | — (not linked by default) |
| Unicode | `python/avui/text/` (unicodedataplus 15.1) | `cpp/include/avui/text/`, bundled generated tables |
