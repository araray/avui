// Command/command-stream/system provider tests — file 06 §7.3 + Table 7.7
// (AVUI-DAT-012…020): real factories, replace/append envelopes, overlap
// policies with accounting (Table 7.10), parameter rebinding (AVUI-DAT-016),
// shell escape-hatch warning, sandbox hooks (AVUI-DAT-020), and a real
// process integration run. Fakes keep the virtual-clock tests synchronous;
// the real-process test uses a SystemClock application with a bounded wait.
#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <limits>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <avui/data/command.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/registry.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/executor.hpp>

namespace avui::data::test {
namespace {

using namespace std::chrono_literals;

struct CommandFixture : ::testing::Test {
    VirtualClock clock;
    Application app{"cmd", clock};
    // Observer/sink storage must outlive the manager: shutdown emits the
    // final stop transitions synchronously.
    std::vector<Event> state_events;
    std::vector<std::unique_ptr<std::vector<Sample>>> sinks_;
    ProviderManager manager{app};
    // Small real pool: runs execute off the UI context (AVUI-RUN-040) while
    // scheduling stays on the VirtualClock.
    std::shared_ptr<ThreadExecutor> exec =
        std::make_shared<ThreadExecutor>(4);

    CommandFixture() {
        manager.set_state_observer(
            [this](const Event& e) { state_events.push_back(e); });
    }

    void pump() { app.drain(4096); }

    void advance_to(std::int64_t now_ms) {
        clock.set_ms(now_ms);
        pump();
    }

    std::vector<Sample>* watch(std::string_view id) {
        auto* sink = new std::vector<Sample>();
        sinks_.emplace_back(sink);
        manager.subscribe(id, [sink](const Sample& s) { sink->push_back(s); });
        return sink;
    }

    ProviderConfig base_config(std::string id) {
        ProviderConfig config;
        config.id = std::move(id);
        config.jitter = 0.0;
        return config;
    }

    // Bounded real-time wait for executor work to cross back to lane 2:
    // pump + sleep until `done` or the deadline (avoids hanging a broken
    // pipeline forever).
    bool wait_until(const std::function<bool()>& done,
                    std::chrono::milliseconds budget = 5s) {
        const auto deadline = std::chrono::steady_clock::now() + budget;
        while (std::chrono::steady_clock::now() < deadline) {
            pump();
            if (done()) {
                return true;
            }
            std::this_thread::sleep_for(2ms);
        }
        pump();
        return done();
    }
};

#ifndef AVUI_EXEC_TEST_HELPER
#define AVUI_EXEC_TEST_HELPER "avui_exec_test_helper"
#endif

// The real-process tests run the cross-platform helper (binary-mode
// stdout, LF-clean) instead of /usr/bin/printf, which does not exist on
// Windows.
CommandSpec argv_spec(std::initializer_list<const char*> argv) {
    CommandSpec spec;
    for (const char* a : argv) {
        spec.argv.emplace_back(a);
    }
    return spec;
}

ExecResult exited(int code, std::string out = {}, std::string err = {}) {
    ExecResult r;
    r.outcome = ExecOutcome::Exited;
    r.exit_code = code;
    r.stdout_bytes = std::move(out);
    r.stderr_head = std::move(err);
    r.duration_ms = 3;
    return r;
}

class MapSecretProvider final : public secrets::SecretProvider {
  public:
    secrets::SecretResult resolve(std::string_view provider,
                                  std::string_view path) override {
        ++calls[{std::string(provider), std::string(path)}];
        const auto found =
            values.find({std::string(provider), std::string(path)});
        return found == values.end()
                   ? secrets::SecretResult::failure(
                         secrets::SecretError::NotFound)
                   : secrets::SecretResult::success(found->second);
    }

    std::vector<std::string> configured_providers() const override {
        return {"vault"};
    }

    secrets::SecretProbeResult probe(std::string_view) override {
        return secrets::SecretProbeResult::reachable_result();
    }

    std::map<std::pair<std::string, std::string>, std::string> values;
    std::map<std::pair<std::string, std::string>, int> calls;
};

class BlockingSecretProvider final : public secrets::SecretProvider {
  public:
    secrets::SecretResult resolve(std::string_view,
                                  std::string_view) override {
        std::unique_lock<std::mutex> lock(mutex_);
        entered_ = true;
        cv_.notify_all();
        cv_.wait(lock, [&] { return released_; });
        return secrets::SecretResult::success("worker-secret");
    }
    std::vector<std::string> configured_providers() const override {
        return {"vault"};
    }
    secrets::SecretProbeResult probe(std::string_view) override {
        return secrets::SecretProbeResult::reachable_result();
    }
    bool wait_until_entered() {
        std::unique_lock<std::mutex> lock(mutex_);
        return cv_.wait_for(lock, 2s, [&] { return entered_; });
    }
    void release() {
        std::lock_guard<std::mutex> lock(mutex_);
        released_ = true;
        cv_.notify_all();
    }

  private:
    std::mutex mutex_;
    std::condition_variable cv_;
    bool entered_ = false;
    bool released_ = false;
};

// --- command: happy path ---

TEST_F(CommandFixture, CommandParsesJsonlIntoReplaceEnvelope) {
    CommandSpec spec = argv_spec({"/fake"});
    spec.parser = ParserSpec{"jsonl", nlohmann::json::object(), std::nullopt};
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink&) {
        return exited(0, "{\"a\":1}\n{\"a\":2}\n");
    };
    manager.add(std::make_unique<CommandProvider>(base_config("c"),
                                                  std::move(spec), exec, fn));
    auto* got = watch("c");
    manager.start("c");
    pump(); // schedules + submits the first run
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    const Sample& s = got->at(0);
    EXPECT_EQ(s.quality, SampleQuality::Good);
    ASSERT_TRUE(s.value.is_array());
    ASSERT_EQ(s.value.size(), 2u);
    EXPECT_EQ(s.value.at(0).at("a"), 1);
    EXPECT_EQ(s.value.at(1).at("a"), 2);
    EXPECT_EQ(s.metadata.at("records"), 2);
    EXPECT_EQ(s.metadata.at("exit_code"), 0);
    // One-shot (no interval): no further runs after completion.
    advance_to(100000);
    ASSERT_TRUE(wait_until([&] { return got->size() > 1u; }, 100ms) == false);
    EXPECT_EQ(got->size(), 1u);
}

TEST_F(CommandFixture, CommandHonorsDeclaredUtf8ErrorPolicies) {
    std::string bytes = "a";
    bytes.push_back(static_cast<char>(0xFF));
    bytes += "b\n";
    const auto add = [&](std::string id, std::string errors) {
        CommandSpec spec = argv_spec({"/fake"});
        spec.errors = std::move(errors);
        ExecFn fn = [bytes](const ExecSpec&,
                            std::shared_ptr<ProcessCancellation>,
                            const OutputChunkSink&) { return exited(0, bytes); };
        manager.add(std::make_unique<CommandProvider>(
            base_config(id), std::move(spec), exec, std::move(fn)));
        auto* samples = watch(id);
        manager.start(id);
        pump();
        EXPECT_TRUE(wait_until([&] { return !samples->empty(); }));
        return samples;
    };

    auto* strict = add("decode-strict", "strict");
    ASSERT_EQ(strict->size(), 1u);
    EXPECT_EQ(strict->front().quality, SampleQuality::Error);
    EXPECT_NE(strict->front().metadata.at("error").get<std::string>().find(
                  "invalid UTF-8"),
              std::string::npos);

    auto* replace = add("decode-replace", "replace");
    ASSERT_EQ(replace->size(), 1u);
    EXPECT_EQ(replace->front().value.at(0).at("line"),
              "a\xEF\xBF\xBD" "b");

    auto* ignore = add("decode-ignore", "ignore");
    ASSERT_EQ(ignore->size(), 1u);
    EXPECT_EQ(ignore->front().value.at(0).at("line"), "ab");
}

TEST_F(CommandFixture, CommandParserWorkLimitIsTypedAndCounted) {
    CommandSpec spec = argv_spec({"/fake"});
    spec.max_output = 64;
    spec.max_parse_bytes = 3;
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink&) { return exited(0, "abcd"); };
    manager.add(std::make_unique<CommandProvider>(
        base_config("bounded-command-parser"), std::move(spec), exec, fn));
    auto* got = watch("bounded-command-parser");
    manager.start("bounded-command-parser");
    pump();

    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().quality, SampleQuality::Error);
    EXPECT_EQ(got->front().metadata.at("malformed"), 1u);
    EXPECT_NE(got->front().metadata.at("error").get<std::string>().find(
                  "parser input exceeded 3 bytes"),
              std::string::npos);
}

TEST_F(CommandFixture, CommandPreservesTsvDelimitersThroughSanitization) {
    CommandSpec spec = argv_spec({"/fake"});
    spec.parser = ParserSpec{"tsv", {{"header", true}}, std::nullopt};
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink&) {
        return exited(0, "name\tvalue\ncpu\t42\n");
    };
    manager.add(std::make_unique<CommandProvider>(
        base_config("command-tsv"), std::move(spec), exec, fn));
    auto* got = watch("command-tsv");
    manager.start("command-tsv");
    pump();

    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().value,
              nlohmann::json::array(
                  {{{"name", "cpu"}, {"value", "42"}}}));
}

TEST_F(CommandFixture, CommandFailureIsDegradedThenFailed) {
    CommandSpec spec = argv_spec({"/fake"});
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink&) {
        return exited(3, "", "boom: password=hunter2");
    };
    ProviderConfig config = base_config("bad");
    config.retry.max = 2;
    config.retry.base_ms = 100;
    config.retry.cap_ms = 100;
    CommandSpec redacted = spec;
    redacted.redaction = RedactionPolicy{}; // built-in key set
    manager.add(std::make_unique<CommandProvider>(std::move(config),
                                                  std::move(redacted), exec,
                                                  fn));
    auto* got = watch("bad");
    manager.start("bad");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_EQ(manager.lookup("bad")->state(), ProviderState::DEGRADED);
    EXPECT_EQ(got->at(0).quality, SampleQuality::Error);
    // stderr head is recorded REDACTED (AVUI-DAT-040).
    const std::string head = got->at(0).metadata.at("stderr_head");
    EXPECT_NE(head.find("boom"), std::string::npos);
    EXPECT_EQ(head.find("hunter2"), std::string::npos);

    advance_to(100); // backoff → second failure exhausts the retry budget
    ASSERT_TRUE(wait_until([&] { return got->size() >= 2u; }));
    EXPECT_EQ(manager.lookup("bad")->state(), ProviderState::FAILED);
    // FAILED probes at retry.cap only; no rapid retries.
    const std::size_t before = got->size();
    advance_to(150);
    std::this_thread::sleep_for(20ms);
    pump();
    EXPECT_EQ(got->size(), before);
}

TEST_F(CommandFixture, CommandReportsTruncationAndTimeout) {
    CommandSpec spec = argv_spec({"/fake"});
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink&) {
        ExecResult r;
        r.outcome = ExecOutcome::Timeout;
        r.error = "timeout after 30000ms";
        return r;
    };
    manager.add(std::make_unique<CommandProvider>(base_config("t"),
                                                  std::move(spec), exec, fn));
    auto* got = watch("t");
    manager.start("t");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_EQ(got->at(0).quality, SampleQuality::Error);
    EXPECT_EQ(got->at(0).metadata.at("outcome"), "timeout");
}

TEST_F(CommandFixture, SecretsResolveAtExecutionAndCannotCrossTheOutputBoundary) {
    auto secrets = std::make_shared<MapSecretProvider>();
    secrets->values[{"vault", "token"}] = "s3cr3t-token";
    secrets->values[{"vault", "directory"}] = "private-dir";
    secrets->values[{"vault", "reference-shaped"}] =
        "{params.q}-${secret:other/path}";

    CommandSpec spec = argv_spec(
        {"/fake", "token=${secret:vault/token}", "{params.q}",
         "${secret:vault/reference-shaped}"});
    spec.cwd = "/tmp/${secret:vault/directory}";
    spec.env["TOKEN"] = "${secret:vault/token}";
    spec.parser = ParserSpec{"jsonl", nlohmann::json::object(), std::nullopt};
    ExecSpec seen;
    std::mutex seen_mutex;
    ExecFn fn = [&](const ExecSpec& exec_spec,
                    std::shared_ptr<ProcessCancellation>,
                    const OutputChunkSink&) {
        {
            std::lock_guard<std::mutex> lock(seen_mutex);
            seen = exec_spec;
        }
        return exited(
            0,
            "{\"echo\":\"s3cr3t-token\",\"s3cr3t-token\":\"ok\"}\n");
    };
    auto* provider = new CommandProvider(
        base_config("secret-command"), std::move(spec), exec, fn, nullptr, {},
        secrets);
    provider->set_param("q", "two words");
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("secret-command");
    manager.start("secret-command");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));

    {
        std::lock_guard<std::mutex> lock(seen_mutex);
        ASSERT_EQ(seen.argv.size(), 4u);
        EXPECT_EQ(seen.argv[1], "token=s3cr3t-token");
        EXPECT_EQ(seen.argv[2], "two words");
        // Neither a reference-shaped secret nor a parameter value is rescanned.
        EXPECT_EQ(seen.argv[3],
                  "{params.q}-${secret:other/path}");
        EXPECT_EQ(seen.cwd, "/tmp/private-dir");
        EXPECT_EQ(seen.env.at("TOKEN"), "s3cr3t-token");
    }
    EXPECT_EQ(secrets->calls[std::make_pair(std::string("vault"),
                                             std::string("token"))],
              1);
    EXPECT_EQ(secrets->calls[std::make_pair(std::string("other"),
                                             std::string("path"))],
              0);
    const std::string recorded = got->front().value.dump();
    EXPECT_EQ(recorded.find("s3cr3t-token"), std::string::npos);
    EXPECT_NE(recorded.find("***REDACTED***"), std::string::npos);
}

TEST_F(CommandFixture, SecretLookupNeverBlocksTheUiWriter) {
    auto secrets = std::make_shared<BlockingSecretProvider>();
    CommandSpec spec = argv_spec({"/fake", "${secret:vault/token}"});
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink&) { return exited(0); };
    manager.add(std::make_unique<CommandProvider>(
        base_config("blocking-secret"), std::move(spec), exec, fn, nullptr,
        ShellWarningSink{}, secrets));
    auto* got = watch("blocking-secret");
    manager.start("blocking-secret");

    std::atomic<bool> pump_returned{false};
    std::thread ui([&] {
        pump();
        pump_returned = true;
    });
    const bool entered = secrets->wait_until_entered();
    const auto deadline = std::chrono::steady_clock::now() + 500ms;
    while (!pump_returned.load() && std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(1ms);
    }
    const bool non_blocking = pump_returned.load();
    secrets->release();
    ui.join();
    ASSERT_TRUE(entered);
    EXPECT_TRUE(non_blocking);
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
}

TEST_F(CommandFixture, MissingSecretIntegrationFailsWithoutExecuting) {
    CommandSpec spec = argv_spec({"/fake", "${secret:vault/token}"});
    bool executed = false;
    ExecFn fn = [&](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                    const OutputChunkSink&) {
        executed = true;
        return exited(0);
    };
    manager.add(std::make_unique<CommandProvider>(
        base_config("missing-secret"), std::move(spec), exec, fn));
    auto* got = watch("missing-secret");
    manager.start("missing-secret");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_FALSE(executed);
    EXPECT_EQ(got->front().quality, SampleQuality::Error);
    EXPECT_EQ(got->front().metadata.at("secret_error"),
              "provider-unavailable");
    EXPECT_EQ(got->front().metadata.at("error"),
              "secret reference resolution failed: provider-unavailable");
}

TEST_F(CommandFixture, ShellSecretsAndParamsAreQuotedExactlyOnce) {
    auto secrets = std::make_shared<MapSecretProvider>();
    secrets->values[{"vault", "token"}] = "a'b; echo unsafe";
    CommandSpec spec;
    spec.shell = true;
    spec.shell_command =
        "tool --token ${secret:vault/token} --query {params.q}";
    ExecSpec seen;
    ExecFn fn = [&](const ExecSpec& exec_spec,
                    std::shared_ptr<ProcessCancellation>,
                    const OutputChunkSink&) {
        seen = exec_spec;
        return exited(0);
    };
    auto* provider = new CommandProvider(
        base_config("secret-shell"), std::move(spec), exec, fn, nullptr, {},
        secrets);
    provider->set_param("q", "x y");
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("secret-shell");
    manager.start("secret-shell");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_EQ(seen.shell_command,
              "tool --token " + shlex_quote("a'b; echo unsafe") +
                  " --query " + shlex_quote("x y"));
    EXPECT_TRUE(seen.shell_quoted);
}

TEST_F(CommandFixture, SandboxFailuresCannotEchoResolvedSecrets) {
    auto secrets = std::make_shared<MapSecretProvider>();
    secrets->values[{"vault", "token"}] = "sandbox-secret";
    SandboxHookRegistry hooks;
    hooks.register_hook("deny", [](ExecSpec& exec_spec, std::string& error) {
        error = "rejected " + exec_spec.argv.at(1);
        return false;
    });
    CommandSpec spec = argv_spec({"/fake", "${secret:vault/token}"});
    spec.sandbox_hook = "deny";
    bool executed = false;
    ExecFn fn = [&](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                    const OutputChunkSink&) {
        executed = true;
        return exited(0);
    };
    manager.add(std::make_unique<CommandProvider>(
        base_config("secret-sandbox"), std::move(spec), exec, fn, &hooks,
        ShellWarningSink{}, secrets));
    auto* got = watch("secret-sandbox");
    manager.start("secret-sandbox");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_FALSE(executed);
    EXPECT_EQ(got->front().metadata.at("sandbox_hook"), "deny");
    const std::string recorded = got->front().metadata.dump();
    EXPECT_EQ(recorded.find("sandbox-secret"), std::string::npos);
    EXPECT_NE(recorded.find("***REDACTED***"), std::string::npos);
}

TEST_F(CommandFixture, CommandDeadlineCancelsAndDiscardsLateCompletion) {
    std::atomic<bool> entered{false};
    std::atomic<bool> observed_cancel{false};
    ProviderConfig config = base_config("command-deadline");
    config.timeout_ms = 50;
    config.retry.base_ms = 1000;
    config.retry.cap_ms = 1000;
    ExecFn fn = [&](const ExecSpec&,
                    std::shared_ptr<ProcessCancellation> cancel,
                    const OutputChunkSink&) {
        entered = true;
        while (!cancel->requested()) {
            std::this_thread::sleep_for(1ms);
        }
        observed_cancel = true;
        return exited(0, "too late\n");
    };
    auto* provider = new CommandProvider(
        std::move(config), argv_spec({"/fake"}), exec, std::move(fn));
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("command-deadline");
    manager.start("command-deadline");
    ASSERT_TRUE(wait_until([&] { return entered.load(); }));

    advance_to(50);
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().quality, SampleQuality::Error);
    EXPECT_TRUE(got->front().metadata.value("timeout", false));
    EXPECT_EQ(provider->overlap_counters().timed_out, 1u);
    EXPECT_EQ(provider->overlap_counters().late_discarded, 1u);
    EXPECT_EQ(provider->overlap_counters().parallel_active, 0u);
    ASSERT_TRUE(wait_until([&] { return observed_cancel.load(); }));
    EXPECT_EQ(got->size(), 1u);
}

TEST_F(CommandFixture, CommandLaneRejectionRecoversAtRunDeadline) {
    std::atomic<bool> entered{false};
    std::atomic<bool> release{false};
    ProviderConfig config = base_config("command-lane-full");
    config.timeout_ms = 50;
    config.retry.base_ms = 1000;
    config.retry.cap_ms = 1000;
    ExecFn fn = [&](const ExecSpec&,
                    std::shared_ptr<ProcessCancellation>,
                    const OutputChunkSink&) {
        entered = true;
        while (!release.load()) {
            std::this_thread::sleep_for(1ms);
        }
        return exited(0, "undeliverable\n");
    };
    auto* provider = new CommandProvider(
        std::move(config), argv_spec({"/fake"}), exec, std::move(fn));
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("command-lane-full");
    manager.start("command-lane-full");
    ASSERT_TRUE(wait_until([&] { return entered.load(); }));

    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        ASSERT_EQ(app.queue().post(Message{[] {}, Lane::Provider, "", false, 0}),
                  PostResult::Accepted);
    }
    release = true;
    const auto deadline = std::chrono::steady_clock::now() + 2s;
    while (provider->overlap_counters().queue_rejected == 0 &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(1ms);
    }
    ASSERT_EQ(provider->overlap_counters().queue_rejected, 1u);
    EXPECT_EQ(provider->overlap_counters().parallel_active, 1u);

    advance_to(50);
    ASSERT_EQ(got->size(), 1u);
    EXPECT_TRUE(got->front().metadata.value("timeout", false));
    EXPECT_EQ(provider->overlap_counters().parallel_active, 0u);
    EXPECT_EQ(provider->overlap_counters().timed_out, 1u);
}

// --- overlap policies (Table 7.10) ---

// A fake whose run blocks until released; records invocations.
struct Gate : std::enable_shared_from_this<Gate> {
    std::mutex m;
    std::condition_variable cv;
    int started = 0;
    int release_after = 1; // release the Nth run automatically
    bool cancel_seen = false;

    ExecFn fn() {
        const std::shared_ptr<Gate> self = shared_from_this();
        return [self](const ExecSpec&,
                      std::shared_ptr<ProcessCancellation> c,
                      const OutputChunkSink&) {
            std::unique_lock<std::mutex> lock(self->m);
            const int n = ++self->started;
            self->cv.notify_all();
            if (n < self->release_after) {
                self->cv.wait_for(lock, 2s, [&] {
                    return self->started >= self->release_after;
                });
            }
            if (c->requested()) {
                self->cancel_seen = true;
                ExecResult r;
                r.outcome = ExecOutcome::Cancelled;
                return r;
            }
            return exited(0);
        };
    }
    bool started_at_least(int n) {
        std::lock_guard<std::mutex> lock(m);
        return started >= n;
    }
    void release_all() {
        std::lock_guard<std::mutex> lock(m);
        release_after = 0;
        cv.notify_all();
    }
};

TEST_F(CommandFixture, OverlapSkipIsCounted) {
    auto gate = std::make_shared<Gate>();
    gate->release_after = 100; // the first run stays in flight
    ProviderConfig config = base_config("ov");
    config.interval_ms = 1000;
    config.interval_from_start = true; // from-start scheduling can overlap
    config.overlap = OverlapPolicy::Skip;
    auto* provider = new CommandProvider(config, argv_spec({"/fake"}), exec,
                                         gate->fn());
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("ov");
    manager.start("ov");
    pump();
    ASSERT_TRUE(wait_until([&] { return gate->started_at_least(1); }));
    advance_to(1000); // second run due while the first is blocked
    advance_to(2000); // and a third: both skipped
    EXPECT_EQ(provider->overlap_counters().skipped, 2u);
    gate->release_all();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
}

TEST_F(CommandFixture, ManualRefreshUsesCommandOverlapPolicy) {
    auto gate = std::make_shared<Gate>();
    gate->release_after = 100;
    ProviderConfig config = base_config("manual-overlap");
    config.overlap = OverlapPolicy::Skip;
    auto* provider = new CommandProvider(config, argv_spec({"/fake"}), exec,
                                         gate->fn());
    manager.add(std::unique_ptr<Provider>(provider));

    ProviderRefreshResult first = manager.request_refresh("manual-overlap");
    EXPECT_EQ(first.status, ProviderRefreshStatus::Accepted);
    ASSERT_TRUE(wait_until([&] { return gate->started_at_least(1); }));
    ProviderRefreshResult overlapping =
        manager.request_refresh("manual-overlap");
    EXPECT_EQ(overlapping.status, ProviderRefreshStatus::Skipped);
    EXPECT_EQ(provider->overlap_counters().skipped, 1u);

    gate->release_all();
    ASSERT_TRUE(wait_until(
        [&] { return provider->overlap_counters().parallel_active == 0; }));
}

TEST_F(CommandFixture, OverlapQueueCollapsesBeyondDepthOne) {
    auto gate = std::make_shared<Gate>();
    gate->release_after = 100;
    ProviderConfig config = base_config("q");
    config.interval_ms = 1000;
    config.interval_from_start = true;
    config.overlap = OverlapPolicy::Queue;
    auto* provider = new CommandProvider(config, argv_spec({"/fake"}), exec,
                                         gate->fn());
    manager.add(std::unique_ptr<Provider>(provider));
    manager.start("q");
    pump();
    ASSERT_TRUE(wait_until([&] { return gate->started_at_least(1); }));
    advance_to(1000); // queued (depth 1)
    advance_to(2000); // collapses into the queued slot
    EXPECT_EQ(provider->overlap_counters().queued, 1u);
    EXPECT_EQ(provider->overlap_counters().collapsed, 1u);
    gate->release_all(); // completion drains the queued run immediately
    ASSERT_TRUE(wait_until([&] { return gate->started_at_least(2); }));
}

TEST_F(CommandFixture, OverlapParallelRequiresDeclaredCap) {
    ProviderConfig config = base_config("p");
    config.overlap = OverlapPolicy::Parallel;
    EXPECT_THROW(CommandProvider(config, argv_spec({"/fake"}), exec, {}),
                 ProviderError);
}

TEST_F(CommandFixture, OverlapParallelRunsConcurrentlyToCap) {
    auto gate = std::make_shared<Gate>();
    gate->release_after = 100; // never auto-release
    ProviderConfig config = base_config("par");
    config.interval_ms = 1000;
    config.interval_from_start = true;
    config.overlap = OverlapPolicy::Parallel;
    CommandSpec spec = argv_spec({"/fake"});
    spec.max_parallel = 2;
    auto* provider = new CommandProvider(config, std::move(spec), exec,
                                         gate->fn());
    manager.add(std::unique_ptr<Provider>(provider));
    manager.start("par");
    pump();
    ASSERT_TRUE(wait_until([&] { return gate->started_at_least(1); }));
    advance_to(1000);
    ASSERT_TRUE(wait_until([&] { return gate->started_at_least(2); }));
    EXPECT_EQ(provider->overlap_counters().parallel_active, 2u);
    advance_to(2000); // at cap: treated as skip
    EXPECT_EQ(provider->overlap_counters().skipped, 1u);
    gate->release_all();
}

TEST_F(CommandFixture, OverlapKillTerminatesTheInFlightRun) {
    auto gate = std::make_shared<Gate>();
    gate->release_after = 100;
    ProviderConfig config = base_config("k");
    config.interval_ms = 1000;
    config.interval_from_start = true;
    config.overlap = OverlapPolicy::Kill;
    auto* provider = new CommandProvider(config, argv_spec({"/fake"}), exec,
                                         gate->fn());
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("k");
    manager.start("k");
    pump();
    ASSERT_TRUE(wait_until([&] { return gate->started_at_least(1); }));
    advance_to(1000); // kill policy cancels run 1 and starts run 2
    ASSERT_TRUE(wait_until([&] { return gate->started_at_least(2); }));
    EXPECT_EQ(provider->overlap_counters().killed_overlap, 1u);
    // Cancellation is not failure (AVUI-RUN-036): the cancelled run does
    // not count as a failure.
    gate->release_all();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_EQ(manager.lookup("k")->counters().failures, 0u);
    EXPECT_TRUE(gate->cancel_seen);
}

// --- parameter slots (AVUI-DAT-016) ---

TEST_F(CommandFixture, MissingParamIsABindingErrorNotEmptySubstitution) {
    CommandSpec spec = argv_spec({"/fake", "{params.user}"});
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink&) { return exited(0); };
    manager.add(std::make_unique<CommandProvider>(base_config("mp"),
                                                  std::move(spec), exec, fn));
    auto* got = watch("mp");
    manager.start("mp");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_EQ(got->at(0).quality, SampleQuality::Error);
    EXPECT_TRUE(got->at(0).metadata.value("param_error", false));
    EXPECT_NE(got->at(0).metadata.at("error").get<std::string>().find("user"),
              std::string::npos);
}

TEST_F(CommandFixture, RebindingCancelsInFlightAndRerunsImmediately) {
    auto gate = std::make_shared<Gate>();
    gate->release_after = 100;
    auto seen_argv = std::make_shared<std::vector<std::vector<std::string>>>();
    auto argv_m = std::make_shared<std::mutex>();
    ExecFn fn = [gate, seen_argv, argv_m](
                    const ExecSpec& s, std::shared_ptr<ProcessCancellation> c,
                    const OutputChunkSink&) {
        {
            std::lock_guard<std::mutex> lock(*argv_m);
            seen_argv->push_back(s.argv);
        }
        return gate->fn()(s, std::move(c), {});
    };
    ProviderConfig config = base_config("rb");
    config.interval_ms = 60000; // far future: only the rebind drives rerun
    CommandSpec spec = argv_spec({"/fake", "{params.q}"});
    auto* provider =
        new CommandProvider(config, std::move(spec), exec, fn);
    provider->set_param("q", "one");
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("rb");
    manager.start("rb");
    pump();
    ASSERT_TRUE(wait_until([&] { return gate->started_at_least(1); }));
    provider->set_param("q", "two"); // cancels run 1, schedules immediate rerun
    pump();
    ASSERT_TRUE(wait_until([&] { return gate->started_at_least(2); }));
    EXPECT_EQ(provider->overlap_counters().rebinding_cancels, 1u);
    gate->release_all();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    std::lock_guard<std::mutex> lock(*argv_m);
    ASSERT_EQ(seen_argv->size(), 2u);
    EXPECT_EQ(seen_argv->at(0).at(1), "one");
    EXPECT_EQ(seen_argv->at(1).at(1), "two");
}

TEST(CommandProviderConfig, ParameterRetentionIsBoundedAndAtomic) {
    ProviderConfig config;
    config.id = "bounded-params";
    CommandProvider provider(std::move(config), argv_spec({"/fake"}));
    provider.set_param("kept", "value");

    EXPECT_THROW(provider.set_param(std::string(257, 'n'), "x"),
                 ProviderError);
    EXPECT_THROW(provider.set_param("bad", std::string(1024 * 1024 + 1, 'x')),
                 ProviderError);
    EXPECT_EQ(provider.params().size(), 1u);
    EXPECT_EQ(provider.params().at("kept"), "value");

    for (int index = 0; index < 255; ++index) {
        provider.set_param("p" + std::to_string(index), "x");
    }
    EXPECT_THROW(provider.set_param("overflow", "x"), ProviderError);
    EXPECT_EQ(provider.params().size(), 256u);
    provider.set_param("kept", "updated");
    EXPECT_EQ(provider.params().at("kept"), "updated");

    ProviderConfig aggregate_config;
    aggregate_config.id = "aggregate-params";
    CommandProvider aggregate(std::move(aggregate_config),
                              argv_spec({"/fake"}));
    const std::string one_mib(1024 * 1024, 'x');
    for (int index = 0; index < 15; ++index) {
        aggregate.set_param("p" + std::to_string(index), one_mib);
    }
    EXPECT_THROW(aggregate.set_param("p15", one_mib), ProviderError);
    EXPECT_EQ(aggregate.params().size(), 15u);
}

// --- shell escape hatch + sandbox hooks ---

TEST(CommandProviderConfig, ShellTrueFiresTheWarningSink) {
    ProviderConfig config;
    config.id = "sh";
    CommandSpec spec;
    spec.shell = true;
    spec.shell_command = "echo hi";
    std::vector<std::string> warned;
    CommandProvider p(std::move(config), std::move(spec), nullptr, {}, nullptr,
                      [&](std::string id) { warned.push_back(std::move(id)); });
    ASSERT_EQ(warned.size(), 1u);
    EXPECT_EQ(warned.at(0), "sh");
}

TEST(CommandProviderConfig, SandboxHookMustBeRegistered) {
    ProviderConfig config;
    config.id = "sb";
    CommandSpec spec = argv_spec({"/fake"});
    spec.sandbox_hook = "bwrap";
    SandboxHookRegistry hooks; // empty registry
    EXPECT_THROW(CommandProvider(config, spec, nullptr, {}, &hooks, {}),
                 ProviderError);

    hooks.register_hook("bwrap", [](ExecSpec& exec, std::string&) {
        exec.argv.insert(exec.argv.begin(), "/usr/bin/bwrap");
        return true;
    });
    CommandProvider ok(std::move(config), std::move(spec), nullptr, {}, &hooks,
                       {});
    EXPECT_EQ(ok.command_spec().sandbox_hook, "bwrap");
}

TEST(CommandStreamProviderConfig, SandboxHookMustBeRegistered) {
    ProviderConfig config;
    config.id = "stream-sandbox";
    CommandSpec spec = argv_spec({"/fake"});
    spec.sandbox_hook = "bwrap";
    EXPECT_THROW(CommandStreamProvider(config, spec), ProviderError);

    SandboxHookRegistry hooks;
    hooks.register_hook("bwrap", [](ExecSpec& exec, std::string&) {
        exec.argv.insert(exec.argv.begin(), "/usr/bin/bwrap");
        return true;
    });
    CommandStreamProvider ok(std::move(config), std::move(spec), nullptr, {},
                             RecordBuffer::kDefaultCapacity,
                             EvictionPolicy::DropOldest, &hooks);
    EXPECT_EQ(ok.command_spec().sandbox_hook, "bwrap");
}

TEST(CommandProviderConfig, DecodingDeclarationIsClosedAndValidated) {
    ProviderConfig command_config;
    command_config.id = "command-decode";
    CommandSpec command_spec = argv_spec({"/fake"});
    command_spec.encoding = "latin-1";
    EXPECT_THROW(CommandProvider(command_config, command_spec), ProviderError);

    ProviderConfig stream_config;
    stream_config.id = "stream-decode";
    CommandSpec stream_spec = argv_spec({"/fake"});
    stream_spec.errors = "surrogateescape";
    EXPECT_THROW(CommandStreamProvider(stream_config, stream_spec),
                 ProviderError);
}

TEST(CommandProviderConfig, ExecutionDeclarationIsClosedAndValidated) {
    const auto valid = [] {
        CommandSpec spec;
        spec.argv = {"/fake"};
        return spec;
    };
    std::vector<CommandSpec> invalid;

    CommandSpec shell_with_argv = valid();
    shell_with_argv.shell = true;
    shell_with_argv.shell_command = "printf ok";
    invalid.push_back(std::move(shell_with_argv));

    CommandSpec argv_with_shell_command = valid();
    argv_with_shell_command.shell_command = "printf ok";
    invalid.push_back(std::move(argv_with_shell_command));

    CommandSpec nul_argv = valid();
    nul_argv.argv.push_back(std::string("bad\0tail", 8));
    invalid.push_back(std::move(nul_argv));

    CommandSpec bad_env = valid();
    bad_env.env["BAD=NAME"] = "value";
    invalid.push_back(std::move(bad_env));

    CommandSpec zero_output = valid();
    zero_output.max_output = 0;
    invalid.push_back(std::move(zero_output));

    CommandSpec zero_parse_budget = valid();
    zero_parse_budget.max_parse_bytes = 0;
    invalid.push_back(std::move(zero_parse_budget));

    CommandSpec oversized_tab = valid();
    oversized_tab.tab_width = 256;
    invalid.push_back(std::move(oversized_tab));

    CommandSpec empty_exit_codes = valid();
    empty_exit_codes.ok_exit_codes.clear();
    invalid.push_back(std::move(empty_exit_codes));

    CommandSpec duplicate_exit_codes = valid();
    duplicate_exit_codes.ok_exit_codes = {0, 0};
    invalid.push_back(std::move(duplicate_exit_codes));

    CommandSpec bad_signal = valid();
    bad_signal.kill_signal = std::numeric_limits<int>::max();
    invalid.push_back(std::move(bad_signal));

    CommandSpec negative_grace = valid();
    negative_grace.kill_grace_ms = -1;
    invalid.push_back(std::move(negative_grace));

    CommandSpec zero_parallel = valid();
    zero_parallel.max_parallel = 0;
    invalid.push_back(std::move(zero_parallel));

    CommandSpec unstable_hook = valid();
    unstable_hook.sandbox_hook = "Bad_Hook";
    invalid.push_back(std::move(unstable_hook));

    for (std::size_t i = 0; i < invalid.size(); ++i) {
        SCOPED_TRACE(i);
        ProviderConfig config;
        config.id = "invalid-command-" + std::to_string(i);
        EXPECT_THROW(CommandProvider(config, invalid.at(i)), ProviderError);
    }

    ProviderConfig stream_config;
    stream_config.id = "invalid-stream";
    EXPECT_THROW(CommandStreamProvider(stream_config, invalid.front()),
                 ProviderError);
}

// --- command-stream ---

TEST_F(CommandFixture, CommandStreamAppendsParsedRecords) {
    CommandSpec spec = argv_spec({"/fake-stream"});
    spec.parser = ParserSpec{"jsonl", nlohmann::json::object(), std::nullopt};
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink& sink) {
        sink("{\"a\":1}\n");
        sink("{\"a\":2}\n{\"a\":3}\n");
        return exited(0);
    };
    manager.add(std::make_unique<CommandStreamProvider>(base_config("cs"),
                                                        std::move(spec), exec,
                                                        fn));
    auto* got = watch("cs");
    manager.start("cs");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    // Append envelopes concatenate in arrival order (no coalescing).
    std::vector<int> values;
    for (const Sample& s : *got) {
        ASSERT_TRUE(s.value.is_array());
        for (const auto& rec : s.value) {
            values.push_back(rec.at("a").get<int>());
        }
    }
    EXPECT_EQ(values, (std::vector<int>{1, 2, 3}));
    // Clean exit without an interval: the stream completes, no restart.
    EXPECT_EQ(manager.lookup("cs")->counters().failures, 0u);
}

TEST_F(CommandFixture, CommandStreamRebindsParametersAndCancelsOldRun) {
    std::atomic<int> attempts{0};
    std::atomic<bool> first_cancelled{false};
    std::mutex seen_mutex;
    std::vector<std::string> seen;
    ExecFn fn = [&](const ExecSpec& spec,
                    std::shared_ptr<ProcessCancellation> cancellation,
                    const OutputChunkSink& sink) {
        const int attempt = ++attempts;
        {
            std::lock_guard<std::mutex> lock(seen_mutex);
            seen.push_back(spec.argv.at(1));
        }
        if (attempt == 1) {
            while (!cancellation->requested()) {
                std::this_thread::sleep_for(1ms);
            }
            first_cancelled = true;
            ExecResult result;
            result.outcome = ExecOutcome::Cancelled;
            return result;
        }
        sink(spec.argv.at(1) + "\n");
        return exited(0);
    };
    ProviderConfig config = base_config("stream-rebind");
    config.interval_ms = 60000;
    auto* provider = new CommandStreamProvider(
        std::move(config), argv_spec({"/fake", "{params.q}"}), exec,
        std::move(fn));
    provider->set_param("q", "one");
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("stream-rebind");
    manager.start("stream-rebind");
    ASSERT_TRUE(wait_until([&] { return attempts.load() == 1; }));

    provider->set_param("q", "two");
    ASSERT_TRUE(wait_until([&] {
        return first_cancelled.load() && attempts.load() == 2 && !got->empty();
    }));
    {
        std::lock_guard<std::mutex> lock(seen_mutex);
        ASSERT_EQ(seen.size(), 2u);
        EXPECT_EQ(seen.at(0), "one");
        EXPECT_EQ(seen.at(1), "two");
    }
    EXPECT_EQ(got->back().value,
              nlohmann::json::array({{{"line", "two"}}}));
    EXPECT_EQ(provider->params().at("q"), "two");
    EXPECT_EQ(provider->stream_counters().rebinding_cancels, 1u);
    EXPECT_EQ(provider->stream_counters().late_discarded, 1u);
    EXPECT_EQ(manager.lookup("stream-rebind")->counters().failures, 0u);
}

TEST_F(CommandFixture, CommandStreamRebindRecoversAfterCompletionRejection) {
    std::atomic<int> attempts{0};
    std::atomic<bool> cancel_seen{false};
    std::atomic<bool> release_first{false};
    ExecFn fn = [&](const ExecSpec& spec,
                    std::shared_ptr<ProcessCancellation> cancellation,
                    const OutputChunkSink& sink) {
        const int attempt = ++attempts;
        if (attempt == 1) {
            while (!cancellation->requested()) {
                std::this_thread::sleep_for(1ms);
            }
            cancel_seen = true;
            while (!release_first.load()) {
                std::this_thread::sleep_for(1ms);
            }
            ExecResult result;
            result.outcome = ExecOutcome::Cancelled;
            return result;
        }
        sink(spec.argv.at(1) + "\n");
        return exited(0);
    };
    ProviderConfig config = base_config("stream-rebind-recovery");
    config.timeout_ms = 50;
    auto* provider = new CommandStreamProvider(
        std::move(config), argv_spec({"/fake", "{params.q}"}), exec,
        std::move(fn));
    provider->set_param("q", "one");
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("stream-rebind-recovery");
    manager.start("stream-rebind-recovery");
    ASSERT_TRUE(wait_until([&] { return attempts.load() == 1; }));

    provider->set_param("q", "two");
    ASSERT_TRUE(wait_until([&] { return cancel_seen.load(); }));
    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        ASSERT_EQ(app.queue().post(Message{[] {}, Lane::Provider, "", false, 0}),
                  PostResult::Accepted);
    }
    release_first = true;
    const auto deadline = std::chrono::steady_clock::now() + 2s;
    while (provider->stream_counters().queue_rejected == 0 &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(1ms);
    }
    ASSERT_GE(provider->stream_counters().queue_rejected, 1u);

    advance_to(50);
    ASSERT_TRUE(wait_until([&] { return attempts.load() == 2 && !got->empty(); }));
    EXPECT_EQ(got->back().value,
              nlohmann::json::array({{{"line", "two"}}}));
    EXPECT_EQ(provider->stream_counters().rebinding_cancels, 1u);
    EXPECT_EQ(provider->stream_counters().timed_out, 0u);
    EXPECT_EQ(provider->stream_counters().late_discarded, 1u);
    EXPECT_EQ(manager.lookup("stream-rebind-recovery")->counters().failures,
              0u);
}

TEST_F(CommandFixture, CommandStreamDecodesSplitUtf8Incrementally) {
    CommandSpec spec = argv_spec({"/fake-stream"});
    spec.errors = "strict";
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink& sink) {
        std::string first = "price=";
        first.push_back(static_cast<char>(0xE2));
        first.push_back(static_cast<char>(0x82));
        sink(first);
        std::string second;
        second.push_back(static_cast<char>(0xAC));
        second.push_back('\n');
        sink(second);
        return exited(0);
    };
    manager.add(std::make_unique<CommandStreamProvider>(
        base_config("split-stream"), std::move(spec), exec, fn));
    auto* got = watch("split-stream");
    manager.start("split-stream");
    pump();

    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().value.at(0).at("line"), "price=€");
    EXPECT_EQ(manager.lookup("split-stream")->counters().failures, 0u);
}

TEST_F(CommandFixture, CommandStreamSanitizesSplitControlStringsIncrementally) {
    CommandSpec spec = argv_spec({"/fake-stream"});
    spec.parser = ParserSpec{"jsonl", nlohmann::json::object(), std::nullopt};
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink& sink) {
        sink("\x1b");
        sink("]52;c;hidden\nclipboard\x1b");
        sink("\\{\"safe\":true}\n");
        return exited(0);
    };
    manager.add(std::make_unique<CommandStreamProvider>(
        base_config("split-control-stream"), std::move(spec), exec, fn));
    auto* got = watch("split-control-stream");
    manager.start("split-control-stream");
    pump();

    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().value,
              nlohmann::json::array({{{"safe", true}}}));
    EXPECT_EQ(got->front().metadata.value("malformed", 0u), 0u);
}

TEST_F(CommandFixture, CommandStreamPreservesTsvDelimiters) {
    CommandSpec spec = argv_spec({"/fake-stream"});
    spec.parser = ParserSpec{"tsv", {{"header", true}}, std::nullopt};
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink& sink) {
        sink("name\tvalue\n");
        sink("cpu\t42\n");
        return exited(0);
    };
    manager.add(std::make_unique<CommandStreamProvider>(
        base_config("stream-tsv"), std::move(spec), exec, fn));
    auto* got = watch("stream-tsv");
    manager.start("stream-tsv");
    pump();

    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().value,
              nlohmann::json::array(
                  {{{"name", "cpu"}, {"value", "42"}}}));
}

TEST_F(CommandFixture, CommandStreamStrictDecodeFailureIsTyped) {
    CommandSpec spec = argv_spec({"/fake-stream"});
    spec.errors = "strict";
    ExecFn fn = [](const ExecSpec&,
                   std::shared_ptr<ProcessCancellation> cancel,
                   const OutputChunkSink& sink) {
        std::string invalid(1, static_cast<char>(0xFF));
        sink(invalid);
        ExecResult result;
        result.outcome = cancel->requested() ? ExecOutcome::Cancelled
                                              : ExecOutcome::Exited;
        return result;
    };
    manager.add(std::make_unique<CommandStreamProvider>(
        base_config("strict-stream"), std::move(spec), exec, fn));
    auto* got = watch("strict-stream");
    manager.start("strict-stream");
    pump();

    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_EQ(got->front().quality, SampleQuality::Error);
    EXPECT_NE(got->front().metadata.at("error").get<std::string>().find(
                  "invalid UTF-8"),
              std::string::npos);
    EXPECT_EQ(manager.lookup("strict-stream")->state(),
              ProviderState::DEGRADED);
}

TEST_F(CommandFixture, CommandStreamParserWorkLimitCancelsTheRun) {
    CommandSpec spec = argv_spec({"/fake-stream"});
    spec.max_output = 64;
    spec.max_parse_bytes = 3;
    ExecFn fn = [](const ExecSpec&,
                   std::shared_ptr<ProcessCancellation> cancel,
                   const OutputChunkSink& sink) {
        sink("ab");
        sink("cd");
        ExecResult result;
        result.outcome = cancel->requested() ? ExecOutcome::Cancelled
                                              : ExecOutcome::Exited;
        return result;
    };
    manager.add(std::make_unique<CommandStreamProvider>(
        base_config("bounded-stream-parser"), std::move(spec), exec, fn));
    auto* got = watch("bounded-stream-parser");
    manager.start("bounded-stream-parser");
    pump();

    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_EQ(got->front().quality, SampleQuality::Error);
    EXPECT_EQ(got->front().metadata.at("malformed"), 1u);
    EXPECT_NE(got->front().metadata.at("error").get<std::string>().find(
                  "parser input exceeded 3 bytes"),
              std::string::npos);
}

TEST_F(CommandFixture, CommandStreamSurfacesAccountingWithoutRecords) {
    CommandSpec spec = argv_spec({"/fake-stream"});
    spec.parser = ParserSpec{
        "regex", {{"pattern", "^keep$"}, {"on_nomatch", "skip"}}, std::nullopt};
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink& sink) {
        sink("discarded\n");
        return exited(0);
    };
    manager.add(std::make_unique<CommandStreamProvider>(
        base_config("accounting-only-stream"), std::move(spec), exec, fn));
    auto* got = watch("accounting-only-stream");
    manager.start("accounting-only-stream");
    pump();

    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().quality, SampleQuality::Good);
    EXPECT_TRUE(got->front().value.empty());
    EXPECT_EQ(got->front().metadata.at("skipped"), 1u);
}

TEST_F(CommandFixture, CommandStreamDeadlineCancelsAndDiscardsLateEnd) {
    std::atomic<bool> entered{false};
    std::atomic<bool> observed_cancel{false};
    ProviderConfig config = base_config("stream-deadline");
    config.timeout_ms = 50;
    config.retry.base_ms = 1000;
    config.retry.cap_ms = 1000;
    ExecFn fn = [&](const ExecSpec&,
                    std::shared_ptr<ProcessCancellation> cancel,
                    const OutputChunkSink& sink) {
        entered = true;
        while (!cancel->requested()) {
            std::this_thread::sleep_for(1ms);
        }
        observed_cancel = true;
        sink("too late\n");
        return exited(0);
    };
    auto* provider = new CommandStreamProvider(
        std::move(config), argv_spec({"/fake"}), exec, std::move(fn));
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("stream-deadline");
    manager.start("stream-deadline");
    ASSERT_TRUE(wait_until([&] { return entered.load(); }));

    advance_to(50);
    ASSERT_EQ(got->size(), 1u);
    EXPECT_EQ(got->front().quality, SampleQuality::Error);
    EXPECT_TRUE(got->front().metadata.value("timeout", false));
    EXPECT_EQ(provider->stream_counters().timed_out, 1u);
    EXPECT_EQ(provider->stream_counters().late_discarded, 1u);
    EXPECT_EQ(provider->stream_counters().active, 0u);
    EXPECT_FALSE(provider->alive_and_streaming());
    ASSERT_TRUE(wait_until([&] { return observed_cancel.load(); }));
    EXPECT_EQ(got->size(), 1u);
}

TEST_F(CommandFixture, CommandStreamLaneRejectionRecoversAtDeadline) {
    std::atomic<bool> entered{false};
    std::atomic<bool> release{false};
    ProviderConfig config = base_config("stream-lane-full");
    config.timeout_ms = 50;
    config.retry.base_ms = 1000;
    config.retry.cap_ms = 1000;
    ExecFn fn = [&](const ExecSpec&,
                    std::shared_ptr<ProcessCancellation>,
                    const OutputChunkSink&) {
        entered = true;
        while (!release.load()) {
            std::this_thread::sleep_for(1ms);
        }
        return exited(0);
    };
    auto* provider = new CommandStreamProvider(
        std::move(config), argv_spec({"/fake"}), exec, std::move(fn));
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("stream-lane-full");
    manager.start("stream-lane-full");
    ASSERT_TRUE(wait_until([&] { return entered.load(); }));

    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        ASSERT_EQ(app.queue().post(Message{[] {}, Lane::Provider, "", false, 0}),
                  PostResult::Accepted);
    }
    release = true;
    const auto deadline = std::chrono::steady_clock::now() + 2s;
    while (provider->stream_counters().queue_rejected == 0 &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(1ms);
    }
    EXPECT_GE(provider->stream_counters().queue_rejected, 1u);
    EXPECT_EQ(provider->stream_counters().active, 1u);

    advance_to(50);
    ASSERT_EQ(got->size(), 1u);
    EXPECT_TRUE(got->front().metadata.value("timeout", false));
    EXPECT_EQ(provider->stream_counters().timed_out, 1u);
    EXPECT_EQ(provider->stream_counters().active, 0u);
}

TEST_F(CommandFixture, CommandStreamLateGenerationCannotCorruptRestart) {
    std::atomic<int> attempts{0};
    std::atomic<bool> first_cancelled{false};
    std::atomic<bool> release_first{false};
    std::atomic<bool> second_entered{false};
    std::atomic<bool> release_second{false};
    ProviderConfig config = base_config("stream-generation");
    config.timeout_ms = 50;
    config.retry.base_ms = 10;
    config.retry.cap_ms = 10;
    ExecFn fn = [&](const ExecSpec&,
                    std::shared_ptr<ProcessCancellation> cancel,
                    const OutputChunkSink& sink) {
        const int attempt = ++attempts;
        if (attempt == 1) {
            while (!cancel->requested()) {
                std::this_thread::sleep_for(1ms);
            }
            first_cancelled = true;
            while (!release_first.load()) {
                std::this_thread::sleep_for(1ms);
            }
            sink("old generation\n");
            return exited(2, {}, "old failure");
        }
        second_entered = true;
        while (!release_second.load()) {
            std::this_thread::sleep_for(1ms);
        }
        sink("new generation\n");
        return exited(0);
    };
    auto* provider = new CommandStreamProvider(
        std::move(config), argv_spec({"/fake"}), exec, std::move(fn));
    manager.add(std::unique_ptr<Provider>(provider));
    auto* got = watch("stream-generation");
    manager.start("stream-generation");
    ASSERT_TRUE(wait_until([&] { return attempts.load() == 1; }));

    advance_to(50);
    ASSERT_TRUE(wait_until([&] { return first_cancelled.load(); }));
    ASSERT_EQ(got->size(), 1u);
    EXPECT_TRUE(got->front().metadata.value("timeout", false));

    advance_to(60);
    ASSERT_TRUE(wait_until([&] { return second_entered.load(); }));
    EXPECT_TRUE(provider->alive_and_streaming());
    EXPECT_EQ(provider->stream_counters().active, 1u);

    release_first = true;
    ASSERT_TRUE(wait_until([&] {
        return exec->counters().completed >= 1;
    }));
    EXPECT_TRUE(provider->alive_and_streaming());
    EXPECT_EQ(provider->stream_counters().active, 1u);
    EXPECT_EQ(got->size(), 1u);

    release_second = true;
    ASSERT_TRUE(wait_until([&] { return got->size() == 2; }));
    EXPECT_EQ(got->back().quality, SampleQuality::Good);
    EXPECT_EQ(got->back().value,
              nlohmann::json::array({{{"line", "new generation"}}}));
    EXPECT_FALSE(provider->alive_and_streaming());
    EXPECT_EQ(provider->stream_counters().active, 0u);
}

TEST_F(CommandFixture, CommandStreamFailureIsCountedAndRetried) {
    auto attempts = std::make_shared<std::atomic<int>>(0);
    ExecFn fn = [attempts](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                           const OutputChunkSink&) {
        ++*attempts;
        return exited(2, "", "stream died");
    };
    ProviderConfig config = base_config("cf");
    config.retry.max = 5;
    config.retry.base_ms = 100;
    config.retry.cap_ms = 100;
    manager.add(std::make_unique<CommandStreamProvider>(std::move(config),
                                                        argv_spec({"/fake"}),
                                                        exec, fn));
    auto* got = watch("cf");
    manager.start("cf");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_EQ(got->at(0).quality, SampleQuality::Error);
    EXPECT_EQ(got->at(0).metadata.at("exit_code"), 2);
    EXPECT_EQ(manager.lookup("cf")->state(), ProviderState::DEGRADED);
    advance_to(100); // backoff fires the restart
    ASSERT_TRUE(wait_until([&] { return attempts->load() >= 2; }));
}

TEST_F(CommandFixture, CommandStreamRedactsSecretsSplitAcrossChunks) {
    auto secrets = std::make_shared<MapSecretProvider>();
    secrets->values[{"vault", "token"}] = "s3cr3t-token";
    CommandSpec spec = argv_spec({"/fake", "${secret:vault/token}"});
    spec.env["TOKEN"] = "prefix-${secret:vault/token}";
    spec.parser = ParserSpec{"jsonl", nlohmann::json::object(), std::nullopt};
    ExecSpec seen;
    ExecFn fn = [&](const ExecSpec& exec_spec,
                    std::shared_ptr<ProcessCancellation>,
                    const OutputChunkSink& sink) {
        seen = exec_spec;
        sink("{\"value\":\"s3");
        sink("cr3t-token\"}\n");
        ExecResult result = exited(2, {}, "token=s3cr3t-token");
        result.error = "backend repeated s3cr3t-token";
        return result;
    };
    manager.add(std::make_unique<CommandStreamProvider>(
        base_config("secret-stream"), std::move(spec), exec, fn, 16,
        EvictionPolicy::DropOldest, nullptr, ShellWarningSink{}, secrets));
    auto* got = watch("secret-stream");
    manager.start("secret-stream");
    pump();
    ASSERT_TRUE(wait_until([&] { return got->size() >= 2u; }));
    EXPECT_EQ(seen.argv.at(1), "s3cr3t-token");
    EXPECT_EQ(seen.env.at("TOKEN"), "prefix-s3cr3t-token");
    std::string recorded;
    for (const Sample& sample : *got) {
        recorded += sample.value.dump();
        recorded += sample.metadata.dump();
    }
    EXPECT_EQ(recorded.find("s3cr3t-token"), std::string::npos);
    EXPECT_NE(recorded.find("***REDACTED***"), std::string::npos);
}

TEST_F(CommandFixture, CommandStreamMissingSecretNeverExecutes) {
    CommandSpec spec = argv_spec({"/fake", "${secret:vault/token}"});
    bool executed = false;
    ExecFn fn = [&](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                    const OutputChunkSink&) {
        executed = true;
        return exited(0);
    };
    manager.add(std::make_unique<CommandStreamProvider>(
        base_config("missing-stream-secret"), std::move(spec), exec, fn));
    auto* got = watch("missing-stream-secret");
    manager.start("missing-stream-secret");
    pump();
    ASSERT_TRUE(wait_until([&] { return !got->empty(); }));
    EXPECT_FALSE(executed);
    EXPECT_EQ(got->front().metadata.at("secret_error"),
              "provider-unavailable");
}

// --- system (bounded native snapshots) ---

#ifdef __linux__
TEST(SystemProviderTest, LoadavgParsesProcLoadavg) {
    ProviderConfig config;
    config.id = "sys";
    SystemProvider p(std::move(config), "loadavg");
    PollResult r = p.poll();
    ASSERT_TRUE(r.ok) << r.error;
    EXPECT_TRUE(r.value.contains("load1"));
    EXPECT_TRUE(r.value.contains("load5"));
    EXPECT_TRUE(r.value.contains("load15"));
    EXPECT_GE(r.value.at("load1").get<double>(), 0.0);
}

TEST(SystemProviderTest, MeminfoGoesThroughTheProcParser) {
    ProviderConfig config;
    config.id = "sysm";
    SystemProvider p(std::move(config), "meminfo");
    PollResult r = p.poll();
    ASSERT_TRUE(r.ok) << r.error;
    ASSERT_TRUE(r.value.is_array());
    ASSERT_FALSE(r.value.empty());
    EXPECT_TRUE(r.value.at(0).contains("name"));
    EXPECT_TRUE(r.value.at(0).contains("value"));
}

TEST(SystemProviderTest, CoreMetricCategoriesExposeClosedSnapshots) {
    const auto poll = [](SystemMetric metric, std::string path = {}) {
        ProviderConfig config;
        config.id = std::string("sys-") + to_string(metric);
        SystemProvider provider(std::move(config),
                                SystemSpec{metric, std::move(path)});
        return provider.poll();
    };

    const PollResult cpu = poll(SystemMetric::Cpu);
    ASSERT_TRUE(cpu.ok) << cpu.error;
    EXPECT_GE(cpu.value.at("logical_count").get<std::uint64_t>(), 1u);
    EXPECT_EQ(cpu.value.at("total_ticks").get<std::uint64_t>(),
              cpu.value.at("user_ticks").get<std::uint64_t>() +
                  cpu.value.at("system_ticks").get<std::uint64_t>() +
                  cpu.value.at("idle_ticks").get<std::uint64_t>() +
                  cpu.value.at("other_ticks").get<std::uint64_t>());

    const PollResult memory = poll(SystemMetric::Memory);
    ASSERT_TRUE(memory.ok) << memory.error;
    EXPECT_EQ(memory.value.at("used_bytes").get<std::uint64_t>() +
                  memory.value.at("available_bytes").get<std::uint64_t>(),
              memory.value.at("total_bytes").get<std::uint64_t>());

    const PollResult process = poll(SystemMetric::Process);
    ASSERT_TRUE(process.ok) << process.error;
    EXPECT_GT(process.value.at("pid").get<std::uint64_t>(), 0u);
    EXPECT_GE(process.value.at("thread_count").get<std::uint64_t>(), 1u);

    const PollResult filesystem = poll(SystemMetric::Filesystem, "/");
    ASSERT_TRUE(filesystem.ok) << filesystem.error;
    EXPECT_EQ(filesystem.value.at("used_bytes").get<std::uint64_t>() +
                  filesystem.value.at("free_bytes").get<std::uint64_t>(),
              filesystem.value.at("total_bytes").get<std::uint64_t>());

    const PollResult network = poll(SystemMetric::Network);
    ASSERT_TRUE(network.ok) << network.error;
    ASSERT_TRUE(network.value.at("interfaces").is_array());
    EXPECT_EQ(network.value.at("interface_count").get<std::size_t>(),
              network.value.at("interfaces").size());
}

TEST(SystemProviderTest, TypedMetricNamesAndFilesystemPathAreClosed) {
    for (const SystemMetric metric :
         {SystemMetric::LoadAverage, SystemMetric::MemoryInfo,
          SystemMetric::Cpu, SystemMetric::Memory, SystemMetric::Process,
          SystemMetric::Filesystem, SystemMetric::Network}) {
        SystemMetric parsed = SystemMetric::LoadAverage;
        ASSERT_TRUE(system_metric_from_string(to_string(metric), parsed));
        EXPECT_EQ(parsed, metric);
    }
    SystemMetric parsed = SystemMetric::Cpu;
    EXPECT_FALSE(system_metric_from_string("cpu-percent", parsed));

    ProviderConfig config;
    config.id = "bad-path";
    EXPECT_THROW(SystemProvider(
                     std::move(config),
                     SystemSpec{SystemMetric::Cpu, "/"}),
                 ProviderError);

    ProviderConfig relative_config;
    relative_config.id = "relative-path";
    SystemProvider relative(
        std::move(relative_config),
        SystemSpec{SystemMetric::Filesystem, "relative-volume"});
    EXPECT_EQ(relative.system_spec().path, "relative-volume");
}

TEST(SystemProviderTest, UnknownMetricFailsConstruction) {
    ProviderConfig config;
    config.id = "sysx";
    EXPECT_THROW(SystemProvider(std::move(config), "cpupercent"),
                 ProviderError);
}
#endif

#ifdef __APPLE__
TEST(SystemProviderMacOS, CoreMetricCategoriesExposeClosedSnapshots) {
    const auto poll = [](SystemMetric metric) {
        ProviderConfig config;
        config.id = std::string("macos-") + to_string(metric);
        SystemProvider provider(std::move(config), SystemSpec{metric, {}});
        return provider.poll();
    };

    const PollResult cpu = poll(SystemMetric::Cpu);
    ASSERT_TRUE(cpu.ok) << cpu.error;
    EXPECT_EQ(cpu.value.at("total_ticks").get<std::uint64_t>(),
              cpu.value.at("user_ticks").get<std::uint64_t>() +
                  cpu.value.at("system_ticks").get<std::uint64_t>() +
                  cpu.value.at("idle_ticks").get<std::uint64_t>() +
                  cpu.value.at("other_ticks").get<std::uint64_t>());

    const PollResult memory = poll(SystemMetric::Memory);
    ASSERT_TRUE(memory.ok) << memory.error;
    EXPECT_EQ(memory.value.at("used_bytes").get<std::uint64_t>() +
                  memory.value.at("available_bytes").get<std::uint64_t>(),
              memory.value.at("total_bytes").get<std::uint64_t>());

    const PollResult process = poll(SystemMetric::Process);
    ASSERT_TRUE(process.ok) << process.error;
    EXPECT_GT(process.value.at("pid").get<std::uint64_t>(), 0u);
    EXPECT_GE(process.value.at("thread_count").get<std::uint64_t>(), 1u);

    const PollResult filesystem = poll(SystemMetric::Filesystem);
    ASSERT_TRUE(filesystem.ok) << filesystem.error;
    EXPECT_EQ(filesystem.value.at("used_bytes").get<std::uint64_t>() +
                  filesystem.value.at("free_bytes").get<std::uint64_t>(),
              filesystem.value.at("total_bytes").get<std::uint64_t>());

    const PollResult network = poll(SystemMetric::Network);
    ASSERT_TRUE(network.ok) << network.error;
    EXPECT_EQ(network.value.at("interface_count").get<std::size_t>(),
              network.value.at("interfaces").size());
}
#endif

#ifdef _WIN32
TEST(SystemProviderWindows, CoreMetricCategoriesExposeClosedSnapshots) {
    const auto poll = [](SystemMetric metric) {
        ProviderConfig config;
        config.id = std::string("windows-") + to_string(metric);
        SystemProvider provider(std::move(config), SystemSpec{metric, {}});
        return provider.poll();
    };

    const PollResult cpu = poll(SystemMetric::Cpu);
    ASSERT_TRUE(cpu.ok) << cpu.error;
    EXPECT_EQ(cpu.value.at("total_ticks").get<std::uint64_t>(),
              cpu.value.at("user_ticks").get<std::uint64_t>() +
                  cpu.value.at("system_ticks").get<std::uint64_t>() +
                  cpu.value.at("idle_ticks").get<std::uint64_t>() +
                  cpu.value.at("other_ticks").get<std::uint64_t>());

    const PollResult memory = poll(SystemMetric::Memory);
    ASSERT_TRUE(memory.ok) << memory.error;
    EXPECT_EQ(memory.value.at("used_bytes").get<std::uint64_t>() +
                  memory.value.at("available_bytes").get<std::uint64_t>(),
              memory.value.at("total_bytes").get<std::uint64_t>());

    const PollResult process = poll(SystemMetric::Process);
    ASSERT_TRUE(process.ok) << process.error;
    EXPECT_GT(process.value.at("pid").get<std::uint64_t>(), 0u);
    EXPECT_GE(process.value.at("thread_count").get<std::uint64_t>(), 1u);

    const PollResult filesystem = poll(SystemMetric::Filesystem);
    ASSERT_TRUE(filesystem.ok) << filesystem.error;
    EXPECT_EQ(filesystem.value.at("used_bytes").get<std::uint64_t>() +
                  filesystem.value.at("free_bytes").get<std::uint64_t>(),
              filesystem.value.at("total_bytes").get<std::uint64_t>());

    const PollResult network = poll(SystemMetric::Network);
    ASSERT_TRUE(network.ok) << network.error;
    EXPECT_EQ(network.value.at("interface_count").get<std::size_t>(),
              network.value.at("interfaces").size());
}
#endif

// --- real process integration (SystemClock, bounded wait) ---

TEST(CommandIntegration, RealProcessThroughTheManager) {
    Application app{"real"}; // internal SystemClock
    ProviderManager manager{app};
    ProviderConfig config;
    config.id = "echo";
    config.jitter = 0.0;
    CommandSpec spec =
        argv_spec({AVUI_EXEC_TEST_HELPER, "echo-args", R"({"a":1})", R"({"a":2})"});
    spec.parser = ParserSpec{"jsonl", nlohmann::json::object(), std::nullopt};
    manager.add(
        std::make_unique<CommandProvider>(std::move(config), std::move(spec)));
    std::vector<Sample> got;
    manager.subscribe("echo", [&](const Sample& s) { got.push_back(s); });
    manager.start("echo");
    const auto deadline = std::chrono::steady_clock::now() + 5s;
    while (got.empty() && std::chrono::steady_clock::now() < deadline) {
        app.drain(4096);
        std::this_thread::sleep_for(5ms);
    }
    ASSERT_EQ(got.size(), 1u);
    ASSERT_TRUE(got.at(0).value.is_array());
    ASSERT_EQ(got.at(0).value.size(), 2u);
    EXPECT_EQ(got.at(0).value.at(0).at("a"), 1);
    EXPECT_EQ(got.at(0).metadata.at("records"), 2);
    EXPECT_EQ(manager.lookup("echo")->state(), ProviderState::READY);
}

TEST(CommandStreamIntegration, RealProcessStreamsThenCompletes) {
    Application app{"realstream"};
    ProviderManager manager{app};
    ProviderConfig config;
    config.id = "stream";
    config.jitter = 0.0;
    CommandSpec spec = argv_spec(
        {AVUI_EXEC_TEST_HELPER, "echo-args", "one", "two", "three"});
    spec.parser = ParserSpec{"lines", nlohmann::json::object(), std::nullopt};
    manager.add(std::make_unique<CommandStreamProvider>(std::move(config),
                                                        std::move(spec)));
    std::vector<Sample> got;
    manager.subscribe("stream", [&](const Sample& s) { got.push_back(s); });
    manager.start("stream");
    int total = 0;
    const auto deadline = std::chrono::steady_clock::now() + 5s;
    while (total < 3 && std::chrono::steady_clock::now() < deadline) {
        app.drain(4096);
        total = 0;
        for (const Sample& s : got) {
            total += static_cast<int>(s.value.size());
        }
        if (total < 3) {
            std::this_thread::sleep_for(5ms);
        }
    }
    EXPECT_EQ(total, 3);
    EXPECT_EQ(manager.lookup("stream")->counters().failures, 0u);
}

// --- registry config parsing (Table 7.7 declaration forms) ---

TEST(CommandRegistry, CommandSpecParsesFullDeclaration) {
    ProviderRegistry reg = make_core_provider_registry();
    ProviderConfig config;
    config.id = "full";
    auto p = reg.create(
        "command", std::move(config),
        {{"cmd", "printf 'a b'"},
         {"cwd", "/tmp"},
         {"env", {{"A", "1"}}},
         {"ok_exit_codes", {0, 2}},
         {"kill_grace_ms", 500},
         {"max_output", 1024},
         {"stderr", "merge"},
         {"parser", {{"kind", "csv"}, {"options", {{"header", true}}},
                     {"keep_raw", false}}}});
    auto* cp = dynamic_cast<CommandProvider*>(p.get());
    ASSERT_NE(cp, nullptr);
    const CommandSpec& spec = cp->command_spec();
    ASSERT_EQ(spec.argv.size(), 2u);
    EXPECT_EQ(spec.argv.at(0), "printf");
    EXPECT_EQ(spec.argv.at(1), "a b");
    EXPECT_EQ(spec.cwd, "/tmp");
    EXPECT_EQ(spec.env.at("A"), "1");
    EXPECT_EQ(spec.ok_exit_codes, (std::vector<int>{0, 2}));
    EXPECT_EQ(spec.kill_grace_ms, 500);
    EXPECT_EQ(spec.max_output, 1024u);
    EXPECT_EQ(spec.stderr_mode, StderrDisposition::Merge);
    EXPECT_EQ(spec.parser.kind, "csv");
    ASSERT_TRUE(spec.parser.keep_raw.has_value());
    EXPECT_FALSE(*spec.parser.keep_raw);
}

TEST(CommandRegistry, ShellAliasIsAnExactClosedForm) {
    ProviderRegistry reg = make_core_provider_registry();
    ProviderConfig config;
    config.id = "shell-alias";
    auto p = reg.create("command", std::move(config),
                        {{"shell", true}, {"command", "printf ok"}});
    auto* cp = dynamic_cast<CommandProvider*>(p.get());
    ASSERT_NE(cp, nullptr);
    EXPECT_TRUE(cp->command_spec().shell);
    EXPECT_EQ(cp->command_spec().shell_command, "printf ok");
    EXPECT_TRUE(cp->command_spec().argv.empty());
}

TEST(CommandRegistry, MalformedExecutionDeclarationsFailClosed) {
    const auto base = [] {
        return nlohmann::json{
            {"argv", nlohmann::json::array({"/bin/true"})}};
    };
    std::vector<nlohmann::json> invalid;

    invalid.push_back(nlohmann::json::object());

    auto both_forms = base();
    both_forms["cmd"] = "true";
    invalid.push_back(std::move(both_forms));

    auto bad_shell = base();
    bad_shell["shell"] = "true";
    invalid.push_back(std::move(bad_shell));

    auto shell_with_argv = base();
    shell_with_argv["shell"] = true;
    shell_with_argv["cmd"] = "true";
    invalid.push_back(std::move(shell_with_argv));

    auto bad_env = base();
    bad_env["env"] = {{"A", 1}};
    invalid.push_back(std::move(bad_env));

    auto bad_env_clear = base();
    bad_env_clear["env_clear"] = 1;
    invalid.push_back(std::move(bad_env_clear));

    auto zero_output = base();
    zero_output["max_output"] = 0;
    invalid.push_back(std::move(zero_output));

    auto float_output = base();
    float_output["max_output"] = 1.5;
    invalid.push_back(std::move(float_output));

    auto bad_stderr = base();
    bad_stderr["stderr"] = 1;
    invalid.push_back(std::move(bad_stderr));

    auto empty_exit_codes = base();
    empty_exit_codes["ok_exit_codes"] = nlohmann::json::array();
    invalid.push_back(std::move(empty_exit_codes));

    auto duplicate_exit_codes = base();
    duplicate_exit_codes["ok_exit_codes"] = {0, 0};
    invalid.push_back(std::move(duplicate_exit_codes));

    auto non_integer_exit_code = base();
    non_integer_exit_code["ok_exit_codes"] = {0, "bad"};
    invalid.push_back(std::move(non_integer_exit_code));

    auto negative_grace = base();
    negative_grace["kill_grace_ms"] = -1;
    invalid.push_back(std::move(negative_grace));

    auto bad_overlap = base();
    bad_overlap["overlap"] = false;
    invalid.push_back(std::move(bad_overlap));

    auto zero_parallel = base();
    zero_parallel["max_parallel"] = 0;
    invalid.push_back(std::move(zero_parallel));

    auto bad_hook = base();
    bad_hook["sandbox_hook"] = 7;
    invalid.push_back(std::move(bad_hook));

    auto bad_parser = base();
    bad_parser["parser"] = {{"kind", 7}};
    invalid.push_back(std::move(bad_parser));

    ProviderRegistry reg = make_core_provider_registry();
    for (std::size_t i = 0; i < invalid.size(); ++i) {
        SCOPED_TRACE(i);
        ProviderConfig config;
        config.id = "invalid-registry-" + std::to_string(i);
        EXPECT_THROW(reg.create("command", std::move(config), invalid.at(i)),
                     ProviderError);
    }

    ProviderConfig stream_config;
    stream_config.id = "invalid-stream-registry";
    EXPECT_THROW(reg.create("command-stream", std::move(stream_config),
                            invalid.at(4)),
                 ProviderError);
}

TEST(CommandRegistry, CommandStreamParsesBufferDeclaration) {
    ProviderRegistry reg = make_core_provider_registry();
    ProviderConfig config;
    config.id = "buf";
    auto p = reg.create("command-stream", std::move(config),
                        {{"argv", nlohmann::json::array({"/bin/true"})},
                         {"buffer",
                          {{"capacity", 64}, {"eviction", "drop-newest"}}}});
    auto* sp = dynamic_cast<CommandStreamProvider*>(p.get());
    ASSERT_NE(sp, nullptr);
    EXPECT_EQ(sp->buffer().capacity(), 64u);
}

} // namespace
} // namespace avui::data::test
