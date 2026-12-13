## 5. Rendering, Text, Layout, Focus, and Input

**Document control:** version `1.0.0-draft.2`; status: draft; master file `04-rendering-layout-input.md` of the 17-file Markdown master set; depends on files 02 and 03; feeds files 05, 08, 09, 10, 11, 12, 13, and 15, which cite the widget paint contract, the capability profile, the layout explanation data, the normalized event schema, semantic commands, the style-selector surface, the backend contract, and the headless conformance artifacts defined here.

- **Last change:** 2026-12-13 — R1 ratification batch (AVUI-CMD-007 into Table 5.13); prior change 2026-08-25 — review revision pass 1.
- **Change summary:** specified the backend interface contract, the immutable per-frame capability profile with its shared JSON schema (Schema 5.1), defensive discovery, the backend support matrix, Windows tiering, degraded-terminal and resize policy, and color/enhancement handling; specified the Cell model, Canvas, DisplayList (Schema 5.2), the frame pipeline, damage coalescing with a worked example, diff semantics with the wide-grapheme worked example, and the overlay/cursor contract; specified Unicode and text-layout rules; specified the layout engine, container matrix, box model, overflow, oscillation, and inspection; specified the styling model and selector surface; specified the FocusManager, the modal focus-trapping FSM, hit testing and pointer capture, the normalized event schema (Schema 5.3) and taxonomy, input normalization, routing, semantic commands, keymap precedence, and pub/sub boundaries; revision pass 1 corrected the damage-coalescing worked-example union arithmetic, reconciled keymap precedence with event routing as a two-phase rule (effective-set computation per Table 5.10, then capture/target/bubble routing over the effective set), split multi-value release-applicability rows into AVUI-LAY-002/011 and AVUI-FOC-003/008, qualified Python direct Windows/VT staging per C-07 as AVUI-BCK-014, added `widget.error`/`focus.trap.empty`/`focus.trap.violation` to the taxonomy, repaired provenance mappings (DS:EVT-032, retained items 26, 28, 73–76, D01:LAY-012…015), clarified the DisplayList sequence domain, and normalized citation forms. R1 ratification batch (2026-12-13): ratified AVUI-CMD-007 — the suspend-scoped `app.print_above` command — from DESIGN 14 into Table 5.13.
- **Affected canonical requirement IDs:** AVUI-BCK-004…014; AVUI-REN-001…014; AVUI-TXT-001…007; AVUI-LAY-001…011; AVUI-STY-001…007; AVUI-FOC-001…008; AVUI-EVT-001…013; AVUI-CMD-001…004, AVUI-CMD-007.
- **Reviewer / approver:** drafting stage / pending Stage 4 integration review per [file 00, §1.3.2].

This chapter defines the language-neutral presentation and interaction contract: how AVUI discovers what a terminal can do and talks to it (§5.1), how pixels-equivalent state — Cells on a Canvas — is produced, composed, damaged, diffed, and committed (§5.2), how text is measured and laid out under Unicode rules (§5.3), how integer-only layout distributes space (§5.4), how styles and themes resolve (§5.5), and how focus, input, events, and commands are routed (§5.6). The chapter is deliberately backend-neutral: no widget, container, or layout rule in this chapter or in [file 05] imports curses, terminfo, or any terminal-specific API; only Backends perform terminal I/O (§5.1.1). The runtime queue, single-writer invariant, and lifecycle machines that host this pipeline are owned by [file 03]; geometry, index domains, and state dimensions by [file 02]; the shared predicate core and combined selector grammar by [file 08] [RAT §5]. Requirement tables use the five-field row format of [file 00, §1.1.4]; this chapter continues the `AVUI-BCK-*` sequence after AVUI-BCK-001…003, which are owned by [file 03].

### 5.1 Terminal Backends and Capability Discovery

#### 5.1.1 Backend interface contract

A Backend is the only component that performs terminal I/O, and it is driven exclusively by the single-writer runtime context of [file 03, §4.2]. The interface contract (AVUI-BCK-004), inherited from both source drafts [SRC-A §12.2; SRC-B §4.4], comprises: `initialize` (acquire terminal modes, discover capabilities, return the initial capability profile of §5.1.2); `shutdown` (idempotent teardown honoring the restoration contract of AVUI-BCK-002); `size` (current terminal dimensions in cells); `input` (a pollable or asynchronous stream of raw input for the normalization layer of §5.6.5); an output transaction (`begin`, write changed cell runs with absolute positions, `clear` regions, `commit` with a single flush); cursor control (position, shape, visibility); title; optional input modes (bracketed paste, focus events, mouse modes, progressive keyboard enhancement) each negotiated against the capability profile; and typed error reporting distinguishing recoverable output errors from fatal loss of the terminal.

Backend neutrality is enforced structurally (AVUI-BCK-005): widgets, containers, layout, and style resolution never import curses, terminfo, or console APIs, and terminal constants, color-pair identifiers, raw key codes, and backend window handles never appear in public APIs [DS:ARCH-001; D01:BCK-001, D01:BCK-005]. The verification is mechanical — a delivery-pipeline import/linkage gate over the core and widget packages — not a code-review hope. Backend failure policy is explicit (AVUI-BCK-013): a recoverable output error invalidates the affected region and retries on the next frame; repeated failure, an impossible size, or loss of the terminal may be fatal and enters the application lifecycle as `FAILED` per [file 03, §4.3.1]; a commit that fails is never recorded as the committed canvas (§5.2.7); and diagnostics name the operation and capability context without raw control sequences in user-facing logs by default [SRC-A §12.6].

#### 5.1.2 The immutable per-frame capability profile

Every frame renders against an immutable capability profile captured at backend initialization and refreshed only at well-defined points: startup, managed-suspension resume, and resize-settle where dimensions are concerned (AVUI-BCK-006; retained item 24). Immutability within a frame is what makes rendering a deterministic pure function (§5.2.4): paint code reads capabilities, it never queries the terminal. Table 5.1 defines the capability matrix; Schema 5.1 publishes the profile as versioned JSON, a shared artifact consumed identically by the C++ and Python realizations and by the conformance suite [SRC-C N-02].

**Table 5.1 — Terminal capability matrix**

| Capability | Profile field | Detection sources (in precedence order) | Degradation / fallback |
|---|---|---|---|
| Dimensions | `size.width`, `size.height` | Backend `size` (ioctl / console API / scripted) | Too-small fallback below `layout.min_size` (§5.4.4) |
| Color level | `color.level` ∈ `mono` \| `8` \| `16` \| `256` \| `truecolor` | terminfo colors, `COLORTERM`, profile database, explicit override | Degradation ladder of §5.5.2; `NO_COLOR` honored |
| Text attributes | `attributes.{bold,dim,italic,underline,reverse,blink,strike}` | terminfo, profile database | Attribute dropped; state still distinguishable per AVUI-STY-005 |
| Unicode profile | `unicode.{utf8, emoji_wide, ambiguous_width}` | locale (`LANG`/`LC_ALL`), profile database, optional width probe | `render.ascii_only` escape hatch; ASCII glyph set (§5.5.2) |
| Mouse | `input.mouse` ∈ `sgr1006` \| `x10` \| `none` | terminfo, profile database, probe | Pointer interactions degrade to keyboard-complete equivalents |
| Focus events | `input.focus_events` | terminfo, profile database | Focus-in/out terminal events ignored; in-app focus unaffected |
| Bracketed paste | `input.bracketed_paste` | terminfo, profile database, probe | Paste arrives as ordinary input bytes; size limits still enforced |
| Cursor control | `output.cursor_control`, `output.cursor_shape` | terminfo, profile database | Cursor request dropped; effective cursor hidden (§5.2.8) |
| Title | `output.title` | terminfo, profile database | Title request dropped silently, counted |
| Hyperlinks (OSC 8) | `output.hyperlinks` | profile database, probe | Rendered as plain text with non-color indicator |
| Clipboard (OSC 52) | `output.clipboard` ∈ `osc52` \| `none` | profile database, explicit enable | Copy commands report unavailability through command diagnostics |
| Synchronized output (DECSET 2026) | `output.synchronized_output` | profile database, probe | Commit proceeds without the wrap; tearing risk accepted and documented |
| Keyboard protocol | `input.keyboard_protocol` ∈ `kitty` \| `legacy` | probe (progressive enhancement query), profile database | Legacy escape parsing with the disambiguation rules of §5.6.5 |

**Schema 5.1 — Capability profile JSON skeleton (`avui.caps/v1`, normative)**

```json
{
  "$schema": "avui.caps/v1",
  "backend": {"name": "headless|curses|terminfo|ansi-vt|windows-console", "version": "1.0"},
  "terminal": {"term": "xterm-256color", "program": "", "profile": "", "cache_key": ""},
  "size": {"width": 120, "height": 40},
  "color": {"level": "truecolor", "no_color": false, "default_colors": true},
  "attributes": {"bold": true, "dim": true, "italic": true, "underline": true,
                 "reverse": true, "blink": false, "strike": true},
  "unicode": {"utf8": true, "emoji_wide": true, "ambiguous_width": "narrow"},
  "input": {"mouse": "sgr1006", "focus_events": true, "bracketed_paste": true,
            "keyboard_protocol": "legacy"},
  "output": {"cursor_control": true, "cursor_shape": true, "title": true,
             "hyperlinks": false, "clipboard": "none", "synchronized_output": false},
  "discovery": {"sources": ["terminfo", "env", "profile-db"], "probes": [],
                "probe_timeout_ms": 100}
}
```

The profile is data, not code: it contains no callbacks, no terminal handles, and no prose diagnostics, so it can cross the framed-envelope boundary of [file 03, §4.2.6], appear in recordings (N-35), and be replayed headlessly. Every capability that gates an enhancement appears here and nowhere else — paint code that branches on an undeclared capability is a conformance defect.

#### 5.1.3 Defensive capability discovery

Discovery is defensive and layered (AVUI-BCK-007; retained items 25, 31): terminfo (or the platform equivalent) first, then environment hints (`COLORTERM`, `TERM_PROGRAM`, `NO_COLOR`, `LANG`/`LC_ALL`), then the bundled terminal profile database, then optional active probes. Environment variables inform but never prove a capability [SRC-A §12.3; SRC-B §4.4]. Active probes — primary device attributes (DA1), `XTVERSION`, a `CSI 6n`-based width probe, and the kitty keyboard-enhancement query — run only when enabled, each with a short timeout (default 100 ms), because over SSH, tmux, or screen a probe that waits indefinitely turns a degradation decision into a hang. Probe results are cached per-TERM in a user cache so a session pays the probe cost at most once per terminal type. The bundled terminal profile database (N-33) carries minimal overrides for known terminals and is consulted before probing; it is an acceleration and correctness aid, never a hardcoded emulator requirement — an unknown terminal still works, degraded but functional.

#### 5.1.4 Backend support matrix

AVUI ships one backend contract realized by the family in Table 5.2 [SRC-C C-07, D-10, D-11]. All backends consume the same DisplayList diff transaction and expose the same capability profile, so the backend conformance suite of [file 15] runs unchanged against each, with declared capability differences only.

**Table 5.2 — Backend support matrix**

| Backend | Language realization | Mechanism | Constraints and notes | Release applicability |
|---|---|---|---|---|
| Headless | C++ and Python, identical | In-memory canvas; consumes DisplayList diffs | Committed frame queryable as cell matrix, plain text (configurable trailing-space policy), styled runs, and canonical snapshot; scripted sizes, synthetic input/paste/resize/timer/provider events, fake clock, failure injection (AVUI-BCK-008; retained item 27) | core-1.0 |
| Curses (POSIX) | Python first (retained item 26; [SRC-C C-07]) | ncurses via the standard library; single physical window/pad, no `subwin`; `noutrefresh` + one `doupdate()` per frame | No curses objects, constants, or window handles leak into public APIs (AVUI-BCK-005); color-pair cache of §5.1.8 [DS:RENDER-030] | core-1.0 (Python) |
| Terminfo/ncurses | C++ optional (retained item 28; [SRC-C D-10]) | terminfo database or ncurses linkage | Same transaction contract; optional because the direct ANSI/VT backend is the portable C++ path | optional-capability |
| Direct ANSI/VT | C++ and Python (retained item 28; [SRC-C N-31]) | Writes SGR/CSI sequences directly from the diff; absolute cursor moves per run (§5.3.1) | No curses global state; required for embedding, tests, and Windows Terminal; shares the cell/run transaction contract exactly | core-1.0 (C++); staged-1.0 (Python) [SRC-C C-07] |
| Windows Console / ConPTY / VT | C++ and Python (retained items 28, 29; [SRC-C D-11, N-32]) | Tiered per §5.1.5 | Console input events for resize/mouse; polling where signals are absent; no fake SIGWINCH assumptions | core-1.0 (C++); staged-1.0 (Python) [SRC-C C-07] |

#### 5.1.5 Windows tiering

Windows is a first-class target with documented tiering (AVUI-BCK-009; retained item 29; [SRC-C D-11, N-32]), not a best-effort port. The tiers, in preference order:

1. **VT mode.** When the console supports virtual-terminal processing (Windows Terminal, modern `conhost`), the backend enables VT input/output modes and behaves as the direct ANSI/VT backend, including SGR mouse and bracketed paste where reported.
2. **ConPTY for hosted child sessions.** When AVUI hosts a child console session, ConPTY provides the translation layer; AVUI itself never assumes it is running inside a ConPTY it did not create.
3. **Legacy console API fallback.** Where VT processing is unavailable, the backend maps the output transaction onto console buffer writes and reads console input events directly, with the capability profile honestly reporting the reduced feature set (no hyperlinks, limited attributes).

Resize and mouse arrive as console input events, not signals; where no event source exists, bounded polling replaces it. No implementation fabricates a SIGWINCH-equivalent assumption onto Windows code paths [SRC-C N-32]; the resize contract of §5.1.7 is stated in platform-neutral terms precisely so each platform supplies its own notification mechanism. Staging follows [SRC-C C-07]: the C++ realization ships this backend at core-1.0, while Python ships its curses and headless backends first and stages its direct Windows/VT backend (AVUI-BCK-014), so no Python milestone claims Windows support it has not qualified.

#### 5.1.6 Degraded-terminal policy

Degradation is a designed posture, not an accident (AVUI-BCK-010; retained item 30). Under `TERM=dumb` the runtime refuses interactive mode — there is no reliable cursor addressing to write a diff against — and offers a render-once/plain-text mode that runs the same pipeline headlessly and prints the final frame, which is what makes `TERM=dumb` a valid CI target rather than a crash [SRC-B §15]. Under SSH, tmux, or screen, probe timeouts stay short (§5.1.3) and the profile database's multiplexer entries apply: synchronized output and clipboard are typically unavailable inside a multiplexer, and the profile says so rather than discovering it by corruption. Every enhancement is capability-gated with a functional fallback, per Table 5.1's degradation column; the rule "degrade, never hang, never crash" is the portability invariant the CI matrix of [file 14] exercises with `TERM=dumb` and `LC_ALL=C` entries.

#### 5.1.7 Safe resize handling

Resize is a storm-prone, platform-heterogeneous input, and the contract is (AVUI-BCK-011; retained item 32): on POSIX, the signal handler does nothing but write one byte to a self-pipe — concurrency invariant C5 of [file 03, §4.2] — and all handling executes later on the runtime queue; on Windows, console input events or polling supply the notification. Arriving resize notifications are coalesced and debounced (default 120 ms); when the size settles, the runtime re-reads dimensions, refreshes the size fields of the capability profile, bumps the geometry epoch, promotes the DamageSet to full-frame damage, emits `view.resized`, and produces one full correct frame after settle — never a sequence of half-laid-out intermediate frames [DS:RENDER-040]. The curses `KEY_RESIZE` path and the signal path are idempotent with each other. Resize-storm coalescing interacts with the scheduler rules of [file 03, §4.4.4]; below `layout.min_size` the too-small-terminal fallback of §5.4.4 applies.

#### 5.1.8 Color and enhancement details

Three inherited mechanisms complete the backend contract (AVUI-BCK-012; retained items 33–35). First, where the terminal model requires indexed color pairs (curses), the backend maintains a bounded LRU color-pair cache keyed by `(fg, bg)`; exhaustion is deterministic — the least-recently-used pair is re-initialized and every cell depending on the evicted pair is damaged, so the next frame repaints them correctly instead of leaving stale colors on screen [DS:RENDER-030]. Second, where the profile reports truecolor, the backend bypasses pair allocation and emits direct SGR `38;2`/`48;2` sequences [DS:RENDER-031]. Third, two optional enhancements are used only when the profile advertises them: synchronized output (DECSET 2026) wraps each commit transaction to reduce tearing, and kitty-style progressive keyboard enhancement is pushed at startup and popped at shutdown with a clean fallback to legacy escape parsing (§5.6.5). Theme changes drop the pair cache and repaint fully, per §5.5.2.

**Table 5.3 — Normative requirements: backends and capabilities**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-BCK-004 | Every Backend MUST implement the interface contract of §5.1.1: initialize, idempotent shutdown, size, pollable/asynchronous input, a begin/write/commit output transaction with absolute-positioned cell runs, clear-regions, cursor position/shape/visibility, title, capability-negotiated optional input modes, and typed recoverable/fatal error reporting. | Backend conformance suite; API surface inspection | core-1.0 | retained item 23; [SRC-A §12.2]; [SRC-B §4.4] |
| AVUI-BCK-005 | Widgets, containers, layout, and style resolution MUST NOT import or depend on curses, terminfo, or console APIs; terminal constants, color-pair identifiers, raw key codes, and backend window handles MUST NOT appear in public APIs. | Delivery-pipeline inspection (import/linkage gate); API surface inspection | core-1.0 | retained item 23; DS:ARCH-001; D01:BCK-001, D01:BCK-005 |
| AVUI-BCK-006 | Each frame MUST render against an immutable capability profile covering the fields of Table 5.1; the profile MUST be refreshed only at startup, managed-suspension resume, and resize-settle (dimensions only), and MUST be serializable as `avui.caps/v1` JSON per Schema 5.1 as a shared C++/Python artifact. | Schema validation test; Headless golden display-list test; Conformance parity suite | core-1.0 | retained item 24; [SRC-C N-02] |
| AVUI-BCK-007 | Capability discovery MUST combine terminfo/platform sources, environment hints, the bundled terminal profile database, and optional active probes with short timeouts (default 100 ms) and a per-TERM user cache; environment variables MUST inform but never prove a capability; an unknown terminal MUST degrade to a functional profile rather than failing or hanging. | Backend conformance suite; CI matrix entry (SSH/tmux/screen profiles) | core-1.0 | retained items 25, 31; [SRC-C N-33] |
| AVUI-BCK-008 | The headless Backend MUST expose the committed frame as a cell matrix, plain text with configurable trailing-space policy, styled runs, and a canonical snapshot, and MUST support scripted sizes, synthetic input/paste/resize/timer/provider events, a fake clock, and failure injection. | Headless golden display-list test; Unit or property test | core-1.0 | retained item 27; D01:BCK-015; DS:TEST-001 |
| AVUI-BCK-009 | The Windows backend MUST implement the tiering of §5.1.5: VT mode preferred, ConPTY for hosted child sessions, legacy console API fallback, console input events (or bounded polling) for resize/mouse; no code path MUST assume a fake SIGWINCH. Every shipped Windows backend in any realization MUST satisfy this row; the C++ realization MUST ship it at core-1.0. | Backend conformance suite; CI matrix entry (Windows tiers) | core-1.0 | retained item 29; [SRC-C D-11, N-32] |
| AVUI-BCK-010 | Under `TERM=dumb` the runtime MUST refuse interactive mode and offer render-once/plain-text mode; under SSH/tmux/screen, probes MUST use short timeouts and capability-gated fallbacks MUST apply. | CI matrix entry (`TERM=dumb`); Backend conformance suite | core-1.0 | retained items 30, 31; [SRC-B §15] |
| AVUI-BCK-011 | Resize notification MUST arrive via self-pipe byte on POSIX (signal handlers do no other work) and via console events or bounded polling on Windows; notifications MUST be coalesced and debounced (default 120 ms), and the frame committed after settle MUST be a full correct frame following a geometry-epoch bump, full damage promotion, and a `view.resized` event. | Pseudo-terminal test with a VT parser; Acceptance scenario run (AC-03) | core-1.0 | retained item 32; DS:RENDER-040 |
| AVUI-BCK-012 | Where indexed color pairs are required, the backend MUST maintain a bounded LRU pair cache keyed by (fg, bg) with deterministic exhaustion handling (evicted pair re-initialized, dependent cells damaged); where truecolor is advertised, the backend MUST emit direct SGR `38;2`/`48;2`; synchronized output and progressive keyboard enhancement MUST be used only when advertised by the capability profile, with functional fallbacks. | Pseudo-terminal test with a VT parser (pair exhaustion, truecolor, sync-output cases) | core-1.0 | retained items 33–35; DS:RENDER-030, DS:RENDER-031; DS:EVT-032 |
| AVUI-BCK-013 | A recoverable backend output error MUST invalidate the affected region and retry on the next frame; repeated failure, impossible size, or terminal loss MAY be fatal and MUST enter the application lifecycle as `FAILED`; a failed commit MUST NOT be recorded as the committed canvas; backend diagnostics MUST include operation and capability context and MUST NOT include raw control sequences in user-facing logs by default. | Soak, fuzz, or failure-injection run; Pseudo-terminal test with a VT parser | core-1.0 | retained item 23; [SRC-A §12.6]; D01:BCK-009; D01:REN-016 |
| AVUI-BCK-014 | The Python direct Windows/VT backend MUST implement the Windows tiering of §5.1.5 and the direct ANSI/VT transaction contract of Table 5.2 identically to the C++ realization; per [SRC-C C-07] the earliest Python milestone MAY ship curses and headless backends only, and the Python direct Windows/VT backend MUST be complete before stable 1.0. | Backend conformance suite; CI matrix entry (Windows tiers, Python realization) | staged-1.0 | retained items 26, 28, 29; [SRC-C C-07, D-11, N-32] |

### 5.2 Cell Canvas, Display List, and Frame Pipeline

#### 5.2.1 Widget tree ownership

Rendering operates on the retained widget tree of [file 02]: rooted, acyclic, exactly one parent per mounted widget, no multiply mounted instances, and explicit reparenting only (AVUI-REN-001; retained item 36) [D01:DOM-001, D01:DOM-002, D01:DOM-003, D01:DOM-009]. The rule is restated here because the frame pipeline depends on it: a single-parent acyclic tree is what gives every Cell an unambiguous clip chain (§5.2.4), every hit test a unique ancestor path (§5.6.3), and every damage rect a stable coordinate frame. Structural mutations — mount, unmount, reparent, reorder — never occur between the layout and commit phases of a frame; they are queued and applied at the next frame boundary (AVUI-REN-009) [DS:RENDER-001].

#### 5.2.2 The cell model

The Cell is the atomic unit of the frame (AVUI-REN-002; retained items 38–39). One Cell per terminal column carries: the grapheme cluster occupying the column (an empty string for a continuation cell), the display width of that cluster (0 for continuation, 1, or 2), a continuation flag, foreground/background colors, the attribute set of §5.5.1, and optional hyperlink and metadata fields. Wide graphemes occupy a lead cell (width 2) followed by a continuation cell (width 0); the pair is written and cleared atomically — painting over either half clears the full footprint, so a partially overwritten wide grapheme can never leave a ghost glyph on screen [DS:RENDER-020; D01:REN-005, D01:REN-006]. Schema 5.2 fixes the serializable form.

**Schema 5.2 — Cell and DisplayList schema (`avui.display/v1`, normative)**

```text
DisplayList := {
  schema : "avui.display/v1",
  seq    : uint64,                  // Application sequence domain, shared with
                                    // events (Schema 5.3); monotonic, with gaps
  epoch  : uint64,                  // geometry epoch, bumped on resize settle
  size   : Size,                    // frame dimensions in cells
  ops    : [Op],                    // paint order: base view, then overlay stack low→high
  cursor : Cursor | null,           // the single effective cursor of §5.2.8
  title  : string | null
}
Op      := { op: "run", at: Point, style: Style, cells: [Cell] }
         | { op: "clear", rect: Rect, style: Style }
Cell    := { g: string,             // one grapheme cluster; "" iff cont
             w: 0 | 1 | 2,
             cont: bool,            // true: continuation of the preceding lead cell
             link: string | null,   // OSC 8 target; null unless caps.output.hyperlinks
             meta: object | null }  // semantic hooks (e.g., role, row id); JSON only
Style   := { fg: Color | null, bg: Color | null,
             attrs: { bold, dim, italic, underline, reverse, blink, strike } }
Cursor  := { at: Point, shape: "block" | "bar" | "underline",
             visible: bool, blink: bool }
```

Invariants: cells within a run are horizontally contiguous on one row; a continuation cell never appears without its lead in the same run; no run extends beyond `size`; every coordinate is a display-cell coordinate per [file 02, §3.2]; the whole structure is JSON-serializable with no implementation-object references. These invariants are what make the DisplayList the golden-test artifact, the record/replay payload, and the conformance-parity comparison form. The DisplayList `seq` is assigned at composition time from the same Application sequence domain as queue messages and event records ([file 03, §4.4.1]; Schema 5.3), so frames share one total order with the events and inputs that produced them; the domain is application-monotonic but not contiguous — sequence numbers consumed by non-frame work appear as gaps in the frame stream — and consumers treat `seq` as an ordering and correlation key, never as a contiguous frame counter.

#### 5.2.3 Canvas and display list as serializable artifacts

Widgets paint onto a virtual cell Canvas, and overlay composition (§5.2.8) produces the DisplayList: a backend-neutral, fully serializable description of one frame (AVUI-REN-003; retained item 37) [DS:ARCH-002; D01:REN-002, D01:REN-009]. Keeping this boundary clean is a deliberate future hook [SRC-C N-34]: because the DisplayList and the semantic tree of [file 14] are serializable, a future web renderer, remote automation driver, screen reader, or recording/replay tool consumes the same artifact the terminal backends consume, without touching widget internals. The recording of input events, provider samples, capabilities, clock, and the display-list stream for deterministic replay [SRC-C N-35] is owned with the persistence chapter by [file 13]; this chapter owns the artifact formats that make replay faithful.

#### 5.2.4 Paint discipline and determinism

Widgets paint only through a bounded Painter — a clipped view of the Canvas restricted to the widget's content rect intersected with its ancestors' clip rects and the terminal bounds (AVUI-REN-004; retained item 40). Paint performs no backend I/O, no layout mutation, and no state mutation; in strict/development mode an out-of-bounds paint attempt raises, while production clips the attempt and counts it [DS:RENDER-010]. `measure()` and `paint()` are pure and idempotent (AVUI-REN-006): the conformance property is paint-twice-identical with a state digest taken before and after [DS:CMP-005; D01:STA-008].

Rendering as a whole is a deterministic pure function of the view model, geometry, resolved style, and the capability profile, with time ticks and provider deltas admitted only as explicit frame inputs delivered through the runtime queue and scheduler (AVUI-REN-005) [SRC-C C-11; retained item 40]. Animation state changes only through scheduler ticks; a widget that smuggles wall-clock reads or background-thread writes into paint breaks golden-test equivalence and is the idle-CPU hazard the scheduler rules of [file 03, §4.4.4] exist to contain [DS:CMP-100].

#### 5.2.5 The frame pipeline

One frame executes the following stages in order (AVUI-REN-007; retained item 41), merging the legacy nine-phase loop with the draft's normative pipeline [SRC-B §4.1; SRC-A §17.4]:

1. **Invalidation collection.** Drain queued invalidations (style, layout, paint classes per [file 02, §3.4]) and build the DamageSet (§5.2.6).
2. **Style resolution.** Resolve the cascade of §5.5.2 for every widget whose style inputs changed.
3. **Measure.** Bottom-up intrinsic measurement under the constraints of §5.4.
4. **Arrange.** Top-down integer track distribution; assign final rects.
5. **Paint.** Widgets paint through bounded Painters onto the Canvas.
6. **Overlay compose.** Apply the overlay stack of §5.2.8, producing the DisplayList.
7. **Cursor/title resolution.** Compute the single effective cursor and title (§5.2.8).
8. **Diff.** Compare against the last committed frame and emit the bounded differential transaction (§5.2.7).
9. **Commit.** One backend output transaction per frame; on success the new frame becomes the committed canvas.
10. **Metrics emission.** Per-stage timings, damage rect count, cells written, and diff size flow to the observability layer of [file 13].

Frames are produced only when damage is non-empty; an idle application schedules no repaint and idles at approximately zero CPU (AVUI-REN-008) [DS:RENDER-002; D01:PERF-001]. The render cap (`target_fps`, default 30, range [1, 120]) bounds frame frequency under input or provider floods and is part of the backpressure chain of [file 06] [DS:RENDER-003].

#### 5.2.6 Damage tracking and the coalescing walkthrough

The DamageSet is a bounded set of rectangles in screen coordinates, computed after clipping (AVUI-REN-010; retained item 42) [SRC-B §4.2]. Coalescing keeps small invalidations cheap without degenerating into hundreds of single-cell repaints: the set holds at most `damage.max_rects` (K = 16) rectangles; an incoming rect merges with an existing one when the union's area is at most 1.25 times the sum of the separate areas; and the set promotes to full-frame damage when a merge would exceed K rectangles or when total damaged area exceeds 60% of the viewport. Promotion is also forced by any geometry-epoch bump (§5.1.7) and by theme changes (§5.5.2).

**Worked example — damage-rect coalescing.** Viewport 80×24 (1,920 cells). During one invalidation-collection pass, four widgets invalidate:

| Step | Incoming rect `{x, y, w, h}` | Area | Merge test | Resulting DamageSet |
|---|---|---|---|---|
| 1 | R1 `{70, 0, 8, 1}` (clock label) | 8 | — | {R1} (1 rect) |
| 2 | R2 `{2, 6, 40, 3}` (table rows) | 120 | union with R1: bbox `{2, 0, 76, 9}` = 684 > 1.25 × 128 = 160 → no merge | {R1, R2} (2 rects) |
| 3 | R3 `{2, 9, 20, 1}` (status text) | 20 | union with R2: `{2, 6, 40, 4}` = 160 ≤ 1.25 × 140 = 175 → merge into R23 `{2, 6, 40, 4}`; union of R23 with R1: 760 > 210 → separate | {R1, R23} (2 rects) |
| 4 | R4 `{60, 20, 6, 2}` (notification icon) | 12 | union with R23: `{2, 6, 64, 16}` = 1,024 > 1.25 × 172 = 215 → no; union with R1: `{60, 0, 18, 22}` = 396 > 1.25 × 20 = 25 → no | {R1, R23, R4} (3 rects) |

The diff of §5.2.7 then restricts its cell comparison to the three damaged rectangles. Two promotion cases follow: a provider burst invalidating 17 separate one-row rects exceeds K = 16 and collapses to full-frame damage; and a resize settles, bumping the geometry epoch and forcing full damage regardless of the current set. Total damaged area here is 8 + 160 + 12 = 180 cells, far below the 60% threshold of 1,152, so area-based promotion does not trigger in this example.

#### 5.2.7 Diff semantics and the wide-grapheme walkthrough

The diff compares the new DisplayList against the last committed frame within the DamageSet and emits a bounded differential transaction of styled runs with absolute cursor moves (AVUI-REN-011; retained item 43) [DS:RENDER-022; D01:REN-010…012], following the diff algorithm of [SRC-B App. C]. Emission rules: runs are maximal — adjacent cells with equal style merge into one run; runs never split a wide grapheme; runs are placed by absolute moves, never relative cursor motion (a width miscalculation then desyncs at most one run, not the whole frame); adjacent changed cells separated by a gap of at most `diff.gap_tolerance` (default 4) unchanged cells are merged into one run, because a run header is cheaper than a second move; and the move count is never greater than the run count. The transaction is therefore deliberately bounded rather than minimal: gap-tolerant merging rewrites a few unchanged cells to save move overhead, while the correctness invariant below, not minimality, is the normative property. The defining correctness invariant: applying the emitted transaction to the old frame reproduces the new frame exactly — this is exercised as a property test over the Unicode stress corpus. The committed canvas advances only after the backend reports a successful commit (AVUI-REN-012; AVUI-BCK-013).

**Worked example — wide-grapheme diff.** One row (y = 3) changes. Old committed cells (x growing rightward): `A` at x0; the wide grapheme `你` as lead at x1 (w 2) plus continuation at x2 (w 0); `b` at x3; `c` at x4. New frame: `A` at x0; `x` at x1; `b` at x2; `c` at x3; blank at x4.

| x | Old cell | New cell | Differs? |
|---|---|---|---|
| 0 | `A` (w 1) | `A` (w 1) | no |
| 1 | `你` lead (w 2) | `x` (w 1) | yes |
| 2 | continuation (w 0) | `b` (w 1) | yes |
| 3 | `b` (w 1) | `c` (w 1) | yes |
| 4 | `c` (w 1) | blank (w 1) | yes |

The differing region x1…x4 is emitted as one maximal run: `MOVE(1, 3); RUN("xbc ", style)`. Two wide-grapheme rules were applied. First, boundary extension against the *old* frame: a naive cell comparison might start the run at x2 if x1 happened to compare equal, but writing at x2 would target the continuation half of `你` with terminal-dependent results; the generator therefore extends any differing region left to the lead cell of an overlapping old wide footprint (and symmetrically right), so the full footprint is always rewritten. Second, integrity against the *new* frame: the run's content is taken from the new frame's cells — including the trailing blank at x4 that erases the second half of the old wide glyph — and a run never begins or ends inside a new wide grapheme. Applying the transaction to the old row yields exactly the new row, satisfying the invariant. In the curses backend this falls out of the cell-writer; in the direct ANSI/VT backend the absolute move plus full-footprint rewrite is what prevents the classic wide-character desync that pseudo-terminal tests with a VT parser are designed to catch [file 15].

#### 5.2.8 Overlay composition and the effective cursor

Above the base view sits the overlay stack: dialogs, menus, tooltips, notifications, and drag previews, in stack (z) order (AVUI-REN-013; retained item 44). Composition is painter's-algorithm over the Canvas: base view first, then overlays from lowest to highest; a modal overlay applies its dimming style to all lower layers at compose time. Transparency exists only as a composition-time concept — the DisplayList the backend receives is always a fully resolved opaque frame [SRC-A §17.7, §17.8]. Overlays participate in damage and diffing like any other content; closing a notification damages exactly its footprint.

One effective terminal cursor exists per frame (AVUI-REN-014; retained item 65): after composition, the runtime resolves the cursor request of the focused widget — position, shape, visibility, blink — provided the requested position is not clipped away and the requesting widget is not obscured by a higher overlay; requests from unfocused or obscured widgets are ignored. The resolved cursor is clipped to the viewport and recorded in the DisplayList (`cursor` field of Schema 5.2), and the title is resolved the same way [D01:REN-022, D01:FOC-016].

**Table 5.4 — Normative requirements: canvas, pipeline, damage, and diff**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-REN-001 | The widget tree MUST be rooted and acyclic with exactly one parent per mounted widget; multiply mounted instances MUST be rejected, and reparenting MUST be an explicit operation. | Unit or property test (tree-invariant corpus) | core-1.0 | retained item 36; D01:DOM-001…003, D01:DOM-009 |
| AVUI-REN-002 | The Cell model MUST conform to Schema 5.2 (grapheme cluster, width ∈ {0, 1, 2}, continuation flag, foreground/background, attributes, optional hyperlink/metadata); a wide grapheme MUST occupy a lead cell plus a continuation cell, and painting over either half MUST clear the full footprint. | Unit or property test (Unicode stress corpus); Schema validation test | core-1.0 | retained items 38, 39; DS:RENDER-020; D01:REN-005, D01:REN-006 |
| AVUI-REN-003 | The Canvas and the DisplayList MUST be backend-neutral and fully serializable per Schema 5.2, with no implementation-object references, so that identical frames compare equal across backends and languages. | Headless golden display-list test; Conformance parity suite | core-1.0 | retained item 37; [SRC-C N-34]; DS:ARCH-002; D01:REN-002, D01:REN-009 |
| AVUI-REN-004 | Widgets MUST paint only through a bounded Painter clipped to the widget's content rect intersected with ancestor clip rects and terminal bounds; paint MUST NOT perform backend I/O; strict/development mode MUST raise on out-of-bounds paint, and production MUST clip and count. | Unit or property test (clipping corpus); API surface inspection | core-1.0 | retained item 40; DS:RENDER-010 |
| AVUI-REN-005 | Rendering MUST be a deterministic pure function of the view model, geometry, resolved style, and the capability profile; time ticks and provider deltas MUST enter a frame only as explicit inputs via the runtime queue or scheduler. | Headless golden display-list test (replay determinism) | core-1.0 | retained item 40; [SRC-C C-11]; DS:ARCH-002 |
| AVUI-REN-006 | `measure()` and `paint()` MUST be pure and idempotent; state mutation during paint MUST be detected and diagnosed in debug/test builds. | Unit or property test (paint-twice-identical plus state digest) | core-1.0 | retained item 40; DS:CMP-005; D01:STA-008 |
| AVUI-REN-007 | The frame pipeline MUST execute the ten stages of §5.2.5 in order, with exactly one backend commit transaction per frame and per-stage metrics emission. | Unit or property test (pipeline-stage instrumentation); Performance gate | core-1.0 | retained item 41; [SRC-B §4.1]; [SRC-A §17.4] |
| AVUI-REN-008 | Frames MUST be produced only when damage is non-empty; an idle application MUST NOT schedule repaints, and frame frequency MUST be bounded by `target_fps` (default 30, range [1, 120]). | Performance gate (idle CPU); Soak, fuzz, or failure-injection run | core-1.0 | retained item 41; DS:RENDER-002, DS:RENDER-003; D01:PERF-001 |
| AVUI-REN-009 | Structural tree mutations MUST NOT occur between the layout and commit phases of a frame; mutation requests MUST be queued and applied at the next frame boundary. | Unit or property test (mutation-timing assertion) | core-1.0 | retained item 36; DS:RENDER-001 |
| AVUI-REN-010 | Damage MUST be tracked as a bounded set of at most 16 screen-coordinate rectangles computed after clipping; an incoming rect MUST merge when the union area is at most 1.25 times the summed areas; the set MUST promote to full-frame damage when the rect bound would be exceeded, when damaged area exceeds 60% of the viewport, on a geometry-epoch bump, or on a theme change. | Unit or property test (coalescing walkthrough corpus, including Table in §5.2.6) | core-1.0 | retained item 42; [SRC-B §4.2] |
| AVUI-REN-011 | The diff MUST emit maximal styled runs with absolute cursor moves, MUST merge changed cells across gaps of at most `diff.gap_tolerance` (default 4) unchanged cells, MUST NOT split a wide grapheme, MUST extend differing regions to cover the full footprint of any overlapped old wide grapheme, and applying the transaction to the old frame MUST reproduce the new frame exactly. | Unit or property test (diff-equivalence property over the Unicode stress corpus); Pseudo-terminal test with a VT parser | core-1.0 | retained item 43; DS:RENDER-022; [SRC-B App. C]; D01:REN-010…012 |
| AVUI-REN-012 | The committed canvas MUST advance only after the backend reports a successful commit; a failed commit MUST leave the previous frame as the diff base. | Soak, fuzz, or failure-injection run; Unit or property test | core-1.0 | retained item 43; D01:REN-016 |
| AVUI-REN-013 | An overlay stack for dialogs, menus, tooltips, notifications, and drag previews MUST composite in stack order over the base view with modal dimming applied at compose time; transparency MUST exist only at composition time, and the emitted DisplayList MUST be a resolved opaque frame. | Headless golden display-list test (overlay corpus) | core-1.0 | retained item 44; [SRC-A §17.7, §17.8] |
| AVUI-REN-014 | Exactly one effective terminal cursor MUST be resolved after composition from the focused widget's request, clipped to the viewport; requests from unfocused or obscured widgets MUST be ignored, and the resolved cursor and title MUST be recorded in the DisplayList. | Headless golden display-list test (cursor/title corpus) | core-1.0 | retained item 65; D01:REN-022; D01:FOC-016 |

### 5.3 Unicode and Text Layout

#### 5.3.1 Unicode handling

All text is UTF-8 end to end (AVUI-TXT-001; retained item 53). Segmentation follows UAX #29 grapheme clusters before any measurement — bytes and code points are never units of layout (AVUI-DOM-005) — and widths follow UAX #11 via wcwidth-equivalent tables. Combining marks and zero-width joiners have width 0 and attach to their preceding cluster; emoji sequences measure as width 2 when `unicode.emoji_wide` is set; East-Asian ambiguous characters follow the profile's `ambiguous_width` policy (`narrow` default, `wide` where the terminal and locale demand it). The dependency policy is pragmatic: correctness-focused grapheme/width libraries are allowed, and C++ may use ICU or reviewed bundled tables [SRC-C D-22]; whichever source is used, both languages validate against the same Unicode stress corpus in the parity suite.

Control characters follow an explicit policy (AVUI-TXT-002): they render as U+FFFD or as `^X` notation per `render.control_policy`, and tabs are expanded at decode time — never at paint time — with default tab width 8 [DS:RENDER-021]. Because terminals occasionally disagree with wcwidth tables (the "width lie"), three mitigations are mandatory (AVUI-TXT-003): the diff uses an absolute move per run and never relative cursor motion (§5.2.7); an optional startup width probe with per-TERM cache calibrates suspect terminals (§5.1.3); and `render.ascii_only` provides a complete escape hatch for pathological environments.

#### 5.3.2 Bidi limits

Bidirectional text is documented as unsupported in the first release (AVUI-TXT-004) [SRC-C D-23]: mixed-direction text renders in logical order with per-cluster widths, and the limitation is stated in the portability matrix of [file 14] rather than discovered by users. The API surface is shaped so the limitation can be lifted later: cursor, selection, and hit-test positions are declared in the grapheme or display-cell index domains of [file 02, §3.2.3], and byte-offset-only cursor designs are forbidden — a future bidi implementation changes cluster order within a line, not the position model.

#### 5.3.3 Text layout

Text layout operates on grapheme clusters in display cells (AVUI-TXT-005; retained item 54). Truncation happens only at grapheme boundaries — never inside a cluster, never inside a wide grapheme's footprint. Ellipsis placement is end, start, or middle, with the ellipsis itself occupying one cell. Wrapping is `none`, `char` (cluster-boundary), or `word` (break at word boundaries, falling back to cluster breaks for unbroken runs); alignment is left, center, or right, with justification where the widget's role calls for it. Wrapped layouts are cached keyed by content identity and width, invalidated on width change or content mutation — the cache key discipline is what keeps a 64 KiB log line from being re-wrapped on every frame [DS:CMP-110].

#### 5.3.4 ANSI in data

Text arriving from providers, files, or the network is untrusted terminal input (AVUI-TXT-006; retained item 55): ANSI/escape sequences are stripped by default, and OSC sequences are always stripped and never interpreted — clipboard, title, and hyperlink injection through data channels is a known attack class [DS:SEC-011]. Designated text views may opt into SGR-to-style parsing (`parse_ansi`), which maps color/attribute SGR sequences onto Style spans of §5.5.1 and strips everything else, including all OSC; the opt-in is per-view, explicit, and declared in the widget's configuration so a hostile stream cannot turn it on [SRC-B §6.3].

#### 5.3.5 Reduced motion

A reduced-motion preference — set explicitly by the user or derived from platform hints — affects every time-driven visual (AVUI-TXT-007; retained item 56): marquees render statically with an ellipsis instead of scrolling, blinking renders steady, indeterminate progress shows a static working indicator with text, and transitions complete instantly. The preference is consulted at style resolution and at scheduler tick registration, so it composes with the determinism rule of §5.2.4: motion is a frame input, and removing motion removes those inputs.

**Table 5.5 — Normative requirements: Unicode and text layout**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TXT-001 | All text handling MUST be UTF-8 with UAX #29 grapheme segmentation before measurement and UAX #11 display widths; combining marks and zero-width joiners MUST have width 0 and attach to the preceding cluster; emoji sequences MUST measure width 2 when `unicode.emoji_wide` is set; East-Asian ambiguous characters MUST follow the profile's `ambiguous_width` policy. | Unit or property test (Unicode stress corpus); Conformance parity suite | core-1.0 | retained item 53; [SRC-C D-22]; DS:RENDER-021; D01:REN-005 |
| AVUI-TXT-002 | Control characters in display text MUST render per `render.control_policy` as U+FFFD or `^X`; tabs MUST be expanded at decode time (default width 8) and MUST NOT be expanded at paint time. | Unit or property test (control-character corpus) | core-1.0 | retained item 53; DS:RENDER-021 |
| AVUI-TXT-003 | Width-mismatch mitigations MUST include absolute cursor moves per emitted run (no relative motion), an optional startup width probe with per-TERM cache, and a `render.ascii_only` escape hatch. | Pseudo-terminal test with a VT parser; Backend conformance suite | core-1.0 | retained item 53; DS:RENDER-022 |
| AVUI-TXT-004 | Bidirectional text MUST be documented as unsupported for the first release, with logical-order rendering, and cursor/selection/hit-test APIs MUST use the declared index domains of [file 02, §3.2.3] so future bidi support is not foreclosed; byte-offset-only cursor designs MUST NOT be introduced. | Specification review; API surface inspection | core-1.0 | [SRC-C D-23] |
| AVUI-TXT-005 | Truncation MUST occur only at grapheme boundaries with ellipsis at end, start, or middle; wrapping MUST support none/char/word modes; alignment MUST support left/center/right with justification where appropriate; wrapped layouts MUST be cached keyed by content identity and width and invalidated only on width change or content mutation. | Unit or property test (truncation/wrap corpus over the Unicode stress corpus) | core-1.0 | retained item 54; DS:CMP-110 |
| AVUI-TXT-006 | ANSI/escape sequences in data text MUST be stripped by default; OSC sequences MUST always be stripped and MUST NOT be interpreted; SGR-to-style parsing MUST be an explicit per-view opt-in available only on designated text views and MUST still strip OSC. | Unit or property test (hostile-sequence corpus); Soak, fuzz, or failure-injection run | core-1.0 | retained item 55; DS:SEC-011; D01:BCK-012 |
| AVUI-TXT-007 | A reduced-motion preference MUST render marquees statically with ellipsis, render blink steady, replace indeterminate progress animation with a static indicator plus text, and complete transitions instantly. | Headless golden display-list test (reduced-motion corpus) | core-1.0 | retained item 56; DS:STY-014; D01:A11Y-005 |

### 5.4 Layout Engine

#### 5.4.1 Layout units

Track and constraint sizes are expressed in six units (AVUI-LAY-001; retained item 45) [SRC-B §3.4.1; SRC-A §18.3]: `cells(n)` — an absolute cell count; `percent(p)` — a percentage of the original available extent; `fr(w)` — a fraction/weight share of the remaining extent (`*` is shorthand for `1fr`); `auto` — the widget's intrinsic measurement (§5.4.3); `fill` — claim all remaining extent (equivalent to a large weight); and `minmax(min, max)` — a bounded expression clamping any of the other units, with both bounds in cells or percent. All units resolve to non-negative integers before arrangement; fractional results never reach geometry, per the distribution rules below.

#### 5.4.2 The container matrix

Placement is expressed by nesting containers, not by per-view mode selection: each Container arranges its children by its own semantics, and absolute placement survives as the overlay/absolute container rather than as a competing coordinate system (AVUI-LAY-002, AVUI-LAY-011; retained item 46) [SRC-C D-16]. Table 5.6 is the normative matrix; per D-16, stack, dock, overlay/absolute, and scroll view are mandatory for any release, while flex, grid, frame/panel, tabs/view stack, and split pane are normative before stable 1.0.

**Table 5.6 — Layout container matrix**

| Container | Arrangement semantics | Measurement behavior | Release applicability |
|---|---|---|---|
| Vertical / horizontal stack | Ordered tracks along one axis using the units of §5.4.1; cross axis fills or clamps to child intrinsic size | Two-pass measure/arrange with the distribution order of §5.4.3 | core-1.0 |
| Dock | Edge-attached regions (top, bottom, left, right) claim their intrinsic or configured extent in declaration order; the last or designated child fills the remainder | Docked children measured first; fill child receives the residue | core-1.0 |
| Overlay / absolute | Children placed at explicit `Point`/`Size` geometry, stacked in declaration order; the substrate for floating panels and the overlay stack of §5.2.8 | No negotiation; children receive their declared geometry clipped to the parent | core-1.0 |
| Scroll view | One child laid out at its full intrinsic extent inside a clipped viewport with scroll offsets | Child measured without viewport clamp on the scrolled axis; offsets in cells | core-1.0 |
| Flex | One-axis distribution with per-child grow/shrink weights and alignment options | Same integer distribution as stack, with shrink order applied per §5.4.3 | staged-1.0 |
| Grid | Two-dimensional track matrix; children assigned to cells or spans; tracks use the units of §5.4.1 | Track resolution applies the distribution algorithm per axis; spans distribute residue cell-by-cell in declaration order | staged-1.0 |
| Frame / panel | Box-model decoration (border, title, footer, padding) around exactly one content child | Content rect derived by the box model of §5.4.4 | staged-1.0 |
| Tabs / view stack | Exactly one visible child at a time; switching preserves per-child focus/scroll/selection per [file 03] | Hidden children are not painted or hit-tested; the visible child gets the full extent | staged-1.0 |
| Split pane | Two or more resizable adjacent regions with user-adjustable dividers and declared minima | Weights persist across frames; divider drags redistribute integer cells between neighbors | staged-1.0 |

#### 5.4.3 Integer-only deterministic distribution

Track distribution is integer-only and deterministic (AVUI-LAY-003; retained item 47) [SRC-B §3.4.3; DS:CMP-011]. Resolution order within an axis: fixed `cells` tracks first; then `percent` tracks as the floor of the percentage applied to the original extent; then `auto` tracks by intrinsic measurement, clamped to their minmax bounds; then `fr` shares of what remains, with the integer remainder distributed one cell at a time in declaration order. Over-constrained layouts shrink in the order fr → auto → percent → fixed, each down to its declared minimum, and only then report too-small (§5.4.4). Two algebraic properties are normative and property-tested (AVUI-LAY-004): the sum of assigned tracks plus gaps equals the available extent exactly, and assigned extents are monotonic non-decreasing in the available extent — a larger terminal never shrinks a track.

Intrinsic measurement (AVUI-LAY-005; retained item 48) returns a `Size` in display cells computed with the same wrapping semantics as paint (§5.3.3), so a label's measured height under `wrap: word` equals the height it will actually occupy; measure is pure and idempotent (AVUI-REN-006) and receives the same constraint the arranger will later enforce, never an unconstrained probe that paint cannot honor.

#### 5.4.4 Box model and the too-small fallback

Every widget carries the box model margin → border → padding → content (AVUI-LAY-006; retained item 50) [SRC-B §3.3.1]: margin is never painted; border draws the frame decoration; padding separates border from content; the content rect is what the Painter of §5.2.4 clips to. When the content extent degrades below one cell, the widget renders collapsed — border only, or a single `·` at 1×1 — sets its `too-small` flag, and emits `widget.collapsed` once per geometry epoch, not per frame [DS:CMP-004]. At the application level, when the terminal falls below `layout.min_size` (default 20×5), the runtime suspends normal painting and centers a too-small message instead (AVUI-LAY-007; retained item 50) [DS:RENDER-040; D01:LAY-014, D01:LAY-015]; crucially, the application stays in control — input routing, emergency bindings (§5.6.6), and shutdown all keep working, and normal rendering resumes with a full frame once the size recovers [D01:LAY-012, D01:LAY-013].

#### 5.4.5 Overflow policies

When content exceeds its arranged extent, exactly one declared overflow policy applies (AVUI-LAY-008; retained item 49): `clip` (hard cut at the content rect); `wrap` (reflow per §5.3.3, consuming more height where the container allows); `ellipsis` (grapheme-boundary truncation with an end/start/middle marker); `scroll` (viewport offset within a scroll view); `marquee` (scheduler-driven horizontal animation, subject to the reduced-motion rule of §5.3.5); and `strict-error` (a layout error surfaced through the diagnostics of [file 14], for configurations where silent clipping is unacceptable). The default is `clip`; every policy decision is recorded in the layout inspection data of §5.4.6.

#### 5.4.6 Oscillation detection and layout inspection

Layout that feeds back on itself — a scrollbar appearing because content wrapped, which narrows content, which removes the wrap, which removes the scrollbar — is a known oscillation class (AVUI-LAY-009; retained item 51). Within one frame, measure/arrange may iterate a bounded number of settle passes (default 4); if a fixed point is not reached, the runtime keeps the last stable geometry, flags the frame, and emits a `layout.oscillation` diagnostic naming the participating widgets and their requested/measured values per pass. Oscillation is a diagnosed defect, never an infinite loop and never a silently flickering UI.

Every arranged widget records inspection data (AVUI-LAY-010; retained item 52): requested constraints, measured result, arranged rect, applied clipping, the overflow decision, and the invalidation cause that triggered the pass, with a configuration source location where the widget came from a declarative file. This record is what the `explain-layout` CLI command of [file 07] renders in human table and JSON derivation form [SRC-C N-28], and what the dev inspector of [file 13] shows for why-explanations; layout is debuggable from data, not from stepping through the arranger.

**Table 5.7 — Normative requirements: layout engine**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-LAY-001 | Layout sizes MUST be expressed in the units of §5.4.1 (cells, percent, fr/weight with `*` = `1fr`, auto/intrinsic, fill, bounded minmax) and MUST resolve to non-negative integers before arrangement. | Schema validation test; Unit or property test | core-1.0 | retained item 45; [SRC-B §3.4.1] |
| AVUI-LAY-002 | The mandatory container set of Table 5.6 MUST be provided: vertical/horizontal stack, dock, overlay/absolute, and scroll view; placement MUST be expressed by container nesting with absolute placement confined to the overlay/absolute container. | Headless golden display-list test (container corpus); Specification review | core-1.0 | retained item 46; [SRC-C D-16] |
| AVUI-LAY-003 | Track distribution MUST be integer-only and deterministic, resolving fixed → percent (floor of original extent) → auto (measure, clamped) → fr shares with the remainder distributed one cell at a time in declaration order; over-constrained layouts MUST shrink in the order fr → auto → percent → fixed to declared minima before reporting too-small. | Unit or property test (distribution corpus) | core-1.0 | retained item 47; DS:CMP-011; [SRC-B §3.4.3] |
| AVUI-LAY-004 | For every arrangement, the sum of assigned tracks plus gaps MUST equal the available extent exactly, and assigned extents MUST be monotonic non-decreasing in the available extent. | Unit or property test (layout algebra property) | core-1.0 | retained item 47; DS:CMP-011 |
| AVUI-LAY-005 | Intrinsic measurement MUST return a display-cell Size computed with the same wrapping semantics as paint, under the constraint the arranger will enforce; measurement MUST be pure and idempotent. | Unit or property test (measure/paint agreement corpus) | core-1.0 | retained item 48; [SRC-A §18.5] |
| AVUI-LAY-006 | The box model MUST be margin → border → padding → content with margin never painted; when content extent falls below one cell the widget MUST render collapsed (border only, or `·` at 1×1), set its `too-small` flag, and emit `widget.collapsed` once per geometry epoch. | Headless golden display-list test (collapse corpus); Unit or property test | core-1.0 | retained item 50; DS:CMP-004; [SRC-B §3.3.1] |
| AVUI-LAY-007 | Below `layout.min_size` (default 20×5) the runtime MUST suspend normal painting, display a centered too-small message, and keep input routing, emergency bindings, and shutdown functional; recovery MUST resume with a full correct frame. | Acceptance scenario run (AC-03); Pseudo-terminal test with a VT parser | core-1.0 | retained item 50; DS:RENDER-040; D01:LAY-012…015 |
| AVUI-LAY-008 | Each widget MUST declare exactly one overflow policy — clip (default), wrap, ellipsis, scroll, marquee, or strict-error — and the policy decision MUST be recorded in layout inspection data; marquee MUST honor the reduced-motion preference. | Headless golden display-list test (overflow corpus) | core-1.0 | retained item 49; [SRC-A §18.7] |
| AVUI-LAY-009 | Layout MUST converge within a bounded number of settle passes per frame (default 4); failure to converge MUST keep the last stable geometry and emit a `layout.oscillation` diagnostic naming participating widgets and per-pass requested/measured values; oscillation MUST NOT loop unboundedly. | Unit or property test (oscillation corpus); Soak, fuzz, or failure-injection run | core-1.0 | retained item 51; D01:LAY-019 |
| AVUI-LAY-010 | Every arranged widget MUST record inspection data — requested constraints, measured result, arranged rect, clipping, overflow decision, invalidation cause, and configuration source location where applicable — sufficient to render the `explain-layout` output of [file 07] without re-running layout. | Acceptance scenario run (CLI `explain-layout`); Schema validation test (JSON form) | core-1.0 | retained item 52; [SRC-C N-28]; D01:LAY-020 |
| AVUI-LAY-011 | The staged container set of Table 5.6 — flex, grid, frame/panel, tabs/view stack, and split pane — MUST be complete before stable 1.0, conforming to the arrangement and measurement semantics of Table 5.6. | Headless golden display-list test (container corpus); Specification review | staged-1.0 | retained item 46; [SRC-C D-16]; [RAT §2] |

### 5.5 Styling and Theming

#### 5.5.1 The styling model and the selector surface

Styling combines semantic tokens, typed style objects, and bounded selector-based rules (AVUI-STY-001) [SRC-C D-17]; a full CSS-like cascade is explicitly rejected as a non-goal of [file 01, §2.1.3]. A Style is a frozen typed record — foreground, background, and the attributes bold, dim, italic, underline, reverse, blink, strike — combined by field-wise `merge`, so composition is associative, total, and cheap to reason about [SRC-A §19.2]. Semantic tokens (`surface.default`, `text.primary`, `status.error`, `focus.border`, …) name roles rather than colors, which is what allows one theme document to re-skin an application without touching widget code [SRC-A §19.3].

Style selectors are a restricted surface over the shared bounded predicate core owned by [file 08] (AVUI-STY-002) [RAT §5]: type selectors (`Button`), class selectors (`.metrics`), ID selectors (`#id`), descendant composition (`Dialog Button`), and the pseudo-states `:focus`, `:focus-within`, `:disabled`, `:selected`, `:checked`, `:hover`, `:pressed`, `:loading`, `:unavailable`, `:error`, `:invalid`, which are projections of the state dimensions of [file 02, §3.4.1] for matching only. This chapter defines the surface and its semantics; the predicate algebra, operator precedence, complexity bounds, and deterministic ordering it compiles to are normative in [file 08] and are not redefined here. Selector surfaces may differ in delimiters between styling, events (§5.6.9), and tag queries; semantics and bounds are shared.

#### 5.5.2 Theme resolution, glyph sets, and capability-aware degradation

Theme resolution follows one fixed chain (AVUI-STY-003), inherited as the authoritative cascade [DS:THEME-010] and reconciled with the broader draft chain [SRC-A §19.4]: `theme.defaults` → theme class rules → theme class.part rules → theme tag rules in declaration order → instance style → state overlays applied in the fixed order disabled → stale → error → selected → focus. Bounded declaration-order precedence replaces specificity wars: later rules in the same tier win field-wise, and the whole chain is resolvable statically enough that the inspector can answer "why this color" with a derivation, not a guess.

Color degrades along a fixed ladder when the capability profile requires it (AVUI-STY-004): truecolor → 256 (nearest xterm-cube color by CIE76 ΔE) → 16 → 8 → mono (attributes only) [DS:THEME-001]. `NO_COLOR` is honored, `CLICOLOR_FORCE` forces color, and the `--colors` CLI flag overrides both. Every state distinguished by color is also distinguished by a non-color indicator (AVUI-STY-005) — error carries ✕ plus reverse, stale ○ plus dim, focus a heavy border, selected a marker plus reverse [DS:THEME-003] — which is simultaneously the monochrome fallback and an accessibility rule exercised by acceptance scenario AC-10 in [file 15].

Glyph sets are capability-gated (AVUI-STY-006): the unicode sets (light, heavy, double, rounded, dashed) require `unicode.utf8`; the ASCII set (`+-|`) always works; no theme assumes UTF-8 [DS:THEME-020, DS:CMP-150]. A theme change is an atomic style invalidation: the pair cache is dropped, the DamageSet promotes to full frame, and the next frame repaints completely (AVUI-STY-007) [DS:THEME-011]. Theme documents are declarative theme/style files per [file 07], and live hot reload in 1.0 is limited to exactly these documents [RAT §8].

**Table 5.8 — Normative requirements: styling and theming**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-STY-001 | Styling MUST be expressed as semantic tokens, frozen typed Style records with field-wise merge, and bounded selector-based rules; a full CSS-like cascade MUST NOT be introduced. | Specification review; Unit or property test (merge algebra) | core-1.0 | [SRC-C D-17]; [SRC-A §19.2, §19.3] |
| AVUI-STY-002 | The style selector surface MUST comprise type, class, ID, and descendant selectors plus the pseudo-states of §5.5.1, compiled through the shared bounded predicate core of [file 08]; pseudo-states MUST be projections of the state dimensions of [file 02, §3.4.1] with no new state storage. | Unit or property test (selector truth tables, shared with [file 08]); Specification review | core-1.0 | [RAT §5]; D01:STA-010 |
| AVUI-STY-003 | Theme resolution MUST follow the fixed chain of §5.5.2 (defaults → class → class.part → tag in declaration order → instance style → state overlays in the order disabled → stale → error → selected → focus), with field-wise later-wins precedence within a tier. | Headless golden display-list test (theme corpus); Unit or property test | core-1.0 | DS:THEME-010; [SRC-A §19.4] |
| AVUI-STY-004 | When the capability profile requires it, colors MUST degrade along the ladder truecolor → 256 (CIE76 ΔE nearest xterm-cube) → 16 → 8 → mono (attributes only); `NO_COLOR` MUST be honored, `CLICOLOR_FORCE` MUST force color, and `--colors` MUST override both. | Acceptance scenario run (AC-10); Headless golden display-list test (across capability profiles) | core-1.0 | DS:THEME-001; retained item 56 link; [SRC-B §10] |
| AVUI-STY-005 | Every semantic state distinguished by color MUST also be distinguished by a non-color indicator (glyph, attribute, or border weight). | Headless golden display-list test (mono profile corpus); Specification review | core-1.0 | DS:THEME-003; D01:STY-008, D01:STY-009; D01:A11Y-002 |
| AVUI-STY-006 | Glyph sets MUST be selected against the capability profile: unicode sets require `unicode.utf8`, the ASCII set MUST always be available, and no theme MUST assume UTF-8. | Headless golden display-list test (ASCII/`LC_ALL=C` corpus); CI matrix entry | core-1.0 | DS:THEME-020; DS:CMP-150 |
| AVUI-STY-007 | A theme change MUST apply as an atomic style invalidation: drop the color-pair cache, promote the DamageSet to full frame, and repaint completely on the next frame; live hot reload MUST be limited to theme/style documents. | Unit or property test (theme-switch corpus); Headless golden display-list test | core-1.0 | DS:THEME-011; D01:STY-011, D01:STY-012; [RAT §8] |

### 5.6 Focus, Input, Events, and Commands

#### 5.6.1 The central FocusManager

Focus is centralized in one FocusManager per Application (AVUI-FOC-001; retained items 57–58) [SRC-A §16; SRC-B §3.6]. Exactly one widget holds keyboard focus per active focus scope; the ancestors of the focused widget receive `focus-within`, so containers can style the focused region without holding focus themselves. A widget is eligible for focus only when it is simultaneously mounted, effectively visible (no hidden or collapsed ancestor), enabled, available, inside the active scope, and declared focusable by its widget-type policy (AVUI-FOC-002). Eligibility is evaluated against the orthogonal state dimensions of [file 02, §3.4.1], not against any single combined state enum. Focus is always indicated by a non-color means — a heavy border by default — so focus remains perceivable on monochrome terminals and for colorblind users (AVUI-FOC-007) [DS:CMP-033; D01:A11Y-001].

#### 5.6.2 Traversal, scopes, and the modal-trapping state machine

Traversal is deterministic (AVUI-FOC-003; retained item 59): explicit `tab_index` values ascending first, then tree/declaration order; Tab and Shift-Tab move forward and backward and wrap at the scope boundary; Ctrl-Tab and Ctrl-Shift-Tab dispatch the `view.next` / `view.previous` commands — enabled when the presentation scope holds more than one view — to switch views [DS:CMP-032]; optional spatial (arrow-key) navigation may be enabled per scope (AVUI-FOC-008). When the focused widget loses eligibility — hidden, disabled, unmounted, or its scope deactivated — focus relocates deterministically (AVUI-FOC-004): next eligible widget in traversal order, then previous, then the scope root or its declared default, then no focus with a diagnostic; removing a subtree never leaves dangling focus [D01:FOC-006, D01:FOC-007].

Focus scopes form a stack with history (AVUI-FOC-005; retained item 60): views, dialogs, and menus each carry a scope; entering a scope remembers the previously focused target so leaving restores it. Modal focus trapping is specified as an explicit state machine, inherited from the legacy focus model [SRC-B §3.6] and the draft's transition algorithm [SRC-A §16, App. A.6]:

**FSM: modal focus trapping.**

| State | Meaning | Permitted next states |
|---|---|---|
| `UNTRAPPED` | No trapping scope is active; focus roams the active view scope freely. | `TRAPPING` |
| `TRAPPING` | A modal overlay was pushed; the ordered focus-event sequence into the modal scope is in progress. | `TRAPPED`, `RESTORING` |
| `TRAPPED` | Focus is confined to the modal scope; traversal wraps within it; activations outside it are rejected or dismiss-per-policy. | `TRAPPING` (nested modal), `RESTORING` |
| `RESTORING` | The modal was popped; focus is being restored from scope history. | `UNTRAPPED`, `TRAPPING` (another modal pending) |

Transition guards and rules:

1. `UNTRAPPED → TRAPPING` requires a modal overlay entering the overlay stack of §5.2.8; the transition emits `focus.scope.pushed` with the scope identity.
2. `TRAPPING → TRAPPED` requires a successfully delivered focus into the modal scope: its declared initial target if eligible, else the first eligible widget in traversal order, else the scope root itself if the scope is focusable; if none exists the transition fails to `RESTORING` with a `focus.trap.empty` diagnostic, because a modal with no focusable content would strand keyboard users.
3. While `TRAPPED`, any focus request or pointer activation targeting a widget outside the trapping scope is rejected and counted as `focus.trap.violation`; the policy for outside pointer presses (reject versus dismiss-the-modal) is declared by the overlay, per the dialog contract of [file 05].
4. `TRAPPED → TRAPPING` stacks a nested modal; scopes form a strict stack, and unwinding restores each level in reverse order.
5. `TRAPPED → RESTORING` occurs when the modal is dismissed, completed, or cancelled; `RESTORING → UNTRAPPED` requires the remembered target still eligible, else the relocation algorithm of AVUI-FOC-004 runs inside the restored scope; the transition emits `focus.scope.restored`.
6. View switches under [file 03, §4.3.2] suspend and restore the whole scope stack atomically with the view; a scope never outlives its view.

Focus changes emit an ordered event sequence (AVUI-FOC-006; retained item 61): a cancellable `focus.request` first, then `focus.out` on the old chain, then `focus.within` changes along the ancestor path, then `focus.in` on the new target. Oscillation — a focus change whose handlers request further focus changes without converging — is bounded by the feedback-loop depth limit of §5.6.6 and diagnosed with the request chain [D01:FOC-010].

#### 5.6.3 Hit testing, pointer capture, and activation convergence

Hit testing walks the composed frame front to back — topmost overlay first, then lower overlays, then the base view — respecting z-order, clipping, effective visibility, and each widget's pointer policy (`auto`, `none`, `children-only`), and returns the hit widget plus its full ancestor path as the capture chain (AVUI-EVT-010; retained item 62) [SRC-A §16.8]. Zero-sized widgets are never hit (AVUI-DOM-003). Pointer capture, taken on press, holds until release, cancel, unmount, or explicit release, and is revoked safely with a cancel event if the capturing widget becomes ineligible (AVUI-EVT-011; retained item 63); captured events route directly to the capturing widget, which is what makes drags robust across boundaries.

Keyboard and pointer activation converge on the same semantic command (AVUI-EVT-012; retained item 64): a click focuses its target before activation, and both Enter/Space and a pointer click dispatch the widget's activation command through the command system of §5.6.7 — one activation per physical interaction, with no separate pointer-only code path that could diverge from keyboard behavior [D01:EVT-015].

#### 5.6.4 The normalized event schema and taxonomy

Every occurrence in the system is a normalized, immutable event record (AVUI-EVT-001; retained item 66) [SRC-A §15.1]. Schema 5.3 fixes the shape; Table 5.9 fixes the taxonomy (AVUI-EVT-003; retained item 67). Event payloads are JSON-serializable at emit time — the emitter fails fast with a typed non-serializable-payload error rather than corrupting a recording or an IPC frame later (AVUI-EVT-002) [DS:EVT-001]; this property is what makes events safe to carry over the framed envelope of [file 03, §4.2.6]. Sequence numbers are application-monotonic, assigned at emission on the runtime queue, and form the ordering domain that [file 03] cites for queue and lifecycle events.

**Schema 5.3 — Normalized event record (`avui.event/v1`, normative)**

```json
{
  "$schema": "avui.event/v1",
  "type": "input.key.pressed",
  "seq": 1042,
  "ts_ms": 88123,
  "source": "backend:ansi-vt",
  "target": "avui://app/main/view/dashboard/widget/search",
  "payload": {"key": "Enter", "text": null},
  "modifiers": ["ctrl"],
  "phase": "target",
  "handled": false,
  "default_prevented": false,
  "trace_id": "tr-7f3a2c"
}
```

Field rules: `type` is a dotted, namespaced string from Table 5.9; `seq` is the application-monotonic sequence; `ts_ms` is a monotonic-clock timestamp in milliseconds (virtual time in tests, per [file 03, §4.4.4]); `source` names the emitting role or backend; `target` is an `avui://` address of [file 02, §3.5] or null for broadcast-eligible categories; `modifiers` is a set drawn from `shift`, `ctrl`, `alt`, `meta`; `phase` is `capture`, `target`, `bubble`, or `direct`; `handled` and `default_prevented` are mutated only through the routing APIs of §5.6.6 and are immutable once dispatch completes; `trace_id` correlates the event with command, provider, and audit records across [file 10] and [file 13]. The `user.*` namespace is reserved: the framework never emits there, so application events are always distinguishable from framework events [DS:EVT-002].

**Table 5.9 — Event taxonomy**

| Category | Namespace examples | Payload essence | Phases | Typical producers |
|---|---|---|---|---|
| Lifecycle | `app.lifecycle.changed`, `view.state.changed`, `view.resized` | state pair, reason, dimensions | direct | runtime, backend |
| Keyboard | `input.key.pressed`, `input.key.unhandled` | key name, repeat flag | capture, target, bubble | input normalization |
| Text | `input.text` | committed UTF-8 text (grapheme-safe) | capture, target, bubble | input normalization |
| Paste | `input.paste` | bounded text payload, size, truncated flag | capture, target, bubble | input normalization |
| Mouse | `input.mouse.pressed/moved/released/wheel` | position, button, delta, capture state | capture, target, bubble | input normalization |
| Focus | `focus.request/in/out/within`, `focus.scope.*`, `focus.trap.empty`, `focus.trap.violation` | old/new target, scope, reason, trap cause | direct (`focus.request`, `focus.scope.*`, `focus.trap.*`); capture, target, bubble along the ordered focus chain (`focus.out/in/within`) | FocusManager |
| Command | `command.invoked/completed/failed/cancelled` | command ID, args digest, result/error, correlation | direct | command router |
| Provider | `provider.state.changed`, `provider.sample` | provider state, sample envelope reference | direct | provider manager ([file 06]) |
| Timer | `timer.fired` | timer ID, scheduled/actual tick | direct | scheduler ([file 03]) |
| Layout and widget diagnostics | `layout.oscillation`, `widget.collapsed`, `widget.error` | participants, per-pass values, geometry epoch, event identity and error digest | direct | layout engine, event dispatcher |
| Custom | `user.*` only | application-defined, JSON-serializable | capture, target, bubble, or direct | application code |

#### 5.6.5 Input normalization

Raw terminal input becomes named, typed events at the normalization layer (AVUI-EVT-004; retained item 68); widgets never interpret raw escape bytes or terminal constants (AVUI-EVT-005) [D01:EVT-002]. Escape disambiguation uses a timeout (default 25 ms, honoring `ESCDELAY`): a lone `\x1b` is the Esc key; a follow-up sequence is Alt or a CSI/function sequence [DS:EVT-031]. Keys arrive as stable names (`Enter`, `Shift+Tab`, `Ctrl+C`, `F1`…`F24`) with a modifier set; printable input arrives as UTF-8 text events, grapheme-safe per §5.3.1; where the kitty progressive keyboard enhancement was negotiated (§5.1.8), its flags are pushed at startup and popped at shutdown, with legacy parsing as the documented fallback [DS:EVT-032]. Bracketed paste delivers one paste event with a bounded payload (default cap 1 MiB; excess is truncated and flagged, never unbounded); mouse input prefers SGR 1006 (required beyond 223 columns) with X10/1000 fallback, and motion events are coalesced; resize enters as the settle-gated event of §5.1.7; end-of-input or disconnect requests a lifecycle shutdown per [file 03, §4.3.3].

#### 5.6.6 Event routing

Routing follows capture → target → bubble phases (AVUI-EVT-006; retained item 69) [SRC-A §15; SRC-B §7]. Key resolution is a two-phase rule that reconciles the inherited input chain [SRC-B §3.6] with the layer precedence of Table 5.10. Phase one computes the effective binding set for the current focus context: for each key, the highest Table 5.10 layer whose scope matches and whose optional context predicate evaluates true against that context contributes the binding — user overrides, then widget, modal/scope, view, application, then framework defaults — and that binding shadows all lower-layer bindings for the same key in the same scope; a higher-layer binding whose context predicate evaluates false neither fires nor shadows, so the next matching lower-layer binding remains effective. The emergency bindings below are reserved: they are always present in the effective set, and no layer can shadow or override them. Phase two routes the event through the capture chain root→leaf, the target, and the bubble chain leaf→root, consulting only the effective binding set; for key events this realizes the inherited lookup order — application-global bindings, view bindings, the focused widget's ancestor chain leaf to root, the widget-type default action, then emission of `input.key.unhandled` [SRC-B §3.6] — over a set from which shadowed bindings were already removed in phase one. The lookup order therefore only prioritizes among non-conflicting bindings: an application-layer binding can never fire in place of a focused-widget binding for the same key, because the shadowed application binding is absent from the effective set before routing begins. Handlers may mark an event handled, prevent its default action, dispatch a command, request focus or pointer capture, and schedule state changes; mutations requested during dispatch are applied through the normal property/invalidation path — never by structural mutation mid-frame (AVUI-REN-009). Handler exceptions are caught, logged with the event identity, surfaced as `widget.error`, and never propagate into the dispatcher (AVUI-EVT-007; retained item 74) [DS:EVT-021]. Feedback loops are bounded by a dispatch depth carried in the trace context: beyond `events.max_depth` (default 16) the dispatch is dropped and logged once per cycle (AVUI-EVT-008; retained item 75) [SRC-B §7.3]. Global emergency bindings — the diagnostics overlay (F10) and the force-quit confirmation chord (F12; double-press inside the one-second window opens the confirmed force-quit dialog, per the cancellation policy of [file 09, §10.4.1]) — remain available even when a widget misbehaves, because they are reserved in the effective set and are evaluated by the runtime before any widget handler runs. Ctrl-Q and Ctrl-\ remain ordinary, rebindable framework defaults (`app.quit` and `app.diagnostics_dump` with an optional `sink` path argument), not reserved chords (AVUI-EVT-009; retained item 76; chord set per ADR-0009) [DS:EVT-030].

#### 5.6.7 The semantic command system

Behavior is invoked through semantic commands, not through raw key handling (AVUI-CMD-001; retained item 70) [SRC-A §16.7]. A command has a namespaced ID (`app.quit`, `app.diagnostics_dump`, `view.next`, `view.previous`, `overlay.dismiss`, `table.sort`, `text.copy`), typed arguments with a schema, an explicit context (the target and the invocation environment), an enablement predicate that is queryable without executing the command (AVUI-CMD-002) — which is how menus, the command palette, and the control plane render availability honestly — a synchronous or asynchronous handler, and cancellation with a correlation/trace ID. Handler precedence runs application-global → view/scope → widget-local; the first enabled handler in precedence order wins. Command-handler precedence is a distinct mechanism from keymap-layer precedence (Table 5.10 and §5.6.6): the keymap decides which binding fires for a key, and handler precedence then decides which registered handler executes the dispatched command. Declarative configurations reference commands by registered name only; no serialized callables, per [file 07]. Command execution emits the `command.*` events of Table 5.9, so the inspector, the audit log, and the control plane observe the same invocation history.

#### 5.6.8 Keymap layers and precedence

Key bindings are layered (AVUI-CMD-003; retained item 71); Table 5.10 defines the precedence from lowest to highest, applied at effective-set computation time per the two-phase rule of §5.6.6. A higher layer shadows a lower layer for the same key in the same scope, subject to the context-predicate rule of §5.6.6 under which a non-matching higher-layer binding does not shadow; two bindings for the same key in the same layer and scope are a configuration error naming both sources and their provenance (AVUI-CMD-004) [DS:API-020]. Conflicts are discoverable before runtime through the validation pipeline of [file 07], and at runtime through the command palette and key-help surface, which render the effective binding set — layer by layer — for the current focus context [SRC-C N-18 cross-reference to file 09].

**Table 5.10 — Keymap layer precedence (low → high)**

| Layer | Scope of effect | Typical contents | Conflict rule |
|---|---|---|---|
| Framework defaults | Every application | Navigation and editing defaults | Shadowed by any higher layer; the reserved emergency bindings of §5.6.6 are exempt — always present in the effective set and never shadowed or overridden |
| Application | One Application | App-wide commands (`app.quit`, `app.suspend`) | Shadows framework defaults |
| View | One view/screen | View switching, view-local commands | Shadows application layer within the view |
| Modal / scope | An active focus scope or modal overlay | Dialog dismiss/confirm, menu navigation | Shadows view layer while the scope is active |
| Widget | One focused widget | Text editing keys, list navigation | Shadows modal/scope within the widget |
| User overrides | Deployment/user configuration | Remapping of any of the above | Highest precedence; same-key same-scope duplicates are a configuration error (AVUI-CMD-004) |

#### 5.6.9 Pub/sub boundaries and the event-pattern surface

Typed pub/sub channels complement direct routing (AVUI-EVT-013; retained item 72): subscriptions are lifecycle-scoped to an application, view, widget, provider, or command scope and are cancelled with that scope per [file 03, §4.4.2]; channels may carry application topics, widget-tag streams, and provider streams; and broadcast is never the path for focused keyboard input — keyboard routing is exactly the chain of §5.6.6, so a misbehaving subscriber cannot steal keystrokes [D01:EVT-022]. Channel subscriptions and style rules share one predicate foundation: this chapter defines the event-pattern surface — `event-pattern @ tag-query`, as in `table.row.activated@hosts` — as a restricted surface, while the shared bounded predicate core, the combined selector grammar, and its complexity bounds are owned normatively by [file 08] (AVUI-STY-002 cross-reference) [RAT §5; DS:EVT-010]. Surface grammars may differ in delimiters; semantics, precedence, bounds, and deterministic ordering are shared.

**Table 5.11 — Normative requirements: focus**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-FOC-001 | Each Application MUST have exactly one central FocusManager; exactly one widget MUST hold keyboard focus per active focus scope; ancestors of the focused widget MUST receive `focus-within`. | Unit or property test (focus corpus); Acceptance scenario run (AC-05) | core-1.0 | retained items 57, 58; [SRC-A §16] |
| AVUI-FOC-002 | Focus eligibility MUST require simultaneously: mounted, effectively visible, enabled, available, in the active scope, and focusable by widget-type policy, evaluated against the orthogonal state dimensions of [file 02, §3.4.1]. | Unit or property test (eligibility matrix) | core-1.0 | retained item 58; D01:FOC-002 |
| AVUI-FOC-003 | Traversal MUST follow explicit `tab_index` ascending then tree/declaration order, with Tab/Shift-Tab moving forward and backward and wrapping at the scope boundary and Ctrl-Tab/Ctrl-Shift-Tab switching views. | Unit or property test (traversal corpus) | core-1.0 | retained item 59; DS:CMP-032 |
| AVUI-FOC-004 | When the focused widget loses eligibility, focus MUST relocate deterministically (next eligible → previous → scope root/default → none-with-diagnostic); removing a subtree MUST NOT leave dangling focus. | Unit or property test (relocation corpus); Acceptance scenario run (AC-05) | core-1.0 | retained item 59; D01:FOC-006, D01:FOC-007 |
| AVUI-FOC-005 | The FocusManager MUST maintain a scope stack with per-scope history and MUST implement the modal focus-trapping state machine of §5.6.2, including the empty-modal fallback, nested stacking, violation counting, and atomic scope-stack preservation across view switches. | Unit or property test (FSM transition corpus); Acceptance scenario run (AC-05) | core-1.0 | retained item 60; [SRC-B §3.6]; [SRC-A §16, App. A.6] |
| AVUI-FOC-006 | Focus changes MUST emit the ordered sequence `focus.request` (cancellable) → `focus.out` → `focus.within` changes → `focus.in`; focus oscillation MUST be bounded by the dispatch depth limit and diagnosed with the request chain. | Unit or property test (event-order corpus; oscillation case) | core-1.0 | retained item 61; D01:FOC-010 |
| AVUI-FOC-007 | Focus MUST be indicated by a non-color means (heavy border by default) in addition to any color change. | Headless golden display-list test (mono profile); Specification review | core-1.0 | DS:CMP-033; D01:A11Y-001 |
| AVUI-FOC-008 | Spatial (arrow-key) navigation MAY be enabled per focus scope; where enabled it MUST be deterministic and MUST compose with, never replace, the traversal order of AVUI-FOC-003. | Unit or property test (spatial-navigation corpus) | optional-capability | retained item 59 |

**Table 5.12 — Normative requirements: events and input**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-EVT-001 | Every occurrence MUST be represented as a normalized immutable event record conforming to Schema 5.3: type, application-monotonic sequence, monotonic timestamp, source, target, payload, modifiers, phase, handled, default_prevented, and trace ID. | Schema validation test; Conformance parity suite | core-1.0 | retained item 66; [SRC-A §15.1] |
| AVUI-EVT-002 | Event payloads MUST be JSON-serializable; emitters MUST fail fast with a typed non-serializable-payload error at emit time. | Unit or property test (payload corpus) | core-1.0 | retained item 66; DS:EVT-001 |
| AVUI-EVT-003 | Event types MUST conform to the taxonomy of Table 5.9 with dotted namespacing; the `user.*` namespace MUST be reserved for application events and the framework MUST NOT emit there. | Specification review; Unit or property test (type-registry lint) | core-1.0 | retained item 67; DS:EVT-002 |
| AVUI-EVT-004 | Input normalization MUST implement: escape-timeout disambiguation (default 25 ms, honoring `ESCDELAY`; lone ESC = Esc), stable named keys with modifier sets, UTF-8 text events for printable input, bracketed paste with a bounded payload (default 1 MiB, truncation flagged), SGR 1006 mouse with X10/1000 fallback and coalesced motion, settle-gated resize, and EOF/disconnect as a shutdown request. | Pseudo-terminal test with a VT parser; Backend conformance suite | core-1.0 | retained item 68; DS:EVT-031, DS:EVT-032 |
| AVUI-EVT-005 | Widgets and application handlers MUST NOT interpret raw escape bytes, curses constants, or backend-specific key codes; all input arrives as the normalized events of Schema 5.3. | API surface inspection; Delivery-pipeline inspection | core-1.0 | retained item 68; D01:EVT-002 |
| AVUI-EVT-006 | Event routing MUST implement capture → target → bubble phases with handled and default-prevented semantics, the two-phase binding-resolution and routing rule of §5.6.6 (effective-set computation per Table 5.10 first, then capture/target/bubble routing over only the effective set), and a safe mutation policy in which mutations requested during dispatch are applied through the normal invalidation path with no structural mutation mid-frame. | Unit or property test (routing corpus) | core-1.0 | retained item 69; [SRC-A §15]; [SRC-B §3.6] |
| AVUI-EVT-007 | Handler exceptions MUST be caught, logged with the event identity, surfaced as `widget.error`, and MUST NOT propagate into the dispatcher. | Soak, fuzz, or failure-injection run; Unit or property test | core-1.0 | retained item 74; DS:EVT-021 |
| AVUI-EVT-008 | Event feedback loops MUST be bounded by a dispatch depth in the trace context; dispatch beyond `events.max_depth` (default 16) MUST be dropped and logged once per cycle. | Unit or property test (loop corpus) | core-1.0 | retained item 75; [SRC-B §7.3] |
| AVUI-EVT-009 | Global emergency bindings (quit, diagnostics dump) MUST be evaluated by the runtime before widget handlers and MUST remain available even when a widget misbehaves. | Acceptance scenario run (AC-05, AC-11); Unit or property test | core-1.0 | retained item 76; DS:EVT-030 |
| AVUI-EVT-010 | Hit testing MUST traverse the composed frame front-to-back respecting overlays, z-order, clipping, effective visibility, and pointer policy (`auto`/`none`/`children-only`), and MUST return the hit widget with its full ancestor path. | Unit or property test (hit-test corpus over overlay compositions) | core-1.0 | retained item 62; [SRC-A §16.8] |
| AVUI-EVT-011 | Pointer capture MUST hold until release, cancel, unmount, or explicit release, and MUST be revoked safely with a cancel event when the capturing widget becomes ineligible; captured events MUST route directly to the capturing widget. | Unit or property test (capture corpus) | core-1.0 | retained item 63; [SRC-A §16.8] |
| AVUI-EVT-012 | Keyboard and pointer activation MUST converge on the same semantic command; a pointer click MUST focus its target before activation, and each physical interaction MUST produce exactly one activation. | Acceptance scenario run (AC-05); Unit or property test | core-1.0 | retained item 64; D01:EVT-015 |
| AVUI-EVT-013 | Pub/sub channels MUST be typed and lifecycle-scoped with cancellation on scope teardown, and MUST NOT be used as the routing path for focused keyboard input; the event-pattern/tag-query surface of §5.6.9 MUST compile through the shared bounded predicate core of [file 08] with shared semantics, precedence, complexity bounds, and deterministic ordering. | Specification review; Unit or property test (scope-teardown corpus; event-pattern truth tables, shared with [file 08]) | core-1.0 | retained items 72, 73; D01:EVT-022; [RAT §5]; DS:EVT-010 |

**Table 5.13 — Normative requirements: commands and keymaps**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CMD-001 | The command system MUST provide namespaced command IDs, typed argument schemas, an explicit invocation context, synchronous or asynchronous handlers, handler precedence application-global → view/scope → widget-local, cancellation with correlation/trace IDs, diagnostics, and declarative references by registered name only. | Unit or property test (command corpus); Specification review | core-1.0 | retained item 70; [SRC-A §16.7] |
| AVUI-CMD-002 | Command enablement MUST be a predicate queryable without executing the command, so menus, the command palette, and the control plane can render availability. | Unit or property test (enablement corpus) | core-1.0 | retained item 70; [SRC-A §16.7] |
| AVUI-CMD-003 | Key bindings MUST be resolved through the layered precedence of Table 5.10 (framework defaults < application < view < modal/scope < widget < user overrides), with higher layers shadowing lower layers for the same key in the same scope. | Unit or property test (keymap resolution corpus) | core-1.0 | retained item 71; [SRC-B App. B]; [SRC-A App. B.5] |
| AVUI-CMD-004 | Two bindings for the same key in the same layer and scope MUST be a configuration error naming both sources and their provenance; conflicts MUST be discoverable at validation time and through the command palette/key-help surface at runtime. | Schema validation test (lint over keymap documents); Acceptance scenario run (CLI) | core-1.0 | retained item 71; DS:API-020 |
| AVUI-CMD-007 | An `app.print_above` command MUST emit bounded lines (≤ 64 KiB per line, ≤ 1024 queued, oldest dropped with a report on overflow) above the live region, valid only inside `suspend_for` scopes; elsewhere it MUST no-op and report a structured `wrong-context` failure. | Headless golden display-list test (suspend/resume transcripts); Unit or property test (over-budget failure corpus) | core-1.0 | D-34; r/09 print lane; p/02 StdoutProxy declined; ratified from DESIGN 14 (2026-12-13) |

### 5.7 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-08-25 | Initial draft of chapter 5 per outline §5 and ratifications: backend contract, capability profile (Schema 5.1, Table 5.1), discovery, backend support matrix (Table 5.2), Windows tiering, degraded-terminal/resize/color policy; cell/Canvas/DisplayList (Schema 5.2), ten-stage frame pipeline, damage coalescing with worked walkthrough, diff semantics with wide-grapheme walkthrough, overlay/cursor contract; Unicode and text layout; layout units, container matrix (Table 5.6), integer distribution, box model, overflow, oscillation, inspection; styling model and selector surface, theme chain, degradation ladder, glyph sets; FocusManager, modal-trapping FSM, hit testing/capture, normalized event schema (Schema 5.3) and taxonomy (Table 5.9), input normalization, routing, commands, keymap precedence (Table 5.10), pub/sub boundary. | AVUI-BCK-004…013; AVUI-REN-001…014; AVUI-TXT-001…007; AVUI-LAY-001…010; AVUI-STY-001…007; AVUI-FOC-001…007; AVUI-EVT-001…013; AVUI-CMD-001…004 | drafting stage / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-08-25 | Review revision pass 1: §5.2.6 worked-example step 4 union arithmetic corrected (R4 ∪ R1 = `{60,0,18,22}` = 396 > 1.25 × 20); keymap precedence and event routing reconciled as a two-phase rule (effective binding set per Table 5.10 with context-predicate shadowing and reserved emergency bindings, then capture/target/bubble routing over the effective set only); AVUI-LAY-002 split into core mandatory containers (AVUI-LAY-002) and staged containers (AVUI-LAY-011); AVUI-FOC-003 split into core traversal (AVUI-FOC-003) and optional spatial navigation (AVUI-FOC-008); Python direct Windows/VT backend staged per C-07 (AVUI-BCK-009 scoped, AVUI-BCK-014 added, Table 5.2 qualified per language); `widget.error`, `focus.trap.empty`, `focus.trap.violation` added to Table 5.9 and `channel` removed as a phase; kitty keyboard-enhancement provenance normalized to `DS:EVT-032`; retained items 26/28 added to backend rows, item 73 moved to AVUI-EVT-013, items 74–76 bound in §5.6.6; too-small-terminal provenance corrected to D01:LAY-012/013 (app in control) and D01:LAY-014/015 (min-size messaging); "minimal transaction" reworded to bounded differential transaction; display-list `seq` clarified as the shared Application sequence domain with gaps; citation forms normalized (`[SRC-B App. C]`). | AVUI-BCK-004…014; AVUI-REN-001…014; AVUI-TXT-001…007; AVUI-LAY-001…011; AVUI-STY-001…007; AVUI-FOC-001…008; AVUI-EVT-001…013; AVUI-CMD-001…004 | independent reviewer (revision pass 1) / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass: verification-method fields normalized to the [file 00, §1.3.1] registry (41 rows: case variants capitalized; shortened forms (`unit test`, `headless golden test`, `soak run`) and unregistered phrases mapped to the least-semantics-changing registered phrases; qualifiers preserved). No normative statement, applicability, or provenance changed. | AVUI-BCK-006, AVUI-BCK-008, AVUI-BCK-010, AVUI-BCK-011, AVUI-BCK-013, AVUI-REN-002, AVUI-REN-003, AVUI-REN-007, AVUI-REN-008, AVUI-REN-011, AVUI-REN-012, AVUI-TXT-001, AVUI-TXT-003, AVUI-TXT-006, AVUI-LAY-001, AVUI-LAY-002, AVUI-LAY-006, AVUI-LAY-007, AVUI-LAY-009, AVUI-LAY-010, AVUI-LAY-011, AVUI-STY-001, AVUI-STY-002, AVUI-STY-003, AVUI-STY-004, AVUI-STY-005, AVUI-STY-007, AVUI-FOC-001, AVUI-FOC-004, AVUI-FOC-005, AVUI-FOC-007, AVUI-EVT-001, AVUI-EVT-003, AVUI-EVT-004, AVUI-EVT-005, AVUI-EVT-007, AVUI-EVT-009, AVUI-EVT-012, AVUI-EVT-013, AVUI-CMD-001, AVUI-CMD-004 | integration swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass (editorial, file 16 review finding): concrete command IDs adopted into the owning command/keymap material — `app.diagnostics_dump` (Ctrl-\, optional `sink` path argument) named alongside `app.quit` in the §5.6.6 reserved emergency bindings, and `view.next` / `view.previous` named as the commands dispatched by Ctrl-Tab / Ctrl-Shift-Tab in §5.6.2 and in the §5.6.7 command-ID examples. This aligns the owning chapter with the command reference and default keymap republished in [file 16, §17.2]. No new canonical ID allocated and no requirement row changed — the IDs bind to the existing AVUI-EVT-009, AVUI-FOC-003, and AVUI-CMD-001/002 obligations. | AVUI-EVT-009, AVUI-FOC-003, AVUI-CMD-001 (prose context only; rows unchanged) | integration swarm / orchestrator |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
| 1.0.0-draft.2 | 2026-12-13 | R1 ratification batch: ratified one DESIGN 14 row — AVUI-CMD-007, the bounded suspend-scoped `app.print_above` command, into Table 5.13; statement and applicability verbatim, verification phrase mapped to the file 00 §1.3.1 registry, provenance qualified "D-34; ratified from DESIGN 14 (2026-12-13)" per AVUI-DOC-005/011. | AVUI-CMD-007 | R1 ratification batch / orchestrator |
