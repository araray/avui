## 12. C++17+ Implementation Specification

**Document control:** version `1.0.0-draft.1`; status: draft; master file `11-cpp-implementation.md` of the 17-file Markdown master set; depends on files 00–08 and 10 (the language-neutral norms being realized, including the file 07 declarative data model cited throughout); feeds files 13, 14, 15, and 16, which cite the build target matrix, the embedding contract, the C ABI ownership/error rules, the binding mechanism matrix, the C++ backend family, and the parity-suite obligations defined here.

- **Change summary:** specified the six-target build matrix (Table 12.1) with link-level dependency invariants; specified packaging (CMake install/export, pkg-config, vcpkg/conan, static/shared, embeddable source package, symbol visibility, sanitizer presets); fixed the C++17 language floor with feature-macro extension rules and the Unicode dependency policy; specified the host-ownership embedding contract and the RAII `TerminalSession` with the minimal-embedding worked example; specified the C ABI contract (Schema 12.1), the public API classification (Table 12.4), the binding mechanism matrix (Table 12.6), and the out-of-process `avui-host` mode as a consumer of the file 03 framed envelope and file 10 operation envelopes; specified the C++ concurrency and backend realizations; specified MCP/AHP optional build targets and the C++ parity suite.

This chapter is the C++ realization specification for the language-neutral architecture of files 02–04, per the dual-language scope decision (C-01, D-01) [SRC-C]. It defines how AVUI/C++ — the descriptive label per [file 00, §1.3.3], not a package name — is built, packaged, embedded, bound from other languages, and verified for parity with AVUI/Python. Requirements in files 02–10 remain the normative semantic contract; the rows in this chapter are realization obligations and do not restate language-neutral semantics except where the C++ mapping itself needs a rule. The C ABI rules of §12.3 follow the orchestrator ratifications on ABI ownership, errors, and change management [RAT §7] exactly; the framed envelope belongs to [file 03, §4.2.6]; the control-plane value envelopes belong to [file 10, §11.3].

### 12.1 Build Targets and Packaging

#### 12.1.1 Build target matrix

AVUI/C++ is delivered as a family of six link targets rather than one monolithic library [SRC-C N-03]. These six are the core decomposition; the MCP and AHP adapters of §12.5.1 build as additional optional adapter targets (`avui_mcp`, `avui_ahp`) layered on the core set, and no row of Table 12.1 depends on them. The decomposition exists for three reasons: embedded consumers link only what they use; the terminal-dependent code is confined to one target so the core can be built, fuzzed, and golden-tested with no terminal or curses dependency (the same property headless CI relies on); and the stable C ABI facade is a separable deliverable with its own release cadence. Where header-only delivery is practical — small value types, geometry, inline templates — headers remain self-contained, but the shipped artifacts are normal compiled targets, not a header-only library (D-05) [SRC-C N-03].

**Table 12.1 — Build target matrix**

| Target | Contents | Link dependencies | Terminal dependency | Build requirement | Provenance |
|---|---|---|---|---|---|
| `avui_core` | Geometry (`Point`/`Size`/`Rect`), Unicode text and grapheme/width tables, canvas model, normalized events, layout engine, widget/container base, provider/model/command machinery, declarative config *semantics* (data model), runtime (`run_loop`, queue, scopes, diagnostics) | None (optional ICU) | None — links no terminal libraries (enforced by AVUI-CPP-002) | Required in every build | [SRC-C N-03]; C-01 |
| `avui_render` | Display-list diff, damage coalescing, compositor, backend-facing output transaction | `avui_core` | None — may be merged into `avui_core`; if merged, the same dependency rules apply | Required (merged or separate) | [SRC-C N-03] |
| `avui_terminal` | Headless, direct ANSI/VT, Windows Console/ConPTY/VT backends, optional ncurses/terminfo backend (§12.4.2) | `avui_core`, `avui_render` | The only target permitted to perform terminal I/O | Required for interactive use; headless-only builds may omit it | [SRC-C N-03, D-10] |
| `avui_config` | YAML 1.2/JSON loader, builder, schema validation against the file 07 JSON Schema | `avui_core` | None — no dependency on `avui_terminal` (enforced by AVUI-CPP-005) | Required for the declarative runner; minimal embedded builds may omit it | [SRC-C N-03, D-03] |
| `avui_cli` | `avui` runner/validator/inspector executables per [file 07, §8.6] and [RAT §9] | All of the above | Via `avui_terminal` | Required for the standalone runner; excluded from embedded packages | [SRC-C N-03] |
| `avui_c` | Stable C ABI facade (Schema 12.1) exposing the public C++ API as opaque handles | `avui_core`, `avui_config`; `avui_terminal` only when terminal backends are linked | Inherited from linked targets only | `staged-1.0` deliverable (per AVUI-ABI-001) | [SRC-C N-03, C-08, D-06] |

The dependency direction is strictly acyclic in the order shown: `avui_core` is the root, no target may link a target below it in the table, and the "terminal dependency" column is enforced at link time — the CI link check fails if any object in `avui_core`, `avui_render`, or `avui_config` resolves a symbol from a terminal library (`ncurses`, console API shims) or performs raw terminal I/O outside the Backend interface of [file 04, §5.1.1] (per AVUI-BCK-001). `avui_render` is explicitly permitted to be folded into `avui_core` [SRC-C N-03]; the matrix treats the merged result as satisfying both rows, and the link invariants are unchanged.

#### 12.1.2 Packaging

Packaging follows D-05: static archives, shared libraries, and an embeddable source package are all first-class deliverables [SRC-C N-03, D-05]. The concrete packaging contract is:

1. **CMake install/export.** The build installs CMake package configuration files exporting namespaced targets (`AVUI::core`, `AVUI::render`, `AVUI::terminal`, `AVUI::config`, `AVUI::cli`, `AVUI::c`) consumable with `find_package(AVUI CONFIG)`; component selection maps one-to-one onto Table 12.1.
2. **pkg-config.** One `.pc` file per target with correct `Requires:`/`Libs.private:` splits so static linking resolves transitively.
3. **Library names and sonames (frozen by D-35, ADR-0005).** Library basenames are `libavui_core`, `libavui_terminal`, `libavui_config`, and `libavui_c` (`.a`/`.so`/`.dylib`; Windows import/static `avui_core.lib` and so on), and the in-tree lowercase CMake aliases (`avui::core`, `avui-run`, …) are build-tree conveniences only — the installed export is `AVUI::` exclusively. The C++ libraries make no cross-release link-compatibility promise (Table 12.4: the public C++ API is source-compatible, not ABI-stable), so their soname/SOVERSION scheme is a packaging detail owned by the release-packaging task; the `libavui_c` soname, however, follows the C ABI major only (AVUI-ABI-009), so one `libavui_c.so.<abi-major>` serves every minor within the major.
4. **Package-manager metadata.** vcpkg and Conan manifests are maintained in the repository and exercised in CI; they build from the same source tree as the embeddable package so package drift is a build failure, not a review finding.
5. **Static and shared.** `AVUI_BUILD_SHARED` and `AVUI_BUILD_STATIC` select artifact kinds; both are built and tested in the CI matrix. The two kinds are behaviorally identical; the C ABI (§12.3) is available in both.
6. **Embeddable source package.** A versioned source archive (and equivalent `add_subdirectory` layout) that embeds with no generated-code step and no terminal dependency for the core targets; this is the delivery path for isolation-sensitive embedded consumers (N-04).
7. **Symbol visibility.** All targets compile with hidden default visibility; only declarations marked with the `AVUI_API` export macro are visible in shared artifacts, and ELF builds additionally apply a version script so the dynamic symbol table contains exactly the documented surface (§12.3.1, Table 12.4). Internal symbols leaking into a shared library's dynamic table is a release-blocking defect.
8. **Sanitizer presets.** CMake presets `asan`, `ubsan`, and `tsan` are maintained; the headless conformance corpus of §12.5.2 runs under `asan`+`ubsan`, and the concurrency suite of §12.4.1 runs under `tsan`, in CI.

#### 12.1.3 Language floor

The language floor is C++17 for the core, with optional C++20/23 facilities offered only behind feature macros (D-04; AVUI-CPP-001 in [file 01, §2.4.2]). Feature macros follow the `AVUI_HAVE_<STANDARD>_<FEATURE>` convention (for example `AVUI_HAVE_CXX20_CONCEPTS`, `AVUI_HAVE_CXX23_EXPECTED`) and are set by the build system's compile checks, never by consumers editing headers. Two rules keep the floor honest: the same source tree compiles warning-clean at `-std=c++17` on the tier-1 toolchain matrix, and no feature macro may alter the stable C ABI — the ABI surface, struct layouts, and handle semantics of §12.3 are identical in a C++17 build and a C++23 build, so a C++17 consumer can link a library produced by a C++23 toolchain.

Unicode support follows D-22: the implementation uses either ICU or bundled grapheme-break/width tables that have passed review, with correctness favored over dependency minimalism [SRC-C D-22]. The choice is a build option (`AVUI_UNICODE=icu|bundled`), is recorded in the build manifest and the capability profile (`avui.caps/v1`, [file 04, Schema 5.1]), and is constrained by parity: whichever source is chosen, the bundled tables declare their Unicode version and the C++ build must pass the shared Unicode corpus of §12.5.2 with results identical to the Python build. Bundled tables are generated artifacts checked in with their generator and Unicode-data provenance; hand-edited tables are forbidden.

**Table 12.2 — Normative requirements: build targets, packaging, and language floor**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CPP-002 | The C++ build MUST decompose into the six targets of Table 12.1 as the core decomposition — the `avui_mcp`/`avui_ahp` adapter targets of §12.5.1 are additive optional targets outside this core set — with the dependency direction acyclic in table order, and `avui_core` MUST NOT link or load any terminal library or perform terminal I/O outside the Backend interface. | Build-target inspection (link-line audit); CI matrix entry | core-1.0 | [SRC-C N-03]; C-01 |
| AVUI-CPP-003 | `avui_render` MAY be merged into `avui_core`; whether merged or separate, the diff/compositor code MUST NOT acquire terminal modes and MUST consume only the backend output transaction of [file 04, §5.1.1]. | Build-target inspection; API surface inspection | core-1.0 | [SRC-C N-03] |
| AVUI-CPP-004 | `avui_terminal` MUST be the only target that performs terminal I/O, and each backend MUST be selectable independently at build time, with headless-only builds linkable without any OS terminal dependency. | Build-target inspection; Backend conformance suite | core-1.0 | [SRC-C N-03, D-10] |
| AVUI-CPP-005 | `avui_config` MUST NOT depend on `avui_terminal`, and MUST load and validate the file 07 YAML/JSON data model identically in headless and interactive builds. | Build-target inspection; Schema validation test | core-1.0 | [SRC-C N-03, D-03] |
| AVUI-CPP-006 | The `avui_cli` executables MUST be built from the library targets of Table 12.1 only (no private copies of core code), and MUST be excludable from embedded packages. | Build-target inspection; Packaging/install test in CI | core-1.0 | [SRC-C N-03] |
| AVUI-CPP-007 | The `avui_c` facade MUST expose only the C ABI surface of §12.3 and MUST NOT export any C++ symbol from its shared artifact. | ABI conformance test; API surface inspection (dynamic symbol audit) | staged-1.0 | [SRC-C N-03, C-08]; [RAT §7] |
| AVUI-CPP-008 | The build MUST install CMake package configuration exporting the namespaced targets of §12.1.2 and one pkg-config file per target with correct static-link transitive resolution. | Packaging/install test in CI | core-1.0 | [SRC-C N-03, D-05] |
| AVUI-CPP-009 | Static and shared artifacts MUST both be produced and tested in CI and MUST be behaviorally identical across the conformance corpus of §12.5.2. | Build-matrix verification; Conformance parity suite | core-1.0 | [SRC-C D-05] |
| AVUI-CPP-010 | An embeddable source package MUST be published per release, buildable via `add_subdirectory` with no generated-code prerequisite, and MUST NOT require `avui_terminal` for core-only consumers. | Packaging/install test in CI | core-1.0 | [SRC-C N-03, N-04, D-05] |
| AVUI-CPP-011 | All shared artifacts MUST compile with hidden default visibility, export only `AVUI_API`-marked declarations (plus a linker version script on ELF platforms), and MUST NOT leak internal symbols into the dynamic symbol table. | API surface inspection (dynamic symbol audit); CI matrix entry | core-1.0 | [SRC-C N-03, D-05] |
| AVUI-CPP-012 | Sanitizer presets (`asan`, `ubsan`, `tsan`) MUST be maintained, and the headless conformance corpus MUST pass under `asan`+`ubsan` and the concurrency suite under `tsan` in CI. | CI matrix entry; Soak, fuzz, or failure-injection run | core-1.0 | [SRC-C N-03] |
| AVUI-CPP-013 | vcpkg and Conan manifests MUST be maintained and built in CI from the same source tree as the embeddable source package. | Packaging/install test in CI | staged-1.0 | [SRC-C N-03, D-05] |
| AVUI-CPP-014 | Feature macros enabling C++20/23 facilities MUST be set by build-system compile checks under the `AVUI_HAVE_<STANDARD>_<FEATURE>` convention and MUST NOT change the stable C ABI surface, struct layouts, or handle semantics. | Build-matrix verification; ABI conformance test | core-1.0 | [SRC-C D-04]; [RAT §7] |
| AVUI-CPP-015 | The Unicode implementation MUST be ICU or reviewed bundled tables selected by the `AVUI_UNICODE` build option (`icu` or `bundled`); the selection MUST be recorded in the capability profile, bundled tables MUST declare their Unicode version and generator provenance, and both selections MUST pass the shared Unicode corpus with results identical to AVUI/Python. | Conformance parity suite (Unicode corpus); Specification review (table provenance) | core-1.0 | [SRC-C D-22, N-02, N-07] |

### 12.2 Embedding Contract

#### 12.2.1 Host ownership

AVUI/C++ is a library first: the embedding host owns the process [SRC-C N-04]. The host may own `main`, the logging stack, the filesystem, networking, and the scheduler; AVUI adapts to all five through explicit constructor/configuration parameters rather than global discovery. Three host-ownership prohibitions are normative through AVUI-CPP-016. First, AVUI must not permanently install global signal handlers: the only signal interaction permitted is the transient `SIGWINCH` self-pipe handler of [file 04, §5.1.7], installed at terminal acquisition, chained to any pre-existing handler, and restored at release; no other signal is touched, and no handler survives `TerminalSession` destruction. Second, AVUI must not mutate global locale or global `stdio` state: all locale-sensitive behavior (collation, number formatting, Unicode tables) is resolved through explicit locale/ICU objects held by the runtime context, so an AVUI call never changes the observable locale of host code running in the same process. Third, AVUI must not require ownership of `stdout` except while terminal mode is active: outside an acquired `TerminalSession`, the library writes nothing to `stdout`/`stderr` on the host's behalf; diagnostics go to the host-provided logging sink. Loading the library must itself be side-effect-free — static initialization performs no terminal, locale, signal, or stdio interaction (realizing retained item 6 of [file 03, §4.1.3] for C++), because shared-library load time is the host's least controllable moment.

Logging, filesystem, and network integration points are constructor-injected: a log sink callback (level, component, message, structured fields) replaces any default output; provider filesystem and network access is declared and performed by host-visible provider implementations, never by hidden global clients (the trust-posture consequences are owned by [file 14]). The scheduler boundary is §12.4.1: the host may drive `run_loop` from its own event loop or hand AVUI a thread.

#### 12.2.2 `TerminalSession` acquisition and release

Terminal control is an explicit, scoped resource. `avui::TerminalSession` is a move-only RAII object (AVUI-CPP-018): construction (or `acquire()` on a default-constructed session) negotiates terminal modes through the Backend of [file 04, §5.1.1] and binds the session to exactly one runtime context; destruction — or `release()`, which is idempotent — restores the prior terminal state in the order defined by the startup/shutdown ordering of [file 03, §4.3.3], and does so on every exit path including exceptions and partial startup failure. Acquiring a second session on the same terminal while one is active is an error surfaced as a structured `avui::Error` (category `runtime`, code `terminal.already_acquired`), never an assertion or a deadlock; this is the C++ enforcement surface of the single-writer invariant of [file 03, §4.2.1]. Managed suspension (`suspend()`/`resume()`) maps onto the suspension operation of [file 03, §4.1.6], including the full-repair repaint on resume.

**Worked example — minimal embedding with host-owned `main`.** A host application embeds AVUI, runs a declarative file, and restores the terminal safely on all paths:

```cpp
int main(int argc, char** argv) {
    host_log_init();                       // host owns logging
    avui::RuntimeOptions opts;
    opts.log_sink = &host_log;             // diagnostics go to the host
    avui::Runtime rt(opts);                // no terminal touched yet
    try {
        avui::TerminalSession term(rt, avui::TerminalOptions::detect());
        // terminal mode is now active; stdout belongs to AVUI
        auto app = avui::load_file(rt, "dashboard.yaml",
                                   avui::TrustProfile::restricted());
        int code = rt.run_loop();          // blocks until quit
        term.release();                    // idempotent; also in ~TerminalSession
        return code;
    } catch (const avui::Error& e) {
        // ~TerminalSession has already restored the terminal if acquired
        host_log(avui::LogLevel::error, "avui", e.what(), e.context_json());
        return 2;
    }
}
```

Step-by-step observable contract: (1) before `TerminalSession` construction, the host can verify `isatty(stdout)` and its own locale unchanged — the library has performed no terminal or locale interaction; (2) acquisition switches the terminal to application mode (alternate screen, raw input, negotiated input modes) exactly once, from the runtime context thread; (3) `load_file` builds the view tree under the restricted trust profile of [file 07] with no shell execution; (4) `run_loop()` returns only through the quit paths of [file 03, §4.3]; (5) whether the program exits normally, via `avui::Error`, or via partial startup failure, the destructor/restoration path runs before the host prints anything, so the host's final `host_log` line never interleaves with terminal control sequences; (6) after `release()`, the host owns `stdout` again and a second `TerminalSession` may be acquired cleanly.

**Table 12.3 — Normative requirements: embedding contract**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CPP-016 | AVUI/C++ MUST NOT permanently install global signal handlers, MUST NOT mutate global locale or global `stdio` state, and MUST NOT write to `stdout`/`stderr` except while a `TerminalSession` holds terminal mode; any transient signal handler MUST be installed at acquisition, chained, and restored at release. | Unit or property test (locale/signal/stdio invariant harness); Pseudo-terminal test with a VT parser | core-1.0 | [SRC-C N-04] |
| AVUI-CPP-017 | Loading the AVUI/C++ library and constructing a `Runtime` MUST have no terminal, locale, signal, or `stdio` side effects; all host integration points (log sink, filesystem, network, scheduler) MUST be explicit injected parameters. | Unit or property test (load-time invariant); API surface inspection | core-1.0 | [SRC-C N-04]; retained item 6 |
| AVUI-CPP-018 | `TerminalSession` MUST be a move-only RAII object whose acquisition occurs only through the Backend from the single-writer runtime context, whose `release()` is idempotent, and whose destructor restores the prior terminal state on every exit path including exceptions and partial startup failure. | Unit or property test (exception/partial-failure matrix); Pseudo-terminal test with a VT parser | core-1.0 | [SRC-C N-04]; retained item 9 |
| AVUI-CPP-019 | Acquiring a second `TerminalSession` on a terminal with an active session MUST fail with a structured `avui::Error` (`terminal.already_acquired`) and MUST NOT assert, abort, or corrupt the active session's state. | Unit or property test; Soak, fuzz, or failure-injection run | core-1.0 | [SRC-C N-04]; C-03 |

### 12.3 C ABI and Language Bindings

#### 12.3.1 C ABI contract

The stable C ABI is the foundation of every non-C++ binding (C-08, D-06; AVUI-ABI-001 in [file 01, §2.4.3]) and follows the ratified ownership, error, and change rules [RAT §7]. Its defining property is that nothing C++-specific crosses it: no C++ exceptions, no STL object ownership, no C++ type layout. Handles are opaque pointers to incomplete types; every handle type has a paired `avui_<type>_destroy`; strings are UTF-8 buffers with explicit lengths (embedded NULs permitted, invalid UTF-8 rejected with a structured error); callbacks carry a user-data pointer and are invoked only on documented threads; all input/output structs are versioned with an explicit leading `size` field so the ABI extends additively; and every fallible entry point reports through a structured error object rather than a bare integer.

**Schema 12.1 — C ABI header contract summary (normative skeleton, not the generated header)**

```c
/* Error object: owned by the callee until the next call on the same thread;
 * avui_error_copy transfers ownership to the caller. */
typedef struct {
  uint32_t    size;          /* in: sizeof(avui_error_t) — versioned struct  */
  int32_t     code;          /* stable string-mapped code, e.g. terminal.already_acquired */
  int32_t     category;      /* runtime | config | protocol | io | capability */
  int32_t     retryable;     /* 0 = final, 1 = retryable after correction      */
  const char* message;       /* UTF-8, length in message_len, callee-owned     */
  size_t      message_len;
  const char* context_json;  /* optional JSON object, callee-owned, may be NULL */
  size_t      context_json_len;
} avui_error_t;

typedef struct avui_runtime_s*   avui_runtime_h;    /* opaque handle */
typedef struct avui_session_s*   avui_session_h;    /* opaque handle */
typedef struct avui_app_s*       avui_app_h;        /* opaque handle */

uint32_t    avui_abi_version(void);   /* major<<16 | minor; additive within major */
avui_status avui_runtime_create(const avui_runtime_options_t* opts,
                                avui_runtime_h* out, avui_error_t* err);
void        avui_runtime_destroy(avui_runtime_h rt);          /* NULL-safe */
avui_status avui_terminal_acquire(avui_runtime_h rt,
                                  const avui_terminal_options_t* opts,
                                  avui_session_h* out, avui_error_t* err);
void        avui_session_release(avui_session_h s);           /* idempotent, NULL-safe */

/* Callback trampoline: user_data is caller-owned; the callback is invoked
 * only on the runtime (UI) thread of rt unless the registration says otherwise. */
typedef void (*avui_event_fn)(void* user_data,
                              const char* event_utf8, size_t event_len);
avui_status avui_on_event(avui_app_h app, const char* pattern, size_t pattern_len,
                          avui_event_fn fn, void* user_data, avui_error_t* err);
```

The skeleton's forward references — `avui_status`, `avui_runtime_options_t`, and `avui_terminal_options_t` — are defined in the generated header produced from this contract: `avui_status` is the status type whose non-success values are always paired with a filled `avui_error_t` (AVUI-ABI-007), and the two options structs are size-versioned input structs per AVUI-ABI-006. Naming on this surface is frozen by D-35 (ADR-0005): the generated header installs at `<prefix>/include/avui/avui_c.h`, and the C ABI symbol prefix is `avui_` — functions `avui_<object>_<verb>`, types `avui_<name>_t`, opaque handles `avui_<type>_h`, and the `avui_abi_version()` entry point of Schema 12.1 — exactly as the skeleton already spells them.

Ownership rules are caller-visible and uniform [RAT §7]: the caller owns every handle it receives from a create/acquire call and destroys it exactly once with the paired destroy function (destroy functions are NULL-safe and, where marked, idempotent); buffers passed *to* the ABI are borrowed for the duration of the call unless documented as retained; buffers received *from* the ABI are callee-owned and valid until the next call on the same thread, unless returned through an explicit `_copy` function. Callback trampolines are invoked only on the thread documented at registration (by default the runtime/UI thread, preserving the single-writer invariant for any callback that mutates UI state), and unregistering a callback guarantees no invocation after the unregister call returns. The ABI is versioned additively: `avui_abi_version` reports `major<<16 | minor`; new functions, new trailing struct fields (gated by `size`), and new error codes may be added within a major version, while any breaking change requires a new ABI major with a parallel symbol surface so both majors can coexist in one process.

**Table 12.4 — Public API classification and stability tiers**

| Surface tier | Contents | Stability rule | Consumer contract | Verification |
|---|---|---|---|---|
| Stable C ABI | `avui_c` functions, opaque handles, versioned structs (Schema 12.1) | Additive within an ABI major; breaking changes only via new ABI major with parallel symbol surface [RAT §7] | All bindings (§12.3.2) and C consumers | ABI conformance test |
| Public C++ API | Installed headers under `avui/` marked `AVUI_API`: `Runtime`, `TerminalSession`, `Application`, widgets, providers, commands, config loader | SemVer; source-compatible within a major; ABI stability not promised between C++ releases | C++ embedders (§12.2) | API surface inspection |
| Internal | `avui/detail/**`, all `src/**`, unexported symbols | No stability; excluded from install and from shared-library dynamic symbols (AVUI-CPP-011) | None — not consumable | API surface inspection |
| Generated bindings | Rust crate, Go module, C# assembly, Swift module | Derived from the stable C ABI (or `avui-host`, §12.3.3); track the ABI major they bind | Language consumers | Binding smoke test |

**Table 12.5 — Normative requirements: C ABI contract and API classification**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-ABI-002 | All cross-ABI state MUST be represented by opaque handles to incomplete types; no C++ type layout, STL object, or STL ownership MUST cross the ABI boundary. | ABI conformance test; API surface inspection | staged-1.0 | [SRC-C C-08, N-05]; [RAT §7] |
| AVUI-ABI-003 | Every handle type MUST have a paired explicit destroy function that is NULL-safe, MUST document caller ownership, and MUST be safe to call exactly once per owned handle (idempotent where marked). | ABI conformance test (ownership matrix); Unit or property test | staged-1.0 | [SRC-C C-08, N-05]; [RAT §7] |
| AVUI-ABI-004 | All strings crossing the ABI MUST be UTF-8 buffers with explicit lengths; embedded NULs MUST be preserved, and invalid UTF-8 MUST be rejected with a structured error rather than truncated or sanitized silently. | ABI conformance test (UTF-8 corpus); Unit or property test | staged-1.0 | [SRC-C C-08, N-05]; [RAT §7] |
| AVUI-ABI-005 | Every callback registration MUST carry a caller-owned user-data pointer, MUST document the invoking thread (default: the runtime/UI thread), and MUST guarantee no invocation after its unregister call returns. | ABI conformance test; Unit or property test (unregister race) | staged-1.0 | [SRC-C C-08, N-05]; [RAT §7] |
| AVUI-ABI-006 | Every input/output struct crossing the ABI MUST begin with an explicit `size` field and MUST extend only by appending fields, with the callee ignoring fields beyond the caller's declared size. | ABI conformance test (size-gated forward/backward cases) | staged-1.0 | [SRC-C C-08, N-05]; [RAT §7] |
| AVUI-ABI-007 | Every fallible ABI entry point MUST report failures through the structured error object of Schema 12.1 (code, category, retryability, message, optional JSON context); bare status integers alone MUST NOT be the only error channel. | ABI conformance test (error-object completeness) | staged-1.0 | [SRC-C C-08, N-05]; [RAT §7] |
| AVUI-ABI-008 | No C++ exception MUST propagate across the ABI; every entry point MUST catch all exceptions at the boundary and translate them into structured errors. | ABI conformance test (exception-injection); Soak, fuzz, or failure-injection run | staged-1.0 | [SRC-C C-08, N-05]; [RAT §7] |
| AVUI-ABI-009 | The ABI MUST be versioned as a packed major/minor integer (`major` shifted left 16, plus `minor`), changes within a major MUST be additive (new functions, size-gated trailing fields, new error codes), and a breaking change MUST ship as a new ABI major with a parallel symbol surface coexisting in one process. | ABI conformance test (dual-major load); Specification review | staged-1.0 | [SRC-C C-08, D-06]; [RAT §7] |
| AVUI-ABI-010 | The `avui_c` facade MUST be the canonical binding definition from which the C header and the language bindings of §12.3.2 are generated or mechanically maintained, so no binding hand-encodes ABI details. | Binding smoke test; Specification review (generation pipeline) | staged-1.0 | [SRC-C C-08, N-05, D-06] |
| AVUI-API-003 | Every installed C++ header MUST be classified into exactly one tier of Table 12.4, and internal headers MUST NOT be installed or reachable from installed headers' public interfaces. | API surface inspection (install-tree audit) | core-1.0 | [SRC-C N-03, D-05] |
| AVUI-API-004 | The public C++ API MUST be SemVer-versioned: source-compatible within a major release, with deprecations marked for at least one minor release before removal. | API surface inspection; Specification review | core-1.0 | [SRC-C D-05]; retained item 153 |
| AVUI-API-005 | The public C++ API surface that participates in parity (runtime, widgets, providers, commands, config) MUST expose semantics identical to the AVUI/Python public API for every scenario in the parity suite, with naming allowed to follow C++ idioms. | Conformance parity suite; API surface inspection | core-1.0 | [SRC-C C-01, D-34, N-07] |
| AVUI-API-006 | Every new public symbol introduced by a DESIGN-ratified feature MUST enter its runtime's api-surface manifest classified provisional in the same change set, with reference documents regenerated; promotion to stable MUST require both-runtime evidence; a feature whose manifest, profile-allowlist, or doctor/inspector surface is not updated in the same change set MUST NOT be marked Done. | API surface inspection; Specification review | core-1.0 | retained item 153; D-05; ratified from DESIGN 01 (2026-12-12) |

#### 12.3.2 Binding mechanism matrix

Bindings are provided for C, Rust, Go, C#, and Swift (D-07). C is the canonical generated binding; Rust, C#, and Swift bind in-process over the C ABI; Go supports both an in-process cgo binding and a pure-Go binding over the out-of-process host protocol of §12.3.3, with the pure-Go host binding the recommended default for isolation-sensitive applications [RAT §7]. "Recommended default" is a documented posture, not a restriction: cgo remains supported where in-process performance dominates and the host accepts shared-address-space lifetime hazards.

**Table 12.6 — Binding mechanism matrix**

| Language | Mechanism | Process mode | Isolation posture | Release applicability | Provenance |
|---|---|---|---|---|---|
| C | Generated header + link against `avui_c` | In-process | Shared address space; caller obeys ownership rules | staged-1.0 | [SRC-C C-08, D-07] |
| Rust | `avui-sys` crate (generated FFI) plus a safe RAII/ownership wrapper crate | In-process | Type-encoded ownership; unsafe confined to `avui-sys` | staged-1.0 | [SRC-C C-08, D-07] |
| Go | `cgo` wrapper over `avui_c`, or pure-Go module over `avui-host` (recommended default for isolation-sensitive applications) | In-process (cgo) or out-of-process (pure-Go) | cgo: shared address space; pure-Go: process boundary with framed envelope | staged-1.0 | [SRC-C C-08, D-06, D-07]; [RAT §7] |
| C# | P/Invoke declarations over `avui_c` with `SafeHandle`-based ownership | In-process | Finalizer-guarded handles; structured errors as exceptions | staged-1.0 | [SRC-C C-08, D-07] |
| Swift | C interop via the Clang importer over the generated C header | In-process | ARC-managed wrappers over opaque handles | staged-1.0 | [SRC-C C-08, D-07] |

Each binding ships with a smoke suite that exercises handle create/destroy symmetry, callback delivery on the documented thread, structured-error mapping into the host language's error idiom, and one headless golden scenario from the parity corpus (§12.5.2). A binding that passes compilation but fails ownership or error mapping is not a deliverable.

**Table 12.7 — Normative requirements: language bindings**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-ABI-011 | The Rust binding MUST be delivered as a generated `avui-sys` FFI crate plus a safe wrapper encoding handle ownership in types, with all `unsafe` code confined to the FFI crate. | Binding smoke test; Specification review | staged-1.0 | [SRC-C C-08, D-07] |
| AVUI-ABI-012 | The Go binding MUST offer both a cgo in-process module and a pure-Go module over `avui-host`, and MUST document the pure-Go host binding as the recommended default for isolation-sensitive applications. | Binding smoke test (both modes); Specification review | staged-1.0 | [SRC-C C-08, D-06, D-07]; [RAT §7] |
| AVUI-ABI-013 | The C# binding MUST bind over `avui_c` via P/Invoke with `SafeHandle`-based handle ownership and MUST map structured error objects to typed exceptions. | Binding smoke test | staged-1.0 | [SRC-C C-08, D-07] |
| AVUI-ABI-014 | The Swift binding MUST bind via C interop over the generated C header with ARC-managed wrappers, and MUST NOT require consumers to call raw destroy functions. | Binding smoke test | staged-1.0 | [SRC-C C-08, D-07] |

#### 12.3.3 Out-of-process `avui-host` protocol

For Go and for safety-sensitive hosts that cannot accept shared ABI/lifetime hazards, AVUI ships an out-of-process host mode [SRC-C N-05, D-06]. The architecture is fixed by ownership boundaries, not redefined here: `avui-host` is a *consumer* of the shared framed envelope specified in [file 03, §4.2.6] (Schema 4.1; AVUI-RUN-018) with the peer role `host-client`, and its `HOST_OP` frames carry the serialized control-plane value envelopes (operation envelopes `avui.control/v1`) of [file 10, §11.3.1] (Schema 11.1; AVUI-CTL-015) [RAT §7]. This chapter adds no wire format, no framing variant, and no envelope field; payload encodings follow the file 03 negotiated `json`/`msgpack`/`cbor` payload-encoding negotiation. MCP and AHP wire formats remain external protocol formats owned by file 10 and are never tunneled through the internal envelope [RAT §6].

The realization obligations specific to the C++ deliverable are lifecycle and failure semantics. The embedding library spawns `avui-host` as a child process (anonymous pipe pairs or stdio transport per [file 03, §4.2.6]), performs version negotiation of the framed envelope before any operation envelope is exchanged, and exposes the resulting session through the same handle model as the in-process ABI so pure-Go consumers see one API across both modes. Failure isolation is the point of the mode and is therefore specified precisely: if `avui-host` crashes or violates the protocol, the embedding side receives a structured error (`category=io`, `code=host.lost`) on every outstanding and subsequent operation, and its own process state is unaffected; if the embedding side dies, `avui-host` detects transport closure and shuts down, restoring any terminal it owns, within the worker-join shutdown grace of [file 03, §4.3.3] (step 4: join up to the shutdown grace, default 3 s, before terminate/kill escalation) — a lifecycle grace bound distinct from the RAT §10 performance ceiling of graceful shutdown ≤ 2 s after cancellation grace (AVUI-ABI-016). Malformed frames are handled exactly as the file 03 malformed-frame rules specify; `avui-host` adds no permissive parsing of its own. Because `avui-host` owns the terminal in this mode, it is bound by the same single-writer rules as an in-process runtime (AVUI-RUN-024).

**Table 12.8 — Normative requirements: out-of-process `avui-host`**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-ABI-015 | `avui-host` MUST use the framed envelope of [file 03, Schema 4.1] verbatim and MUST carry control-plane operation envelopes of [file 10, Schema 11.1] in `HOST_OP` frames; it MUST NOT define additional framing, envelope fields, or wire formats, and MUST NOT tunnel MCP/AHP wire formats. | Unit or property test (framed-envelope round-trip over `avui-host`); Specification review | staged-1.0 | [SRC-C N-05, D-06]; [RAT §6, §7] |
| AVUI-ABI-016 | On `avui-host` crash or protocol violation the embedding side MUST receive structured `host.lost` errors on all outstanding operations with its own process state unaffected; on transport closure `avui-host` MUST shut down and restore any owned terminal within the worker-join shutdown grace of [file 03, §4.3.3] (default 3 s), a lifecycle grace distinct from the RAT §10 post-cancellation-grace shutdown ceiling (≤ 2 s). | Soak, fuzz, or failure-injection run; Pseudo-terminal test with a VT parser | staged-1.0 | [SRC-C N-05, D-06]; retained item 9; [RAT §7] |

### 12.4 Runtime and Backend Realization

#### 12.4.1 C++ concurrency realization

The C++ realization of the language-neutral concurrency rule (C-03; [file 03, §4.2.2]) is explicit rather than ambient: there is no hidden global event loop and no implicitly started thread. The realization surface is:

1. **`run_loop`**. `avui::Runtime::run_loop()` runs the runtime queue of [file 03, §4.4] on the calling thread until quit; it is the only context from which frames are committed. `run_loop_once()`/`poll()` variants let a host-owned scheduler pump the queue incrementally, which is how hosts that own their event loop (game engines, existing tool loops) embed without ceding the thread.
2. **`post_to_ui`**. A thread-safe, bounded entry point that moves a callable onto the runtime queue; it is the *only* legal path for worker results to reach UI state. Queue bounds, overflow policy (shed/coalesce/fail by event class), and fairness follow [file 03, §4.4]; the C++ API makes the bound explicit per registration instead of hiding an unbounded queue.
3. **`spawn_worker`**. `rt.spawn_worker(scope, fn)` runs `fn` on the runtime's bounded worker pool and returns a future-like handle; workers compute, fetch, parse, and supervise subprocesses but never draw, per the single-writer invariant. Worker lifetimes attach to the scope/cancellation tree of [file 03, §4.4.2–4.4.3] (scoped tasks plus the scope/cancellation matrix): cancelling a scope cancels its workers, and `run_loop` never returns while a live scope holds unfinished work without an explicit detach.
4. **Futures and coroutines.** Where the toolchain provides them (C++20 coroutines behind the feature macros of §12.1.3), asynchronous composition uses awaitable task types that complete on the runtime queue; at the C++17 floor the same operations are expressed through future/continuation handles with identical completion-context guarantees. Completion always lands on the runtime queue via `post_to_ui` — never directly on a worker.

Enforcement of the single-writer invariant has the two layers defined by [file 03, §4.2.1] (AVUI-RUN-014): by construction, because the terminal/output transaction is reachable only from runtime-context objects that are not `thread_local`-shareable and `post_to_ui` is the only cross-thread door; and by runtime assertion, because debug and test builds tag the writer thread at `run_loop` entry and assert on any canvas/output-transaction access from another thread (the `tsan` preset of §12.1.2 is the CI enforcement vehicle). Widget-owned terminal threads remain forbidden (C-03): no public C++ API hands a widget a thread, a file descriptor for the terminal, or the output transaction.

#### 12.4.2 C++ backend realization

The C++ backend family realizes the backend contract of [file 04, §5.1.1] (AVUI-BCK-004) and ships all four reference backends (D-10, C-07):

1. **Headless.** The default for CI, golden tests, and embedding validation: a deterministic in-memory backend whose output is the DisplayList diff itself, serializable for the golden display-list comparisons of §12.5.2. It implements the full capability profile schema with explicitly declared (not silently absent) capabilities.
2. **Direct ANSI/VT.** A dependency-free backend emitting VT sequences directly [SRC-C N-31], sharing the same cell/run transaction contract as every other backend; it is the default POSIX backend and the preferred path on Windows Terminal, and it avoids curses global state entirely (C-07).
3. **Windows Console/ConPTY/VT.** First-class per D-11 and the Windows plan [SRC-C N-32]: VT processing is preferred when the console supports it; the legacy console API is the documented fallback, mapping the output transaction onto console buffer writes and reading console input events directly, with the capability profile honestly reporting the reduced feature set ([file 04, §5.1.5]). Process-tree supervision uses job objects rather than POSIX signal assumptions; resize and mouse arrive as console input events — no fake `SIGWINCH` semantics [SRC-C N-32]. Windows tiering and the required test coverage follow [file 04, §5.1.5] and [file 14].
4. **Optional ncurses/terminfo.** A compatibility backend for exotic terminals where terminfo data materially improves behavior. It is strictly optional: `avui_core` never links curses (AVUI-CPP-002), the ncurses backend is its own build option, and no other backend requires curses state — per C-07, ncurses must never be the only path.

All four backends consume the same DisplayList diff transaction, expose the immutable per-frame capability profile of [file 04, Schema 5.1] (`avui.caps/v1`), and run the same backend conformance suite with declared capability differences only. Backend selection is explicit (`TerminalOptions::backend`) or auto-detected in the documented order — headless override, Windows VT/ConPTY on Windows, direct ANSI/VT on POSIX, ncurses fallback where enabled — and the selected backend and its declared profile are recorded in runtime diagnostics ([file 03, §4.5]).

**Table 12.9 — Normative requirements: C++ runtime and backend realization**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CPP-020 | The C++ runtime MUST expose explicit `run_loop`, `post_to_ui`, and `spawn_worker` primitives with no hidden global event loop and no implicitly started threads; `post_to_ui` MUST be the only cross-thread path into UI state and MUST be bounded with explicit overflow policy. | API surface inspection; Unit or property test (queue bounds/overflow) | core-1.0 | [SRC-C C-03]; retained item 14 |
| AVUI-CPP-021 | Worker lifetimes MUST attach to the scope/cancellation tree of [file 03, §4.4.2–4.4.3], and asynchronous completions (futures at C++17, coroutines where available) MUST complete on the runtime queue via `post_to_ui`, never directly on a worker. | Unit or property test (cancellation/completion-context); CI matrix entry (`tsan` preset) | core-1.0 | [SRC-C C-03, D-04] |
| AVUI-CPP-022 | The C++ API MUST enforce the single-writer invariant by construction (output transaction reachable only from runtime-context objects) and MUST assert writer-thread affinity on canvas/output access in debug and test builds; widget-owned terminal threads MUST NOT be expressible through the public API. | Unit or property test (affinity assertions); CI matrix entry (`tsan` preset); API surface inspection | core-1.0 | [SRC-C C-03]; retained item 14 |
| AVUI-CPP-023 | The C++ build MUST ship headless, direct ANSI/VT, and Windows Console/ConPTY/VT backends plus an optional ncurses/terminfo backend, all consuming the same DisplayList diff transaction and all exposing the capability profile of [file 04, Schema 5.1] as `avui.caps/v1`. | Backend conformance suite; Schema validation test | core-1.0 | [SRC-C C-07, D-10, N-31] |
| AVUI-CPP-024 | The Windows backend MUST prefer VT processing with a documented legacy-console fallback, MUST use job objects for process-tree supervision and console input events for resize/mouse, and MUST NOT assume POSIX signal semantics. | Backend conformance suite (Windows tier); CI matrix entry | core-1.0 | [SRC-C D-11, N-32] |
| AVUI-CPP-025 | The ncurses/terminfo backend MUST be a separate build option; no core, render, or config target MUST link curses, and no other backend MUST require curses state. | Build-target inspection (link audit); Backend conformance suite | core-1.0 | [SRC-C C-07, D-10] |

### 12.5 Feature Gating and Conformance

#### 12.5.1 MCP/AHP as optional C++ build targets

The external agent-control feature layer is optional in the C++ build at two distinct levels, matching D-27 and N-46: it is *disabled by default at runtime* (the enablement keys and trust posture are owned by [file 07] and [file 10, §11.1]), and it is *removable at link time* — the MCP adapter builds as `avui_mcp` and the AHP adapter as `avui_ahp`, each depending only on the protocol-neutral control-plane API of [file 10, §11.2] (AVUI-CTL-011), and a minimal embedded build excludes both targets entirely with no dangling references, no stubbed behavior differences, and no loss of conformance. Removability is a link property, not an `#ifdef` scattering: the core, render, terminal, config, CLI, and C ABI targets build, pass the full parity corpus of §12.5.2, and pass ABI conformance with the adapters absent. This is the C++ realization of "independently removable for minimal embedded builds" [SRC-C N-46]; the Python-side gating mechanism (extras/plugins) is owned by [file 12].

#### 12.5.2 C++ parity suite

Parity with AVUI/Python is a release gate, not an aspiration (D-34) [SRC-C N-07]. The C++ implementation runs, in its headless backend, the same shared conformance artifacts as the Python implementation (AVUI-CPP-028): the headless scenario set, the declarative config corpus (valid and invalid), the golden display lists of [file 04], the Unicode corpus of §12.1.3, the parser corpus (events per [file 04, §5.6.4], selectors and predicates per [file 08, §9.2]), and the acceptance scenarios of [file 15]. The artifacts are shared files, not per-language reimplementations (N-02): both languages consume the same JSON configs, the same golden display-list documents, and the same corpus directories, and both report results against the same scenario identifiers in the file 15 traceability matrix.

Divergence is permitted only where it is declared: any difference in behavior between the C++ and Python runs of the parity corpus is recorded as a capability difference in the capability profile (`avui.caps/v1`, [file 04, Schema 5.1]) and, where it concerns the control plane, in the cross-language capability profile of [file 10, Schema 11.3] (AVUI-CPP-029). An undocumented divergence — a golden display list that differs without a capability entry, a config accepted by one language and rejected by the other without a declared difference — is a conformance failure in whichever implementation deviates from the language-neutral semantics of files 02–10. Per D-34, parity (same control model, schemas, capability IDs, errors, and conformance suite in both implementations) is a precondition for the stable 1.0 release; the CI gate blocks any change that reduces parity-suite agreement.

**Table 12.10 — Normative requirements: feature gating and conformance**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CPP-026 | The MCP and AHP adapters MUST be delivered as separate C++ build targets (`avui_mcp`, `avui_ahp`) depending only on the protocol-neutral control-plane API, and MUST be disabled by default at runtime. | Build-target inspection; Protocol conformance test (MCP/AHP) | optional-capability | [SRC-C N-46, D-27, D-28] |
| AVUI-CPP-027 | A minimal embedded build MUST exclude `avui_mcp` and `avui_ahp` entirely at link time, and the remaining targets MUST build and pass the full parity corpus and ABI conformance with the adapters absent. | Build-matrix verification; Conformance parity suite | core-1.0 | [SRC-C N-46, D-27] |
| AVUI-CPP-028 | The C++ implementation MUST execute the shared parity suite — identical headless scenarios, config files, golden display lists, Unicode corpus, parser corpus, and acceptance scenarios as AVUI/Python — from the shared artifact set, reporting results against the same scenario identifiers. | Conformance parity suite; CI matrix entry | core-1.0 | [SRC-C N-07, N-02, D-34] |
| AVUI-CPP-029 | Any behavioral difference between the C++ and Python parity runs MUST be declared as a capability difference in the capability profile (and the file 10 cross-language profile where applicable); an undocumented divergence MUST be treated as a conformance failure. | Conformance parity suite; Schema validation test | core-1.0 | [SRC-C N-07, D-34] |
| AVUI-CPP-030 | Parity-suite agreement (same control model, schemas, capability IDs, errors, and conformance results across both implementations) MUST gate the stable 1.0 release, and CI MUST block changes that reduce agreement. | Conformance parity suite; Delivery-pipeline inspection | core-1.0 | [SRC-C D-34] |

For the file 15 traceability matrix, the reserved ID remainders of this chapter's ranges are recorded here without allocating new requirements: this chapter allocates AVUI-CPP-002…030, AVUI-ABI-002…016, and AVUI-API-003…006; AVUI-CPP-001 and AVUI-ABI-001 are allocated in [file 01, §2.4.2–2.4.3], and AVUI-API-001…002 are allocated in [file 02]. All remaining numbers in the AVUI-CPP, AVUI-ABI, and AVUI-API ranges are unallocated and reserved.

### 12.6 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-09-01 | Initial draft of chapter 12 per outline §12 and ratifications: six-target build matrix with link-level dependency invariants (Table 12.1); packaging contract (CMake export, pkg-config, vcpkg/conan, static/shared, embeddable source, symbol visibility, sanitizer presets); C++17 floor with feature-macro and Unicode-dependency rules (§12.1.3); host-ownership embedding contract and RAII `TerminalSession` with the minimal-embedding worked example (§12.2); C ABI contract with normative header skeleton (Schema 12.1), public API classification tiers (Table 12.4), binding mechanism matrix (Table 12.6), and `avui-host` as consumer of the file 03 framed envelope and file 10 operation envelopes (§12.3); C++ concurrency and four-backend realization (§12.4); MCP/AHP optional build targets and the C++ parity suite with declared-difference rule (§12.5). | AVUI-CPP-002…030, AVUI-ABI-002…016, AVUI-API-003…005 | writing swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass: verification-method fields normalized to the [file 00, §1.3.1] registry (27 rows: case variants capitalized; shortened forms (`unit test`, `headless golden test`, `soak run`) and unregistered phrases mapped to the least-semantics-changing registered phrases; qualifiers preserved). No normative statement, applicability, or provenance changed. | AVUI-CPP-004, AVUI-CPP-005, AVUI-CPP-006, AVUI-CPP-009, AVUI-CPP-012, AVUI-CPP-015, AVUI-CPP-016, AVUI-CPP-018, AVUI-CPP-019, AVUI-ABI-003, AVUI-ABI-004, AVUI-ABI-005, AVUI-ABI-008, AVUI-ABI-009, AVUI-ABI-010, AVUI-API-004, AVUI-ABI-011, AVUI-ABI-012, AVUI-ABI-015, AVUI-ABI-016, AVUI-CPP-020, AVUI-CPP-023, AVUI-CPP-025, AVUI-CPP-026, AVUI-CPP-027, AVUI-CPP-029, AVUI-CPP-030 | integration swarm / orchestrator |
| 1.0.0-draft.1 | 2026-12-12 | R0 governance batch: ratified the DESIGN 01 row AVUI-API-006 into Table 12.5 (api-surface manifest lifecycle, provenance qualified "ratified from DESIGN 01 (2026-12-12)"); allocation note updated to AVUI-API-003…006; spec version bumped to 1.0.0-draft.1. | AVUI-API-006 | R0 governance batch / orchestrator |
