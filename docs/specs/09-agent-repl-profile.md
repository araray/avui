## 10. Agent Harness and REPL Profile

**Document control:** version `1.0.0-draft.2`; status: draft; master file `09-agent-repl-profile.md` of the 17-file Markdown master set; depends on files 02 (identity, `avui://` address grammar), 03 (runtime queue, scopes, managed suspension, shutdown), 04 (overlay stack, keymap layers, normalized events), 05 (widget catalog and common contract), 06 (bounded buffers, backpressure chain, streaming primitives), 07 (named profiles, trust stances), and 08 (tag queries, selection sets); feeds files 10 (approvals and sessions as controllable objects), 13 (session snapshot persistence), and 15 (acceptance scenarios and reference agent applications).

- **Last change:** 2026-12-13 — R1 ratification batch (five DESIGN 20 rows: AGT-026/028/033/034/035); prior change 2026-08-25 — initial draft.
- **Change summary:** defined the `agent-repl` profile as a reusable widget set plus provider/command conventions selected through the profile mechanism of [file 07]; specified the transcript and composer widgets; owned the approval/permission overlay lifecycle state machine (Tables 10.5–10.6); specified the tool-call inspector, diff/patch viewer, and agent/task graph widgets; owned the cancellation chord policy (Table 10.8); owned the session persistence field table with sensitivity classification (Table 10.10) and the session snapshot profile schema (Schema 10.1); specified the streaming feed of transcript and tool-call widgets with the worked backpressure example; specified optional REPL adapters, the safe command palette, and the panic/safe-mode UI. R1 ratification batch (2026-12-13): ratified five DESIGN 20 rows — AGT-026 (speaker-attributed transcript rows) into Table 10.4; AGT-028 (participant directory) with the new §10.3.5 and its Table 10.13; AGT-033/034/035 (profile release identity, terminal-free profile probe, local release gates) with the new §10.5.5 and Table 10.14.
- **Affected canonical requirement IDs:** AVUI-AGT-002…024, AVUI-AGT-026, AVUI-AGT-028, AVUI-AGT-033…035.
- **Reviewer / approver:** drafting stage / pending Stage 4 integration review per [file 00, §1.3.2].

This chapter defines the `agent-repl` profile: the bundled specialization of AVUI for agent harnesses and interactive REPL/CLI sessions [SRC-C C-09, D-12, N-27]. The ownership boundaries are explicit. Base widget contracts belong to [file 05]; streaming primitives, bounded buffers, and the backpressure chain belong to [file 06, §7.5]; profile selection and trust stances belong to [file 07, §8.4]; tag queries and selection sets belong to [file 08]. This chapter owns the profile-level contracts layered on those mechanisms: the agent-session widgets, the approval/permission overlay as a user-facing mechanism [RAT §4], the cancellation chord policy, and the session snapshot profile fields with their sensitivity classification. Protocol-specific sessions, capability checks, and consent routing for *external* agents belong to [file 10]; persistence storage, retention, and atomic-write mechanics belong to [file 13]. The bundled profile is `staged-1.0` [RAT §2]: the generic runtime, layout, data, and widget primitives it consumes are `core-1.0`, but an implementation may ship a conformant 1.0 milestone without the profile and add it before stable 1.0. Requirement tables use the five-field row format of [file 00, §1.1.4]; this chapter continues the `AVUI-AGT-*` sequence after AVUI-AGT-001, owned by [file 01, §2.3.2].

### 10.1 Profile Definition

#### 10.1.1 A profile on the generic core

The `agent-repl` profile is a named entry in the profile capability matrix of [file 07, §8.4.1]: a closed bundle of available widgets, providers, capabilities, and defaults that a configuration selects with `application.profile: agent-repl`. It extends `dashboard`, which extends `core` [file 07, Table 8.6]. Selecting the profile changes what a document may declare and which defaults apply; it never activates a parallel framework. Every profile widget is a registered widget type satisfying the ten-element common contract of [file 05, §6.1.1] (AVUI-WID-001), paints through the bounded Painter, participates in the lifecycle and presentation-state machines, and is addressable by the `avui://` grammar of [file 02, §3.5]. Profile commands are ordinary namespaced commands of [file 04, §5.6.7]; profile data flow uses the providers, models, and bindings of [file 06]. This is the operative content of AVUI-AGT-001: the agent-harness and REPL/CLI specialization is realized as a profile of ordinary widgets, providers, and commands, and no separate agent framework exists [SRC-C C-09, D-12].

Table 10.1 maps each profile role to its realization. The mapping rule is normative in both directions: profile widgets are built from catalog widgets wherever the catalog suffices, and every profile widget is registered under a stable type name ([file 05, §6.1.1] item 10; retained item 112) so that declarative documents, the inspector, and the conformance suite refer to it identically in both language realizations.

**Table 10.1 — Profile widget-role matrix**

| Profile role | Registered type name | Realized from (base widgets of [file 05]) | Contract section | Role-specific obligations |
|---|---|---|---|---|
| Session transcript | `agent-transcript` | `text-view` (virtualized, `FOLLOWING` state) over a bounded append-only stream model | §10.2.1 | Role spans, streaming chunks, collapsible blocks, status markers, semantic roles, speaker attribution (AGT-026) |
| Prompt composer | `agent-composer` | `text-area` (multiline editing) plus history ring and template store | §10.2.2 | Paste sanitization, submit/cancel chords, draft persistence, completion/highlight hooks |
| Approval overlay | `agent-approval` | `dialog` hosted on the overlay stack of [file 04, §5.2.8] with modal focus trapping of [file 04, §5.6.2] | §10.3.1 | Lifecycle FSM (Tables 10.5–10.6), capability/argument/diff presentation, risk labels, timeout policy |
| Tool-call inspector | `agent-tool-inspector` | `table` or `tree-view` with detail pane (`text-view`) | §10.3.2 | Status, duration, redacted arguments/results, trace-ID correlation, cancel/retry commands |
| Diff/patch viewer | `agent-diff-view` | Paired `text-view` instances (side-by-side) or single `text-view` (inline) | §10.3.3 | Hunk navigation, apply/reject commands routed through the approval overlay, large-diff virtualization |
| Agent/task graph | `agent-graph` | `tree-view` with per-node status markers and detail pane | §10.3.4 | Node states, dependency edges, cancel/retry, focus/detail navigation |
| Session status line | (composed) | `status-bar` / notifications of [file 05, §6.3.3] | §10.2.1, §10.5.1 | Follow/pause state, dropped-record and sequence-gap counters, active model/provider, pending-approval count |
| Operations palette | (composed) | `command-palette` (Select/Menu/CommandPalette of [file 05, §6.3.1]) | §10.5.3 | Command/provider search by ID, name, provenance, and declared capability; widget search by tag, ID, and name; enablement display, argument entry, capability warnings |
| Participant directory | (composed, not a registered type) | `list-view` roster pane + `text-view` detail pane | §10.3.5 | Bounded host-fed directory, `unavailable` presentation for unsupplied fields, authorized private detail, drop-oldest overflow |

Provider and command conventions complete the profile. Agent back ends are consumed as providers: a model or agent runtime that emits partial completions connects through the token stream adapter of [file 06, §7.5.3]; tool executions are command providers of [file 06, §7.3] in argv form; every command reachable from the profile declares its capability requirements so the approval overlay of §10.3.1 can present them. Nothing in the profile bypasses the single-writer invariant of [file 03, §4.2], the trust stances of [file 07, §8.4.2], or the security baselines of [file 14]: an agent harness that executes tool calls is an executable artifact in the sense of [SRC-C C-12], and unknown declarative files run restricted or inspect-only regardless of the profile they request (D-20).

**Table 10.2 — Normative requirements: profile definition**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-AGT-002 | The `agent-repl` profile MUST be selectable exclusively through the profile mechanism of [file 07, §8.4] (`application.profile` or `--profile`), MUST extend `dashboard` per the profile capability matrix, and MUST gate schema validation and runtime authority identically to every other named profile. | Profile conformance test; Schema validation test | staged-1.0 | [SRC-C N-27, D-12]; [RAT §2] |
| AVUI-AGT-003 | Every profile widget of Table 10.1 MUST be registered under its stable type name, MUST satisfy the common widget contract of [file 05, §6.1.1] (AVUI-WID-001), and MUST be realized from the listed base widgets or their documented composition; profile-specific rendering paths outside the bounded Painter MUST NOT exist. | Profile conformance test; Headless golden display-list test | staged-1.0 | [SRC-C C-09, D-12]; retained items 79, 112 |

### 10.2 Transcript and Composer Widgets

#### 10.2.1 The session transcript (`agent-transcript`)

The transcript is the center of the profile: a virtualized, append-only record of one agent session [SRC-C N-08]. Its content model is a sequence of *blocks*. Each block carries a role span from the closed set `user`, `assistant`, `system`, `tool` — `tool` blocks are further qualified by tool name and call identifier so the inspector of §10.3.2 can cross-reference them — plus a monotonic block identifier, a wall-clock timestamp for display, a status marker from Table 10.3, and a collapsed/expanded flag. Streaming text arrives as chunks appended to the currently open `assistant` or `tool` block through the token adapter of [file 06, §7.5.3]; a block with status `STREAMING` is repainted from its buffered content, never by writing directly to the canvas, so the single-writer invariant holds and the transcript remains a deterministic function of its model.

**Table 10.3 — Transcript block status markers**

| Status | Meaning | Presentation rule |
|---|---|---|
| `PENDING` | Block recorded; no content yet (queued user turn, announced tool call). | Dimmed placeholder with spinner suppressed under reduced motion ([file 04, §5.3.5]). |
| `STREAMING` | Chunks are actively appending. | Streaming indicator distinct from color alone; content repaints at frame cadence. |
| `COMPLETE` | Block finished normally. | Default presentation; timestamp rendered per locale policy. |
| `FAILED` | Producer reported an error (provider `FAILED`, tool error, transport loss). | Error marker plus accessible digest; block retained. |
| `CANCELLED` | Terminated by the §10.4.1 cancellation policy or by the producer. | Cancellation marker; partial content retained and marked. |
| `INTERRUPTED-GAP` | Synthetic marker inserted on a detected sequence gap. | "messages lost here" marker carrying the missing sequence range ([file 06, §7.5.3]). |

Viewport behavior inherits the `text-view` follow contract of [file 05, §6.2.4] and the scroll-anchoring rule of [file 06, §7.5.1]: follow mode pins the viewport to the newest block, any user scroll-up pauses follow, and an explicit follow command or scroll-to-bottom resumes it; anchoring is by block identity, so eviction under retention never moves content under the user's selection. Retention is the bounded buffer of [file 06, §7.5.1] applied at block granularity (default capacity 10 000 blocks, `drop-oldest` eviction, cumulative dropped counter surfaced in the session status line). Selection and copy operate in the grapheme index domain of [file 02, §3.2.3] and produce plain text with role labels; ANSI-in-data policy of [file 04, §5.3.4] applies unchanged — strip by default, OSC always stripped, opt-in SGR parsing only where the block source is designated. Search is the `text-view` incremental search over rendered block text with match counts exposed as text; collapsible blocks (long tool outputs, reasoning traces, system scaffolding) collapse to a one-line summary with the byte/line count preserved; timestamps toggle between absolute and relative display without mutating the model. Accessibility roles follow [file 05]: the transcript exposes the `log` role, each block exposes its role span as a semantic label, and status markers are non-color-distinguishable so the monochrome and screen-reader paths of [file 14, §15.3.1] carry the same information.

#### 10.2.2 The prompt composer (`agent-composer`)

The composer is a multiline editor for operator input [SRC-C N-09], built on `text-area`, whose editing contract satisfies the grapheme-safe editing guarantees of [file 05, §6.2.3–6.2.4]. Editing features: soft wrapping, cursor movement and selection in the grapheme domain, an undo stack bounded by configuration, and a bounded history ring (default 500 entries) navigable with the configured history chords; history recall never submits. Completion and syntax-highlight hooks are registered providers and transforms, not arbitrary code: completion candidates come from a completion adapter (§10.5.2) through an async, cancellable, bounded request; highlight rules are the ordered `highlight` rules of `text-view` applied read-only. Prompt templates are named, parameterized text assets supplied by configuration packages ([file 07, §8.3.3]) and expanded into the composer as editable text; templates reference no serialized callables (retained item 115).

Paste is the highest-risk input path and is specified explicitly. When the backend reports bracketed paste ([file 04, §5.1.2] capability profile), pasted text is inserted atomically, marked as a paste region, and never auto-submits: the submit chord must be pressed separately after a paste. Two bounds apply in sequence and are owned by different chapters. The transport cap of [file 04, §5.6.5] applies first and generically: a bracketed-paste payload is bounded (default 1 MiB) with excess truncated and flagged. The composer then applies its own stricter sanitization policy, owned by this chapter, to all pasted content — bracketed or not: control characters other than newline and tab are stripped; the accepted size is bounded by configuration (default 256 KiB); and an oversized paste is rejected outright and counted, not truncated, so the operator never unknowingly submits a silently clipped prompt. Terminal escape sequences can never reach the output path through the composer. The external-editor command opens the current draft in the operator's configured editor through the managed suspension of [file 03, §4.1.6]: the terminal is released and resumed with full frame repair, and the edited file is re-read through the same paste sanitization. Submit and cancel chords are profile defaults, configurable through the keymap layers of [file 04, §5.6.8]: `Enter` submits, the configured newline chord (default `Ctrl+J`) inserts a literal newline, and `Esc` cancels a pending submission or clears the draft; the interaction between `Ctrl+C` in the composer and the global cancellation policy is defined in §10.4.1. A non-empty draft survives focus changes and view switches through the opt-in draft persistence field of §10.4.2, so an interrupted operator never silently loses composed input.

**Table 10.4 — Normative requirements: transcript and composer**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-AGT-004 | The transcript MUST present an append-only block sequence with role spans from the closed set `user`/`assistant`/`system`/`tool`, virtualized rendering over the bounded buffer of [file 06, §7.5.1], follow/pause/resume per the `text-view` contract, grapheme-domain selection and copy, incremental search with match counts, collapsible blocks, toggleable timestamps, the status markers of Table 10.3, and semantic accessibility roles with non-color status distinction. | Headless golden display-list test (block corpus per status); Profile conformance test | staged-1.0 | [SRC-C N-08]; retained item 84 |
| AVUI-AGT-005 | Streaming chunks MUST append to the open block exclusively through the token stream adapter and bounded buffer of [file 06, §7.5], and detected sequence gaps MUST surface as `INTERRUPTED-GAP` marker blocks; direct canvas writes from stream callbacks MUST NOT occur. | Unit or property test (gap corpus under virtual time); Soak, fuzz, or failure-injection run | staged-1.0 | [SRC-C N-08, N-16]; [file 06, §7.5.3] |
| AVUI-AGT-006 | The composer MUST provide grapheme-safe multiline editing, a bounded history ring (default 500), bounded undo, completion and highlight hooks realized only as registered providers/transforms, and named prompt templates expanded as editable text without serialized callables. | Unit or property test; Profile conformance test | staged-1.0 | [SRC-C N-09]; retained items 85, 115 |
| AVUI-AGT-007 | Pasted content MUST pass the composer sanitization of §10.2.2 — control characters stripped except newline/tab, size bounded at a configurable default of 256 KiB with oversized pastes rejected and counted — applied after, and strictly tighter than, the generic bracketed-paste transport cap of [file 04, §5.6.5] (1 MiB, truncate and flag); bracketed paste MUST insert atomically as a marked region; and no paste path MUST trigger submission — submission MUST require the explicit submit chord. | Pseudo-terminal test with a VT parser (bracketed-paste corpus); Unit or property test | staged-1.0 | [SRC-C N-09]; retained item 68 |
| AVUI-AGT-008 | The external-editor command MUST route through the managed suspension of [file 03, §4.1.6] with full frame repair on resume, and re-read content MUST pass the §10.2.2 paste sanitization before insertion. | Acceptance scenario run (suspend/edit/resume); Pseudo-terminal test with a VT parser | staged-1.0 | [SRC-C N-09]; retained item 7 |
| AVUI-AGT-026 | The transcript model MUST accept optional, frozen speaker metadata on a block — stable `speaker_id` (1…256 bytes), `label` (1…128 bytes), a display-only `kind`, and an optional membership `generation` — sanitized as inert content at construction, with the transport role set (`user`/`assistant`/`system`/`tool`) unchanged and unattributed blocks rendered byte-identically to today; the rendered header MUST show the speaker label with a non-color kind marker, MUST disambiguate duplicate visible labels with a deterministic short-ID suffix, and MUST NOT feed kind or label into any authorization path. | Headless golden display-list test; Conformance parity suite (shared corpus); Pseudo-terminal test with a VT parser | staged-1.0 | D-34; NEXT `wairu-participant-controls.md` §Transcript and composer; orchestrator assignment; ratified from DESIGN 20 (2026-12-13) |

### 10.3 Approval, Inspection, and Review Widgets

#### 10.3.1 The approval overlay (`agent-approval`) and its lifecycle

The approval/permission overlay is the profile's consent mechanism [SRC-C N-10] and the user-facing half of the capability policy engine owned by [file 14, §15.2.3]; [file 10] routes external-agent operations through this same overlay rather than maintaining a parallel consent path [RAT §4]. An approval request arises whenever a command or provider declares a capability that is not already granted: tool execution, command execution, file write, network access, or secret use. Every request is an addressable control object (`avui://app/{app}/approval/{approval}`, [file 02, Table 3.9]) whose lifecycle is the state machine below; the decided record remains immutable and addressable until audit retention evicts it ([file 13]).

**Table 10.5 — Approval overlay lifecycle states**

| State | Meaning | Entry artifacts |
|---|---|---|
| `REQUESTED` | Request created and queued; overlay not yet presented (another approval may be modal, or the view may be backgrounded). | Request record: capability, arguments, origin identity (local command, session, or external-agent client), risk label, diff/preview payload reference, timeout policy, trace ID. |
| `PRESENTED` | Overlay is on the overlay stack with modal focus trapping; awaiting operator decision. | Fully rendered request; focus on the default action; countdown visible when a timeout applies. |
| `DECIDED` | Operator or policy produced a decision: `allow-once`, `deny`, or one of the remember outcomes below. | Immutable decision record with scope, timestamp, and trace ID. |
| `TIMED_OUT` | The request's timeout expired with no decision; the configured default was applied. | Decision record annotated `via: timeout-default`. |
| `WITHDRAWN` | The requester cancelled the request before decision (the agent turn ended, the command was interrupted). | Decision record annotated `via: withdrawn`; no grant issued. |

**Table 10.6 — Approval overlay transitions**

| Transition | Trigger | Guard | Emitted event / diagnostics | Cleanup obligations |
|---|---|---|---|---|
| — → `REQUESTED` | Command/provider capability check fails and policy requires consent ([file 14, §15.2.3]) | Request schema validated; requester scope alive | `approval.requested` with request address and trace ID | Request registered in the bounded pending-approval set. |
| `REQUESTED → PRESENTED` | Overlay becomes topmost eligible modal (queue drains or view activates) | No higher-priority modal active per [file 04, §5.2.8] | `approval.presented` | Focus trap installed; prior focus recorded for restore. |
| `REQUESTED → DECIDED` | Policy auto-decision (existing remembered grant applies; inspect-only stance denies) | Matching remembered grant at compatible scope | `approval.decided` with `via: policy` | As for an operator decision. |
| `PRESENTED → DECIDED` | Operator chooses allow/deny, optionally with remember scope | none | `approval.decided` with outcome, scope, `via: operator` | Focus restored; grant persisted per §10.4.2 when remembered; command proceeds or receives denial. |
| `REQUESTED`/`PRESENTED → TIMED_OUT` | Monotonic timeout expires | Timeout policy declared on the request | `approval.timed_out`; default decision applied and recorded | Default MUST be deny unless the trusted profile explicitly configures otherwise (see below). |
| `REQUESTED`/`PRESENTED → WITHDRAWN` | Requester scope cancelled or revokes the request | Request not yet decided | `approval.withdrawn` | Overlay dismissed; focus restored; no grant issued; requester notified of non-decision. |

`DECIDED`, `TIMED_OUT`, and `WITHDRAWN` are terminal for the request; a denied or timed-out operation that the agent still needs must be re-requested as a new request object.

Presentation content is normative because consent without information is not consent. The overlay shows: the requested capability using the vocabulary of [file 14] (`filesystem.write`, `process.execute`, `network.http`, `secrets.read`, and so on); the arguments, with sensitive values redacted by the N-38 redaction type and reveal available only in a trusted prompt; a diff or preview for mutating operations (file writes render through the §10.3.3 diff viewer; command executions render the exact argv); the origin identity — local profile command, named session, or an external MCP/AHP client with its negotiated identity from [file 10]; and a risk label from the closed set `low`, `moderate`, `high` assigned by the capability policy. Risk labels and protocol annotations supplied by an agent are presentation hints only and never lower the effective policy; authorization derives solely from the capability policy engine [SRC-C D-33, N-57]. Remember-choice scopes are `once`, `session`, `scoped` (same capability plus matching argument pattern), and `remembered` (persisted per §10.4.2); the `remembered` scope is offered only under profiles whose trust stance permits persisted grants, and remembered grants are revocable from the introspection surfaces. Timeout policy is declared per request class by configuration: every request carries a bounded timeout (default 60 s), the countdown is visible while `PRESENTED`, and the timeout default is deny unless an explicit trusted-profile configuration selects otherwise — an allow-on-timeout default in a restricted or inspect-only stance is a validation error. The overlay is keyboard-complete: the semantic commands `approval.allow`, `approval.deny`, `approval.cycle_scope`, and `approval.toggle_details` cover allow (with an optional `scope` argument drawn from the remember-scope set `once`/`session`/`scoped`/`remembered`), deny, remember-scope cycling, and detail expansion including diff navigation; all four are bound to overlay chords and are enabled exactly while the overlay is `PRESENTED`, with the `remembered` scope offered only where the trust stance permits; `Esc` dispatches `approval.deny` and never `approval.allow`; and the pointer path converges to the same semantic commands per [file 04, §5.6.3].

#### 10.3.2 The tool-call inspector (`agent-tool-inspector`)

The inspector is a table (flat) or tree (grouped by agent turn) of tool calls in the session [SRC-C N-11]. Each row carries: tool name and registered command address; arguments with N-38 redaction applied before display; status from the provider lifecycle of [file 06, §7.1.2] mapped onto `running`, `succeeded`, `failed`, `cancelled`; duration from monotonic timestamps; bounded stdout/stderr/result previews (full content opens in a detail `text-view` with its own bounded buffer); the error digest for failures; and the trace ID that correlates the row with transcript `tool` blocks (§10.2.1) and with audit records ([file 10, §11.7.3], [file 13]). Row actions are ordinary commands: `tool.cancel` issues scope cancellation per [file 03, §4.4.2], and `tool.retry` re-invokes through the capability check — a retry of a capability-gated call that lacks a grant opens the approval overlay like any first attempt. The inspector is a data widget and therefore renders the presentation-state matrix of [file 05, §6.1.2]: an empty session shows the empty state, a disconnected agent provider shows `unavailable`, and redacted fields are marked rather than blank so operators can distinguish "no value" from "withheld value".

#### 10.3.3 The diff/patch viewer (`agent-diff-view`)

The diff viewer presents proposed or recorded file changes [SRC-C N-12] in two modes: side-by-side (paired `text-view` panes with synchronized scrolling and aligned change rows) and inline (single `text-view` with added/removed/context line classes). Highlighting is syntax-agnostic by contract: line-class and intra-line change spans are computed from the diff itself, so no grammar packages are required and rendering is identical in both language realizations. Hunk navigation (`next`/`previous` hunk, count display `hunk 3/12`) operates on the hunk index, not on line numbers, so folded context does not break position reporting. Large diffs virtualize: hunks outside the viewport are not materialized as rows, and the viewer declares its own bounded memory independent of diff size. The `apply` and `reject` actions are commands routed through the approval overlay of §10.3.1: `apply` on a capability-gated write presents the same diff inside the overlay as its preview payload, so the operator reviews one rendering, not two divergent ones. The viewer is read-only with respect to filesystem content; it never writes except through the approved command path.

#### 10.3.4 The agent/task graph (`agent-graph`)

The graph widget renders the session's agents, subagents, and tasks as a tree or DAG [SRC-C N-13] built on `tree-view`: nodes are tasks with a state from the closed set `pending`, `running`, `waiting-approval`, `succeeded`, `failed`, `cancelled`; edges express dependency and delegation; and each node carries a log link (opening the detail pane or filtering the transcript to the node's blocks), duration, and origin. Node actions are the commands `task.cancel` and `task.retry`, which propagate through the scope/cancellation matrix of [file 03, Table 4.8] and the capability policy respectively; a node in `waiting-approval` exposes a chord that raises the corresponding approval overlay directly. Focus/detail navigation follows the traversal rules of [file 04, §5.6.2]: the graph is one focusable widget, node selection moves within it, and `Enter` moves focus to the detail pane, with `Esc` returning. Because the graph is a tree of models, it composes with the tag and selection machinery of [file 08]: nodes carry tags such as `agent:planner`, and a frozen selection set of failed tasks can drive a batch retry through the group operations API with per-target capability checks.

**Table 10.7 — Normative requirements: approval, inspection, and review widgets**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-AGT-009 | Approval requests MUST be addressable control objects per [file 02, Table 3.9] whose lifecycle is exactly the state machine of Tables 10.5–10.6; transitions outside Table 10.6 MUST be rejected and diagnosed, and every transition MUST emit its declared event with the request trace ID. | Unit or property test (lifecycle corpus); Headless golden display-list test | staged-1.0 | [SRC-C N-10]; [RAT §4] |
| AVUI-AGT-010 | The presented overlay MUST show capability, redacted arguments, diff/preview for mutating operations, origin identity, and a risk label from the closed set `low`/`moderate`/`high`; agent-supplied annotations MUST be treated as presentation hints only and MUST NOT alter the effective policy. | Headless golden display-list test; Threat-model or risk analysis | staged-1.0 | [SRC-C N-10, N-57, D-33] |
| AVUI-AGT-011 | The overlay MUST be keyboard-complete (allow, deny, remember-scope cycling, detail expansion, diff navigation, `Esc` denies); pointer and keyboard activation MUST converge to the same semantic commands. | Acceptance scenario run (keyboard-only approval flow); Headless golden display-list test | staged-1.0 | [SRC-C N-10]; retained item 147 |
| AVUI-AGT-012 | Every approval request MUST carry a bounded timeout (default 60 s) with a visible countdown; the timeout default MUST be deny unless a trusted-profile configuration explicitly selects otherwise; selecting an allow-on-timeout default under a restricted or inspect-only stance MUST be a validation error; remembered grants MUST be offered only where the trust stance permits and MUST be revocable. | Schema validation test; Unit or property test (timeout corpus under virtual time) | staged-1.0 | [SRC-C N-10]; [SRC-C C-12, D-20] |
| AVUI-AGT-013 | The tool-call inspector MUST present per-call command address, redacted arguments, status, monotonic duration, bounded stdout/stderr/result previews, error digest, and trace ID correlating to transcript blocks and audit records; cancel and retry MUST be ordinary commands with capability checks, and redacted fields MUST be marked distinctly from empty fields. | Headless golden display-list test; Profile conformance test | staged-1.0 | [SRC-C N-11]; N-38 |
| AVUI-AGT-014 | The diff viewer MUST provide side-by-side and inline modes with syntax-agnostic highlighting, hunk-index navigation, virtualized rendering bounded independently of diff size, and apply/reject commands routed through the approval overlay; the viewer MUST NOT write content except through an approved command. | Headless golden display-list test (large-diff corpus); Performance gate | staged-1.0 | [SRC-C N-12] |
| AVUI-AGT-015 | The agent/task graph MUST render nodes with the closed state set `pending`/`running`/`waiting-approval`/`succeeded`/`failed`/`cancelled`, dependency edges, log links, and cancel/retry commands, and MUST interoperate with the tag/selection machinery of [file 08] for batch operations with per-target capability checks. | Profile conformance test; Acceptance scenario run | staged-1.0 | [SRC-C N-13]; [file 08, §9.5] |

#### 10.3.5 The participant directory (`agent-participants`)

The participant directory presents the session's human and agent participants as a bounded, host-fed roster. It composes existing primitives only — a roster pane over `list-view` and a detail pane over the text-view detail pattern of §10.3.2 — and introduces no new registered widget type, unlike the registered profile widgets of Table 10.1. The host supplies frozen directory entries with byte-bounded fields and an explicit capacity (1…1,024) with visible drop-oldest overflow accounting; measurements the host did not supply render through the existing `unavailable` presentation state, and private detail appears only when an authorized projection supplies it. Participant status, pending jobs, delegated choices, and owner approvals reuse the graph/approval status vocabulary of §10.3.1 and §10.3.4, keeping the participant surface visually coherent with the rest of the profile. (Ratified from DESIGN 20, D-34, 2026-12-13.)

**Table 10.13 — Normative requirements: participant directory**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-AGT-028 | A bounded, host-fed participant directory (frozen entries, byte-bounded fields, explicit capacity 1…1,024 with visible drop-oldest overflow counters) MUST back a roster pane composed from the existing `ListView` and a detail pane over the existing TextView-detail pattern — no new registered widget type; every host-unsupplied measurement MUST render through the existing `unavailable` presentation state, private detail MUST appear only from an authorized projection, and participant status, pending jobs, delegated choices, and owner approvals MUST remain visually distinct through the existing graph/approval status vocabulary. | Headless golden display-list test; Conformance parity suite (shared corpus); Pseudo-terminal test with a VT parser | staged-1.0 | D-34; NEXT §Participant and job detail; ledger item "participant list" (coordination-views:17); ratified from DESIGN 20 (2026-12-13) |

### 10.4 Cancellation and Session Semantics

#### 10.4.1 The cancellation chord policy

Agent sessions concentrate several meanings on a small chord set, so the profile separates them explicitly [SRC-C N-14]. Five distinct intents exist: interrupt the current agent turn, cancel a foreground command, copy a selection, quit the application, and force-quit when the runtime is unresponsive. Collapsing these onto one key with context-dependent meaning is how terminals lose work; the profile therefore assigns each intent its own default and makes the whole policy configurable through the keymap layers of [file 04, §5.6.8]. Table 10.8 fixes the ratified defaults [RAT §6].

**Table 10.8 — Cancellation chord policy (defaults; all rows configurable)**

| Chord (default) | Context precedence | First press | Second press within 1 s | After confirmation | Never does |
|---|---|---|---|---|---|
| `Ctrl+C` with an active selection in the transcript or composer | Selection copy wins | Copy selection to clipboard (where the capability exists) and clear selection | — | — | Interrupt; text with a selection is never discarded by a copy chord |
| `Ctrl+C` with no selection, agent turn or foreground command running | Foreground interrupt | Interrupt: cancel the current agent turn's scope and/or the foreground command's process group per [file 06, §7.3.2]; transcript block marked `CANCELLED` | Open the force-quit confirmation dialog ([file 05] `dialog`) | Force-quit: orderly shutdown per [file 03, §4.3.3] with the grace sequence, then hard teardown | Kill the process tree without confirmation; leave the terminal unrestored |
| `Ctrl+C`, idle | No-op with status hint | Status line shows "nothing to interrupt; press again within 1 s to force-quit" | Open the force-quit confirmation dialog | As above | Exit immediately |
| `Esc` | Innermost dismissible surface first | Close/cancel the topmost dismissible surface: composer submission, palette, inspector detail, overlay (deny) | — | — | Deny an approval without recording the decision; close a non-dismissible dialog |
| `Ctrl+Q` | Application scope | Request orderly quit through the standard shutdown sequence; if a session has unsaved opt-in state, prompt once | — | — | Skip the shutdown sequence or bypass persistence prompts |
| `Ctrl+\` (POSIX terminals delivering SIGQUIT) | Last resort | Same force-quit confirmation as double `Ctrl+C` | — | Hard teardown if the confirmation itself is unreachable | Corrupt rendering (see below) |

Two invariants bind the policy. First, the interrupt path is scope cancellation, not signal folklore: the first `Ctrl+C` cancels the runtime scope owning the agent turn or foreground command ([file 03, §4.4.2]), which terminates process groups with the grace sequence of [file 06, §7.3.2] on both POSIX and Windows and marks the transcript block `CANCELLED`. Second, rendering integrity survives every path: a terminal-delivered `SIGINT` (or the Windows console control event) is translated by the backend into an input event on the runtime queue — signal handlers set flags and post events only, per [file 04, §5.6.5] and the safe-signal rules of [file 14, §15.1.3] — so no interrupt lands mid-frame, the frame pipeline always commits a complete transaction, and terminal restoration on the quit paths follows the highest-priority restoration obligation of [file 14, §15.1.3]. The one-second window is measured on the monotonic clock ([file 03, §4.4.4]), so wall-clock adjustments cannot extend or erase it.

**Table 10.9 — Normative requirements: cancellation chord policy**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-AGT-016 | The profile MUST implement the chord policy of Table 10.8: the first `Ctrl+C` (no active selection) MUST interrupt the current agent turn or foreground command via scope cancellation, a second press within one monotonic second MUST open a force-quit confirmation, and `Ctrl+C` with an active selection MUST copy and MUST NOT interrupt. | Acceptance scenario run (chord corpus); Pseudo-terminal test with a VT parser | staged-1.0 | [SRC-C N-14]; [RAT §6] |
| AVUI-AGT-017 | Every chord of Table 10.8 MUST be rebindable through the keymap layers of [file 04, §5.6.8] with conflict diagnostics; terminal-delivered `SIGINT`/console control events MUST be translated to runtime-queue input events (signal handlers MUST NOT perform rendering or teardown work), and no cancellation path MUST leave the terminal unrestored or the frame pipeline mid-transaction. | Soak, fuzz, or failure-injection run (signal storm during paint); Pseudo-terminal test with a VT parser | staged-1.0 | [SRC-C N-14]; [RAT §6]; retained item 145 |

#### 10.4.2 Session persistence: fields, sensitivity, and the snapshot profile schema

Session persistence gives operators resumable agent sessions without making the profile a surveillance surface [SRC-C N-15, D-19]. Storage mechanics — `avui.snapshot/v1` envelope, platform-appropriate locations, atomic writes, file modes 0600/0700, retention — are owned by [file 13, §14.1]; this chapter owns the profile's field set and its sensitivity classification. Table 10.10 is the normative field table. The sensitivity column uses four classes: `public` (no confidentiality concern), `internal` (operational state with low sensitivity), `sensitive` (may contain user- or agent-supplied confidential content; redaction filters apply), and `secret` (credentials and tokens; never persisted in any form).

**Table 10.10 — Session persistence fields and sensitivity**

| Field | Content | Persistence default | Sensitivity | Restore behavior and notes |
|---|---|---|---|---|
| `session.id` | Resumable session identifier, stable across restarts | Persisted | internal | Resume key; regenerated on explicit `session.new`. |
| `session.created_ms` / `session.last_active_ms` | Wall-clock timestamps | Persisted | public | Display and retention accounting only. |
| `transcript.meta` | Block count, role histogram, per-block IDs/timestamps/status markers | Persisted | internal | Enough to render the session list and integrity summary without content. |
| `transcript.content` | Full block text of §10.2.1 | **Opt-in** (off by default) | sensitive | Persisted only when explicitly enabled; secret-pattern redaction filters run before write; resuming without content restores metadata and marks content unavailable. |
| `composer.history` | Prompt history ring | Persisted (disable switch provided) | sensitive | Entries matching configured secret patterns are excluded before write; the ring bound (default 500) applies on disk. |
| `composer.draft` | Unsubmitted composer text | Opt-in | sensitive | Restored into the composer marked as a restored draft. |
| `approvals.policy` | Remembered grants: capability, scope, argument pattern, expiry | Persisted | sensitive | Loaded before any command runs; revocable entries are dropped; an entry whose trust stance is no longer satisfied is ignored with a diagnostic. |
| `layout.state` | View/window layout, split ratios, active view | Persisted | internal | Restored after widget-tree construction; stale widget IDs follow the unknown-stale-ID policy of [file 13]. |
| `model.settings` | Active model/provider selection and non-secret parameters | Persisted | internal | Validated against the current configuration; unknown providers fall back to defaults with a diagnostic. |
| `scroll.anchor` / follow flag | Transcript viewport anchor | Persisted | internal | Restored by block identity; missing anchor clamps to newest. |
| `secrets.*` | API keys, tokens, credentials | **Never persisted** | secret | Excluded by construction: secret values exist only as N-38 redacted wrapper references to the configured secret provider ([file 07, §8.3.2]; [file 14]); persistence of a secret value is a defect of the highest severity class. |

The declarative source for `model.settings` is
`settings.agent_model`. Its required `provider` is a closed
`provider:<name>` reference resolved against the document's declared
providers, and its optional `parameters` object (at most 128 top-level
members) defines the current non-secret parameter defaults and the allowed
parameter names/types for runtime selection. A session may select any provider
still declared by the current configuration. Persisted parameter overrides are
type-checked against that current default map and missing top-level values are
filled from it. A removed provider, unknown parameter, or incompatible value
rejects the persisted model field as a unit, restores the current
`settings.agent_model` default, and emits a diagnostic before the first frame.
When `settings.agent_model` is absent, the neutral state is
`{"provider": null, "parameters": {}}`.

**Schema 10.1 — Session snapshot profile (`avui.session/v1`; carried as an application section inside the `avui.snapshot/v1` envelope of [file 13])**

```json
{
  "$schema": "avui.snapshot/v1",
  "snapshot_id": "snap_01JZK4…",
  "app": "agent-console",
  "created_ms": 1787702400123,
  "app_version": "1.5.0",
  "sections": {
    "agent-session": {
      "schema": "avui.session/v1",
      "version": 3,
      "fields": {
        "session": {
          "id": "sess_01JZK2…",
          "created_ms": 1787616000000,
          "last_active_ms": 1787702400100
        },
        "transcript": {
          "persist_content": false,
          "meta": {
            "block_count": 2,
            "roles": {"user": 1, "assistant": 1, "system": 0, "tool": 0},
            "dropped_blocks": 0, "dropped_bytes": 0,
            "truncated_blocks": 0, "sequence_gaps": 0,
            "missing_sequences": 0,
            "blocks": [
              {"id": 187, "role": "user", "timestamp_ms": 1787702399000,
               "status": "COMPLETE", "collapsed": false, "truncated": false,
               "tool_name": "", "call_id": "", "trace_id": "",
               "error_digest": "", "gap_from": null, "gap_to": null,
               "content_available": false},
              {"id": 188, "role": "assistant", "timestamp_ms": 1787702400000,
               "status": "COMPLETE", "collapsed": false, "truncated": false,
               "tool_name": "", "call_id": "", "trace_id": "",
               "error_digest": "", "gap_from": null, "gap_to": null,
               "content_available": false}
            ]
          }
        },
        "composer": {"history": ["…redaction-filtered entries…"], "draft": null},
        "approvals": {"remembered": [
          {"id": "policy_save_output", "capability": "fs.write",
           "scope": "scoped", "operation": "command.invoke",
           "target_pattern": "avui://app/agent-console/command/save-output",
           "argument_pattern": {"path_prefix": "/srv/out"},
           "created_ms": 1787702400000, "expires_ms": 1787788800000,
           "required_trust": "trusted"}
        ]},
        "layout": {"active_view": "main", "splits": [{"id": "main-split", "weights": [7, 3]}]},
        "model": {"provider": "provider:agent_primary", "parameters": {"temperature": 0.2}},
        "viewport": {"anchor_block": 187, "following": true}
      }
    }
  },
  "integrity": {
    "algorithm": "sha256",
    "digest": "sha256:b202bfba536847c7a8ae687ce8d6277a9a79e308fc67ea1dcb4850130c085a87"
  }
}
```

Three rules govern the profile. First, opt-in means opt-in: `transcript.persist_content` defaults to `false`, the key and its default are visible in the normalized configuration of [file 07, §8.5.2], and enabling it is recorded in the operator audit log of [file 13, §14.4.4]. Second, redaction precedes persistence: every `sensitive` field passes the configured secret-pattern filters before write, filtered entries are excluded rather than stored masked-with-recoverable-content, and `secret` values never reach the serializer at all because they exist only as references (N-38; AVUI-DAT-040). Third, resume is honest about gaps: resuming a session by ID restores exactly what the snapshot holds, marks missing content (opted-out transcript, expired approvals) distinctly, and never fabricates history.

**Table 10.11 — Normative requirements: session persistence**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-AGT-018 | Session persistence MUST implement exactly the field set and sensitivity classes of Table 10.10 inside the `avui.snapshot/v1` envelope per Schema 10.1; transcript content persistence MUST default to off and MUST be opt-in, and the opt-in action MUST be audit-logged. | Schema validation test; Acceptance scenario run (snapshot save/restore) | staged-1.0 | [SRC-C N-15, D-19]; retained item 120 |
| AVUI-AGT-019 | Fields classified `sensitive` MUST pass configured secret-pattern redaction before write; fields classified `secret` MUST NOT be persisted in any form and MUST exist only as N-38 secret-provider references; a secret value reaching the serializer MUST be treated as a highest-severity defect. | Soak, fuzz, or failure-injection run (secret-injection corpus); Schema validation test | staged-1.0 | [SRC-C N-15]; N-38; [SRC-B §14] |
| AVUI-AGT-020 | Resuming by session ID MUST restore exactly the persisted fields, MUST validate remembered approvals against the current trust stance (ignoring stale grants with a diagnostic), MUST mark absent opt-in content distinctly, and MUST NOT fabricate transcript history. | Acceptance scenario run (resume matrix); Unit or property test | staged-1.0 | [SRC-C N-15]; [file 13, §14.1] |

### 10.5 Streaming, Adapters, and Operations

#### 10.5.1 Feeding transcript and tool-call widgets from the streaming primitives

The profile owns no streaming machinery of its own: token, line, and event adapters, bounded buffers, coalescing keys, sequence-gap detection, and render-friendly batching are the primitives of [file 06, §7.5] (AVUI-DAT-025…029), and the profile's obligation is to wire them so that an agent back end cannot stall, flood, or corrupt the session surface. The normative wiring is: the agent provider emits envelope-wrapped chunks ([file 06, Schema 7.1]) with a strictly monotonic per-stream sequence; a token adapter batches chunks to the frame cadence; the transcript model appends to the open block through its bounded buffer; tool-call lifecycle events ride an event adapter into the inspector's table model; and every stage of the backpressure chain of [file 06, Table 7.16] keeps its declared bound and overflow policy. The transcript never implements a private fast path.

**Worked example — one streaming assistant response with backpressure.** An agent provider streams a 3 000-token assistant response (block `blk_0188`) over a local socket while the operator watches in follow mode on a 120×40 terminal with `target_fps` 30.

1. **Arrival.** The provider's reader batches partial-completion chunks into groups of at most 512 lines or 50 ms ([file 06, Table 7.16], stage 1). Over 40 s the stream yields 1 840 chunks (mean 46 chunks/s) totaling 96 KiB of UTF-8 text.
2. **Coalescing.** Each group enters runtime queue lane 2 with the coalescing key `(provider:agent_primary, binding:transcript.stream)`: within one frame interval, chunk batches concatenate, so at most 30 transcript updates per second reach the model regardless of upstream rate. The render cap (stage 5) means a burst of 200 chunks inside one 33 ms frame interval produces one repaint of block `blk_0188`, not 200.
3. **Buffering.** The block's text accumulates through the incremental UTF-8 decoder of [file 05, §6.2.4] — a multi-byte grapheme split across chunk boundaries never produces replacement characters — into the transcript's bounded buffer (10 000 blocks; this session holds 214, so no eviction occurs and `dropped` stays 0).
4. **Sequence gap.** Chunk sequence numbers jump from 411 to 417. Gap detection increments `sequence_gaps` to 1 and inserts an `INTERRUPTED-GAP` marker between the chunks received so far and chunk 417, displaying "messages lost here (412–416)" rather than silently omitting the hole. The session status line's gap counter becomes 1.
5. **Viewport.** The viewport is pinned in follow mode, so each coalesced batch extends the visible block and the viewport stays at the newest content. When the operator scrolls up to re-read an earlier tool call, follow pauses (`view.follow_paused`), the viewport anchors to block `blk_0179` by identity, and incoming chunks continue appending without moving the user's position; the status line shows the paused state and the count of blocks appended since the pause.
6. **Overload excursion.** A second tool call floods stderr at 50 000 lines/s. Its detail view sits behind its own bounded buffer with `drop-oldest`; the chain's degradation law applies — the inspector shows the most recent records and a rising dropped counter, memory stays bounded, and the operator's next `Ctrl+C` interrupts the flooding command in under one frame interval because provider floods cannot starve input handling ([file 03, §4.4.5]).
7. **Completion.** The provider emits the terminal chunk and a completion event; block `blk_0188` transitions `STREAMING → COMPLETE`, its status marker changes, and the tool-call row's duration freezes at the monotonic elapsed time.

The evidence artifacts for this example are headless and replayable: scripted chunk feeds, a fake clock, and golden display lists per stage, recorded as acceptance scenarios in [file 15].

#### 10.5.2 Optional REPL protocol adapters

The profile interoperates with external editing and completion ecosystems through optional adapters, none of which is a core dependency [SRC-C N-17]. Four adapter classes are defined. *Line-editing bridges* let a host application reuse an existing line-editing system inside the composer, with the composer contract (grapheme safety, sanitization, chords) preserved — the bridge translates, it does not bypass. *Completion sources* adapt LSP-like completion servers into the completion hook of §10.2.2: requests are async, bounded (default 200 ms budget, 200 candidates), cancellable on composer scope, and their failure degrades to no-completion editing with a diagnostic, never an editor error. *Shell-history imports* read a shell history file as a one-way, sanitized import into the composer history ring; the profile never writes to shell history files. *Agent protocol event streams* normalize an external agent runtime's event feed through the event adapter of [file 06, §7.5.3] so third-party runtimes can drive the transcript and inspector without profile changes. Adapters are registered providers/plugins subject to the discovery and trust rules of [file 13, §14.3]: an adapter that fails to load leaves the core profile fully functional.

#### 10.5.3 The safe command palette for operations

The profile's command palette is the catalog CommandPalette of [file 05, §6.3.1] with three operational obligations [SRC-C N-18]. Search covers commands, providers, and widgets by tag, ID, or name, using the shared query engine of [file 08] — the same predicate core, so a palette query and an inspector filter agree. Display is honest about executability: every entry shows its enablement state computed from the command system of [file 04, §5.6.7], and disabled entries remain visible with the reason (missing capability, unavailable provider, wrong focus scope) rather than vanishing. Execution is guarded: commands with typed arguments present an argument-entry form with validation before invocation, and commands whose capability requirements are unmet display a capability warning and route through the approval overlay of §10.3.1 — the palette is a discovery surface, never an authority escalation path. A bounded recent-actions list (default 20) seeds the palette, and every invocation is recorded in the operator audit log with its trace ID.

#### 10.5.4 Panic and safe-mode UI

Fatal errors in an agent session carry the same terminal obligation as everywhere else, stated here because the profile is where operators most often run unattended long-lived sessions [SRC-C N-19]. On a fatal error the runtime restores the terminal first — the highest-priority obligation of [file 14, §15.1.3] covers normal exit, cancellation, unhandled exceptions, and partial initialization — and only then prints a single concise line naming the crash-report path; the crash report itself follows the redaction rules of [file 13] so secrets and control characters cannot leak into it. No interactive dialog is attempted after a fatal error, because the rendering stack can no longer be trusted. The `--safe-mode` CLI flag runs a static recovery UI: configuration is parsed and validated, but no providers run, no plugins load, no control-plane transports start, and no commands execute; the operator can inspect the validated configuration, view the crash report summary, and export diagnostics. Safe mode is therefore reachable precisely when the normal session is not, and it composes with the tooling non-execution posture of [file 07, §8.4.2] rather than weakening it.

**Table 10.12 — Normative requirements: streaming, adapters, and operations**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-AGT-021 | Transcript and tool-call widgets MUST be fed exclusively through the streaming primitives and backpressure chain of [file 06, §7.5] — envelope-wrapped chunks with monotonic sequences, token/event adapters, frame-cadence coalescing, bounded buffers with visible drop accounting — and the profile MUST NOT implement private streaming fast paths that bypass any chain stage. | Acceptance scenario run (worked example of §10.5.1); Soak, fuzz, or failure-injection run | staged-1.0 | [SRC-C N-16, N-08, N-11] |
| AVUI-AGT-022 | REPL adapters (line-editing bridges, LSP-like completion sources, shell-history imports, agent protocol event streams) MUST be optional registered providers/plugins subject to [file 13, §14.3] discovery and trust rules; no adapter MUST be a core dependency, and adapter failure MUST degrade to unassisted editing with a diagnostic. | Build-target inspection; Unit or property test (adapter failure corpus) | staged-1.0 | [SRC-C N-17] |
| AVUI-AGT-023 | The command palette MUST search commands, providers, and widgets by tag/ID/name through the shared query engine of [file 08]; MUST display enablement state with reasons for disabled entries; MUST validate typed arguments before invocation; and MUST route capability-gated commands through the approval overlay rather than executing directly. | Acceptance scenario run (palette corpus); Profile conformance test | staged-1.0 | [SRC-C N-18]; retained item 78 |
| AVUI-AGT-024 | On fatal error the runtime MUST restore the terminal before any reporting and MUST then print the crash-report path as a single concise line with no further interactive UI; `--safe-mode` MUST run a static UI that validates configuration but starts no providers, plugins, transports, or command execution. | Acceptance scenario run (crash/restore scenario); Soak, fuzz, or failure-injection run | staged-1.0 | [SRC-C N-19]; retained items 9, 145 |

#### 10.5.5 Profile release identity and local release gates

The Python realization of the profile ships as a distribution in its own right, so its release identity is a profile concern rather than a packaging afterthought. Promoted builds carry a non-placeholder versioned identity with reproducible build metadata; an installed wheel answers the profile questions through one terminal-free lookup that aggregates the existing manifests without maintaining a second capability catalog; and the release gates run locally before any promoted build, per the no-CI posture of ADR-0012. No gate mints a real version number during development — the gate mechanism is proven with a fixture version. (Ratified from DESIGN 20, D8, 2026-12-13.)

**Table 10.14 — Normative requirements: profile release identity and gates**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-AGT-033 | Promoted Python builds MUST carry a non-placeholder, versioned distribution identity with reproducible build metadata attached by release tooling, and the tooling MUST reject ambiguous placeholder versions (e.g. `0.0.0`) for promoted builds; supported consumer constraints MUST be published only after a versioned release exists, and deprecations MUST carry a documented transition path keyed by profile major/minor. | Acceptance scenario run (local acceptance pack); Specification review | core-1.0 | D-34; NEXT `wairu-python-profile.md` §Profile requirements; AVUI-PY-026/027 baseline; ratified from DESIGN 20 (2026-12-13) |
| AVUI-AGT-034 | An installed wheel MUST answer the profile questions — distribution version and build identity, profile revision, supported widgets, public operations, available terminal backend, bounded-queue and cancellation behavior — through one terminal-free lookup that acquires no terminal, starts no network service, and imports no optional native engine, and that aggregates the existing manifests (widget catalog, api surface, backend availability, profile allowlists) without maintaining a second independent capability catalog. | API surface inspection; Headless golden display-list test (pipe-run probe) | core-1.0 | D-34; NEXT §Profile requirements; invariant 5; DP-07; ratified from DESIGN 20 (2026-12-13) |
| AVUI-AGT-035 | The release gates MUST run locally before any promoted build: clean-checkout build, empty-environment install with the source absent, manifest/resource lookup plus terminal-free profile probe, the five repository reference programs exiting zero on the installed wheel, the consumer event-loop scenario (stream, gap, approval, withdraw, late answer, stop, workers joined), foreign-thread flood bounds including stale widget targets, a PTY mode-restoration case, and an explicitly published supported host/Python matrix; a failing gate MUST hold the default Wairu backend switch while the explicit local preview remains usable. | Acceptance scenario run (local acceptance pack); Pseudo-terminal test with a VT parser | core-1.0 | D-34; NEXT §Consumer acceptance; ADR-0012 (no CI); ratified from DESIGN 20 (2026-12-13) |

### 10.6 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-08-25 | Initial draft of chapter 10 per outline §10 and ratifications: profile definition on the generic core with the widget-role matrix (Table 10.1); transcript and composer widgets (§10.2) with block status markers (Table 10.3); approval/permission overlay lifecycle FSM (Tables 10.5–10.6) with presentation, keyboard, remember-scope, and timeout policy; tool-call inspector, diff/patch viewer, and agent/task graph (§10.3.2–10.3.4); cancellation chord policy (Table 10.8) with SIGINT rendering-integrity invariants; session persistence field table with sensitivity classification (Table 10.10) and session snapshot profile schema (Schema 10.1); streaming wiring with the backpressure worked example (§10.5.1); optional REPL adapters, safe command palette, and panic/safe-mode UI (§10.5.2–10.5.4). | AVUI-AGT-002…024 | drafting stage / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass (editorial, file 16 review finding): the concrete command IDs `approval.allow`, `approval.deny`, `approval.cycle_scope`, and `approval.toggle_details` adopted into §10.3.1 as the commands satisfying the keyboard-complete approval overlay, with enablement while `PRESENTED`, the trust-stance gate on the `remembered` scope, and `Esc` dispatching `approval.deny` — matching the command reference republished in [file 16, §17.2.2]. No new canonical ID allocated and no requirement row changed — the IDs bind to the existing AVUI-AGT-011 obligation. | AVUI-AGT-011 (prose context only; row unchanged) | integration swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | Implementation reconciliation corrected Schema 10.1 to the exact version-3 runtime representation: complete remembered-policy records, stable split widget IDs with integer weights, numeric transcript block anchors, and the required canonical SHA-256 integrity object. No requirement changed. | AVUI-AGT-018…020 (example correction only) | implementation reconciliation / pending review |
| 1.0.0-draft.0 | 2026-09-01 | Implementation reconciliation bound Table 10.10's `model.settings` field to the implemented `settings.agent_model` declaration: a resolved provider reference plus a bounded non-secret parameter-default/type map, with whole-field fallback and a diagnostic when restored state is no longer valid. No requirement changed. | AVUI-AGT-018…020 (prose clarification only) | implementation reconciliation / pending review |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
| 1.0.0-draft.2 | 2026-12-13 | R1 ratification batch: ratified five DESIGN 20 rows — AGT-026 (speaker-attributed transcript rows) into Table 10.4; AGT-028 (participant directory) with the new §10.3.5, its Table 10.13, and the Table 10.1 participant row; AGT-033/034/035 (profile release identity, terminal-free probe, local release gates) with the new §10.5.5 and Table 10.14. Governance normalization in the same batch: verification phrases mapped to the file 00 §1.3.1 registry, applicability restricted to the closed set, and D-34 added as approved provenance per AVUI-DOC-004/005/011. | AVUI-AGT-026, AVUI-AGT-028, AVUI-AGT-033…035 | R1 ratification batch / orchestrator |
