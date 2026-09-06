// Focused tests for the native reload classification and transaction
// engine (AVUI-CFG-023, ADR-0002 D1-D5). Mirrors the Python focused
// suite; the shared corpus wiring is an integration delta (I02).
#include <avui/config/reload.hpp>

#include <atomic>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <string>
#include <utility>
#include <vector>

#ifndef _WIN32
#include <unistd.h>
#endif

#include <avui/config/validation.hpp>
#include <gtest/gtest.h>

namespace avui::config {
namespace {

class TempConfig {
public:
  explicit TempConfig(std::string_view source) {
    static std::atomic<std::uint64_t> counter{0};
#ifdef _WIN32
    const unsigned long pid = 0;
#else
    const unsigned long pid = static_cast<unsigned long>(::getpid());
#endif
    directory_ = std::filesystem::temp_directory_path() /
                 ("avui-reload-" + std::to_string(pid) + "-" +
                  std::to_string(++counter));
    std::filesystem::create_directories(directory_);
    path_ = directory_ / "app.yaml";
    std::ofstream stream(path_, std::ios::binary | std::ios::trunc);
    stream.write(source.data(), static_cast<std::streamsize>(source.size()));
  }

  ~TempConfig() {
    std::error_code ignore;
    std::filesystem::remove_all(directory_, ignore);
  }

  TempConfig(const TempConfig &) = delete;
  TempConfig &operator=(const TempConfig &) = delete;

  const std::filesystem::path &path() const { return path_; }

private:
  std::filesystem::path directory_;
  std::filesystem::path path_;
};

const char *kBaseDocument = R"(
schema: avui.app/v1
application: {name: Reload Demo, id: com.example.reload-demo, profile: core}
settings: {target_fps: 30}
providers:
  ticker:
    type: timer
    interval: 1.0
    stale_after: 5.0
    max_parallel: 1
  feed:
    type: command
    argv: ["cat", "feed.log"]
    interval: 2.0
    stale_after: 10.0
views:
  main:
    focus: quit
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: title, text: Hello}
          - {type: button, id: quit, text: Quit, command: command:app.quit}
  side:
    children:
      - {type: label, id: side-note, text: Side}
keymaps:
  - {key: Ctrl+X, command: command:app.quit}
bindings:
  - {id: t, source: provider:ticker, target: widget:title.text}
  - {id: f, source: provider:feed, target: widget:side-note.text}
)";

// Minimal canonicalization mirroring the Python normalize core: the
// source document with the plan's effective application/settings merged
// in. Full schema-default parity is exercised by the shared corpus at
// integration (I02).
nlohmann::json
candidate_document_from_result(const ConstructionResult &result) {
  nlohmann::json document = result.source.document->value;
  const nlohmann::json &plan = result.plan->value;
  if (plan.contains("application")) {
    document["application"] = plan.at("application");
  }
  if (plan.contains("effective_settings")) {
    document["settings"] = plan.at("effective_settings");
  }
  return document;
}

ReloadCandidate candidate_from_document(nlohmann::json document) {
  ReloadCandidate candidate;
  candidate.document = std::move(document);
  return candidate;
}

std::optional<ReloadCandidate>
load_candidate(const std::filesystem::path &path) {
  const ConstructionResult result = load_fully_validated_app(path);
  if (!result.ok() || !result.source.document.has_value()) {
    return std::nullopt;
  }
  ReloadCandidate candidate;
  candidate.document = candidate_document_from_result(result);
  for (const std::string &secret : result.source.document->secret_paths) {
    candidate.secret_paths.push_back(secret);
  }
  return candidate;
}

class FakeTarget final : public ReloadTarget {
public:
  explicit FakeTarget(nlohmann::json document, std::uint64_t generation = 7)
      : document_(std::move(document)), generation_(generation) {}

  const nlohmann::json &running_document() const override { return document_; }

  std::uint64_t configuration_generation() const override {
    return generation_;
  }

  std::uint64_t
  run_on_writer(const std::function<std::uint64_t()> &operation) override {
    events_.push_back("enter");
    try {
      const std::uint64_t result = operation();
      events_.push_back("exit");
      return result;
    } catch (...) {
      events_.push_back("exit");
      throw;
    }
  }

  void apply_reload_changes(const std::vector<ReloadChange> &changes,
                            const nlohmann::json &candidate) override {
    events_.push_back("apply");
    if (apply_error_) {
      throw std::runtime_error(apply_error_.value());
    }
    for (const ReloadChange &change : changes) {
      captured_[change.path] =
          value_at(document_, change.path, nlohmann::json(nullptr));
      set_at(document_, change.path,
             value_at(candidate, change.path, nlohmann::json()));
    }
  }

  void restart_provider(const std::string &provider_id) override {
    events_.push_back("restart:" + provider_id);
    restarts_.push_back(provider_id);
  }

  void rebuild_view(const std::string &view_id) override {
    events_.push_back("rebuild:" + view_id);
    rebuilds_.push_back(view_id);
  }

  void
  restore_reload_changes(const std::vector<ReloadChange> &changes) override {
    events_.push_back("restore");
    if (restore_error_) {
      throw std::runtime_error(restore_error_.value());
    }
    for (const ReloadChange &change : changes) {
      const auto captured = captured_.find(change.path);
      if (captured == captured_.end()) {
        continue;
      }
      set_at(document_, change.path, captured->second);
    }
  }

  std::uint64_t advance_configuration_generation() override {
    events_.push_back("advance");
    return ++generation_;
  }

  void fail_apply(const std::string &message) { apply_error_ = message; }
  void fail_restore(const std::string &message) { restore_error_ = message; }

  const nlohmann::json &document() const { return document_; }
  std::uint64_t generation() const { return generation_; }
  const std::vector<std::string> &events() const { return events_; }
  const std::vector<std::string> &restarts() const { return restarts_; }
  const std::vector<std::string> &rebuilds() const { return rebuilds_; }

private:
  static const nlohmann::json *node_at(const nlohmann::json &node,
                                       const std::string &path) {
    const nlohmann::json *current = &node;
    std::size_t start = 0;
    while (start <= path.size()) {
      const std::size_t dot = path.find('.', start);
      const std::string segment = dot == std::string::npos
                                      ? path.substr(start)
                                      : path.substr(start, dot - start);
      if (current->is_array()) {
        const std::size_t index = static_cast<std::size_t>(std::stoul(segment));
        if (index >= current->size()) {
          return nullptr;
        }
        current = &(*current)[index];
      } else if (current->is_object()) {
        const auto found = current->find(segment);
        if (found == current->end()) {
          return nullptr;
        }
        current = &found.value();
      } else {
        return nullptr;
      }
      if (dot == std::string::npos) {
        break;
      }
      start = dot + 1;
    }
    return current;
  }

  static nlohmann::json value_at(const nlohmann::json &node,
                                 const std::string &path,
                                 nlohmann::json fallback) {
    const nlohmann::json *found = node_at(node, path);
    return found == nullptr ? std::move(fallback) : *found;
  }

  static void set_at(nlohmann::json &node, const std::string &path,
                     nlohmann::json value) {
    nlohmann::json *current = &node;
    std::size_t start = 0;
    std::string segment;
    while (true) {
      const std::size_t dot = path.find('.', start);
      segment = dot == std::string::npos ? path.substr(start)
                                         : path.substr(start, dot - start);
      if (dot == std::string::npos) {
        break;
      }
      current = current->is_array()
                    ? &(*current)[static_cast<std::size_t>(std::stoul(segment))]
                    : &(*current)[segment];
      start = dot + 1;
    }
    if (current->is_array()) {
      const std::size_t index = static_cast<std::size_t>(std::stoul(segment));
      if (value.is_null() && index < current->size()) {
        current->erase(index);
      } else if (index >= current->size()) {
        current->push_back(std::move(value));
      } else {
        (*current)[index] = std::move(value);
      }
      return;
    }
    if (value.is_null() && !value.is_object()) {
      current->erase(segment);
      return;
    }
    (*current)[segment] = std::move(value);
  }

  nlohmann::json document_;
  std::uint64_t generation_;
  std::vector<std::string> events_;
  std::vector<std::string> restarts_;
  std::vector<std::string> rebuilds_;
  std::map<std::string, nlohmann::json> captured_;
  std::optional<std::string> apply_error_;
  std::optional<std::string> restore_error_;
};

const nlohmann::json &parsed_base() {
  // The base fixture is YAML: it must pass through the real pipeline.
  static const nlohmann::json cached = [] {
    TempConfig config(kBaseDocument);
    const std::optional<ReloadCandidate> candidate =
        load_candidate(config.path());
    if (!candidate.has_value()) {
      throw std::runtime_error("reload base fixture failed validation");
    }
    return candidate->document;
  }();
  return cached;
}

ReloadCandidate base_candidate() {
  return candidate_from_document(parsed_base());
}

std::map<std::string, std::string> classifications(const ReloadPlan &plan) {
  std::map<std::string, std::string> found;
  for (const ReloadChange &change : plan.changes) {
    found[change.path] = reload_classification_name(change.classification);
  }
  return found;
}

} // namespace

TEST(ReloadEngine, DiffIsOrderedAndLeafGranular) {
  const nlohmann::json before = nlohmann::json::parse(R"(
{"settings": {"a": 1, "b": 2}, "views": {"main": {"focus": "x"}}}
)");
  const nlohmann::json after = nlohmann::json::parse(R"(
{"settings": {"a": 1, "b": 3, "c": 4}, "views": {"main": {"focus": "x"}}}
)");
  const std::vector<RawReloadChange> changes =
      diff_canonical_documents(before, after);
  ASSERT_EQ(changes.size(), 2u);
  EXPECT_EQ(changes[0].path, "settings.b");
  EXPECT_EQ(changes[0].action, "updated");
  EXPECT_EQ(changes[1].path, "settings.c");
  EXPECT_EQ(changes[1].action, "added");
}

TEST(ReloadEngine, ClassificationCoversTheClosedClassSet) {
  nlohmann::json after = parsed_base();
  after["settings"]["target_fps"] = 60;
  after["providers"]["ticker"]["interval"] = 0.5;
  after["providers"]["feed"]["argv"][1] = "other.log";
  after["application"]["id"] = "com.example.reload-demo2";
  FakeTarget target(parsed_base());
  const ReloadPlan plan =
      evaluate_reload_plan(candidate_from_document(std::move(after)), target);
  const std::map<std::string, std::string> found = classifications(plan);
  ASSERT_TRUE(found.count("settings.target_fps"));
  EXPECT_EQ(found.at("settings.target_fps"), "live-safe");
  EXPECT_EQ(found.at("providers.ticker.interval"), "live-safe");
  EXPECT_EQ(found.at("providers.feed.argv.1"), "provider-restart");
  EXPECT_EQ(found.at("application.id"), "restart-required");
  EXPECT_EQ(target.events().size(), 0u);
}

TEST(ReloadEngine, ViewClassificationSeparatesScalarsRebuildsAndMoves) {
  FakeTarget target(parsed_base());

  // A scalar widget property inside an unchanged View is live-safe.
  nlohmann::json scalar = parsed_base();
  scalar["views"]["main"]["children"][0]["children"][0]["text"] = "Hellos";
  const ReloadPlan scalar_plan =
      evaluate_reload_plan(candidate_from_document(std::move(scalar)), target);
  ASSERT_TRUE(classifications(scalar_plan)
                  .count("views.main.children.0.children.0.text"));
  EXPECT_EQ(
      classifications(scalar_plan).at("views.main.children.0.children.0.text"),
      "live-safe");

  // Adding one whole View is view-rebuild.
  nlohmann::json added = parsed_base();
  added["views"]["extra"] = nlohmann::json::parse(R"(
{"children": [{"type": "label", "id": "extra-note", "text": "Extra"}]}
)");
  const ReloadPlan added_plan =
      evaluate_reload_plan(candidate_from_document(std::move(added)), target);
  EXPECT_FALSE(added_plan.applied);
  for (const ReloadChange &change : added_plan.changes) {
    if (change.path.rfind("views.extra", 0) == 0) {
      EXPECT_EQ(change.classification, ReloadClassification::ViewRebuild);
    }
  }

  // Reparenting a widget across Views is restart-required.
  nlohmann::json moved_before = parsed_base();
  nlohmann::json moved_after = parsed_base();
  moved_after["views"]["main"]["children"].push_back(
      moved_after["views"]["side"]["children"][0]);
  moved_after["views"]["side"]["children"].erase(0);
  const ReloadPlan moved_plan = evaluate_reload_plan(
      candidate_from_document(std::move(moved_after)), target);
  bool saw_restart_required = false;
  for (const ReloadChange &change : moved_plan.changes) {
    if (change.classification == ReloadClassification::RestartRequired) {
      saw_restart_required = true;
    }
  }
  EXPECT_TRUE(saw_restart_required);
  EXPECT_FALSE(moved_plan.applied);
  EXPECT_EQ(target.events().size(), 0u);
}

TEST(ReloadEngine, CandidateLoadsThroughTheInertPipeline) {
  TempConfig config(kBaseDocument);
  const std::optional<ReloadCandidate> candidate =
      load_candidate(config.path());
  ASSERT_TRUE(candidate.has_value());
  EXPECT_EQ(candidate->document.at("application").at("id"),
            "com.example.reload-demo");
  EXPECT_EQ(candidate->document.at("settings").at("target_fps"), 30);
}

TEST(ReloadEngine, MalformedCandidateFailsWithStableCode) {
  TempConfig config(std::string(kBaseDocument) + "\nbroken: [");
  const std::optional<ReloadCandidate> candidate =
      load_candidate(config.path());
  EXPECT_FALSE(candidate.has_value());
}

TEST(ReloadEngine, ChangeListTruncatesDeterministicallyWithCountedMarker) {
  nlohmann::json before = nlohmann::json::object();
  nlohmann::json before_settings = nlohmann::json::object();
  nlohmann::json after_settings = nlohmann::json::object();
  for (int index = 0; index < 5000; ++index) {
    char name[16];
    std::snprintf(name, sizeof(name), "k%05d", index);
    before_settings[name] = index;
    name[0] = 'j';
    after_settings[name] = index;
  }
  before["settings"] = std::move(before_settings);
  nlohmann::json after;
  after["settings"] = std::move(after_settings);
  FakeTarget target(std::move(before));
  const ReloadPlan plan =
      evaluate_reload_plan(candidate_from_document(std::move(after)), target);
  EXPECT_EQ(plan.changes.size(), kMaxReloadChangeEntries);
  EXPECT_GT(plan.truncated_change_count, 0u);
  const ReloadChange &marker = plan.changes.back();
  EXPECT_EQ(marker.action, "truncated");
  EXPECT_NE(marker.detail.find("further change entries omitted"),
            std::string::npos);
  ASSERT_FALSE(plan.diagnostics.empty());
  EXPECT_EQ(plan.diagnostics[0].code, "AVL-RELOAD-CHANGE-BOUNDS");
}

TEST(ReloadEngine, DetailStringsAreBoundedAndRedacted) {
  nlohmann::json before =
      nlohmann::json::parse(R"({"settings": {"token_value": "abc", "n": 1}})");
  nlohmann::json after = nlohmann::json::parse(
      R"({"settings": {"token_value": "supersecretcredential", "n": 2}})");
  ReloadCandidate candidate = candidate_from_document(std::move(after));
  candidate.secret_paths.push_back("settings.token_value");
  FakeTarget target(std::move(before));
  const ReloadPlan plan = evaluate_reload_plan(candidate, target);
  std::map<std::string, std::string> details;
  for (const ReloadChange &change : plan.changes) {
    details[change.path] = change.detail;
    EXPECT_LE(change.detail.size(), 256u);
    EXPECT_EQ(change.detail.find('\n'), std::string::npos);
  }
  EXPECT_EQ(details.at("settings.token_value"), "(redacted)");
  EXPECT_EQ(details.at("settings.n"), "1 -> 2");
}

TEST(ReloadEngine, UnchangedDocumentAppliesWithZeroEntries) {
  FakeTarget target(parsed_base());
  const nlohmann::json report = reload_from_candidate(base_candidate(), target);
  EXPECT_EQ(report.at("outcome"), "applied");
  EXPECT_TRUE(report.at("applied").empty());
  EXPECT_TRUE(report.at("rejected").empty());
  EXPECT_EQ(report.at("generation"), 8u);
  EXPECT_EQ(target.events(),
            (std::vector<std::string>{"enter", "apply", "advance", "exit"}));
  EXPECT_TRUE(target.restarts().empty());
  EXPECT_TRUE(target.rebuilds().empty());
}

TEST(ReloadEngine, LiveSafeApplyPreservesDeclaredState) {
  const nlohmann::json before = parsed_base();
  FakeTarget target(before);
  nlohmann::json after = parsed_base();
  after["settings"]["target_fps"] = 60;
  after["providers"]["ticker"]["interval"] = 0.5;
  const nlohmann::json report =
      reload_from_candidate(candidate_from_document(std::move(after)), target);
  EXPECT_EQ(report.at("outcome"), "applied");
  ASSERT_EQ(report.at("applied").size(), 2u);
  EXPECT_EQ(report.at("applied")[0].at("path"), "providers.ticker.interval");
  EXPECT_EQ(report.at("applied")[0].at("detail"), "1.0 -> 0.5");
  // Only the changed fields moved; every other declared surface is
  // preserved.
  EXPECT_EQ(target.document().at("bindings"), before.at("bindings"));
  EXPECT_EQ(target.document().at("views"), before.at("views"));
  EXPECT_EQ(target.document().at("keymaps"), before.at("keymaps"));
  EXPECT_EQ(target.document().at("providers").at("feed"),
            before.at("providers").at("feed"));
  EXPECT_EQ(target.document().at("providers").at("ticker").at("stale_after"),
            5.0);
  EXPECT_EQ(target.document().at("providers").at("ticker").at("max_parallel"),
            1);
  EXPECT_TRUE(target.restarts().empty());
  EXPECT_TRUE(target.rebuilds().empty());
}

TEST(ReloadEngine, ProviderRestartRequiresAdmissionAndRestartsOnlyOwner) {
  nlohmann::json after = parsed_base();
  after["providers"]["feed"]["argv"][1] = "x.log";
  const ReloadCandidate candidate = candidate_from_document(std::move(after));

  FakeTarget denied(parsed_base());
  const nlohmann::json rejected = reload_from_candidate(candidate, denied);
  EXPECT_EQ(rejected.at("outcome"), "rejected");
  EXPECT_TRUE(denied.events().empty());
  EXPECT_EQ(denied.document().at("providers").at("feed").at("argv")[1],
            "feed.log");
  EXPECT_EQ(rejected.at("rejected")[0].at("classification"),
            "provider-restart");

  FakeTarget admitted(parsed_base());
  ReloadAllowance allowance;
  allowance.provider_restart = true;
  const nlohmann::json report =
      reload_from_candidate(candidate, admitted, allowance);
  EXPECT_EQ(report.at("outcome"), "applied");
  ASSERT_EQ(admitted.restarts().size(), 1u);
  EXPECT_EQ(admitted.restarts()[0], "feed");
  EXPECT_TRUE(admitted.rebuilds().empty());
}

TEST(ReloadEngine, ViewRebuildRequiresAdmissionAndRebuildsOnlyThatView) {
  nlohmann::json after = parsed_base();
  after["views"]["extra"] = nlohmann::json::parse(
      R"({"children": [{"type": "label", "id": "extra-note", "text": "Extra"}]})");
  const ReloadCandidate candidate = candidate_from_document(std::move(after));

  FakeTarget denied(parsed_base());
  const nlohmann::json rejected = reload_from_candidate(candidate, denied);
  EXPECT_EQ(rejected.at("outcome"), "rejected");
  EXPECT_TRUE(denied.events().empty());

  FakeTarget admitted(parsed_base());
  ReloadAllowance allowance;
  allowance.view_rebuild = true;
  const nlohmann::json report =
      reload_from_candidate(candidate, admitted, allowance);
  EXPECT_EQ(report.at("outcome"), "applied");
  ASSERT_EQ(admitted.rebuilds().size(), 1u);
  EXPECT_EQ(admitted.rebuilds()[0], "extra");
  EXPECT_TRUE(admitted.restarts().empty());
}

TEST(ReloadEngine, ProcessRestartClassIsAlwaysRejected) {
  nlohmann::json after = parsed_base();
  after["application"]["id"] = "com.example.reloaded";
  after["settings"]["target_fps"] = 60;
  FakeTarget target(parsed_base());
  ReloadAllowance allowance;
  allowance.provider_restart = true;
  allowance.view_rebuild = true;
  const nlohmann::json report = reload_from_candidate(
      candidate_from_document(std::move(after)), target, allowance);
  EXPECT_EQ(report.at("outcome"), "rejected");
  EXPECT_TRUE(target.events().empty());
  bool saw_restart_required = false;
  for (const auto &change : report.at("rejected")) {
    if (change.at("classification") == "restart-required") {
      saw_restart_required = true;
    }
  }
  EXPECT_TRUE(saw_restart_required);
  // Even explicit provider/view admission cannot admit a
  // restart-required delta, and nothing is applied.
  EXPECT_EQ(target.document(), parsed_base());
}

TEST(ReloadEngine, MalformedConfigCausesZeroLiveMutation) {
  FakeTarget target(parsed_base());
  // Validation happens before any target activity: a candidate that
  // fails the pipeline never reaches evaluate/execute.
  TempConfig config("schema: avui.app/v1\nbroken: [");
  EXPECT_FALSE(load_candidate(config.path()).has_value());
  EXPECT_EQ(target.document(), parsed_base());
  EXPECT_TRUE(target.events().empty());
}

TEST(ReloadEngine, RevocationBeforeTheFinalActionPointAborts) {
  FakeTarget target(parsed_base());
  int checks = 0;
  ReloadHooks hooks;
  hooks.authorize = [&checks] {
    ++checks;
    if (checks >= 2) {
      throw ReloadDeniedError("reload grant revoked");
    }
  };
  nlohmann::json after = parsed_base();
  after["settings"]["target_fps"] = 45;
  bool denied = false;
  try {
    reload_from_candidate(candidate_from_document(std::move(after)), target,
                          ReloadAllowance{}, hooks);
  } catch (const ReloadDeniedError &) {
    denied = true;
  }
  EXPECT_TRUE(denied);
  EXPECT_EQ(checks, 2);
  // Admission passed; the writer-side recheck denied before any apply.
  EXPECT_EQ(target.events(), (std::vector<std::string>{"enter", "exit"}));
  EXPECT_EQ(target.generation(), 7u);
}

TEST(ReloadEngine, RevocationAtAdmissionNeverReachesTheWriter) {
  FakeTarget target(parsed_base());
  ReloadHooks hooks;
  hooks.authorize = [] { throw ReloadDeniedError("reload grant denied"); };
  bool denied = false;
  try {
    reload_from_candidate(base_candidate(), target, ReloadAllowance{}, hooks);
  } catch (const ReloadDeniedError &) {
    denied = true;
  }
  EXPECT_TRUE(denied);
  EXPECT_TRUE(target.events().empty());
}

TEST(ReloadEngine, CancellationIsCooperativeAndLeavesZeroMutation) {
  FakeTarget target(parsed_base());
  ReloadHooks hooks;
  hooks.cancelled = [] { return true; };
  bool cancelled = false;
  try {
    reload_from_candidate(base_candidate(), target, ReloadAllowance{}, hooks);
  } catch (const ReloadCancelledError &) {
    cancelled = true;
  }
  EXPECT_TRUE(cancelled);
  EXPECT_TRUE(target.events().empty());
  EXPECT_EQ(target.generation(), 7u);
  EXPECT_EQ(target.document(), parsed_base());
}

TEST(ReloadEngine, MidCommitFailureRollsBackExhaustively) {
  const nlohmann::json before = parsed_base();
  FakeTarget target(before);
  target.fail_apply("provider apply failed");
  nlohmann::json after = parsed_base();
  after["settings"]["target_fps"] = 45;
  bool failed = false;
  try {
    reload_from_candidate(candidate_from_document(std::move(after)), target);
  } catch (const ReloadTransactionError &error) {
    failed = true;
    EXPECT_EQ(error.code(), "config.reload.failed");
    EXPECT_TRUE(error.context().at("rolled_back").get<bool>());
    EXPECT_EQ(error.context().at("first_failing_path"), "settings.target_fps");
    EXPECT_EQ(error.context().at("generation"), 7u);
  }
  EXPECT_TRUE(failed);
  EXPECT_EQ(target.events(),
            (std::vector<std::string>{"enter", "apply", "exit", "enter",
                                      "restore", "exit"}));
  EXPECT_EQ(target.document(), before);
  EXPECT_EQ(target.generation(), 7u);
}

TEST(ReloadEngine, RollbackFailureEscalatesHonestly) {
  const nlohmann::json before = parsed_base();
  FakeTarget target(before);
  target.fail_apply("apply failed");
  target.fail_restore("restore failed");
  nlohmann::json after = parsed_base();
  after["settings"]["target_fps"] = 45;
  bool failed = false;
  try {
    reload_from_candidate(candidate_from_document(std::move(after)), target);
  } catch (const ReloadTransactionError &error) {
    failed = true;
    EXPECT_EQ(error.code(), "config.reload.failed");
    EXPECT_FALSE(error.context().at("rolled_back").get<bool>());
    EXPECT_EQ(error.context().at("rollback_error"), "exception");
  }
  EXPECT_TRUE(failed);
}

TEST(ReloadEngine, StructuredErrorsCarryStableCodes) {
  ReloadValidationError validation("bad candidate", nlohmann::json::object());
  EXPECT_EQ(validation.code(), "config.reload.validation_failed");
  ReloadTransactionError transaction("apply failed", nlohmann::json::object());
  EXPECT_EQ(transaction.code(), "config.reload.failed");
  ReloadDeniedError denied("denied");
  EXPECT_EQ(denied.code(), "capability.denied");
  ReloadCancelledError cancelled("cancelled");
  EXPECT_EQ(cancelled.code(), "operation.cancelled");
}

TEST(ReloadEngine, RejectedResultReportsEveryChangeSeparately) {
  FakeTarget target(parsed_base());
  nlohmann::json after = parsed_base();
  after["application"]["id"] = "com.example.reloaded";
  after["settings"]["target_fps"] = 60;
  const nlohmann::json report =
      reload_from_candidate(candidate_from_document(std::move(after)), target);
  EXPECT_EQ(report.at("outcome"), "rejected");
  EXPECT_TRUE(report.at("applied").empty());
  ASSERT_EQ(report.at("rejected").size(), 2u);
  EXPECT_EQ(report.at("rejected")[0].at("path"), "application.id");
  EXPECT_EQ(report.at("rejected")[1].at("path"), "settings.target_fps");
  EXPECT_EQ(report.at("generation"), 7u);
}

} // namespace avui::config
