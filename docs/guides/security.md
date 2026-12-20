# Security guide

[![Consent belongs to a specific action](../assets/diagrams/control.svg)](../assets/diagrams/control.png)

AVUI is a UI framework, not a sandbox. Application code and in-process
plugins execute with the host user's full privileges and are trusted;
declarative files, provider output, and external agents are the untrusted
surfaces. The security architecture concentrates on four boundaries —
declarative documents, untrusted text, executed commands, and external
agents — and makes every trust decision explicit, defaulted-deny, and
auditable. Check local diagnostics before granting any permission.

Companion guides: [plugins.md](plugins.md) for the discovery/trust machinery,
[persistence.md](persistence.md) for redaction at the write points and the
audit-log integrity model, [migration.md](migration.md) for why legacy shell
commands are quarantined instead of carried forward.

## Read this first: the non-protections

Two limitations are deliberate and documented, because an undocumented
limitation is indistinguishable from a vulnerability:

1. **AVUI does not sandbox the commands it runs.** Command providers spawn
   processes with the user's authority. Sandbox *hooks* are a defined
   integration point (a host can wrap spawns through `bwrap`,
   `sandbox-exec`, Job Objects, or a container runtime), and a command whose
   declared hook fails to start never runs unwrapped — but the framework
   asserts nothing about confinement.
2. **A `trusted` configuration is equivalent in power to a script.** That is
   exactly why trust elevation is explicit, attributable, and displayed
   together with the document's executable-artifact classification before
   any execution.

In-process plugins are likewise trusted code with full application authority
(see [plugins.md](plugins.md)); the registry is not a security boundary.

## Trust stances and the permission matrix

Documents are loaded under one of three stances, selected with `--trust
{inspect-only,restricted,trusted}` on `run`, `validate`/`check`, and
`replay`. Unknown files default to `inspect-only` for tooling and
`restricted` for `run` — no document executes its declared effects without an
explicit, attributable elevation.

The runtime permission matrix each stance resolves to (spec file 14, Table
15.7; the unified vocabulary, with the control-plane grant spellings of file
10 mapped one-to-one so the vocabularies cannot fork):

| Capability | inspect-only | restricted | trusted |
| --- | --- | --- | --- |
| `config.parse` | granted | granted | granted |
| `process.execute` (argv commands) | denied | allowlisted providers only | granted per declared grant |
| `process.shell` (`shell: true`) | denied | denied (validation error) | explicit grant only; still warns |
| `filesystem.read` | document-adjacent includes only | allowlisted roots | declared roots |
| `filesystem.write` | denied | state directory only | declared roots |
| `network.access` | denied | denied (validation error) | declared origins |
| `secrets.read` (`${secret:…}`) | denied | allowlisted providers | declared references |
| `secrets.reveal` | denied | denied | scoped reveal in trusted prompts only |
| `plugins.load` | denied | denied (validation error) | allowlisted entries |
| `clipboard.write` / `terminal.hyperlink` | denied | denied unless enabled | per declared grant |
| `controlplane.enable` (MCP/AHP) | denied | denied (validation error) | explicit enable block only |
| `config.reload` | denied | denied (validation error) | explicit `config.reload` grant |

Three invariants hold everywhere: unknown or undeclared capabilities resolve
to **denied** in every stance (no ambient wildcard); the matrix is monotone
in trust (elevation adds, never subtracts); elevation is explicit and
attributable.

Verified against the current build (with an owner-controlled file, mode
0600 — a group- or world-writable file additionally draws the
`AVC-SECURITY-FILE-PERMISSION` warning shown below). A document whose label
text is a secret reference validates fine but names its requirement:

```
$ avui validate secret.yaml
classification: inert
required capabilities: secrets.read
```

and is refused at run time under the default restricted posture:

```
$ avui run --render-once secret.yaml
…/secret.yaml:10:11: error AVC-SECURITY-CAPABILITY: secret reference requires
  capability 'secrets.read', denied by profile 'restricted' [/views/main/children/0/text]
```

A document declaring an unavailable provider type or capability under
restricted gets structured errors with source locations, e.g.
`AVC-REGISTRY-PROFILE-DENIED: provider type 'command-stream' is unavailable
in profile 'restricted'` and `AVC-SECURITY-CAPABILITY: command provider
'events' requires capability 'process.execute', denied by profile
'restricted'`.

## Executable-artifact classification and shell gating

Any document that declares commands or command providers is classified —
reported and displayed — as an **executable artifact** in every stance,
including restricted, before any execution. Verified classifications appear
on every loading command (`validate`, `inspect`, `record`, `replay`):
`classification: executable` vs `classification: inert`.

Shell execution is off by default. Command providers use argv form; string
commands are tokenized without a shell. `shell: true` is the explicit escape
hatch, and the layers around it are all verified:

```
$ avui validate shell.yaml            # cmd: "ps aux | head -5", shell: true
…/shell.yaml:7:12: warning AVL-COMMAND-SHELL: command source 'ps' declares
  shell: true; document is an executable artifact [/providers/ps/shell]
…/shell.yaml:7:12: error AVC-SECURITY-CAPABILITY: shell provider 'ps' requires
  capability 'process.shell', denied by profile 'core' [/providers/ps/shell]
classification: executable
required capabilities: process.execute, process.shell
```

- `--no-shell` hardens any stance: `AVC-SECURITY-SHELL: shell provider 'ps'
  is forbidden by --no-shell`.
- A shell provider declared in a file not controlled solely by the invoking
  user is refused outright: `AVC-SECURITY-SHELL: shell provider 'ps' comes
  from a file not controlled solely by the invoking user`.
- Even without `shell:`, any group- or world-writable configuration draws a
  warning before trust is granted:
  `AVC-SECURITY-FILE-PERMISSION: configuration file '…' is group- or
  world-writable — make the file owner-controlled before granting trust`.

## Baseline rules (enforced unconditionally)

The eight baseline security rules, with their enforcement points:

1. **No arbitrary config code.** Documents are data: no `eval`/`exec`, no
   serialized callables, no arbitrary module import from document names;
   safe YAML/JSON parsing only; transforms use registered names or the
   restricted predicate grammar.
2. **Shell off by default** (above).
3. **Sanitized text.** Provider/subprocess/file/user text is data: ANSI
   stripped by default, OSC always stripped, terminal title never set from
   data — a hostile provider string cannot inject terminal escapes.
4. **Bounded resources.** Every input-driven allocation, queue, buffer,
   retry, and grammar has a declared bound with visible drop accounting (see
   the bounds table below).
5. **Path policy.** File APIs normalize and validate paths; includes are
   bounded with cycle detection and network-disabled by default; snapshot/
   export writes are atomic and symlink-safe; state files default 0600,
   directories 0700.
6. **Secret redaction** (below).
7. **Plugin allowlists** ([plugins.md](plugins.md)): controlled discovery,
   hardened mode, no world-writable plugin paths, `module:function`
   references resolving only inside declared roots.
8. **Unsafe serialization forbidden.** No pickle or native-object
   deserialization of untrusted data anywhere — IPC envelopes, snapshots,
   and recordings are canonical JSON; YAML is safe-loaded.

## Secrets and redaction

Secrets exist only as `${secret:provider/path}` references resolved at the
point of use through the injected secret provider (the standalone CLI has
none configured by default; `doctor` reports this under
`secrets.reachability` with the remediation "inject and configure a secret
provider before running documents that contain ${secret:…} references").
A sensitive-looking key holding an inline credential draws a lint (verified):

```
$ avui validate inline-secret.yaml
…/inline-secret.yaml:4:14: warning AVL-SECRET-INLINE: '/settings/api_token'
  looks like an inline credential [/settings/api_token]
```

The normative redaction policy, applied at every write point — before
snapshot writes, recording writes, audit writes, and crash-report assembly;
before error display/logging; before consent-prompt rendering; before
control-plane result serialization:

- `secret`-classified values never appear in any form;
- `sensitive`-classified values are excluded by configured pattern filters,
  never masked-with-recoverable-content.

Reveal is exceptional and audited: a resolved secret may be shown to the
operator only inside a trusted-stance prompt as a scoped, single-purpose
`secrets.reveal` operation, and revealed values are never persisted.
Remembered approval policy never persists secret-reveal or approval
authority (covered by the native `RememberedPolicy` tests).

## Resource bounds

Representative enforced bounds (retention bounds are configurable downward;
overflow is visible and counted, never silent):

| Mechanism | Default bound |
| --- | --- |
| Snapshot file | 16 MiB ceiling (min 1024 B); writes coalesced ≥ 5 s apart (min 1 s) |
| Custom-widget state entry | 65,536 B per entry (min 1024), depth ≤ 32, ≤ 4,096 entries per section |
| Recording | 256 MiB ceiling, clean truncation marker |
| Protocol session recording | 64 MiB default (absolute max 256 MiB) |
| Audit log | 10,000 records / 32 MiB; segments 512 records / 4 MiB |
| Control-plane envelope | 256 KiB; `config.reload` specifically 16 MiB, JSON depth ≤ 64, ≤ 4,096 changes and 256 diagnostics per result, 60 s timeout (bounds 5–300 s) |
| Structured-log ring | 4,096 entries per category |
| Trace/frame/invalidation buffers | bounded trace buffer; 240-frame stats window; 1,024-entry invalidation history |
| Time-travel buffer | 1,024 events / 1,024 deltas / 120 frames |
| Discovery | ≤ 32 roots, ≤ 128 manifests, 256 KiB manifest bound, ≤ 64 entries per plugin, ≤ 256 lifecycle targets |

## External agents: grants, consent, and the threat model

Control-plane sessions (MCP/AHP) add a remote, potentially adversarial
initiator. The mitigations, and what they do and do not claim:

**Grants.** Sessions hold explicit grants from the closed control-plane
vocabulary — `tree.read`, `state.read`, `command.invoke`,
`property.write`, `input.inject`, `provider.exec`, `fs.read`, `fs.write`,
`net.access`, `secret.reveal`, `data.export`, `lifecycle.control`,
`approval.manage`, `config.reload` (the advertised set is visible in
`avui doctor --format json` under `capability_profile.grants`). Per-envelope
grant checks run at dispatch against the runtime matrix above; deny-by-
default; no ambient authority. Enabling an adapter grants nothing by itself
beyond the session's declared grants.

**Consent.** Side-effect-graded operations route through the approval flow
with allow / deny / remember decisions; prompt timeout defaults to deny;
stance-forbidden requests are auto-denied rather than presented (consent
fatigue is a modeled threat); remembered decisions are persisted, ceiling-
capped, revocable, and never widen a trust stance. Every verdict — including
auto-denials and timeouts — is an audited event.

**Threat-to-mitigation summary** (spec file 14, Table 15.11):

| Threat | Mitigation | Residual scope |
| --- | --- | --- |
| T1 Confused deputy | Per-envelope grant checks at dispatch; deny-by-default; S3 consent; no ambient authority | Operator-approved actions remain possible; approval content must be truthful (T2) |
| T2 Prompt injection via tool output | Text is data (rule 3); structured tool results with output schemas; agent-supplied metadata never lowers policy; annotations are hints, never authorization | The agent's *model* may still act on injected instructions; AVUI bounds what acting can reach (grants), it cannot sanitize model reasoning |
| T3 Consent fatigue | Auto-deny for stance-forbidden requests; scoped consent with ceilings; request-rate visibility and quarantine in the introspection UI | Session-scoped allows concentrate risk in one session |
| T4 Transport attacks | Remote transports require authentication, authorization, TLS where applicable, origin display, disconnect cleanup; local stdio/IPC inherits same-user OS protections | TLS endpoints and credential custody are host responsibilities |
| T5 Replay/audit evasion | Bounded audit with recorded eviction (no silent gaps); digest-chained records; AHP stale-action rejection against authoritative sequence numbers | Evicted history is gone; export-before-evict is operator policy |

The audit chain provides tamper **evidence**, not tamper proofing — deletion
or reordering is detectable, not prevented (see
[persistence.md](persistence.md) for the chaining mechanics). No agent-
supplied metadata — MCP annotations, tool descriptions, AHP action metadata —
ever lowers policy, widens a grant, or suppresses a consent prompt. Approval
prompts present truthful, injection-resistant content: redacted arguments,
exact argv for executions, diff/preview for mutations, and a data-leaving
indicator for egress.

## Stdio discipline

While a backend owns the terminal in raw/alternate-screen mode, framework
code writes nothing to stdout/stderr and installs no global console logging
handlers; diagnostics flow to the injected sink. An opt-in capture guard
intercepts stray writes, attributes them, and routes them to the diagnostics
sink. The strict development mode escalates any stray write to an error:

```sh
avui run --strict-stdio CONFIG
```

During suspension and external-process interaction the backend yields the
terminal first, so child-process output has a defined window.

## Tooling posture (no ambient execution)

The inspecting tools are inert by construction: `validate`, `check`,
`normalize`, `inspect`, `explain-layout`, `doctor`, `schema`, `migrate`,
and stored/reconstructing replay never start providers, import plugins,
acquire a terminal, or execute commands. `doctor` is diagnostic-only. Safe
mode (`avui run --safe-mode`) additionally runs the document with plugins
unloaded and persistence-sensitive factories inert, and is the required mode
for `--crash-report`/`--export-diagnostics`. Recording replay of untrusted
recordings follows the same rule: the embedded document starts at the
`restricted` posture and elevates only through an explicit `--trust` grant
on the replay invocation (verified in [persistence.md](persistence.md));
the recording's own header is never a grant.

## Supply chain

Released artifacts carry supply-chain metadata: the Python distribution
ships an SPDX 2.3 SBOM (`python/avui/avui.spdx.json`, enumerating `avui`,
`PyYAML`, `jsonschema`, `unicodedataplus`), and the root
`dependencies.toml` (`avui.dependency-registry/v1`) records purpose,
version range, license review, and security-update policy for every
framework dependency — validated by `python scripts/dependency_registry.py
validate` (verified: `dependency registry valid: 15 dependencies`).
Registry entries record origin and version; content hashes are optional;
signature verification is deliberately outside core — a deployment that
needs it composes an external verifier that gates the plugin allowlist
rather than the framework growing a PKI.

## Where the code lives

| Area | Python | C++ |
| --- | --- | --- |
| Trust stances / security validation | `python/avui/config/security.py` | `cpp/include/avui/config/validation.hpp` |
| Capability policy engine | `python/avui/control/policy.py` | `cpp/include/avui/control/policy.hpp` |
| Grants / capability profile | `python/avui/control/capabilities.py` | `cpp/include/avui/control/capability_profile.hpp` |
| Approvals / remembered policy | `python/avui/control/{approval,remembered_policy}.py` | same tree |
| Redaction | `python/avui/data/redaction.py` | `cpp/include/avui/data/redaction.hpp` |
| Secrets | `python/avui/secrets.py` | `cpp/include/avui/secrets/{provider,value}.hpp` |
| Text sanitization | `python/avui/text/sanitize.py` | `cpp/include/avui/text/` |
| SBOM / dependency registry | `python/avui/avui.spdx.json`, `dependencies.toml` | `cpp/api_surface.json`, same registry |
