// End-to-end `config reload` CLI scenarios (AVUI-CLI-006, ADR-0002
// D3/D6/D7/D10) — B02/L3.
//
// Drives the isolated CLI command adapter (avui::cli::reload_command)
// through a loopback transport into the real server-side operation
// adapter (ConfigReloadService) wired to the real L1 reload engine
// (make_control_reload_executor) over a protocol-faithful target, with a
// real AuditLog recording the correlated `config.reload` records. The
// shared command matrix lives at tests/cli/avui_cli_reload_matrix_v1.json
// and is executed against both runtimes (the Python executor is
// python/tests/test_reload_cli_e2e.py).
//
// The cross-runtime request-byte parity pin lives at
// tests/control/avui_config_reload_request_parity_v1.json: the native
// envelope and the Python `build_reload_request` envelope for the same
// fixed inputs must be byte-identical canonical JSON.
//
// Not CMake-registered (integration delta I02); manual focused link.
#include <avui/cli/reload_command.hpp>

#include <avui/config/reload.hpp>
#include <avui/config/reload_control_binding.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/reload_client.hpp>
#include <avui/control/reload_operation.hpp>
#include <avui/control/session.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/ipc.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

#include <filesystem>
#include <fstream>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "."
#endif

namespace avui::cli {
namespace {

const nlohmann::json &reload_matrix() {
  static const nlohmann::json document = [] {
    std::ifstream stream(std::filesystem::path(AVUI_SOURCE_DIR) / "tests" /
                         "cli" / "avui_cli_reload_matrix_v1.json");
    if (!stream.is_open()) {
      throw std::runtime_error("cannot open avui_cli_reload_matrix_v1.json");
    }
    nlohmann::json parsed = nlohmann::json::parse(stream);
    if (parsed.at("schema") != "avui.cli-reload-matrix/v1") {
      throw std::runtime_error("unexpected reload matrix schema");
    }
    return parsed;
  }();
  return document;
}

// Minimal protocol-faithful reload target (mirrors the L1/L2C fakes).
class FakeTarget final : public config::ReloadTarget {
public:
  explicit FakeTarget(nlohmann::json document, std::uint64_t generation = 7)
      : document_(std::move(document)), generation_(generation) {}

  const nlohmann::json &running_document() const override { return document_; }
  std::uint64_t configuration_generation() const override {
    return generation_;
  }
  std::uint64_t
  run_on_writer(const std::function<std::uint64_t()> &operation) override {
    return operation();
  }
  void apply_reload_changes(const std::vector<config::ReloadChange> &changes,
                            const nlohmann::json &candidate) override {
    for (const config::ReloadChange &change : changes) {
      captured_[change.path] = value_at(document_, change.path);
      set_at(document_, change.path, value_at(candidate, change.path));
    }
  }
  void restart_provider(const std::string &provider_id) override {
    restarted_.push_back(provider_id);
  }
  void rebuild_view(const std::string &view_id) override {
    rebuilt_.push_back(view_id);
  }
  void restore_reload_changes(
      const std::vector<config::ReloadChange> &changes) override {
    for (const config::ReloadChange &change : changes) {
      const auto captured = captured_.find(change.path);
      if (captured != captured_.end()) {
        set_at(document_, change.path, captured->second);
      }
    }
  }
  std::uint64_t advance_configuration_generation() override {
    return ++generation_;
  }

  const nlohmann::json &document() const { return document_; }
  std::uint64_t generation() const { return generation_; }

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
      if (current->is_object()) {
        const auto found = current->find(segment);
        if (found == current->end()) {
          return nullptr;
        }
        current = &found.value();
      } else if (current->is_array()) {
        const std::size_t index = static_cast<std::size_t>(std::stoul(segment));
        if (index >= current->size()) {
          return nullptr;
        }
        current = &(*current)[index];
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
                                 const std::string &path) {
    const nlohmann::json *found = node_at(node, path);
    return found == nullptr ? nlohmann::json(nullptr) : *found;
  }
  static void set_at(nlohmann::json &node, const std::string &path,
                     const nlohmann::json &value) {
    const std::size_t dot = path.rfind('.');
    const std::string leaf =
        dot == std::string::npos ? path : path.substr(dot + 1);
    nlohmann::json *parent =
        dot == std::string::npos
            ? &node
            : const_cast<nlohmann::json *>(node_at(node, path.substr(0, dot)));
    if (parent != nullptr && parent->is_object()) {
      (*parent)[leaf] = value;
    }
  }

  nlohmann::json document_;
  std::uint64_t generation_;
  std::map<std::string, nlohmann::json> captured_;
  std::vector<std::string> restarted_;
  std::vector<std::string> rebuilt_;
};

// In-process loopback transport: the framed request is decoded and handed
// to the real ConfigReloadService (queue + scheduler drained
// synchronously), and the outcome is framed back. No sockets anywhere —
// the production Unix-domain-socket transport is host wiring (D6.3).
class LoopbackTransport final : public control::ConfigReloadTransport {
public:
  LoopbackTransport(std::unique_ptr<control::ConfigReloadService> &service,
                    Queue &queue, Scheduler &scheduler)
      : service_(service), queue_(queue), scheduler_(scheduler) {}

  void connect(const std::string &endpoint) override {
    ++connect_calls;
    connected_endpoint = endpoint;
    if (endpoint.find("/dead.") != std::string::npos) {
      throw control::ConfigReloadTransportError(
          control::ConfigReloadClientStep::Connect,
          "connection refused by " + endpoint);
    }
  }

  std::string request(std::string_view framed_request,
                      std::uint32_t /*timeout_ms*/) override {
    ++request_calls;
    IpcFrameDecoder decoder(control::kConfigReloadMaxEnvelopeBytes);
    const IpcDecodeBatch batch = decoder.feed(framed_request);
    if (decoder.fatal() || batch.frames.size() != 1 ||
        batch.frames.front().type != IpcMessageType::HostOp) {
      throw control::ConfigReloadTransportError(
          control::ConfigReloadClientStep::Transmit,
          "loopback transport requires one HOST_OP frame");
    }
    const nlohmann::json envelope_document =
        decode_ipc_json(batch.frames.front().payload);
    last_request_document = envelope_document;
    control::ConfigReloadOutcome delivered;
    bool completed = false;
    if (!service_->submit(envelope_document,
                          [&](control::ConfigReloadOutcome outcome) {
                            delivered = std::move(outcome);
                            completed = true;
                          })) {
      throw control::ConfigReloadTransportError(
          control::ConfigReloadClientStep::Transmit,
          "the control queue refused the operation");
    }
    queue_.drain(4096);
    scheduler_.run_due();
    queue_.drain(4096);
    if (!completed) {
      throw control::ConfigReloadTransportError(
          control::ConfigReloadClientStep::Transmit,
          "the control operation never completed");
    }
    last_outcome = delivered.to_json();
    nlohmann::json response = *last_outcome;
    // Schema 4.1 payloads carry their own non-empty `$schema` identifier
    // (the same additive member the request frame carries).
    response["$schema"] = "avui.control/v1";
    IpcFrame frame;
    frame.type = IpcMessageType::HostOp;
    frame.payload =
        encode_ipc_json(response, control::kConfigReloadMaxEnvelopeBytes);
    const std::vector<std::uint8_t> bytes =
        encode_ipc_frame(frame, control::kConfigReloadMaxEnvelopeBytes);
    return std::string(bytes.begin(), bytes.end());
  }

  void close() noexcept override {}

  int connect_calls = 0;
  int request_calls = 0;
  std::string connected_endpoint;
  std::optional<nlohmann::json> last_request_document;
  std::optional<nlohmann::json> last_outcome;

private:
  std::unique_ptr<control::ConfigReloadService> &service_;
  Queue &queue_;
  Scheduler &scheduler_;
};

nlohmann::json canonical_running_document() {
  // The server's running document: the canonical plan form of the
  // fixture's `running` document, exactly as each runtime's pipeline
  // produces it.
  const std::string yaml =
      reload_matrix().at("documents").at("running").get<std::string>();
  const config::SourceResult parsed =
      config::parse_app_source(yaml, "reload-e2e-running");
  if (!parsed.ok() || !parsed.document.has_value()) {
    throw std::runtime_error("the running fixture document must parse");
  }
  return config::revalidate_reload_document(parsed.document->value);
}

std::string write_document(const std::filesystem::path &directory,
                           const std::string &name, const std::string &yaml) {
  const std::filesystem::path path = directory / name;
  std::ofstream stream(path, std::ios::binary | std::ios::trunc);
  stream << yaml;
  return path.string();
}

std::string expand_endpoint(const std::string &scenario) {
  if (scenario == "live") {
    return "/avui-e2e/live.control.sock";
  }
  if (scenario == "dead") {
    return "/avui-e2e/dead.control.sock";
  }
  return scenario; // "remote" spellings pass through verbatim
}

class ReloadCommandE2E : public ::testing::Test {
protected:
  ReloadCommandE2E()
      : emitter([this] { return ++event_sequence; }, clock, "reload-e2e"),
        audit(audit_options()), approvals("avui://app/com.example.demo",
                                          scheduler, emitter, {}, {}, &audit),
        sessions("avui://app/com.example.demo", scheduler, emitter, {},
                 &approvals, {}, control::kMaximumControlSessions, &audit),
        transport(service, queue, scheduler) {
    target = std::make_unique<FakeTarget>(canonical_running_document());
    service = std::make_unique<control::ConfigReloadService>(
        queue, scheduler, config::make_control_reload_executor(*target),
        config::make_control_reload_previewer(*target), &approvals, &audit,
        control::ConfigReloadAuthorizer{}, &sessions);
    directory =
        std::filesystem::temp_directory_path() /
        ("avui-reload-e2e-" + std::to_string(static_cast<long>(::getpid())) +
         "-" + std::to_string(++workdir_counter));
    std::filesystem::create_directories(directory);
  }

  ~ReloadCommandE2E() override {
    service->close();
    service.reset();
    sessions.close();
    approvals.close();
    audit.close();
    queue.drain(4096);
    std::error_code ignore;
    std::filesystem::remove_all(directory, ignore);
  }

  static control::AuditLogOptions audit_options() {
    control::AuditLogOptions options;
    options.timestamp_factory = [] { return "2026-09-05T10:14:03.512Z"; };
    return options;
  }

  // Write the case document and run the adapter dispatch end to end.
  ConfigReloadCommandReport run_case(const nlohmann::json &entry) {
    std::vector<std::string> argv;
    const std::string scenario = entry.value("endpoint", "absent");
    bool wrote_document = false;
    for (const auto &argument : entry.at("argv")) {
      std::string spelling = argument.get<std::string>();
      if (spelling == "{config}") {
        if (!wrote_document) {
          config_path =
              write_document(directory, "candidate.yaml",
                             reload_matrix()
                                 .at("documents")
                                 .at(entry.at("document").get<std::string>())
                                 .get<std::string>());
          wrote_document = true;
        }
        spelling = config_path;
      } else if (spelling == "{endpoint}") {
        spelling = expand_endpoint(scenario);
      }
      argv.push_back(std::move(spelling));
    }
    return dispatch_config_reload_command(argv, transport);
  }

  VirtualClock clock;
  Queue queue;
  Scheduler scheduler{clock, queue};
  std::uint64_t event_sequence = 0;
  EventEmitter emitter;
  control::AuditLog audit;
  control::ApprovalRegistry approvals;
  control::SessionRegistry sessions;
  std::unique_ptr<FakeTarget> target;
  std::unique_ptr<control::ConfigReloadService> service;
  LoopbackTransport transport;
  std::filesystem::path directory;
  std::string config_path;

  static std::atomic<int> workdir_counter;
};

std::atomic<int> ReloadCommandE2E::workdir_counter{0};

// ---------------------------------------------------------------------------
// Shared matrix (both runtimes execute the same rows)
// ---------------------------------------------------------------------------

TEST_F(ReloadCommandE2E, EveryMatrixCaseAgreesWithTheSharedExitRow) {
  const nlohmann::json &cases = reload_matrix().at("cases");
  ASSERT_FALSE(cases.empty());
  for (const auto &entry : cases) {
    SCOPED_TRACE(entry.at("id").get<std::string>());
    transport.connect_calls = 0;
    transport.request_calls = 0;
    const std::uint64_t generation_before = target->generation();
    const int expected_exit = entry.at("exit").get<int>();
    const ConfigReloadCommandReport report = run_case(entry);
    EXPECT_EQ(report.exit_code, expected_exit)
        << "diagnostic: " << report.machine.dump() << " / " << report.human;

    const nlohmann::json *machine = nullptr;
    if (!report.machine.is_null()) {
      machine = &report.machine;
      EXPECT_EQ(machine->at("schema"), "avui.control.config.reload/v1");
    }
    if (entry.contains("outcome")) {
      ASSERT_NE(machine, nullptr);
      EXPECT_EQ(machine->at("result").at("outcome"),
                entry.at("outcome").get<std::string>());
    }
    if (entry.contains("step")) {
      ASSERT_NE(machine, nullptr);
      EXPECT_EQ(machine->at("failure").at("step"),
                entry.at("step").get<std::string>());
    }
    if (entry.contains("machine")) {
      ASSERT_NE(machine, nullptr);
      const nlohmann::json &expectation = entry.at("machine");
      if (expectation.contains("schema")) {
        EXPECT_EQ(machine->at("schema"), expectation.at("schema"));
      }
      if (expectation.contains("resultOutcome")) {
        EXPECT_EQ(machine->at("result").at("outcome"),
                  expectation.at("resultOutcome"));
      }
    }
    if (entry.contains("changedPath")) {
      ASSERT_NE(machine, nullptr);
      bool saw_path = false;
      for (const auto &change : machine->at("result").at("applied")) {
        if (change.at("path") == entry.at("changedPath")) {
          saw_path = true;
        }
      }
      EXPECT_TRUE(saw_path) << "the change report omitted the applied path";
    }
    if (entry.contains("transportCalls")) {
      EXPECT_EQ(transport.request_calls, entry.at("transportCalls").get<int>());
    }
    if (entry.value("generationUnchanged", false)) {
      EXPECT_EQ(target->generation(), generation_before)
          << "a rejected delta must not advance the generation";
    }
  }
}

// ---------------------------------------------------------------------------
// Dedicated end-to-end scenarios (ADR-0002 D3/D5/D7/D10)
// ---------------------------------------------------------------------------

TEST_F(ReloadCommandE2E, AppliedReloadMutatesTheInstanceAndAuditsCorrelated) {
  const nlohmann::json &entry = reload_matrix().at("cases").at(0);
  const ConfigReloadCommandReport report = run_case(entry);
  ASSERT_EQ(report.exit_code, 0);

  // Accepted transaction: the running document carries the delta and the
  // generation advanced exactly once (D5).
  EXPECT_EQ(target->document().at("settings").at("target_fps"), 30);
  EXPECT_EQ(target->generation(), 8u);

  // Machine report: decoded ConfigReloadResult verbatim plus traceId and
  // the resolved endpoint (D10).
  EXPECT_EQ(report.machine.at("traceId"), "reload-cli-1");
  EXPECT_EQ(report.machine.at("endpoint"), "/avui-e2e/live.control.sock");
  ASSERT_TRUE(transport.last_outcome.has_value());
  EXPECT_EQ(report.machine.at("result"), transport.last_outcome->at("result"));

  // Audit (D7): every terminal attempt emits correlated records with a
  // payloadDigest committing to the received document — never the payload.
  const std::vector<control::AuditRecord> records = audit.records();
  ASSERT_GE(records.size(), 4u);
  bool saw_invoke = false;
  bool saw_granted = false;
  bool saw_result = false;
  for (const control::AuditRecord &record : records) {
    EXPECT_EQ(record.operation, "config.reload");
    EXPECT_EQ(record.trace_id, "reload-cli-1");
    EXPECT_EQ(record.target, "avui://app/com.example.demo");
    EXPECT_EQ(record.payload_digest.rfind("sha256:", 0), 0);
    if (record.event == "operation.invoke") {
      saw_invoke = true;
    } else if (record.event == "capability.check" &&
               record.capability_check.has_value() &&
               record.capability_check->result == "granted") {
      saw_granted = true;
    } else if (record.event == "operation.result") {
      saw_result = true;
    }
  }
  EXPECT_TRUE(saw_invoke);
  EXPECT_TRUE(saw_granted) << "authority is checked and audited (D7)";
  EXPECT_TRUE(saw_result);
}

TEST_F(ReloadCommandE2E, RejectedDeltaReportsSeparatelyAndPreservesState) {
  const nlohmann::json &entry = reload_matrix().at("cases").at(4);
  const std::uint64_t generation_before = target->generation();
  const nlohmann::json before = target->document();
  const ConfigReloadCommandReport report = run_case(entry);
  ASSERT_EQ(report.exit_code, 1);

  const nlohmann::json &result = report.machine.at("result");
  EXPECT_EQ(result.at("outcome"), "rejected");
  EXPECT_TRUE(result.at("applied").empty());
  ASSERT_FALSE(result.at("rejected").empty());
  bool restart_required = false;
  for (const auto &change : result.at("rejected")) {
    if (change.at("classification") == "restart-required") {
      restart_required = true;
    }
  }
  EXPECT_TRUE(restart_required)
      << "an application rename is a restart-required delta (D4)";

  // Rejected delta: a completed operation, instance unmodified (D4/D5).
  EXPECT_EQ(target->generation(), generation_before);
  EXPECT_EQ(target->document(), before);
}

TEST_F(ReloadCommandE2E, AcceptedTransactionPreservesRequiredState) {
  const nlohmann::json &entry = reload_matrix().at("cases").at(0);
  const ConfigReloadCommandReport report = run_case(entry);
  ASSERT_EQ(report.exit_code, 0);
  const nlohmann::json &after = target->document();
  // The applied delta touches only the classified change: schema,
  // application identity, and view topology are preserved verbatim (D5).
  EXPECT_EQ(after.at("schema"), "avui.app/v1");
  EXPECT_EQ(after.at("application").at("id"), "com.example.demo");
  EXPECT_EQ(after.at("views"), canonical_running_document().at("views"));
}

TEST_F(ReloadCommandE2E, LocalValidationFailureNeverTransmitsAnything) {
  const nlohmann::json &entry = reload_matrix().at("cases").at(3);
  const ConfigReloadCommandReport report = run_case(entry);
  ASSERT_EQ(report.exit_code, 1);
  EXPECT_EQ(transport.connect_calls, 0);
  EXPECT_EQ(transport.request_calls, 0);
  // Exit-1 content failures report the failure; nothing is sent (D3).
  EXPECT_TRUE(report.machine.contains("failure"));
  EXPECT_FALSE(report.machine.contains("result"));
}

TEST_F(ReloadCommandE2E, InstanceRecordResolverSatisfiesEndpointResolution) {
  const nlohmann::json &entry = reload_matrix().at("cases").at(0);
  std::vector<std::string> argv;
  for (const auto &argument : entry.at("argv")) {
    std::string spelling = argument.get<std::string>();
    if (spelling == "{config}") {
      spelling = write_document(
          directory, "resolver.yaml",
          reload_matrix().at("documents").at("applied").get<std::string>());
    } else if (spelling == "{endpoint}") {
      // No --control: resolution falls to the instance record; drop the
      // flag and its value together.
      argv.pop_back();
      continue;
    }
    argv.push_back(std::move(spelling));
  }

  ASSERT_EQ(argv.front(), "reload");
  argv.erase(argv.begin());
  const ConfigReloadCommandParse parse = parse_config_reload_command(argv);
  ASSERT_TRUE(parse.ok);
  ConfigReloadCommandOptions options = parse.options;
  options.resolve_instance_record = [] {
    return std::optional<std::string>("/avui-e2e/live.control.sock");
  };
  const ConfigReloadCommandReport resolved =
      run_config_reload_command(options, transport);
  EXPECT_EQ(resolved.exit_code, 0) << "diagnostic: " << resolved.machine.dump();
  EXPECT_EQ(resolved.machine.at("endpoint"), "/avui-e2e/live.control.sock");

  // No record and no flag: exit 2 at resolve; no discovery of any kind.
  ConfigReloadCommandOptions unresolved;
  const ConfigReloadCommandReport failed =
      run_config_reload_command(unresolved, transport);
  EXPECT_EQ(failed.exit_code, 2);
  EXPECT_EQ(failed.machine.at("failure").at("step"), "resolve");
  EXPECT_EQ(failed.machine.at("failure")
                .at("diagnostic")
                .get<std::string>()
                .find("no ambient"),
            std::string::npos)
      << "the diagnostic must not hint at any discovery fallback";
}

// ---------------------------------------------------------------------------
// Cross-runtime request-byte parity pin
// ---------------------------------------------------------------------------

TEST(ReloadCommandParity, NativeRequestEnvelopeMatchesTheSharedGolden) {
  const std::filesystem::path golden_path =
      std::filesystem::path(AVUI_SOURCE_DIR) / "tests" / "control" /
      "avui_config_reload_request_parity_v1.json";
  std::ifstream stream(golden_path, std::ios::binary);
  ASSERT_TRUE(stream) << golden_path;
  std::string golden((std::istreambuf_iterator<char>(stream)),
                     std::istreambuf_iterator<char>());

  // The exact fixture document the Python parity executor canonicalizes.
  const std::string yaml =
      reload_matrix().at("documents").at("applied").get<std::string>();
  const config::SourceResult parsed = config::parse_app_source(yaml);
  ASSERT_TRUE(parsed.ok() && parsed.document.has_value());
  const nlohmann::json document =
      config::revalidate_reload_document(parsed.document->value);

  control::ConfigReloadClientRequest request;
  request.app = "com.example.demo";
  request.document = document;
  const nlohmann::json envelope = control::build_config_reload_request(
      request, "reload-parity-1", "reload-parity-trace");
  const std::string bytes = envelope.dump();
  EXPECT_EQ(bytes + "\n", golden)
      << "the native envelope must stay byte-identical to the shared "
         "cross-runtime golden (the Python executor asserts the same)";
}

} // namespace
} // namespace avui::cli
