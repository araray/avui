// Validated configuration reload classification and transaction engine —
// AVUI-CFG-023 (file 07 §8.3.4) and ADR-0002 D1-D5 (native side).
//
// The engine owns the server-side half of the `config.reload` operation:
// candidate preparation through the ordinary ten-stage inert pipeline,
// deterministic canonical dot-path diffing, classification of every
// change into the four closed ADR-0002 D4 classes, a bounded
// deterministic plan, and one writer-serialized atomic transaction with
// admission/final-action authority rechecks, cooperative cancellation,
// exhaustive rollback, and honest escalation. Reports never carry raw
// secret values (redaction before retention, AVUI-DAT-040).
//
// The engine never touches the CLI dispatcher or the central runtime
// host: the host integrates by implementing `ReloadTarget` (the narrow
// integration interface recorded for the batch integrator). Failures
// ride the canonical `avui::Error` root with stable codes; process-fatal
// conditions are never contained.
#pragma once

#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <vector>

#include <avui/core/error.hpp>
#include <nlohmann/json.hpp>

namespace avui::config {

// Closed delta classification set (ADR-0002 D4).
enum class ReloadClassification : std::uint8_t {
  LiveSafe,
  ProviderRestart,
  ViewRebuild,
  RestartRequired,
};

const char *reload_classification_name(ReloadClassification classification);

// Bounds (ADR-0002 D4/D11).
inline constexpr std::size_t kMaxReloadChangeEntries = 4096;
inline constexpr std::size_t kMaxReloadDiagnostics = 256;
inline constexpr std::size_t kMaxReloadDetailScalars = 256;
inline constexpr std::size_t kMaxReloadPathBytes = 1024;

struct ReloadChange {
  std::string path;
  std::string action; // "added" | "removed" | "updated" | "truncated"
  ReloadClassification classification;
  std::string detail;

  nlohmann::json to_json() const;
};

struct ReloadDiagnostic {
  std::string code;
  std::string severity;
  std::string message;
  std::string location;

  nlohmann::json to_json() const;
};

struct ReloadCandidate {
  // Canonical normalized application document (the digest basis).
  nlohmann::json document;
  // Paths carrying secret references; details on them are "(redacted)".
  std::vector<std::string> secret_paths;
};

struct ReloadPlan {
  std::uint64_t generation_before = 0;
  bool applied = false; // outcome: applied or rejected
  std::vector<ReloadChange> changes;
  std::size_t truncated_change_count = 0;
  std::vector<ReloadDiagnostic> diagnostics;
  std::vector<std::string> restart_provider_ids;
  std::vector<std::string> rebuild_view_ids;

  nlohmann::json to_json() const;
};

// Which classes the request admits (ADR-0002 D2 `allow` object).
struct ReloadAllowance {
  bool provider_restart = false;
  bool view_rebuild = false;
};

// Stable-code structured failures riding the canonical error root.
class ReloadValidationError : public avui::Error {
public:
  ReloadValidationError(const std::string &message, nlohmann::json context);
};

class ReloadTransactionError : public avui::Error {
public:
  ReloadTransactionError(const std::string &message, nlohmann::json context);
};

class ReloadDeniedError : public avui::Error {
public:
  explicit ReloadDeniedError(const std::string &message);
};

class ReloadCancelledError : public avui::Error {
public:
  explicit ReloadCancelledError(const std::string &message);
};

// Narrow integration interface between the engine and a live host. The
// target owns the preservation rules of ADR-0002 D5 (prior-value capture,
// focus by stable ID, untouched model/persistence state, ordinary
// exhaustive teardown for restarted providers).
struct ReloadTarget {
  virtual ~ReloadTarget() = default;

  virtual const nlohmann::json &running_document() const = 0;
  virtual std::uint64_t configuration_generation() const = 0;
  // Serialize one operation onto the application writer.
  virtual std::uint64_t
  run_on_writer(const std::function<std::uint64_t()> &operation) = 0;
  // Apply the live-safe delta atomically, capturing prior values; must
  // raise before partial state survives when any change fails.
  virtual void apply_reload_changes(const std::vector<ReloadChange> &changes,
                                    const nlohmann::json &candidate) = 0;
  // Traverse the explicit STOPPED -> STARTING re-start edge.
  virtual void restart_provider(const std::string &provider_id) = 0;
  // Unmount and rebuild one View from the candidate document.
  virtual void rebuild_view(const std::string &view_id) = 0;
  // Restore every prior value captured by the last apply.
  virtual void
  restore_reload_changes(const std::vector<ReloadChange> &changes) = 0;
  virtual std::uint64_t advance_configuration_generation() = 0;
};

// Diff two canonical documents into canonical dot-path order.
struct RawReloadChange {
  std::string path;
  std::string action;
  nlohmann::json before;
  nlohmann::json after;
};

std::vector<RawReloadChange>
diff_canonical_documents(const nlohmann::json &before,
                         const nlohmann::json &after);

// Classify one raw change into exactly one closed class.
ReloadClassification
classify_reload_change(const RawReloadChange &change,
                       const nlohmann::json &membership_before,
                       const nlohmann::json &membership_after);

// Pure evaluation: no mutation, no writer activity, no side effects.
ReloadPlan evaluate_reload_plan(const ReloadCandidate &candidate,
                                ReloadTarget &target,
                                const ReloadAllowance &allowance = {});

// Cooperative cancellation and authority hooks (ADR-0002 D7).
struct ReloadHooks {
  // Rechecked at admission and again on the writer immediately before
  // application; raises ReloadDeniedError when revoked.
  std::function<void()> authorize;
  // Checked at both points; returns true when cancelled.
  std::function<bool()> cancelled;
};

// Execute one writer-serialized atomic reload transaction. A rejected
// plan is a completed evaluation (no writer activity). Any application
// failure rolls the attempted fields back exhaustively; rollback failure
// escalates honestly; process-fatal conditions propagate untouched.
nlohmann::json execute_reload_plan(const ReloadPlan &plan, ReloadTarget &target,
                                   const nlohmann::json &candidate_document,
                                   const ReloadHooks &hooks = {});

// Evaluate and execute one reload end to end (engine entry point).
nlohmann::json reload_from_candidate(const ReloadCandidate &candidate,
                                     ReloadTarget &target,
                                     const ReloadAllowance &allowance = {},
                                     const ReloadHooks &hooks = {});

} // namespace avui::config
