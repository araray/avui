// Focused tests for the native legacy configuration migrator
// (AVUI-MAINT-021..024/026/027, AVUI-CFG-012, AVUI-CLI-005, AC-21).
// Consumes the shared corpus at tests/migration/ (B02-M0) and asserts
// byte-equivalence of the canonical v1 outputs and migration reports with
// the Python migrator's frozen artifacts. CMake registration and the
// corpus compile definition are integration deltas (I02); the macro
// defaults to the repository-relative corpus path so the manually linked
// binary runs from the repository root.

#include <avui/config/migration.hpp>

#include <cstring>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <vector>

#include <gtest/gtest.h>

#ifndef AVUI_MIGRATION_DATA_DIR
#define AVUI_MIGRATION_DATA_DIR "tests/migration"
#endif

namespace avui::config {
namespace {

const std::filesystem::path &corpus_dir() {
  static const std::filesystem::path dir =
      std::filesystem::path(AVUI_MIGRATION_DATA_DIR);
  return dir;
}

std::string read_text(const std::filesystem::path &path) {
  std::ifstream stream(path, std::ios::binary);
  EXPECT_TRUE(stream) << path;
  std::string bytes((std::istreambuf_iterator<char>(stream)),
                    std::istreambuf_iterator<char>());
  return bytes;
}

nlohmann::json read_json(const std::filesystem::path &path) {
  const std::string bytes = read_text(path);
  return nlohmann::json::parse(bytes);
}

const nlohmann::json &manifest() {
  static const nlohmann::json value =
      read_json(corpus_dir() / "avui.migration-corpus.v1.json");
  return value;
}

const nlohmann::json *find_fixture(const std::string &id) {
  // manifest() is a function-local static: pointers into it stay valid.
  for (const auto &fixture : manifest().at("fixtures")) {
    if (fixture.at("id") == id) {
      return &fixture;
    }
  }
  return nullptr;
}

std::filesystem::path fixture_path(const std::string &id) {
  const nlohmann::json *fixture = find_fixture(id);
  EXPECT_NE(fixture, nullptr);
  return corpus_dir() / fixture->at("path").get<std::string>();
}

MigrationResult migrate_fixture(const std::string &id) {
  const std::filesystem::path path = fixture_path(id);
  const SourceResult source = load_data_source(path.string());
  EXPECT_TRUE(source.ok()) << id;
  return migrate_legacy_document(source.document->value,
                                 path.filename().string());
}

std::filesystem::path make_temp_dir(const std::string &label) {
  static std::atomic<unsigned long long> counter{0};
  const std::filesystem::path dir =
      std::filesystem::temp_directory_path() /
      ("avui-migration-" + label + "-" + std::to_string(::getpid()) + "-" +
       std::to_string(++counter));
  std::filesystem::create_directories(dir);
  return dir;
}

std::vector<std::string> action_codes(const MigrationReport &report) {
  std::vector<std::string> codes;
  for (const MigrationAction &action : report.actions) {
    codes.push_back(action.code);
  }
  return codes;
}

void expect_codes(const MigrationReport &report,
                  const nlohmann::json &expectations) {
  const std::vector<std::string> codes = action_codes(report);
  for (const auto &expected : expectations.at("must_include")) {
    EXPECT_TRUE(std::find(codes.begin(), codes.end(),
                          expected.get<std::string>()) != codes.end())
        << "missing " << expected.get<std::string>();
  }
  for (const auto &forbidden : expectations.at("must_exclude")) {
    EXPECT_TRUE(std::find(codes.begin(), codes.end(),
                          forbidden.get<std::string>()) == codes.end())
        << "forbidden " << forbidden.get<std::string>();
  }
}

// Publishes a migrated fixture and returns the published bytes.
std::string publish_to_temp(const MigrationResult &migrated,
                            const std::filesystem::path &source,
                            const std::filesystem::path &directory,
                            const std::string &name = "published.json") {
  const MigrationPublication publication = publish_migrated_document(
      source, migrated.document, migrated.report, directory / name);
  EXPECT_EQ(publication.output, directory / name);
  return read_text(publication.output);
}

// ---------------------------------------------------------------------------
// Frozen corpus byte-equivalence (the acceptance core of B02-M2)
// ---------------------------------------------------------------------------

TEST(MigrationCorpus, SupportedFixturesReproduceFrozenArtifactsByteForByte) {
  for (const auto &fixture : manifest().at("fixtures")) {
    const std::string id = fixture.at("id").get<std::string>();
    const nlohmann::json expected = fixture.at("expected");
    if (expected.at("outcome") != "migrate" ||
        fixture.at("current_capability").at("python") != "supported") {
      continue;
    }
    SCOPED_TRACE(id);
    const MigrationResult migrated = migrate_fixture(id);
    const std::string frozen_report =
        read_text(corpus_dir() / expected.at("report").get<std::string>());
    const std::string frozen_canonical = read_text(
        corpus_dir() / expected.at("canonical_output").get<std::string>());

    const std::string report_text =
        migration_canonical_text(migrated.report.to_json());
    EXPECT_EQ(report_text, frozen_report)
        << id << ": live report diverged from the frozen report";

    const std::filesystem::path directory = make_temp_dir("corpus");
    const std::string published =
        publish_to_temp(migrated, fixture_path(id), directory);
    EXPECT_EQ(published, frozen_canonical)
        << id
        << ": published canonical output diverged from the frozen artifact";
    EXPECT_FALSE(std::filesystem::exists(directory / "published.json.tmp"));
    bool stray = false;
    for (const auto &entry : std::filesystem::directory_iterator(directory)) {
      if (entry.path().filename().string().find(".tmp") != std::string::npos) {
        stray = true;
      }
    }
    EXPECT_FALSE(stray) << id << ": temporary artifacts remain";
    std::error_code ignore;
    std::filesystem::remove_all(directory, ignore);
  }
}

TEST(MigrationCorpus, TransformationIsDeterministicAndPure) {
  for (const std::string id :
       {"avui2-window-layout", "avui2-system-monitor", "avui2-unknown-fields",
        "avui1-save-layout", "avui1-serialized-callables"}) {
    SCOPED_TRACE(id);
    const SourceResult source = load_data_source(fixture_path(id).string());
    const nlohmann::json before = source.document->value;
    const MigrationResult first = migrate_legacy_document(before, "fixture");
    const MigrationResult second = migrate_legacy_document(before, "fixture");
    EXPECT_EQ(migration_canonical_text(first.document),
              migration_canonical_text(second.document));
    EXPECT_EQ(first.report.to_json().dump(), second.report.to_json().dump());
    EXPECT_EQ(before.dump(), source.document->value.dump())
        << id << ": the transformation must not mutate its input";
  }
}

TEST(MigrationCorpus, FrozenExpectationsHoldAgainstNativeReports) {
  for (const auto &fixture : manifest().at("fixtures")) {
    const std::string id = fixture.at("id").get<std::string>();
    const nlohmann::json expected = fixture.at("expected");
    if (expected.at("outcome") != "migrate") {
      continue;
    }
    SCOPED_TRACE(id);
    const MigrationResult migrated = migrate_fixture(id);
    expect_codes(migrated.report, expected.at("action_code_expectations"));
    const nlohmann::json report = migrated.report.to_json();
    EXPECT_EQ(report.at("schema"), "avui.migration-report/v1");
    EXPECT_EQ(report.at("target"), "avui.app/v1");
    EXPECT_EQ(report.at("dialect"), expected.at("dialect").get<std::string>());
    const nlohmann::json summary = report.at("summary");
    std::size_t manual = 0;
    for (const auto &action : report.at("actions")) {
      if (action.at("manual") == true) {
        ++manual;
      }
    }
    EXPECT_EQ(summary.at("actions"), report.at("actions").size());
    EXPECT_EQ(summary.at("manual"), manual);
    EXPECT_EQ(summary.at("automatic"), report.at("actions").size() - manual);
    EXPECT_EQ(migrated.document.at("schema"), "avui.app/v1");
    EXPECT_EQ(
        migrated.document.at("application").at("metadata").at("legacy_dialect"),
        expected.at("dialect").get<std::string>());
  }
}

TEST(MigrationCorpus, SystemMonitorQuarantinesShellCommandsInertly) {
  const MigrationResult migrated = migrate_fixture("avui2-system-monitor");
  EXPECT_FALSE(migrated.document.contains("providers"));
  EXPECT_FALSE(migrated.document.contains("bindings"));
  const nlohmann::json &views = migrated.document.at("views");
  bool quarantined = false;
  for (auto view = views.begin(); view != views.end(); ++view) {
    const nlohmann::json &frame = view.value().at("children")[0];
    const nlohmann::json &stack = frame.at("children")[0];
    for (const auto &widget : stack.at("children")) {
      const auto command = widget.find("x-avui2-quarantined-command");
      if (command != widget.end()) {
        quarantined = true;
        EXPECT_EQ(command->at("enabled"), false);
        EXPECT_TRUE(command->contains("reason"));
        const std::string reason = command->at("reason").get<std::string>();
        EXPECT_TRUE(reason == "invokes a shell interpreter" ||
                    reason == "contains shell syntax")
            << reason;
      }
    }
  }
  EXPECT_TRUE(quarantined) << "no command was quarantined";
}

TEST(MigrationCorpus, UnknownFieldsArePreservedAndReported) {
  const MigrationResult migrated = migrate_fixture("avui2-unknown-fields");
  const nlohmann::json &views = migrated.document.at("views");
  bool saw_unmapped = false;
  bool saw_extra_cells = false;
  bool saw_argv = false;
  for (auto view = views.begin(); view != views.end(); ++view) {
    const nlohmann::json &frame = view.value().at("children")[0];
    const nlohmann::json &stack = frame.at("children")[0];
    for (const auto &widget : stack.at("children")) {
      if (widget.contains("x-avui2-unmapped")) {
        saw_unmapped = true;
        const nlohmann::json &unmapped = widget.at("x-avui2-unmapped");
        EXPECT_TRUE(unmapped.contains("blink") || unmapped.contains("theme"));
      }
      if (widget.contains("model") && widget.at("type") == "table") {
        const std::string model_name =
            widget.at("model").get<std::string>().substr(6);
        const nlohmann::json &model =
            migrated.document.at("models").at(model_name);
        for (const auto &row : model.at("values")) {
          if (row.contains("x-avui2-extra-cells")) {
            saw_extra_cells = true;
          }
        }
      }
    }
  }
  for (const auto &provider : migrated.document.at("providers")) {
    if (provider.is_object() &&
        provider.at("argv") == nlohmann::json::array({"printf", "42"})) {
      saw_argv = true;
      EXPECT_FALSE(provider.contains("shell"));
    }
  }
  EXPECT_TRUE(saw_unmapped);
  EXPECT_TRUE(saw_extra_cells);
  EXPECT_TRUE(saw_argv);
}

// ---------------------------------------------------------------------------
// Structured rejections frozen by the corpus
// ---------------------------------------------------------------------------

TEST(MigrationRejection, DeclaredSchemaIsNeverHeuristicMigrated) {
  bool rejected = false;
  try {
    migrate_fixture("avui2-mixed-versions");
  } catch (const ConfigMigrationError &error) {
    rejected = true;
    EXPECT_EQ(error.code(), "config.migration_source_invalid");
    EXPECT_EQ(error.context().at("declared_schema"), "avui.app/v2");
    EXPECT_TRUE(error.retryable());
    EXPECT_EQ(error.category(), ErrorCategory::Config);
  }
  EXPECT_TRUE(rejected);
}

TEST(MigrationRejection, NonMappingInputIsAStructuredRejection) {
  bool rejected = false;
  try {
    migrate_fixture("invalid-non-mapping");
  } catch (const ConfigMigrationError &error) {
    rejected = true;
    EXPECT_EQ(error.code(), "config.migration_source_invalid");
    EXPECT_EQ(error.context().at("actual_type"), "list");
  }
  EXPECT_TRUE(rejected);
}

TEST(MigrationRejection, UnknownLegacyShapeIsRejectedWithBoundedKeys) {
  bool rejected = false;
  try {
    detect_legacy_dialect(nlohmann::json{{"something", 1}, {"else", true}});
  } catch (const ConfigMigrationError &error) {
    rejected = true;
    EXPECT_EQ(error.code(), "config.migration_dialect_unknown");
    const nlohmann::json keys = error.context().at("top_level_keys");
    EXPECT_EQ(keys, nlohmann::json::array({"else", "something"}));
  }
  EXPECT_TRUE(rejected);
}

TEST(MigrationRejection, UnknownAvui2WidgetClassIsRejectedWithoutPlaceholder) {
  bool rejected = false;
  try {
    migrate_legacy_document(nlohmann::json{
        {"components", nlohmann::json::array({nlohmann::json{
                           {"class", "GaugeComponent"}, {"id", "gauge"}}})}});
  } catch (const ConfigMigrationError &error) {
    rejected = true;
    EXPECT_EQ(error.code(), "config.migration_widget_unsupported");
    EXPECT_EQ(error.context().at("legacy_type"), "GaugeComponent");
    EXPECT_EQ(error.context().at("object_path"), "/components/0");
  }
  EXPECT_TRUE(rejected);
}

TEST(MigrationRejection, UnsupportedTargetIsRejected) {
  bool rejected = false;
  try {
    migrate_legacy_document(
        nlohmann::json{{"components", nlohmann::json::array()}}, "<memory>",
        "avui.app/v2");
  } catch (const ConfigMigrationError &error) {
    rejected = true;
    EXPECT_EQ(error.code(), "config.migration_target_unsupported");
    EXPECT_EQ(error.context().at("supported"),
              nlohmann::json::array({"avui.app/v1"}));
  }
  EXPECT_TRUE(rejected);
}

// ---------------------------------------------------------------------------
// Command conversion and quarantine behavior
// ---------------------------------------------------------------------------

struct CommandProbe {
  std::string reason; // quarantine reason, empty when converted
  std::vector<std::string> argv;
};

CommandProbe probe_command(const nlohmann::json &component) {
  const MigrationResult migrated = migrate_legacy_document(nlohmann::json{
      {"windows", nlohmann::json::array({nlohmann::json{
                      {"id", "probe"},
                      {"components", nlohmann::json::array({component})}}})}});
  if (migrated.document.contains("providers")) {
    for (const auto &provider : migrated.document.at("providers")) {
      if (provider.is_object() && provider.at("type") == "command") {
        std::vector<std::string> argv;
        for (const auto &token : provider.at("argv")) {
          argv.push_back(token.get<std::string>());
        }
        return {"", argv};
      }
    }
  }
  for (auto view = migrated.document.at("views").begin();
       view != migrated.document.at("views").end(); ++view) {
    const nlohmann::json &stack =
        view.value().at("children")[0].at("children")[0];
    for (const auto &widget : stack.at("children")) {
      const auto quarantined = widget.find("x-avui2-quarantined-command");
      if (quarantined != widget.end()) {
        return {quarantined->at("reason").get<std::string>(), {}};
      }
    }
  }
  return {"<no command outcome>", {}};
}

TEST(MigrationCommands, SafeCommandsBecomeArgvProvidersWithoutShell) {
  const CommandProbe probe =
      probe_command(nlohmann::json{{"type", "LabelComponent"},
                                   {"id", "cpu"},
                                   {"text", "x"},
                                   {"command",
                                    {{"type", "current_value"},
                                     {"cmd", "printf 42"},
                                     {"update_interval", 1}}}});
  EXPECT_TRUE(probe.reason.empty());
  ASSERT_EQ(probe.argv.size(), 2u);
  EXPECT_EQ(probe.argv[0], "printf");
  EXPECT_EQ(probe.argv[1], "42");
}

TEST(MigrationCommands, HostileCommandsAreQuarantinedWithReasons) {
  struct Case {
    std::string cmd;
    std::string reason;
  };
  const std::vector<Case> cases = {
      {"ps aux | head -20", "contains shell syntax"},
      {std::string("echo a\nrm -rf /"), "contains shell syntax"},
      {"echo `id`", "contains shell syntax"},
      {"echo $(id)", "contains shell syntax"},
      {"echo $HOME", "contains shell syntax"},
      {"bash -c 'mpstat 1 1'", "invokes a shell interpreter"},
      {"/bin/bash -c 'x'", "invokes a shell interpreter"},
      {"env bash -c 'x'", "invokes a shell interpreter through env"},
      {"nice -n 2 sh -c 'x'", "invokes a shell interpreter through nice"},
      {"sudo pwsh -Command x", "invokes a shell interpreter through sudo"},
      {"echo 'unbalanced", "cannot be tokenized without a shell"},
      {"echo \"mismatched", "cannot be tokenized without a shell"},
      {"echo a\\", "cannot be tokenized without a shell"},
  };
  for (const Case &probe_case : cases) {
    SCOPED_TRACE(probe_case.cmd);
    const CommandProbe probe = probe_command(nlohmann::json{
        {"type", "LabelComponent"},
        {"id", "cpu"},
        {"text", "x"},
        {"command", {{"type", "current_value"}, {"cmd", probe_case.cmd}}}});
    EXPECT_EQ(probe.reason, probe_case.reason);
    EXPECT_TRUE(probe.argv.empty());
  }
  const CommandProbe empty = probe_command(
      nlohmann::json{{"type", "LabelComponent"},
                     {"id", "cpu"},
                     {"text", "x"},
                     {"command", {{"type", "current_value"}, {"cmd", "   "}}}});
  EXPECT_EQ(empty.reason, "empty command");
}

TEST(MigrationCommands, QuarantinedTextIsDisabledInertExtensionData) {
  const MigrationResult migrated = migrate_legacy_document(nlohmann::json{
      {"windows",
       nlohmann::json::array({nlohmann::json{
           {"id", "probe"},
           {"components",
            nlohmann::json::array({nlohmann::json{
                {"type", "LabelComponent"},
                {"id", "cpu"},
                {"text", "x"},
                {"command",
                 {{"type", "current_value"}, {"cmd", "bash -c 'x'"}}}}})}}})}});
  EXPECT_FALSE(migrated.document.contains("providers"));
  EXPECT_FALSE(migrated.document.contains("bindings"));
  const nlohmann::json &views = migrated.document.at("views");
  const nlohmann::json view = views.begin().value();
  const nlohmann::json &widget =
      view.at("children")[0].at("children")[0].at("children")[0];
  const nlohmann::json &quarantined = widget.at("x-avui2-quarantined-command");
  EXPECT_EQ(quarantined.at("enabled"), false);
  EXPECT_EQ(quarantined.at("cmd"), "bash -c 'x'");
  EXPECT_EQ(quarantined.at("reason"), "invokes a shell interpreter");
}

// ---------------------------------------------------------------------------
// No-clobber publication and input preservation (AVUI-CLI-005)
// ---------------------------------------------------------------------------

TEST(MigrationPublication, RefusesExistingDestinationAndEqualsFrozenCanonical) {
  const std::filesystem::path source = fixture_path("avui2-window-layout");
  const std::filesystem::path directory = make_temp_dir("no-clobber");
  const std::filesystem::path destination = directory / "out.json";
  {
    std::ofstream stream(destination, std::ios::binary | std::ios::trunc);
    stream << "keep me";
  }
  const std::string before = read_text(destination);
  const MigrationResult migrated = migrate_fixture("avui2-window-layout");
  bool refused = false;
  try {
    publish_migrated_document(source, migrated.document, migrated.report,
                              destination);
  } catch (const ConfigMigrationError &error) {
    refused = true;
    EXPECT_EQ(error.code(), "config.migration_failed");
    EXPECT_EQ(error.context().at("reason"), "output-exists");
    EXPECT_EQ(error.retryable(), true);
  }
  EXPECT_TRUE(refused);
  EXPECT_EQ(read_text(destination), before)
      << "the pre-existing destination was modified";
  std::error_code ignore;
  std::filesystem::remove_all(directory, ignore);
}

TEST(MigrationPublication, RefusesDestinationEqualToInput) {
  const std::filesystem::path source = fixture_path("avui2-window-layout");
  const std::string before = read_text(source);
  const MigrationResult migrated = migrate_fixture("avui2-window-layout");
  bool refused = false;
  try {
    publish_migrated_document(source, migrated.document, migrated.report,
                              source);
  } catch (const ConfigMigrationError &error) {
    refused = true;
    EXPECT_EQ(error.context().at("reason"), "output-equals-input");
  }
  EXPECT_TRUE(refused);
  EXPECT_EQ(read_text(source), before) << "the input file was modified";
}

TEST(MigrationPublication, FailedValidationCreatesNoDestination) {
  const std::filesystem::path directory = make_temp_dir("failed-validation");
  const MigrationResult migrated = migrate_legacy_document(nlohmann::json{
      {"components", nlohmann::json::array({nlohmann::json{
                         {"class", "LabelComponent"}, {"id", "label"}}})}});
  // A migrated document that does not pass the v1 pipeline must fail
  // validation and publish nothing.
  nlohmann::json poisoned = migrated.document;
  poisoned["views"]["window-1"]["children"][0]["children"][0]["children"][0]
          ["bogus_required"] = nlohmann::json::array({1, 2, 3});
  nlohmann::json &mutable_document = poisoned;
  bool failed = false;
  try {
    publish_migrated_document(corpus_dir() / "fixtures" / "probe.yaml",
                              mutable_document, migrated.report,
                              directory / "out.json");
  } catch (const ConfigMigrationError &error) {
    failed = true;
    EXPECT_EQ(error.code(), "config.migration_failed");
  }
  EXPECT_TRUE(failed);
  EXPECT_FALSE(std::filesystem::exists(directory / "out.json"));
  std::error_code ignore;
  std::filesystem::remove_all(directory, ignore);
}

TEST(MigrationPublication, DefaultDestinationFollowsNoClobberNaming) {
  EXPECT_EQ(migration_default_destination("fixtures/legacy.yaml").string(),
            (std::filesystem::path("fixtures/legacy.avui.yaml"))
                .make_preferred()
                .string());
  EXPECT_EQ(migration_default_destination("fixtures/legacy.json").string(),
            (std::filesystem::path("fixtures/legacy.avui.json"))
                .make_preferred()
                .string());
}

// ---------------------------------------------------------------------------
// Original-AVUI (avui1-legacy) forms
// ---------------------------------------------------------------------------

TEST(MigrationAvui1, SaveLayoutFlagsUnknownClassesAndPreservesGeometry) {
  const MigrationResult migrated = migrate_fixture("avui1-save-layout");
  const std::vector<std::string> codes = action_codes(migrated.report);
  const std::set<std::string> unique(codes.begin(), codes.end());
  for (const std::string required :
       {"legacy.dialect.detected", "legacy.window.responsive",
        "legacy.state.manual", "legacy.widget.manual"}) {
    EXPECT_TRUE(unique.find(required) != unique.end()) << required;
  }
  EXPECT_TRUE(unique.find("legacy.command.argv") == unique.end());
  EXPECT_TRUE(unique.find("legacy.command.quarantined") == unique.end());

  std::size_t flagged = 0;
  std::set<std::string> flagged_classes;
  for (const MigrationAction &action : migrated.report.actions) {
    if (action.code == "legacy.widget.manual") {
      ++flagged;
      for (const std::string name :
           {"StatusLine", "ActionPanel", "TrendChart"}) {
        if (action.message.find(name) != std::string::npos) {
          flagged_classes.insert(name);
        }
      }
    }
  }
  EXPECT_EQ(flagged, 3u);
  EXPECT_EQ(flagged_classes.size(), 3u);

  // Window tags are preserved into the tags key; geometry/state data is
  // retained as extension metadata, and unknown components are retained
  // verbatim as an array under x-avui2-unmapped.components.
  const nlohmann::json &views = migrated.document.at("views");
  const nlohmann::json view = views.begin().value();
  const nlohmann::json &frame = view.at("children")[0];
  const nlohmann::json tags = nlohmann::json::array({"ops", "main"});
  EXPECT_EQ(frame.at("tags"), tags);
  EXPECT_TRUE(view.contains("x-avui2-position"));
  EXPECT_TRUE(view.contains("x-avui2-size"));
  EXPECT_TRUE(view.contains("x-avui2-unmapped"));
  const nlohmann::json &retained = view.at("x-avui2-unmapped");
  ASSERT_TRUE(retained.contains("components"));
  const nlohmann::json &retained_components = retained.at("components");
  ASSERT_TRUE(retained_components.is_array());
  ASSERT_EQ(retained_components.size(), 3u);
  for (const std::string id : {"status", "actions", "trend"}) {
    bool found = false;
    for (const auto &component : retained_components) {
      if (component.is_object() && component.at("id") == id) {
        found = true;
        EXPECT_TRUE(component.at("class") == "StatusLine" ||
                    component.at("class") == "ActionPanel" ||
                    component.at("class") == "TrendChart");
      }
    }
    EXPECT_TRUE(found) << id << " was silently dropped";
  }
}

TEST(MigrationAvui1, SaveLayoutOutputPassesFullV1ValidationDeterministically) {
  const MigrationResult first = migrate_fixture("avui1-save-layout");
  const std::filesystem::path directory = make_temp_dir("avui1-layout");
  const std::string published =
      publish_to_temp(first, fixture_path("avui1-save-layout"), directory);
  const MigrationResult second = migrate_fixture("avui1-save-layout");
  const std::string republished = publish_to_temp(
      second, fixture_path("avui1-save-layout"), directory, "published-2.json");
  EXPECT_EQ(published, republished);
  const nlohmann::json document = nlohmann::json::parse(published);
  EXPECT_EQ(document.at("schema"), "avui.app/v1");
  std::error_code ignore;
  std::filesystem::remove_all(directory, ignore);
}

TEST(MigrationAvui1, SerializedCallablesAreNeverExecutedOrRewritten) {
  const MigrationResult migrated =
      migrate_fixture("avui1-serialized-callables");
  const std::vector<std::string> codes = action_codes(migrated.report);
  EXPECT_TRUE(std::find(codes.begin(), codes.end(),
                        "legacy.dialect.detected") != codes.end());
  EXPECT_TRUE(std::find(codes.begin(), codes.end(), "legacy.behavior.manual") !=
              codes.end());
  EXPECT_TRUE(std::find(codes.begin(), codes.end(), "legacy.command.argv") ==
              codes.end());
  EXPECT_FALSE(migrated.document.contains("providers"));
  EXPECT_FALSE(migrated.document.contains("commands"));
  EXPECT_FALSE(migrated.document.contains("bindings"));
  // The handler references are retained only as inert extension data on
  // the application object (Python `_migrate_avui1_document` placement).
  const nlohmann::json &unmapped =
      migrated.document.at("application").at("x-avui2-unmapped");
  EXPECT_EQ(unmapped.at("handlers").at("refresh"), "app.actions:refresh_view");
  EXPECT_EQ(unmapped.at("handlers").at("export"), "pickle:v1:archive-export");
  std::size_t manual_actions = 0;
  for (const MigrationAction &action : migrated.report.actions) {
    if (action.code == "legacy.behavior.manual") {
      ++manual_actions;
      EXPECT_FALSE(action.message.empty());
    }
  }
  EXPECT_EQ(manual_actions, 3u);

  const std::filesystem::path directory = make_temp_dir("avui1-callables");
  const std::string published = publish_to_temp(
      migrated, fixture_path("avui1-serialized-callables"), directory);
  EXPECT_EQ(nlohmann::json::parse(published).at("schema"), "avui.app/v1");
  std::error_code ignore;
  std::filesystem::remove_all(directory, ignore);
}

// ---------------------------------------------------------------------------
// Structured failure hygiene
// ---------------------------------------------------------------------------

TEST(MigrationErrors, HostileContentStaysBoundedOutOfMessages) {
  std::string hostile(8192, 'x');
  hostile[0] = '7';
  nlohmann::json document = {
      {"components", nlohmann::json::array({nlohmann::json{
                         {"class", hostile}, {"id", "widget"}}})}};
  try {
    migrate_legacy_document(document);
  } catch (const ConfigMigrationError &error) {
    EXPECT_EQ(error.code(), "config.migration_widget_unsupported");
    EXPECT_LE(error.summary().size(), 512u);
    EXPECT_LT(error.context().dump().size(), 4096u);
    EXPECT_EQ(error.context().at("legacy_type").get<std::string>().size(),
              256u);
  }
  // A hostile declared-schema identifier stays bounded in the context too.
  try {
    detect_legacy_dialect(nlohmann::json{{"schema", hostile}});
  } catch (const ConfigMigrationError &error) {
    EXPECT_EQ(error.code(), "config.migration_source_invalid");
    EXPECT_EQ(error.context().at("declared_schema").get<std::string>().size(),
              256u);
  }
}

TEST(MigrationErrors,
     ReportDocumentNeverCarriesQuarantinedBehaviorAsExecutable) {
  const MigrationResult migrated = migrate_fixture("avui2-system-monitor");
  const nlohmann::json report = migrated.report.to_json();
  const std::string dumped = report.dump();
  // The report carries action metadata only; command text never leaks into
  // the report document.
  EXPECT_EQ(dumped.find("mpstat"), std::string::npos);
  EXPECT_EQ(dumped.find("ps aux"), std::string::npos);
  for (const auto &action : report.at("actions")) {
    EXPECT_TRUE(action.contains("code"));
    EXPECT_TRUE(action.contains("confidence"));
    EXPECT_TRUE(action.contains("object_path"));
    EXPECT_TRUE(action.contains("message"));
    EXPECT_TRUE(action.contains("manual"));
    const std::string confidence = action.at("confidence").get<std::string>();
    EXPECT_TRUE(confidence == "high" || confidence == "medium" ||
                confidence == "low");
  }
}

} // namespace
} // namespace avui::config
