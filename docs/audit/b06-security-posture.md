# B06 S2 — final malicious-input/security corpus and posture review

Status: evidence-only review. No production code was changed. Production
defects found here are routed to scoped repair owners; this document records
them rather than patching them.

- Base: `5889d9e` (B06 wave-0 + wave-1 integrated).
- Owns: `tests/security/`, this report.
- Requirements: AVUI-SEC-001…025 minus the B04/B05/S1 completed owners, plus
  the security evidence clauses of AVUI-TEST.

## 1. Scope and method

AVUI is a UI framework, **not a sandbox** (spec 14, §15.2). Application code and
in-process plugins run with the host user's privileges and are trusted; the
untrusted surfaces are declarative documents, untrusted text, executed
commands, and external agents. This review therefore concentrates on those four
boundaries, makes every trust decision explicit and defaulted-deny, and records
what is *not* defended.

Method:

1. Index every open security requirement against the already-owned evidence
   (B04 adapter corpus, B05 C ABI/host suites, S1 secret-value sinks, config
   security/composition, persistence tamper, plugin discovery) so the final
   corpus is an index, not a duplicate.
2. Add executable hostile probes for the untrusted-input surfaces that were not
   driven end to end, under `tests/security/hostile_corpus.json` and
   `python/tests/test_security_corpus.py`.
3. Static-check the framework for banned deserialization and shipped supply-chain
   metadata.
4. Pin still-open defects as strict `xfail` so the corpus is green today and
   fails the moment a repair lands without the corpus being updated.

Run:

```sh
cd python && PYTHONPATH=. python -m pytest tests/test_security_corpus.py -q
tests/fuzz/run_local.sh                    # Q2 seed/mutation corpus (bounded)
```

## 2. What this review does not claim

These are the framework's real limits; stating them is part of the security
contract (AVUI-SEC-009), not an admission of a new gap.

- **No built-in command sandboxing.** Sandbox hooks are a validated *integration
  point*, not a confinement guarantee. A registered hook that cannot start is
  refused (the command does not run unwrapped), but AVUI asserts nothing about
  what a running hook actually confines.
- **A `trusted` configuration is equivalent in power to a script.** Trust
  elevation is explicit, attributable, and displayed with the executable-artifact
  classification — but once granted, document-declared commands run with the
  host user's authority.
- **No protection against a compromised OS, terminal, or secrets backend.**
  File permissions, process credentials, TLS endpoints, credential custody, and
  endpoint hash/signature verification are host/operator responsibilities.
- **The audit chain is tamper-evident, not tamper-proof.** It detects deletion,
  reordering, and record tampering; it cannot prevent them. Evicted history is
  gone, and export-before-evict is operator policy.
- **Agent reasoning is out of scope.** AVUI bounds what a hostile tool output or
  injected instruction can *reach* (grants, consent, sanitization); it cannot
  sanitize the model's own reasoning.
- **No decompression surface was found.** There is no framework path that
  inflates attacker-supplied compressed data (the only `zlib` use is an IPC CRC
  over canonical JSON). Decompression-bomb coverage is therefore not applicable
  rather than silently omitted.

## 3. Threat coverage (external-agent model, spec Table 15.11)

| Threat | Mitigation status | Evidence |
|---|---|---|
| T1 Confused deputy (agent exercises authority it lacks) | Implemented: per-envelope grant checks, deny-by-default, consent for S3, no ambient authority | B04 `tests/control/adapter_security_corpus.json` (29 cases, both runtimes); `python/tests/test_control_adapter_security.py`; SEC-010/013/014 |
| T2 Prompt injection via tool output | Partial by design: text is data (ANSI/OSC stripped), results are structured, annotations are hints only; the model's reasoning is not sanitized | S2 `sanitize_strips_terminal_sequences`; `python/tests/test_mcp_server.py::test_tool_annotations_never_lower_policy`; SEC-003/024 |
| T3 Consent fatigue | Implemented: stance-forbidden requests auto-deny (never prompt); once/session/remember scopes are ceiling-capped and revocable | B04 corpus; SEC-015; `test_config_security.py::test_approval_persistence_and_timeout_defaults_respect_trust` |
| T4 Transport attacks (MCP HTTP / AHP WS) | Implemented: TLS + authenticator mandatory, origin display, auth before negotiation, disconnect cleanup; stdio/IPC inherits same-user OS protections | `python/tests/test_ahp_transport.py::test_wss_requires_tls_and_authenticator`; `python/tests/test_mcp_transport.py`; SEC-025 |
| T5 Replay / audit evasion | Implemented: bounded audit with recorded eviction, digest chaining, AHP stale-action rejection; eviction is discoverable, not silent | `python/tests/test_persistence_audit_storage.py`; S2 `audit_tamper_detected`, `headless_inspect_reachable`; SEC-021 |

## 4. Requirement coverage (AVUI-SEC-001…025)

| Req | Statement (short) | Owner / evidence | Status |
|---|---|---|---|
| SEC-001 | Declarative documents are data-only; safe parsers; no eval/exec/import | S2 `config_python_tag_rejected`, `config_custom_tag_rejected`; composition interpolation tests | Covered |
| SEC-002 | Shell off by default; `shell:true` marks executable and is rejected under restricted/`--no-shell` | `test_config_security.py::test_shell_honors_no_shell_profile_and_trust_gates`, `test_restricted_stance_rejects_powerful_declarations` | Covered |
| SEC-003 | Untrusted text sanitized: ANSI stripped, OSC always stripped, no data-driven title | S2 `sanitize_strips_terminal_sequences`, `sanitize_replaces_control_codes` | Covered (bidi residual, §6) |
| SEC-004 | Every input-driven allocation/queue/buffer/grammar bounded with drop accounting | S2 `config_alias_bomb_bounded`, `config_depth_ceiling`, `config_node_ceiling`, `config_byte_ceiling`, `regex_budget_bounded`, `regex_compile_bounds`, `parser_byte_bound`, `export_formula_injection_neutralized`; Q2/Q3/Q4 harnesses | Covered (empty-doc defect F1 open) |
| SEC-005 | Path normalization; bounded includes with cycle detection; 0600/0700 state files | `test_config_security.py::test_declared_paths_stay_within_injected_roots`; `test_config_composition.py`; `test_persistence_audit_storage.py` | Covered |
| SEC-006 | Secrets redacted before every sink | S1 `python/tests/test_secret_value.py`, `test_secrets.py`; `test_persistence_export.py` | Covered (S1 owner) |
| SEC-007 | Plugin discovery allowlisted; no world-writable dirs; no ambient import search | `test_plugins_discovery.py` | Covered |
| SEC-008 | No pickle/native-object deserialization of untrusted data | S2 `static_no_untrusted_deserialization` (no `pickle.loads`/`yaml.load`); IPC/CPU wire is strict JSON | Covered (nuance §5.5) |
| SEC-009 | Non-protections documented in user documentation | This report §2; spec 14 §15.2 | Covered (review) |
| SEC-010 | Permission decisions resolve per the trust matrix; unknown ⇒ denied | `test_config_security.py::test_unknown_and_profile_denied_requests_are_rejected` | Covered |
| SEC-011 | Matrix monotone in trust; no ambient wildcard; explicit attributable grant | `test_config_security.py::test_trusted_allowlisted_features_need_attributable_grants`; B04 | Covered |
| SEC-012 | Command/command-provider docs classified as executable artifacts pre-execution | S2 `config_executable_classification` | Covered |
| SEC-013 | `controlplane.enable` denied under inspect-only/restricted; trusted needs explicit block | `test_config_security.py::test_control_enablement_checks_stance_and_listed_capabilities`; B04 | Covered |
| SEC-014 | One policy engine returning granted/denied/consent-required | B04 corpus; `python/tests/test_capability_contract.py` | Covered (B04 owner) |
| SEC-015 | Approval prompts present capability/requester/redacted args/consequences; timeout ⇒ deny | B04 corpus; `test_approval_persistence_and_timeout_defaults_respect_trust` | Covered (B04 owner) |
| SEC-016 | Every verdict (incl. auto-deny/timeout) audited; remembered non-widening/revocable | B04 corpus; audit producers tests | Covered (B04 owner) |
| SEC-017 | Sandbox hooks validated/recorded; failed hook ⇒ command does not run unwrapped | `test_data_command_provider.py::test_configuration_is_inert_closed_and_warns_only_for_shell`; `test_data_execution.py` | Covered |
| SEC-018 | Secret values mask by construction across string/serialization sinks | S1 `test_secret_value.py::test_string_sinks_yield_only_mask`; S2 `_secret_sinks_are_masked` | Covered (S1 owner) |
| SEC-019 | Reveal only in trusted scoped audited operations; never persisted | S1 `test_secret_value.py::test_authorized_reveal_is_scoped_single_purpose_and_audited` | Covered (S1 owner) |
| SEC-020 | SBOM for binaries/bindings/distribution; registry origin/version; out-of-core hash/signature | S2 `sbom_present_and_canonical`; `test_dependency_registry.py::test_sbom_*` | Covered |
| SEC-021 | Tamper-evident chained audit, bounded retention with recorded eviction, pre-write redaction, headless reachability | S2 `audit_tamper_detected`, `headless_inspect_reachable`; `test_persistence_audit_storage.py::test_retention_marker_precedes_whole_segment_retirement` | Covered (defects F2/F3 open) |
| SEC-022 | Dependency registry carries purpose/owner/version/license/security-update policy | `test_dependency_registry.py::test_repository_registry_is_valid_and_drift_free` | Covered |
| SEC-023 | Threat model implemented as cited and reviewed per release | This report §3; spec 14 Table 15.11 | Covered (review) |
| SEC-024 | Agent-supplied metadata never lowers policy/widens a grant | `test_mcp_server.py::test_tool_annotations_never_lower_policy`; `test_mcp_protocol.py::test_session_metadata_is_ignored_not_honored` | Covered |
| SEC-025 | Approval content truthful and injection-resistant (redacted args, exact argv, egress) | B04 corpus (`test_adapter_security_corpus_case`); AHP transport auth test | Covered (B04 owner) |

## 5. Findings

### 5.1 F1 — empty/blank configuration documents raise an unhandled `AttributeError`

- Where: `python/avui/config/source.py:486` builds a synthetic `ScalarNode`
  with no start mark for an empty document; `_location` at
  `python/avui/config/source.py:191` dereferences `node.start_mark` without a
  None guard.
- Reproduce: `parse_data_source("")`, `parse_data_source("   \n")`,
  `parse_data_source("# only\n")`, or `avui validate|inspect empty.yaml` — the
  CLI prints a Python traceback and exits 1.
- Expected: a structured `AVC-SYNTAX`/source diagnostic like any other
  malformed document.
- Security relevance: **low–medium.** It is an unhandled non-domain exception on
  attacker-supplied input, so callers that catch only `avui.errors.AvuiError`
  can be crashed and a traceback (internal paths, source line) is disclosed.
  There is no memory-safety or authority impact. It is a robustness/error-model
  defect that the framework's own structured-error contract (AVUI-REL-002/007)
  forbids.
- Status: open; pinned strict `xfail` in `test_security_corpus.py`
  (`known_defect_empty_config_structured_error`). Fix belongs to the config
  loader owner.

### 5.2 F2 — audit segment store accepts a regressed wall clock silently

- Where: `python/avui/persistence/audit_storage.py:423` (`_now`) validates type
  and integer range but never compares against the previous timestamp.
- Reproduce: a clock that returns `1000, 900, 800, …` produces a segment whose
  `segmentClose.closed_ms` (900) precedes its own `segment.opened_ms` (1000);
  reopening the store accepts it.
- Security relevance: **low–medium.** The digest chain still proves record
  order and detects tampering, so this cannot forge or reorder records. It does
  weaken forensic timeline evidence: a regressing clock (NTP step, VM snapshot,
  clock manipulation) can yield non-monotonic audit timestamps with no recorded
  anomaly. This is an integrity-of-evidence issue, not an authority bypass.
- Status: open; pinned strict `xfail` (`known_defect_audit_clock_regression`).

### 5.3 F3 — a torn final audit line makes the whole trail unopenable

- Where: `python/avui/persistence/audit_storage.py:253` rejects any segment that
  does not end in `\n` with `AuditStorageError`.
- Reproduce: a crash/partial write that leaves the last line unterminated; on
  reopen every operation fails, including reading valid earlier records.
- Security relevance: **low, fail-closed.** Refusing to open is the safe
  direction (no torn record is silently accepted), and it is preferable to
  corruption. The cost is availability of oversight: the operator cannot read
  the intact prefix until the file is repaired by hand. A recovery that
  truncates the torn tail after verifying the preceding digest chain would keep
  both properties.
- Status: open; pinned strict `xfail` (`known_defect_audit_torn_final_line`).
  This is a deliberate trade-off to revisit, not an obvious bug.

### 5.4 F4 — order-sensitive `malloc_consolidate` heap corruption in `ChoiceFixture.Palette*` (C++)

- Where: `cpp/tests` choice/palette fixture family (discovered by Q4/Q3; not
  reproduced in this worktree run).
- Reproduce: running
  `ChoiceFixture.PaletteInvokesCommandAndOwnerBoundOverlayCannotLeak` then
  `ChoiceFixture.PaletteValidatesInteractiveTypedArgumentsAndRedactsSensitiveInput`
  in one process aborts with `malloc_consolidate(): invalid chunk size`; each
  case passes in isolation, and the crash reproduces on pre-B06 builds, so it is
  pre-existing rather than a B06 regression.
- Security relevance: **high by defect class.** Heap corruption is memory
  unsafety and belongs to the class of bugs that can become memory-disclosure or
  code-execution primitives. This review does **not** claim a demonstrated
  untrusted-input exploit path: the trigger is an internal two-test ordering
  under the test fixture, and the Redaction/choice data that would carry hostile
  input is not shown to reach the corrupted allocation. Treat as a must-fix
  memory-safety defect requiring ASan triage and a scoped repair owner, not as a
  known-exploitable vulnerability.
- Status: open; recorded here and in `tests/security/hostile_corpus.json`
  (`known-palette-heap-corruption`). Cannot be driven from the Python corpus;
  the repair owner should add a C++ regression that runs the pair in one process
  under ASan.

### 5.5 New observations from this pass

- `sanitize` correctly strips CSI/OSC/OSC-8/DCS and replaces C0/C1 and invalid
  UTF-8, and a data-driven terminal title cannot survive. Unicode bidi/format
  controls (U+202D/E etc.) pass through — see residual risk R-A below.
- `pickle` is imported in `python/avui/runtime/cpu_protocol.py` but only
  `pickle.dumps` is used, to probe argument picklability/size before the strict
  JSON wire encoding is built. There is no `pickle.loads`, `marshal.loads`,
  `shelve.open`, or `yaml.load` anywhere in `python/avui` (static probe). The
  deserialization surface is JSON, enforced by
  `_strict_json_loads` (duplicate-key rejecting). Residual nuance: `pickle.dumps`
  of application-supplied task arguments can execute a `__reduce__` on a hostile
  object; that path is for trusted task submission, not untrusted provider text,
  and is noted here for completeness.
- Export formula injection is neutralized for `= + - @` and for leading
  whitespace/tab/CR variants in CSV/TSV by an apostrophe prefix; JSON/JSONL/
  Markdown/text formats are not spreadsheet formula contexts and are not
  prefixed (by design).

## 6. Residual risks and non-protections

| Ref | Residual risk / non-protection | Why it is not mitigated | Owner |
|---|---|---|---|
| R-A | Unicode bidi/format controls can visually spoof terminal text | `sanitize` covers C0/C1 controls, not the Unicode format category; neutralization is a policy choice the spec does not mandate | widget/text policy owner |
| R-B | Sandbox hooks are an integration point, not a guarantee | AVUI validates and records hook use but asserts nothing about confinement | operator + host |
| R-C | `trusted` configs are equivalent to running a script | elevation is explicit and displayed, but the authority is real | operator |
| R-D | Audit is tamper-evident, not tamper-proof; evicted history is gone | digest chaining detects, cannot prevent; retention evicts with a recorded marker | operator (export-before-evict) |
| R-E | Agent model reasoning can act on injected instructions | AVUI bounds reachable authority, not model cognition | agent host |
| R-F | TLS endpoints, credential custody, and endpoint signature checks | host/operator responsibility; hash/signature verification is out-of-core | operator |
| R-G | F2/F3 audit timeline/recovery weakness | defect F2/F3 open | audit storage owner |
| R-H | CPU task arguments are `pickle.dumps`-probed | trusted-submission path; no untrusted deserialization | runtime owner (document) |
| R-I | Compressed-input flood | no decompression path exists in-framework | n/a (not applicable) |

## 7. Deferred evidence

- Windows/macOS execution of the POSIX-only permission and terminal-reset checks
  remains `DEFERRED-OWNER` (B05/P1 scope); this review exercised POSIX semantics
  only.
- Full C ABI/host fuzz and native consumer runs are owned by B05 (`cpp/tests/abi`,
  `cpp/tests/host`, `tests/fuzz` c-abi target) and are not re-run here; the corpus
  indexes them as `cpp-file` references (`sec008-c-abi-input-structs`,
  `sec008-host-frame-decode`).

## 8. Evidence index

- `tests/security/hostile_corpus.json` — machine-readable case index
  (requirement, surface, threat, attack, expected outcome, evidence location).
- `tests/security/fixtures/` — committed hostile documents (unsafe YAML tags,
  alias bomb, deep nesting, shell + inline secret).
- `python/tests/test_security_corpus.py` — executable probes + corpus integrity
  checks + strict-xfail defect pins.
- Already-owned suites referenced by the corpus: B04
  `tests/control/adapter_security_corpus.json` /
  `python/tests/test_control_adapter_security.py`; S1
  `python/tests/test_secret_value.py` + `test_secrets.py`; config
  `test_config_security.py` + `test_config_composition.py`; persistence
  `test_persistence_audit_storage.py` / `_export` / `_snapshot` / `_recording`;
  plugins `test_plugins_discovery.py`; supply chain
  `test_dependency_registry.py`; protocols `test_mcp_*`, `test_ahp_*`; Q2/Q3/Q4
  harnesses under `tests/fuzz/` and the soak/bench suites.
