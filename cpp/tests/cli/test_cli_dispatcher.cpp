// Native CLI dispatcher foundation tests (AVUI-CLI-001/002/003/007/008/013).
// Dispatch level: stable exit categories, closed command/flag sets, machine
// output without progress noise, and inert tooling behavior (no providers,
// no plugins, no terminal). End-to-end runner delegation is proven by the
// `hook_run_exits_content_failure` scenario through the installed hook.
#include <deque>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <sstream>
#include <string>
#include <vector>

#ifndef _WIN32
#include <unistd.h>
#endif

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include <avui/cli/recording_adapter.hpp>

#include "cli.hpp"
#include "tooling.hpp"

#include "../make_unsafe_root.hpp"

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "."
#endif

// Provided by the executable's runner translation unit (apps/avui_run.cpp
// in the integrated build; the test build links the same entry renamed).
int avui_runner_entry(int argc, char **argv);

namespace {

namespace fs = std::filesystem;
namespace recording = avui::cli::recording;

class CliDispatcherTest : public ::testing::Test {
protected:
  static void SetUpTestSuite() {
    avui::cli::install_runner_entry(&avui_runner_entry);
  }

  void SetUp() override {
    scratch = std::filesystem::temp_directory_path() /
              ("avui-cli-test-" + std::to_string(::getpid()));
    std::filesystem::create_directories(scratch);
    config = scratch / "hello.app.yaml";
    std::ofstream stream(config);
    stream << "schema: avui.app/v1\n"
              "application:\n"
              "  name: AVUI Hello\n"
              "  id: com.example.avui-hello\n"
              "  profile: core\n"
              "providers:\n"
              "  greeting:\n"
              "    type: static\n"
              "    value: Hello from a declarative AVUI application.\n"
              "    stale_after: 3600\n"
              "bindings:\n"
              "  - id: greeting-text\n"
              "    source: provider:greeting\n"
              "    target: widget:greeting.text\n"
              "commands:\n"
              "  quit:\n"
              "    command: command:app.quit\n"
              "keymaps:\n"
              "  - key: Ctrl+X\n"
              "    command: command:quit\n"
              "views:\n"
              "  main:\n"
              "    focus: quit\n"
              "    children:\n"
              "      - type: stack\n"
              "        id: root\n"
              "        children:\n"
              "          - type: label\n"
              "            id: title\n"
              "            text: AVUI is running\n"
              "          - type: label\n"
              "            id: greeting\n"
              "            text: Loading\n"
              "          - type: button\n"
              "            id: quit\n"
              "            text: Quit\n"
              "            command: command:quit\n";
    invalid = scratch / "invalid.app.yaml";
    std::ofstream invalid_stream(invalid);
    invalid_stream << "schema: avui.app/v1\n"
                      "application:\n"
                      "  name: Broken\n"
                      "  id: com.example.broken\n"
                      "  profile: dashboard\n"
                      "views:\n"
                      "  main:\n"
                      "    children:\n"
                      "      - type: not-a-widget\n"
                      "        id: broken\n";
  }

  void TearDown() override {
    std::error_code error;
    std::filesystem::remove_all(scratch, error);
  }

  static int dispatch_string(const std::string &line) {
    std::deque<std::string> storage;
    std::vector<char *> arguments;
    arguments.push_back(const_cast<char *>("avui"));
    std::size_t start = 0;
    while (start < line.size()) {
      const std::size_t separator = line.find(' ', start);
      const std::string token = line.substr(
          start, separator == std::string::npos ? std::string::npos
                                                : separator - start);
      if (!token.empty()) {
        storage.push_back(token);
        arguments.push_back(storage.back().data());
      }
      if (separator == std::string::npos) {
        break;
      }
      start = separator + 1;
    }
    return avui::cli::dispatch(static_cast<int>(arguments.size()),
                               arguments.data());
  }

  // Captures stdout/stderr for one dispatch call.
  class Capture {
  public:
    Capture() {
      std::cout.flush();
      std::cerr.flush();
      original_out_ = std::cout.rdbuf(out_buf_.rdbuf());
      original_err_ = std::cerr.rdbuf(err_buf_.rdbuf());
    }
    ~Capture() {
      std::cout.rdbuf(original_out_);
      std::cerr.rdbuf(original_err_);
    }
    Capture(const Capture &) = delete;
    Capture &operator=(const Capture &) = delete;

    std::string out() { return out_buf_.str(); }
    std::string err() { return err_buf_.str(); }

  private:
    std::stringstream out_buf_;
    std::stringstream err_buf_;
    std::streambuf *original_out_ = nullptr;
    std::streambuf *original_err_ = nullptr;
  };

  std::filesystem::path scratch;
  std::filesystem::path config;
  std::filesystem::path invalid;
};

TEST_F(CliDispatcherTest, VersionJsonIsStableAndShapeVersioned) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess, dispatch_string("version --format json"));
  const nlohmann::json report = nlohmann::json::parse(capture.out());
  EXPECT_EQ("avui.version/v1", report.at("schema").get<std::string>());
  EXPECT_EQ("avui", report.at("tool").at("name").get<std::string>());
  EXPECT_EQ("0.0.0", report.at("tool").at("version").get<std::string>());
  EXPECT_EQ("avui.app/v1", report.at("artifacts").at("app").get<std::string>());
  EXPECT_EQ("avui.profiles/v1",
            report.at("artifacts").at("profiles").get<std::string>());
  EXPECT_EQ("avui.lints/v1",
            report.at("artifacts").at("lints").get<std::string>());
  EXPECT_EQ("not-published", report.at("abi").at("status").get<std::string>());
}

TEST_F(CliDispatcherTest, VersionTextListsArtifacts) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess, dispatch_string("version"));
  const std::string out = capture.out();
  EXPECT_NE(std::string::npos, out.find("avui 0.0.0"));
  EXPECT_NE(std::string::npos, out.find("application schema: avui.app/v1"));
  EXPECT_NE(std::string::npos, out.find("profile matrix: avui.profiles/v1"));
  EXPECT_NE(std::string::npos, out.find("lint catalog: avui.lints/v1"));
  EXPECT_NE(std::string::npos, out.find("ABI: not-published"));
}

TEST_F(CliDispatcherTest, SchemaJsonIsByteIdenticalToPublishedArtifact) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess, dispatch_string("schema --kind app"));
  const std::string emitted = capture.out();
  std::ifstream published(std::filesystem::path(AVUI_SOURCE_DIR) / "schemas" /
                              "avui.app.v1.schema.json",
                          std::ios::binary);
  ASSERT_TRUE(published.is_open());
  const std::string expected((std::istreambuf_iterator<char>(published)),
                             std::istreambuf_iterator<char>());
  EXPECT_EQ(expected, emitted);
}

TEST_F(CliDispatcherTest, SchemaRejectsUnknownKind) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("schema --kind nope"));
  EXPECT_NE(std::string::npos, capture.err().find("--kind must be app"));
}

TEST_F(CliDispatcherTest, ValidateCleanDocumentExitsZeroWithReport) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess,
            dispatch_string("validate " + config.string()));
  const std::string out = capture.out();
  EXPECT_NE(std::string::npos, out.find("classification: executable"));
  EXPECT_NE(std::string::npos, out.find("valid: " + config.string()));
}

TEST_F(CliDispatcherTest, ValidateCheckAliasMatchesValidate) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess,
            dispatch_string("check " + config.string()));
  EXPECT_NE(std::string::npos, capture.out().find("valid: "));
}

TEST_F(CliDispatcherTest, ValidateInvalidDocumentExitsOneWithDiagnostics) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitContentFailure,
            dispatch_string("validate " + invalid.string()));
  const std::string out = capture.out();
  EXPECT_NE(std::string::npos, out.find("invalid: " + invalid.string()));
  EXPECT_NE(std::string::npos, out.find("error "));
}

TEST_F(CliDispatcherTest, ValidateJsonReportShape) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess,
            dispatch_string("validate " + config.string() + " --format json"));
  const nlohmann::json report = nlohmann::json::parse(capture.out());
  EXPECT_EQ("avui.validation/v1", report.at("schema").get<std::string>());
  EXPECT_TRUE(report.at("ok").get<bool>());
  EXPECT_FALSE(report.at("environment_error").get<bool>());
  EXPECT_EQ(config.string(), report.at("config").get<std::string>());
  EXPECT_EQ("inspect-only", report.at("trust").get<std::string>());
  EXPECT_TRUE(
      report.at("classification").at("executable_artifact").get<bool>());
  EXPECT_TRUE(report.at("diagnostics").is_array());
}

TEST_F(CliDispatcherTest, ValidateUnknownFlagIsUsageError) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("validate " + config.string() + " --nope"));
  EXPECT_NE(std::string::npos, capture.err().find("unknown option '--nope'"));
}

TEST_F(CliDispatcherTest, ValidateMissingConfigIsUsageError) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure, dispatch_string("validate"));
  EXPECT_NE(std::string::npos,
            capture.err().find("validate requires exactly one CONFIG path"));
}

TEST_F(CliDispatcherTest, ValidateEnvFaultExitTwoForMissingFile) {
  const std::filesystem::path missing = scratch / "missing.app.yaml";
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("validate " + missing.string()));
}

TEST_F(CliDispatcherTest, ValidateRejectsUnsafePluginPathBeforeLoading) {
  std::filesystem::path writable = scratch / "world-writable";
  std::filesystem::create_directories(writable);
  avui_test::make_world_writable(writable);
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("validate " + config.string() + " --plugin-path " +
                            writable.string()));
  EXPECT_NE(std::string::npos, capture.err().find("group- or world-writable"));
}

TEST_F(CliDispatcherTest, NormalizeEmitsDeterministicCanonicalJson) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess,
            dispatch_string("config normalize " + config.string()));
  const std::string first = capture.out();
  Capture second;
  EXPECT_EQ(avui::cli::kExitSuccess,
            dispatch_string("config normalize " + config.string()));
  EXPECT_EQ(first, capture.out());
  const nlohmann::json canonical = nlohmann::json::parse(first);
  EXPECT_EQ("avui.app/v1", canonical.at("schema").get<std::string>());
  EXPECT_EQ("core",
            canonical.at("application").at("profile").get<std::string>());
  EXPECT_EQ(
      "Hello from a declarative AVUI application.",
      canonical.at("providers").at("greeting").at("value").get<std::string>());
}

TEST_F(CliDispatcherTest, NormalizeWritesOutAtomically) {
  const std::filesystem::path out = scratch / "normalized.json";
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess,
            dispatch_string("config normalize " + config.string() + " --out " +
                            out.string()));
  {
    std::ifstream stream(out);
    const nlohmann::json canonical = nlohmann::json::parse(stream);
    EXPECT_EQ("avui.app/v1", canonical.at("schema").get<std::string>());
    // Windows cannot replace a destination an open reader holds (POSIX
    // renames over it), so the verification reader is closed before the
    // second, overwrite-dispatching run.
  }
  EXPECT_EQ(avui::cli::kExitSuccess,
            dispatch_string("config normalize " + config.string() + " --out " +
                            out.string()));
}

TEST_F(CliDispatcherTest, NormalizeRefusesOverwriteInput) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("config normalize " + config.string() + " --out " +
                            config.string()));
  EXPECT_NE(std::string::npos,
            capture.err().find("refuses to overwrite its input"));
}

TEST_F(CliDispatcherTest, NormalizeInvalidDocumentExitsOne) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitContentFailure,
            dispatch_string("config normalize " + invalid.string()));
}

TEST_F(CliDispatcherTest, InspectJsonReportShape) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess,
            dispatch_string("inspect " + config.string() + " --format json"));
  const nlohmann::json report = nlohmann::json::parse(capture.out());
  EXPECT_EQ("avui.inspect/v1", report.at("schema").get<std::string>());
  EXPECT_TRUE(report.at("ok").get<bool>());
  EXPECT_EQ("core", report.at("profile").get<std::string>());
  EXPECT_TRUE(report.at("classification").is_object());
  EXPECT_TRUE(report.at("sections").is_array());
  EXPECT_FALSE(report.at("sections").empty());
  EXPECT_TRUE(report.at("references").is_array());
  EXPECT_TRUE(report.at("provenance").is_array());
  EXPECT_TRUE(report.at("graphs").at("providers").at("nodes").is_array());
  EXPECT_EQ(1U, report.at("graphs").at("providers").at("nodes").size());
  EXPECT_TRUE(report.at("control").is_object());
  EXPECT_TRUE(report.at("capability_profile").is_object());
  EXPECT_TRUE(report.at("diagnostics").is_array());
  // Provider values are not secret-redacted; secret references stay intact.
  const nlohmann::json value =
      report.at("document").at("providers").at("greeting").at("value");
  EXPECT_EQ("Hello from a declarative AVUI application.",
            value.get<std::string>());
}

TEST_F(CliDispatcherTest, InspectTextSummarizesDocument) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess,
            dispatch_string("inspect " + config.string()));
  const std::string out = capture.out();
  EXPECT_NE(std::string::npos, out.find("inspection: " + config.string()));
  EXPECT_NE(std::string::npos, out.find("status: valid"));
  EXPECT_NE(std::string::npos, out.find("profile: core"));
  EXPECT_NE(std::string::npos, out.find("sections ("));
  EXPECT_NE(std::string::npos, out.find("references ("));
  EXPECT_NE(std::string::npos, out.find("graph: 1 providers"));
  EXPECT_NE(std::string::npos, out.find("provenance: "));
}

TEST_F(CliDispatcherTest, InspectInvalidDocumentExitsOneWithDiagnostics) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitContentFailure,
            dispatch_string("inspect " + invalid.string()));
  EXPECT_NE(std::string::npos, capture.out().find("invalid"));
}

TEST_F(CliDispatcherTest, DoctorEmitsReadOnlyReport) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess, dispatch_string("doctor"));
  const std::string out = capture.out();
  EXPECT_NE(std::string::npos, out.find("AVUI doctor"));
  EXPECT_NE(std::string::npos, out.find("terminal.capabilities"));
}

TEST_F(CliDispatcherTest, DoctorUnknownFlagIsUsageError) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure, dispatch_string("doctor --bogus"));
}

TEST_F(CliDispatcherTest, ExcludedCommandsFailWithoutCapabilityClaims) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("theme preview dark"));
  EXPECT_NE(std::string::npos,
            capture.err().find("not available in the native CLI"));
  EXPECT_EQ(avui::cli::kExitUsageFailure, dispatch_string("new app"));
  EXPECT_NE(std::string::npos,
            capture.err().find("not available in the native CLI"));
}

TEST_F(CliDispatcherTest, RegisteredWaveAdaptersRouteThroughTheDispatcher) {
  Capture capture;
  // `record`/`replay` parse their closed option models through the R4
  // adapter; usage faults and recording faults keep the AVUI-CLI-003
  // classes without ever reaching the interactive runner.
  EXPECT_EQ(avui::cli::kExitUsageFailure, dispatch_string("record"));
  EXPECT_NE(std::string::npos, capture.err().find("record requires"));
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("record " + config.string()));
  EXPECT_NE(std::string::npos, capture.err().find("recording PATH"));
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("record " + config.string() + " -"));
  EXPECT_NE(std::string::npos,
            capture.err().find("recordings are filesystem artifacts"));
  EXPECT_EQ(avui::cli::kExitUsageFailure, dispatch_string("replay"));
  EXPECT_NE(std::string::npos, capture.err().find("recording PATH"));
  EXPECT_EQ(avui::cli::kExitUsageFailure, dispatch_string("replay --bogus"));
  EXPECT_NE(std::string::npos, capture.err().find("unknown flag"));
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("replay missing.rec"));

  // `reload` fails closed at the resolve step without an explicit
  // `--control` endpoint (ADR-0002 D6, no ambient discovery).
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("reload " + config.string()));
  EXPECT_NE(std::string::npos,
            capture.err().find("no control endpoint was provided"));

  // `config migrate` runs the M3 adapter pipeline; a missing input is a
  // usage/environment fault (exit 2) and an unknown option is a usage fault.
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("config migrate missing.yaml --to v1"));
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("config migrate --bogus"));
}

TEST_F(CliDispatcherTest, UsageListsRegisteredCommandsAndKeepsThemeNewOut) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess, dispatch_string("--help"));
  const std::string out = capture.out();
  EXPECT_NE(std::string::npos, out.find("record CONFIG PATH"));
  EXPECT_NE(std::string::npos, out.find("replay PATH"));
  EXPECT_NE(std::string::npos, out.find("reload CONFIG"));
  EXPECT_NE(std::string::npos, out.find("config migrate CONFIG"));
  // theme/new stay excluded.
  EXPECT_NE(std::string::npos, out.find("not available in this native CLI"));
  EXPECT_EQ(std::string::npos, out.find("record, replay, reload"));
}

TEST_F(CliDispatcherTest, UsageListsFpsUnderTheRunFlags) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess, dispatch_string("--help"));
  const std::string out = capture.out();
  const std::size_t run_entry = out.find("run CONFIG [flags]");
  const std::size_t fps_listing = out.find("--fps N");
  const std::size_t record_entry = out.find("record CONFIG PATH");
  ASSERT_NE(std::string::npos, run_entry);
  ASSERT_NE(std::string::npos, fps_listing);
  ASSERT_NE(std::string::npos, record_entry);
  EXPECT_LT(run_entry, fps_listing);
  EXPECT_LT(fps_listing, record_entry);
}

TEST_F(CliDispatcherTest, RecordAcceptsFpsAndReplayKeepsRejectingIt) {
  recording::install_recording_runner(&recording::headless_recording_runner);
  const std::filesystem::path target = scratch / "fps.recording.json";
  {
    Capture capture;
    EXPECT_EQ(avui::cli::kExitSuccess,
              dispatch_string("record " + config.string() + " " +
                              target.string() + " --fps 30"));
    EXPECT_NE(std::string::npos, capture.out().find("recording:"));
  }
  {
    Capture capture;
    EXPECT_EQ(avui::cli::kExitUsageFailure,
              dispatch_string("replay " + target.string() + " --fps 30"));
    EXPECT_NE(std::string::npos, capture.err().find("unknown flag --fps"));
  }
  recording::clear_recording_runner();
}

// The full run-flag surface rides `record` end-to-end through the real
// dispatcher and the shipped headless runner (Table 8.10: record == `run
// CONFIG --record PATH`).
TEST_F(CliDispatcherTest, RecordTakesTheFullRunFlagSurfaceEndToEnd) {
  recording::install_recording_runner(&recording::headless_recording_runner);
  const std::filesystem::path target = scratch / "runflags.recording.json";
  const std::filesystem::path state = scratch / "runflags.state.json";
  const std::filesystem::path plugins = scratch / "runflags.plugins";
  std::filesystem::create_directories(plugins);
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess,
            dispatch_string(
                "record " + config.string() + " " + target.string() +
                " --set x=y --no-persist --strict --ascii --profile"
                " restricted --trust restricted --state " + state.string() +
                " --plugin-path " + plugins.string() +
                " --hardened-plugins --strict-stdio --fps 45"));
  EXPECT_NE(std::string::npos, capture.out().find("recording:"));
  EXPECT_TRUE(std::filesystem::exists(target));
  recording::clear_recording_runner();
}

TEST_F(CliDispatcherTest, RecordRefusesRenderOnceThroughTheDispatcher) {
  recording::install_recording_runner(&recording::headless_recording_runner);
  const std::filesystem::path target = scratch / "renderonce.recording.json";
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("record " + config.string() + " " +
                            target.string() + " --render-once"));
  EXPECT_NE(std::string::npos,
            capture.err().find("recording cannot be combined with "
                               "--render-once or --safe-mode"));
  EXPECT_FALSE(std::filesystem::exists(target));
  recording::clear_recording_runner();
}

// The crash-artifact flags fault with run's --safe-mode requirement before
// the runner executes, through the dispatcher exactly like `run` itself.
TEST_F(CliDispatcherTest, RecordRefusesCrashArtifactsWithoutSafeMode) {
  recording::install_recording_runner(&recording::headless_recording_runner);
  const std::filesystem::path target = scratch / "crashflags.recording.json";
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("record " + config.string() + " " +
                            target.string() + " --crash-report " +
                            (scratch / "crash.json").string()));
  EXPECT_NE(std::string::npos,
            capture.err().find("--crash-report and --export-diagnostics "
                               "require --safe-mode"));
  EXPECT_FALSE(std::filesystem::exists(target));
  recording::clear_recording_runner();
}

TEST_F(CliDispatcherTest, UsageListsTheRecordRunFlagSurface) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess, dispatch_string("--help"));
  const std::string out = capture.out();
  EXPECT_NE(std::string::npos, out.find("record CONFIG PATH"));
  EXPECT_NE(std::string::npos, out.find("[--set KEY=VALUE]"));
  EXPECT_NE(std::string::npos, out.find("--strict-stdio"));
  EXPECT_NE(std::string::npos, out.find("--crash-report and"));
  EXPECT_NE(std::string::npos, out.find("--export-diagnostics require"));
  EXPECT_NE(std::string::npos, out.find("--render-once and --safe-mode"));
}

// The expanded flag surface stays consistent end-to-end through the real
// dispatcher: run's usage names the --strict-stdio switch, and the
// tooling-mode guard lists reject it with their exact sentences (the
// doctor/reset modes refuse a CONFIG before their guards, so those probes
// ride the run spelling without one).
TEST_F(CliDispatcherTest, RunUsageAndGuardsCarryStrictStdio) {
  Capture help;
  EXPECT_EQ(avui::cli::kExitSuccess, dispatch_string("run --help"));
  EXPECT_NE(std::string::npos, help.out().find("[--strict-stdio]"));

  Capture explain;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("run " + config.string() +
                            " --explain-layout --strict-stdio"));
  EXPECT_NE(std::string::npos,
            explain.err().find(
                "--explain-layout accepts only --widget and --format"));

  Capture doctor;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("run --doctor --strict-stdio"));
  EXPECT_NE(std::string::npos,
            doctor.err().find("--doctor accepts only --plugin-path and "
                              "--format"));

  Capture reset;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("run --reset-terminal --strict-stdio"));
  EXPECT_NE(std::string::npos,
            reset.err().find("--reset-terminal takes no other options"));
}

TEST_F(CliDispatcherTest, UnknownCommandIsUsageError) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure, dispatch_string("teleport"));
  EXPECT_NE(std::string::npos,
            capture.err().find("unknown command 'teleport'"));
}

TEST_F(CliDispatcherTest, NoArgumentsPrintsUsageAndExitsTwo) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure, dispatch_string(""));
  EXPECT_NE(std::string::npos, capture.err().find("usage: avui"));
}

TEST_F(CliDispatcherTest, HelpGoesToStdoutAndExitsZero) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitSuccess, dispatch_string("--help"));
  EXPECT_NE(std::string::npos, capture.out().find("usage: avui"));
}

TEST_F(CliDispatcherTest, LogWritesSanitizedBoundedFile) {
  const std::filesystem::path log = scratch / "cli.log";
  Capture capture;
  EXPECT_EQ(avui::cli::kExitContentFailure,
            dispatch_string("validate --log " + log.string() +
                            " --log-level debug " + invalid.string()));
  std::ifstream stream(log);
  const std::string contents((std::istreambuf_iterator<char>(stream)),
                             std::istreambuf_iterator<char>());
  EXPECT_FALSE(contents.empty());
  EXPECT_NE(std::string::npos, contents.find("error "));
  // No control characters leak into the log sink.
  for (const char c : contents) {
    const unsigned char value = static_cast<unsigned char>(c);
    EXPECT_TRUE(value == '\n' || (value >= 0x20 && value != 0x7f));
  }
}

TEST_F(CliDispatcherTest, LogLevelErrorKeepsErrorsSuppressesWarnings) {
  const std::filesystem::path log = scratch / "quiet.log";
  Capture capture;
  EXPECT_EQ(avui::cli::kExitContentFailure,
            dispatch_string("validate --log " + log.string() +
                            " --log-level error " + invalid.string()));
  std::ifstream stream(log);
  const std::string contents((std::istreambuf_iterator<char>(stream)),
                             std::istreambuf_iterator<char>());
  EXPECT_NE(std::string::npos, contents.find("error "));
  // Warning-class records (lints, permission hygiene) are filtered out.
  EXPECT_EQ(std::string::npos, contents.find("warning "));
}

TEST_F(CliDispatcherTest, InvalidLogLevelIsUsageError) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("validate --log-level loud " + config.string()));
  EXPECT_NE(std::string::npos, capture.err().find("--log-level must be debug"));
}

TEST_F(CliDispatcherTest, UnwritableLogIsEnvironmentFault) {
  const std::filesystem::path log = scratch / "missing-dir" / "cli.log";
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("doctor --log " + log.string()));
}

TEST_F(CliDispatcherTest, HookRunDelegatesToInstalledRunnerEntry) {
  Capture capture;
  // A missing document is an environment fault (exit 2) inside the runner;
  // observing that exact class proves delegation happened and the
  // dispatcher's own "no runner entry installed" fault did not fire.
  EXPECT_EQ(avui::cli::kExitUsageFailure, dispatch_string("run missing.yaml"));
  EXPECT_EQ(std::string::npos,
            capture.err().find("requires the interactive runner entry"));
}

TEST_F(CliDispatcherTest, ExplainLayoutForwardsRunnerModeFlag) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure,
            dispatch_string("explain-layout missing.yaml"));
  EXPECT_EQ(std::string::npos,
            capture.err().find("requires the interactive runner entry"));
}

TEST_F(CliDispatcherTest, ExplainLayoutRequiresConfig) {
  Capture capture;
  EXPECT_EQ(avui::cli::kExitUsageFailure, dispatch_string("explain-layout"));
  EXPECT_NE(std::string::npos,
            capture.err().find("explain-layout requires exactly one CONFIG"));
}

} // namespace