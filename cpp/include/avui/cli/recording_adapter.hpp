// Standalone record/replay CLI command adapters (AVUI-CLI-010, AVUI-CLI-003,
// ADR-0003 §6) — the native counterpart of python/avui/cli_recording.py.
//
// This module is deliberately isolated from cpp/apps/cli (the central
// dispatcher): the integrator registers the command entries below on the
// shared `record`/`replay`/`run` surface. It owns the Table 8.10/8.11 option
// models, the explicit-path/stdin rules, the singular positional/flag
// contract (mixing `record <config> PATH` and `run --record PATH` spellings
// in one invocation is a usage error, exit 2), safe overwrite (silent
// overwrite is a defect), text/JSON record and replay metadata (SER-024),
// the real-reconstruction replay engine (never display-list echoing), the
// stable AVUI-CLI-003 exit categories for the ADR-0003 §6 outcome set, and
// the terminal-acquisition rule: verification replay never touches the
// terminal; only interactive scrub acquires it (through the injected hooks).
//
// The record path reaches the recording runner only through the explicitly
// installed recording-runner hook — the same installation pattern as the
// dispatcher's runner entry. The executable below provides the shipped
// headless runner; an integrator's interactive runner replaces it through
// the same hook. No ambient execution happens in this module.
#pragma once

#include <functional>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/persistence/recording.hpp>
#include <avui/render/style.hpp>

namespace avui::cli::recording {

// Exit categories of AVUI-CLI-003 (same values as the central dispatcher).
inline constexpr int kExitSuccess = 0;
inline constexpr int kExitContentFailure = 1;
inline constexpr int kExitUsageFailure = 2;

// Explicit installation seam for the interactive recording runner. The
// integrator's runner executes the validated application with recording
// enabled (terminal acquisition happens there, never in this module) and
// returns the finalized recording metadata.
//
// The invocation carries the full run-flag surface (Table 8.10): `record
// CONFIG PATH <flags>` is defined as exactly `run CONFIG --record PATH
// <flags>`, so every run flag the runner can honor rides the invocation
// after CLI-surface validation. The shipped headless runner applies the
// same posture `run` derives from its flags: assignments and the strict
// switches into validation, trust/profile/no-shell into security (the
// allowlisted grant only under an explicit trusted stance), fps/ascii/
// theme/persistence into the host config, colors into the headless
// backend's capability discovery, plugin discovery through the same
// loader `run` uses (same stderr diagnostics), and strict-stdio into the
// host session config — inert on the headless runner's own backend (the
// runtime skips the guard for a headless backend) but live for an
// integrator's terminal-owning runner.
struct RecordInvocation {
  std::filesystem::path config;
  std::filesystem::path recording_path;
  // Optional `--fps` override of the document's target frame rate,
  // validated to the host's [1, 120] bounds at the CLI surface. Nullopt
  // keeps the document's effective_settings.target_fps.
  std::optional<std::uint32_t> target_fps;
  // `--set KEY=VALUE` assignments: JSON-typed values, last-wins per key
  // (run's exact parsing).
  std::map<std::string, nlohmann::json> assignments;
  bool no_shell = false;
  std::optional<std::string> profile; // `--profile NAME`
  // `--trust` spelling, already validated against the stance list; the
  // runner converts it (absent keeps the restricted default).
  std::optional<std::string> trust;
  std::optional<std::string> theme; // `--theme NAME|PATH`
  std::optional<std::filesystem::path> state; // `--state PATH`
  bool no_persist = false;
  std::vector<std::filesystem::path> plugin_paths; // `--plugin-path`, ordered
  bool hardened_plugins = false;
  bool strict = false;
  bool strict_stdio = false;
  bool ascii = false;
  // `--colors` spelling, already validated against the run surface's
  // closed vocabulary ("auto" keeps no override).
  std::optional<avui::ColorLevel> colors;
};

using RecordingRunner = std::function<avui::persistence::RecordingMetadata(
    const RecordInvocation &)>;

void install_recording_runner(RecordingRunner runner);
void clear_recording_runner();

// The built-in headless recording runner (ADR-0003 §6): executes the
// validated application on the deterministic in-memory backend under the
// same load posture `run` derives from its flags (restricted
// trust/profile unless elevated by an explicit --trust), capturing
// frames, capabilities, and provider samples exactly like the repo record
// harnesses. Terminal-free by construction — nothing on this path reads
// stdin, so `record` completes with no TTY anywhere.
avui::persistence::RecordingMetadata headless_recording_runner(
    const RecordInvocation &invocation);

// Interactive-scrub hooks. The default hooks acquire a real terminal
// (cbreak mode on a live TTY pair); tests inject scripted hooks. Verification
// replay never constructs or calls any of these.
struct ScrubHooks {
  // Returns false when no live terminal is available (usage fault).
  std::function<bool()> acquire;
  // Blocking one-key read; "" signals EOF.
  std::function<std::string()> read_key;
  // Presents stored frame `index` of `count` (already rendered plain text).
  std::function<void(std::size_t index, std::size_t count,
                     const std::string &plain_text)>
      present;
};

// `record CONFIG PATH <flags>` — defined as exactly `run CONFIG
// --record PATH <flags>` (Table 8.10): accepts the run flag surface
// (`--set`, `--no-shell`, `--profile`, `--trust`, `--theme`,
// `--state`, `--no-persist`, `--plugin-path`, `--hardened-plugins`,
// `--strict`, `--strict-stdio`, `--ascii`, `--colors`, `--fps`,
// `--format`, `--force`); the crash-artifact flags
// `--crash-report`/`--export-diagnostics` are recognized and then
// refused with run's --safe-mode requirement (a crash flag riding on
// `--safe-mode` hits the recording refusal instead), and
// `--render-once`/`--safe-mode` are recognized and then refused with
// run's exact sentence. Returns the process exit code.
int record_command(int argc, char **argv,
                   const RecordingRunner *runner_override = nullptr);

// `replay PATH [--replay-mode {auto,stored,reconstruct}] [--interactive]
// [--trust S] [--ascii] [--colors T] [--format json|text]` — defined as
// exactly `run --replay PATH`; the run-only `--fps` stays rejected here.
int replay_command(int argc, char **argv, const ScrubHooks *hooks = nullptr);

// The recording surface of `run`: `run [CONFIG] --record PATH` /
// `run --replay PATH [replay flags]`. The record branch takes the same
// full run-flag surface as the standalone `record` spelling; the replay
// branch keeps rejecting every run flag (including the run-only `--fps`)
// as a usage fault (exit 2) before anything executes, and the guard
// enforces the singular positional/flag contract of Table 8.10.
int run_recording_command(int argc, char **argv,
                          const RecordingRunner *runner_override = nullptr,
                          const ScrubHooks *hooks = nullptr);

} // namespace avui::cli::recording
