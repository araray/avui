# Developing AVUI on Windows

[![Which build is running?](../assets/diagrams/release.svg)](../assets/diagrams/release.png)

AVUI builds and tests natively on Windows with two toolchains — Visual
Studio 2026 (MSVC) and clang-cl — against [vcpkg](https://vcpkg.io)
dependencies. The native suite runs at 99.8% on Windows (2222/2226; the
remainder is one documented environmental family), and the Python suite
at 99.5% on CPython 3.13.

This guide records the verified setup, the test matrix, and the honest
list of what still differs from the Linux hosts.

## Toolchain

| Piece | Verified option | Notes |
|---|---|---|
| Compiler (primary) | Visual Studio 2026 Community, MSVC 14.51 | generator `Visual Studio 18 2026` |
| Compiler (second) | clang-cl | `-T clangcl` uses VS's bundled clang 22; a standalone LLVM older than ~19 cannot compile against the VS 2026 STL |
| Build system | CMake ≥ 3.26 (4.3 verified) | Ninja optional for single-config builds |
| C++ dependencies | vcpkg classic mode | `nlohmann-json`, `yaml-cpp` (x64-windows triplet) |
| Python | CPython 3.11–3.13 | pyenv-win works; `pip install -e python[dev]` |

## One-time setup

```powershell
# 1. dependencies (classic-mode vcpkg; any location works)
git clone --depth 1 https://github.com/microsoft/vcpkg.git c:\dev\vcpkg
c:\dev\vcpkg\bootstrap-vcpkg.bat
c:\dev\vcpkg\vcpkg.exe install nlohmann-json yaml-cpp --triplet x64-windows

# 2. clone (byte-faithful checkout is enforced by .gitattributes; set this
#    so a global core.autocrlf=true cannot corrupt corpora either way)
git clone git@github.com:araray/avui.git c:\dev\avui
git -C c:\dev\avui config core.autocrlf false

# 3. configure + build (MSVC)
cmake -S c:\dev\avui -B c:\dev\avui\build -G "Visual Studio 18 2026" -A x64 `
  -DCMAKE_TOOLCHAIN_FILE=c:/dev/vcpkg/scripts/buildsystems/vcpkg.cmake `
  -DVCPKG_TARGET_TRIPLET=x64-windows
cmake --build c:\dev\avui\build --config Debug --parallel

# 4. run the suite
ctest --test-dir c:\dev\avui\build -C Debug
```

The clang-cl build is the same configure with `-T clangcl` appended to
the generator arguments.

## Running applications

```powershell
.\build\cpp\Debug\avui-run.exe run examples\hello.yaml --render-once
.\build\cpp\Debug\avui-run.exe doctor
python -m avui run examples\hello.yaml --render-once   # after pip install
```

Interactive acquisition works through the tiered Windows backend
(VT-preferred / ConPTY / legacy console); render-once, validation,
`explain-layout`, and `doctor` are pipe-safe exactly as on Linux.

## The test matrix and what remains

Both suites are CI-free by owner policy and run locally:

| Suite | Linux x86_64 | Linux aarch64 | Windows (MSVC) |
|---|---|---|---|
| Native (`ctest`) | 2207/2207 | green | 2222/2226 |
| Python (`pytest`) | 3160+ passed | green | 3164 passed |
| Acceptance packs | 20 green | 20 green | POSIX PTY packs skip |

Windows notes, in the order you will meet them:

- **The four remaining native failures are one family**: the
  `WindowsConptyNative` tests. A standalone probe shows the
  pseudoconsole attaches (its initialization sequences arrive on the
  host pipe) but hosted child stdio reaches the parent console instead.
  Machines with endpoint agents that hook `CreateProcess` (e.g. Avecto
  Privilege Guard / `PGHook.dll`) are the prime suspect; re-check from an
  interactive session without the broker before touching the backend.
- **Allocation-failure injection is GCC/Clang-only**: throwing from a
  budget-exhausted `operator new` deadlocks the MSVC debug heap because
  MSVC allocates exception objects and unwinding state through `operator
  new`. The two ABI tests are gated off `_MSC_VER` with that reason;
  the containment contract stays proven on the other hosts.
- **POSIX-only surfaces skip, they don't silently pass**: PTY-based
  suites (`test_exit_matrix`, `test_terminal_recovery`, the Python
  `fcntl`/`termios`/`pty` modules) and the curses backend. Their Windows
  counterparts are the tiered-backend tests and the ConPTY family above.
- **File semantics that differ by design**: locks are byte-range at a
  fixed far offset (the flock-faithful form — POSIX never blocks
  readers, so AVUI's Windows locks don't either); world-writable
  detection is an Everyone-write DACL audit; `_isatty` lies for the NUL
  device, so terminal probes use `GetConsoleMode`.

## Porting rules the tree follows

These are the conventions every Windows-aware fix in the tree obeys;
follow them when extending:

1. **`windows.h` is included through `avui/portable/windows.hpp`** —
   lean, `NOMINMAX`, and `#undef ERROR` (wingdi's `ERROR` macro collides
   with `Availability::ERROR`). Never include `<windows.h>` directly.
2. **Share modes must allow what other holders do** — a reader that
   wants to coexist with the active writer shares read *and* write;
   `FlushFileBuffers` needs `GENERIC_WRITE`.
3. **CRLF is data, not corruption** — canonical artifacts are written
   `newline="\n"` (LF-locked); parsers collapse CRLF to one newline
   before parsing; the byte-compared corpora are pinned by
   `.gitattributes` (`* -text`).
4. **Path spellings are normalized** — recorded origins/diagnostics use
   native separators (`make_preferred`); cross-runtime fixtures compare
   `as_posix()`.
5. **Range-for over a returned temporary is unrolled** into a named
   local (`const auto snapshot = corpus(); for (… : snapshot.at(…))`) —
   the iterator-into-temporary form is legal but MSVC rejects it.

## Cross-references

- [portability.md](portability.md) — the platform tiers, degradation
  ladder, and the evidence-per-platform table.
- [observability.md](observability.md) — `doctor` on every host.
- [quick reference](../reference/quick-reference.md) — the one-page
  cheat sheet, valid on all platforms.
