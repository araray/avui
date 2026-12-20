// Stable native embedding API — explicit RuntimeOptions DI, side-effect-free
// construction, public run_loop/run_loop_once/post_to_ui/spawn_worker
// semantics, single-writer affinity, foreign-thread handoff, lifecycle rebirth
// for re-acquisition after release, the cross-thread rebirth-gate race
// bounds, and the single-shot rebirth-window arms (worker-completion drop,
// structured rebirth error) through the rebirth observer seam
// (AVUI-CPP-016/017/020/021/022).
#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/core/error.hpp>
#include <avui/runtime/embedding.hpp>
#include <avui/runtime/terminal_session.hpp>

namespace {

using avui::Error;
using avui::ErrorCategory;
using avui::Lane;
using avui::PostResult;

struct HeadlessFixture {
    avui::RuntimeOptions options;
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{avui::Size{40, 10}, "test", 32}};

    HeadlessFixture() { options.app_id = "test.embedding"; }

    avui::TerminalOptions terminal_options() {
        avui::TerminalOptions terminal;
        terminal.external_backend = &backend;
        return terminal;
    }
};

// Bounded pump of run_loop_once until `done` or the attempt budget ends.
template <typename Predicate>
void pump_until(avui::Runtime& runtime, Predicate&& done,
                int max_attempts = 2000) {
    for (int attempt = 0; attempt < max_attempts && !done(); ++attempt) {
        if (runtime.application().state() != avui::AppState::RUNNING) {
            break;
        }
        (void)runtime.run_loop_once();
        if (!done()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    }
}

TEST(EmbeddingRuntime, ConstructionIsInert) {
    avui::Runtime runtime;
    EXPECT_EQ(runtime.application().state(), avui::AppState::CREATED);
    EXPECT_FALSE(runtime.writer_bound());
    EXPECT_FALSE(runtime.is_writer_thread());
    EXPECT_EQ(runtime.options().app_id, "avui.embedded");
    // No session exists, so the driving primitives fail structurally.
    try {
        (void)runtime.run_loop();
        FAIL() << "run_loop without a session must throw";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "terminal.not_acquired");
        EXPECT_EQ(error.category(), ErrorCategory::Runtime);
    }
}

TEST(EmbeddingRuntime, OptionsValidationRejectsContradictions) {
    avui::RuntimeOptions empty_id;
    empty_id.app_id.clear();
    EXPECT_THROW(avui::Runtime{empty_id}, std::invalid_argument);

    avui::RuntimeOptions conflict;
    conflict.worker_executor = std::make_shared<avui::ThreadExecutor>(1, 4);
    conflict.worker_threads = 2;
    EXPECT_THROW(avui::Runtime{conflict}, std::invalid_argument);
}

TEST(EmbeddingRuntime, InjectedClockIsUsed) {
    avui::VirtualClock clock;
    clock.set_ms(4242);
    avui::RuntimeOptions options;
    options.clock = &clock;
    avui::Runtime runtime(std::move(options));
    EXPECT_EQ(runtime.clock().now_ms(), 4242);
    EXPECT_EQ(runtime.application().clock().now_ms(), 4242);
    clock.advance_ms(7);
    EXPECT_EQ(runtime.clock().now_ms(), 4249);
}

TEST(EmbeddingRuntime, PostToUiIsTheForeignThreadHandoff) {
    HeadlessFixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal(runtime, fixture.terminal_options());

    std::atomic<bool> delivered{false};
    std::thread::id posting_thread;
    std::thread::id handler_thread;
    std::thread foreign([&] {
        posting_thread = std::this_thread::get_id();
        EXPECT_EQ(runtime.post_to_ui([&] {
                      handler_thread = std::this_thread::get_id();
                      delivered.store(true);
                      (void)runtime.request_shutdown("handoff complete");
                  }),
                  PostResult::Accepted);
    });
    foreign.join();
    EXPECT_NE(posting_thread, std::this_thread::get_id());

    EXPECT_EQ(runtime.run_loop(), 0);
    EXPECT_TRUE(delivered.load());
    // The handler ran on the writer thread, not on the posting thread.
    EXPECT_EQ(handler_thread, std::this_thread::get_id());
}

TEST(EmbeddingRuntime, PostToUiOverflowIsBoundedAndExplicit) {
    avui::Runtime runtime;
    const std::size_t capacity = avui::lane_capacity(Lane::Provider);
    std::size_t accepted = 0;
    std::size_t rejected = 0;
    for (std::size_t i = 0; i < capacity * 2 + 8; ++i) {
        const PostResult result = runtime.post_to_ui([] {});
        if (result == PostResult::Accepted) {
            ++accepted;
        } else if (result == PostResult::Rejected) {
            ++rejected;
        }
    }
    // Bounded: exactly the lane capacity is admitted, the rest is rejected
    // backpressure — never a block and never unbounded growth.
    EXPECT_EQ(accepted, capacity);
    EXPECT_GT(rejected, 0u);
    EXPECT_EQ(runtime.application().queue().depth(Lane::Provider), capacity);
    EXPECT_GT(runtime.application().queue().counters(Lane::Provider).accepted,
              0u);
}

TEST(EmbeddingRuntime, RunLoopOnceIsBounded) {
    HeadlessFixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal(runtime, fixture.terminal_options());

    constexpr std::size_t kPosted = avui::kDrainCycleBudget * 2;
    std::atomic<std::size_t> handled{0};
    for (std::size_t i = 0; i < kPosted; ++i) {
        ASSERT_EQ(runtime.post_to_ui([&] { handled.fetch_add(1); }),
                  PostResult::Accepted);
    }
    const avui::RuntimeCycle cycle = runtime.run_loop_once();
    // One cycle never exceeds the drain budget; the remainder stays queued.
    EXPECT_LE(cycle.queue_messages, avui::kDrainCycleBudget);
    EXPECT_GT(handled.load(), 0u);
    EXPECT_LT(handled.load(), kPosted);
    EXPECT_GT(runtime.application().queue().total_depth(), 0u);
}

TEST(EmbeddingRuntime, NestedRunLoopIsAStructuredError) {
    HeadlessFixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal(runtime, fixture.terminal_options());

    std::string nested_loop_code;
    std::string nested_once_code;
    ASSERT_EQ(runtime.post_to_ui([&] {
                  try {
                      (void)runtime.run_loop();
                  } catch (const Error& error) {
                      nested_loop_code = error.code();
                  }
                  try {
                      (void)runtime.run_loop_once();
                  } catch (const Error& error) {
                      nested_once_code = error.code();
                  }
                  (void)runtime.request_shutdown("nested probe done");
              }),
              PostResult::Accepted);

    EXPECT_EQ(runtime.run_loop(), 0);
    EXPECT_EQ(nested_loop_code, "runtime.nested_run_loop");
    EXPECT_EQ(nested_once_code, "runtime.nested_run_loop");

    // After the loop closed, duplicate run_loop is rejected structurally.
    try {
        (void)runtime.run_loop();
        FAIL() << "duplicate run_loop must throw";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "runtime.loop_closed");
    }
}

TEST(EmbeddingRuntime, WriterAffinityIsEnforcedAcrossThreads) {
    HeadlessFixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal(runtime, fixture.terminal_options());

    ASSERT_TRUE(runtime.writer_bound());
    ASSERT_TRUE(runtime.is_writer_thread());

    std::string foreign_loop_code;
    std::string foreign_once_code;
    bool foreign_writer = true;
    std::thread foreign([&] {
        foreign_writer = runtime.is_writer_thread();
        try {
            (void)runtime.run_loop();
        } catch (const Error& error) {
            foreign_loop_code = error.code();
        }
        try {
            (void)runtime.run_loop_once();
        } catch (const Error& error) {
            foreign_once_code = error.code();
        }
    });
    foreign.join();
    EXPECT_FALSE(foreign_writer);
    EXPECT_EQ(foreign_loop_code, "runtime.writer_affinity");
    EXPECT_EQ(foreign_once_code, "runtime.writer_affinity");

    // The writer thread itself is unaffected by the violation attempts.
    EXPECT_NO_THROW((void)runtime.run_loop_once());
}

TEST(EmbeddingRuntime, ForeignThreadShutdownStopsRunLoop) {
    HeadlessFixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal(runtime, fixture.terminal_options());

    std::thread foreign([&] {
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
        EXPECT_EQ(runtime.request_shutdown("host stop"), PostResult::Accepted);
    });
    EXPECT_EQ(runtime.run_loop(), 0);
    foreign.join();
    EXPECT_EQ(runtime.application().state(), avui::AppState::TERMINATED);
    EXPECT_EQ(runtime.application().shutdown_reason(), "host stop");
}

// Lifecycle rebirth (Runtime::ensure_live_application): release ends the
// lifecycle TERMINATED; the next acquisition replaces the dead Application
// with a fresh one of the same identity and the same injected clock.
TEST(EmbeddingRuntime, EnsureLiveApplicationRebirthsDeadLifecycle) {
    std::vector<std::string> messages;
    avui::VirtualClock clock;
    clock.set_ms(1000);
    HeadlessFixture fixture;
    fixture.options.clock = &clock;
    fixture.options.log_sink =
        [&](const avui::observability::LogRecord& record) {
            messages.push_back(std::string(record.message));
        };
    avui::Runtime runtime(fixture.options);

    // A live lifecycle is returned unchanged.
    EXPECT_EQ(&runtime.ensure_live_application(), &runtime.application());
    EXPECT_EQ(runtime.application().state(), avui::AppState::CREATED);

    {
        avui::TerminalSession terminal(runtime, fixture.terminal_options());
        EXPECT_EQ(runtime.application().state(), avui::AppState::RUNNING);
    }
    EXPECT_EQ(runtime.application().state(), avui::AppState::TERMINATED);
    EXPECT_EQ(runtime.application().shutdown_reason(),
              "terminal session released");

    // Rebirth: a fresh Application in the same optional storage — proven
    // by the restarted lifecycle fields, the preserved identity, and the
    // shared injected clock.
    avui::Application& reborn = runtime.ensure_live_application();
    EXPECT_EQ(reborn.state(), avui::AppState::CREATED);
    EXPECT_EQ(reborn.shutdown_reason(), "");
    EXPECT_EQ(reborn.app_id(), "test.embedding");
    clock.advance_ms(5);
    EXPECT_EQ(reborn.clock().now_ms(), 1005);

    bool saw_rebirth_note = false;
    for (const std::string& message : messages) {
        if (message.find("reborn") != std::string::npos) {
            saw_rebirth_note = true;
        }
    }
    EXPECT_TRUE(saw_rebirth_note);

    // The reborn lifecycle acquires cleanly and stays live.
    avui::TerminalSession second(runtime, fixture.terminal_options());
    EXPECT_EQ(runtime.application().state(), avui::AppState::RUNNING);
    EXPECT_EQ(&runtime.ensure_live_application(), &runtime.application());
}

// --- Rebirth gate: foreign-thread entry points vs. the rebirth window ---

// Baseline: the rebirth gate must not disturb the common live-app
// handoff — a plain foreign thread posts to the live application and the
// host drain delivers it on the host thread.
TEST(EmbeddingRuntime, PostToUiFromForeignThreadOnLiveApp) {
    avui::Runtime runtime;
    std::atomic<bool> ran{false};
    std::thread foreign([&] {
        EXPECT_EQ(runtime.post_to_ui([&] { ran.store(true); }),
                  PostResult::Accepted);
    });
    foreign.join();
    EXPECT_EQ(runtime.application().drain(4), 1u);
    EXPECT_TRUE(ran.load());
}

// Bounded stress of the rebirth gate: four foreign threads post_to_ui in a
// tight loop while the host thread runs 50 acquire/release cycles — every
// acquisition rebirths the TERMINATED lifecycle inside
// TerminalSession::acquire. Each post must land on a live application
// (Accepted), be explicitly rejected (backpressure or shutdown
// admission), or — when it loses the race to the reset<->emplace
// window — fail with the structured runtime.rebirth_in_progress error.
// Outcomes are counted per thread and merged after join, so the
// pass/fail verdict is deterministic.
TEST(EmbeddingRuntime, PostToUiRacingRebirthIsBoundedAndStructured) {
    HeadlessFixture fixture;
    avui::Runtime runtime(fixture.options);

    // One full lifecycle so release() ends it TERMINATED; every
    // acquisition below then rebirths.
    {
        avui::TerminalSession first(runtime, fixture.terminal_options());
        ASSERT_EQ(runtime.application().state(), avui::AppState::RUNNING);
    }
    ASSERT_EQ(runtime.application().state(), avui::AppState::TERMINATED);

    struct Tally {
        std::size_t attempts = 0;
        std::size_t accepted = 0;
        std::size_t rejected = 0;
        std::size_t rebirth_errors = 0;
        std::vector<std::string> unexpected;
    };

    std::atomic<bool> stop{false};
    std::mutex merge_mutex;
    Tally total;
    constexpr int kPosterThreads = 4;
    std::vector<std::thread> posters;
    posters.reserve(kPosterThreads);
    for (int i = 0; i < kPosterThreads; ++i) {
        posters.emplace_back([&] {
            Tally local;
            while (!stop.load(std::memory_order_relaxed)) {
                ++local.attempts;
                try {
                    const PostResult result = runtime.post_to_ui([] {});
                    switch (result) {
                    case PostResult::Accepted:
                        ++local.accepted;
                        break;
                    case PostResult::Rejected:
                        ++local.rejected;
                        break;
                    default:
                        local.unexpected.push_back(
                            "post result " +
                            std::to_string(static_cast<int>(result)));
                        break;
                    }
                } catch (const Error& error) {
                    if (error.code() != "runtime.rebirth_in_progress") {
                        local.unexpected.push_back(error.code());
                        continue;
                    }
                    ++local.rebirth_errors;
                    // The structured shape of the new error is part of the
                    // contract: Runtime category, Application scope, and
                    // the operation in the context.
                    if (error.category() != ErrorCategory::Runtime) {
                        local.unexpected.push_back(
                            "rebirth error category");
                    }
                    if (error.scope() != avui::ErrorScope::Application) {
                        local.unexpected.push_back("rebirth error scope");
                    }
                    if (error.context().value("operation",
                                              std::string()) !=
                        "post_to_ui") {
                        local.unexpected.push_back(
                            "rebirth error operation context");
                    }
                } catch (...) {
                    local.unexpected.push_back("non-error exception");
                }
            }
            std::lock_guard<std::mutex> lock(merge_mutex);
            total.attempts += local.attempts;
            total.accepted += local.accepted;
            total.rejected += local.rejected;
            total.rebirth_errors += local.rebirth_errors;
            total.unexpected.insert(total.unexpected.end(),
                                     local.unexpected.begin(),
                                     local.unexpected.end());
        });
    }

    // 50 rebirth cycles on the host thread: each acquisition rebirths the
    // dead lifecycle, each release ends TERMINATED again for the next one.
    for (int cycle = 0; cycle < 50; ++cycle) {
        avui::TerminalSession session(runtime, fixture.terminal_options());
        ASSERT_EQ(runtime.application().state(), avui::AppState::RUNNING);
    }
    stop.store(true);
    for (std::thread& poster : posters) {
        poster.join();
    }

    std::string unexpected_report;
    for (const std::string& entry : total.unexpected) {
        unexpected_report += entry + "; ";
    }
    EXPECT_TRUE(total.unexpected.empty()) << unexpected_report;
    // No attempt may vanish: every post landed, was rejected, or failed
    // with the rebirth-race error — and never a crash.
    EXPECT_GT(total.attempts, 0u);
    EXPECT_EQ(total.attempts,
              total.accepted + total.rejected + total.rebirth_errors);
    // The gate never breaks the live handoff: posts landed throughout.
    EXPECT_GT(total.accepted, 0u);
}

// --- Rebirth seam: single-shot coverage of the rebirth-window arms ---
//
// The two-phase rebirth leaves the gate FREE while app_ is empty between
// the reset and the re-emplace, and RuntimeOptions::rebirth_observer
// runs exactly there. That makes the previously interleaving-unreachable
// arms deterministically observable in one shot: a worker completion in
// the window is dropped and forgotten, and post_to_ui()/request_shutdown()
// in the window answer with the structured runtime.rebirth_in_progress
// error.

// The worker-completion drop branch, single-shot: one real worker is
// spawned and parked on a latch; the observer (inside the window, gate
// free, app_ empty) releases the latch and bounded-waits until the worker
// registry drains — proof the REAL completion-post path ran its
// drop+forget arm while the application was absent, not the delivered
// arm (a late post past phase 2 would surface as a delivered
// completion and fail the assertions below). The reborn application
// never runs the pre-rebirth completion.
TEST(EmbeddingRuntime, WorkerCompletionRacingRebirthIsDroppedAndForgotten) {
    HeadlessFixture fixture;

    std::mutex task_mutex;
    std::condition_variable task_cv;
    bool task_release = false;
    bool observer_ran = false;
    bool registry_drained_in_window = false;
    avui::Runtime* runtime_ptr = nullptr;

    fixture.options.rebirth_observer = [&] {
        observer_ran = true;
        avui::Runtime* const runtime = runtime_ptr;
        if (runtime == nullptr) {
            return;
        }
        // Gate-free, app_ empty: release the parked worker task so its REAL
        // completion path posts against the empty optional, then
        // bounded-wait for the drop arm's forget_worker().
        {
            std::lock_guard<std::mutex> lock(task_mutex);
            task_release = true;
        }
        task_cv.notify_all();
        const auto deadline = std::chrono::steady_clock::now() +
                              std::chrono::seconds(5);
        while (runtime->outstanding_workers() != 0) {
            if (std::chrono::steady_clock::now() >= deadline) {
                return;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        registry_drained_in_window = true;
    };

    avui::Runtime runtime(fixture.options);
    runtime_ptr = &runtime;

    // Park one real worker on the task latch.
    std::atomic<bool> completion_delivered{false};
    const avui::WorkerHandle handle = runtime.spawn_worker(
        [&] {
            std::unique_lock<std::mutex> lock(task_mutex);
            // Bounded park: an escape hatch so a stalled run cannot wedge
            // ~Runtime's in-flight join.
            (void)task_cv.wait_for(lock, std::chrono::seconds(10),
                                   [&] { return task_release; });
        },
        [&](const avui::WorkerOutcome&) {
            completion_delivered.store(true);
        });
    ASSERT_TRUE(handle.valid());
    ASSERT_EQ(runtime.outstanding_workers(), 1u);

    // End the lifecycle so the next ensure_live_application() rebirths.
    {
        avui::TerminalSession terminal(runtime, fixture.terminal_options());
        ASSERT_EQ(runtime.application().state(), avui::AppState::RUNNING);
    }
    ASSERT_EQ(runtime.application().state(), avui::AppState::TERMINATED);

    // Rebirth on the writer thread: the observer holds the seam window
    // open until the worker's completion post loses its race.
    avui::Application& reborn = runtime.ensure_live_application();

    EXPECT_TRUE(observer_ran);
    EXPECT_TRUE(registry_drained_in_window)
        << "the worker registry did not drain inside the rebirth window";
    // The task ran, its completion was dropped and forgotten: no registry
    // leak, no delivery, no crash.
    EXPECT_TRUE(handle.done());
    EXPECT_EQ(runtime.outstanding_workers(), 0u);
    EXPECT_FALSE(completion_delivered.load());
    EXPECT_EQ(reborn.state(), avui::AppState::CREATED);
    EXPECT_EQ(reborn.app_id(), "test.embedding");
    EXPECT_EQ(runtime.rebirth_observer_failures(), 0u);

    // The reborn application acquires cleanly and never runs the
    // pre-rebirth completion, even after pumping its queue.
    {
        avui::TerminalSession second(runtime, fixture.terminal_options());
        EXPECT_EQ(runtime.application().state(), avui::AppState::RUNNING);
        for (int i = 0; i < 20; ++i) {
            (void)runtime.run_loop_once();
        }
        EXPECT_FALSE(completion_delivered.load());
        EXPECT_EQ(runtime.outstanding_workers(), 0u);
    }
}

// A post_to_ui() issued inside the seam window fails with the structured
// runtime.rebirth_in_progress error — the exact shape (code, category,
// scope, operation context) the stress test merges over many attempts,
// proven here in one deterministic shot.
TEST(EmbeddingRuntime, PostToUiInsideTheRebirthWindowIsAStructuredError) {
    HeadlessFixture fixture;
    avui::Runtime* runtime_ptr = nullptr;
    bool observer_ran = false;
    bool saw_structured_error = false;
    std::string unexpected;

    fixture.options.rebirth_observer = [&] {
        observer_ran = true;
        avui::Runtime* const runtime = runtime_ptr;
        if (runtime == nullptr) {
            return;
        }
        try {
            // Gate-free, app_ empty: this exact call is the window probe.
            const PostResult result = runtime->post_to_ui([] {});
            unexpected = "post inside the window returned " +
                         std::to_string(static_cast<int>(result));
        } catch (const Error& error) {
            if (error.code() == "runtime.rebirth_in_progress" &&
                error.category() == ErrorCategory::Runtime &&
                error.scope() == avui::ErrorScope::Application &&
                error.context().value("operation", std::string()) ==
                    "post_to_ui") {
                saw_structured_error = true;
            } else {
                unexpected = "wrong error shape: " + error.code();
            }
        } catch (...) {
            unexpected = "non-error exception";
        }
    };

    avui::Runtime runtime(fixture.options);
    runtime_ptr = &runtime;
    {
        avui::TerminalSession terminal(runtime, fixture.terminal_options());
        ASSERT_EQ(runtime.application().state(), avui::AppState::RUNNING);
    }
    ASSERT_EQ(runtime.application().state(), avui::AppState::TERMINATED);

    avui::Application& reborn = runtime.ensure_live_application();
    EXPECT_TRUE(observer_ran);
    EXPECT_TRUE(saw_structured_error);
    EXPECT_EQ(unexpected, "");
    EXPECT_EQ(reborn.state(), avui::AppState::CREATED);
    EXPECT_EQ(runtime.rebirth_observer_failures(), 0u);

    // The rebirth completed: the live handoff works again on the reborn
    // application.
    EXPECT_EQ(runtime.post_to_ui([] {}), PostResult::Accepted);
    EXPECT_EQ(runtime.application().drain(4), 1u);
}

// A request_shutdown() issued inside the seam window fails with the same
// structured error (no session is active during a re-acquisition
// rebirth, so the direct lane-0 branch is the one probed), and the
// refused request does not poison the fresh lifecycle: the reborn
// application acquires and shuts down cleanly.
TEST(EmbeddingRuntime, RequestShutdownInsideTheRebirthWindowIsAStructuredError) {
    HeadlessFixture fixture;
    avui::Runtime* runtime_ptr = nullptr;
    bool observer_ran = false;
    bool saw_structured_error = false;
    std::string unexpected;

    fixture.options.rebirth_observer = [&] {
        observer_ran = true;
        avui::Runtime* const runtime = runtime_ptr;
        if (runtime == nullptr) {
            return;
        }
        try {
            const PostResult result =
                runtime->request_shutdown("window probe");
            unexpected = "request_shutdown inside the window returned " +
                         std::to_string(static_cast<int>(result));
        } catch (const Error& error) {
            if (error.code() == "runtime.rebirth_in_progress" &&
                error.category() == ErrorCategory::Runtime &&
                error.scope() == avui::ErrorScope::Application &&
                error.context().value("operation", std::string()) ==
                    "request_shutdown") {
                saw_structured_error = true;
            } else {
                unexpected = "wrong error shape: " + error.code();
            }
        } catch (...) {
            unexpected = "non-error exception";
        }
    };

    avui::Runtime runtime(fixture.options);
    runtime_ptr = &runtime;
    {
        avui::TerminalSession terminal(runtime, fixture.terminal_options());
        ASSERT_EQ(runtime.application().state(), avui::AppState::RUNNING);
    }
    ASSERT_EQ(runtime.application().state(), avui::AppState::TERMINATED);

    avui::Application& reborn = runtime.ensure_live_application();
    EXPECT_TRUE(observer_ran);
    EXPECT_TRUE(saw_structured_error);
    EXPECT_EQ(unexpected, "");
    EXPECT_EQ(reborn.state(), avui::AppState::CREATED);
    EXPECT_EQ(runtime.rebirth_observer_failures(), 0u);

    // The refused request left no poison: the reborn lifecycle acquires,
    // takes a fresh shutdown request, and terminates orderly.
    avui::TerminalSession terminal(runtime, fixture.terminal_options());
    EXPECT_EQ(runtime.application().state(), avui::AppState::RUNNING);
    EXPECT_EQ(runtime.request_shutdown("clean stop after the window probe"),
              PostResult::Accepted);
    EXPECT_EQ(runtime.run_loop(), 0);
    EXPECT_EQ(runtime.application().state(), avui::AppState::TERMINATED);
    EXPECT_EQ(runtime.application().shutdown_reason(),
              "clean stop after the window probe");
}

TEST(EmbeddingRuntime, WorkerCompletionRunsOnWriterThread) {
    HeadlessFixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal(runtime, fixture.terminal_options());

    std::atomic<bool> completed{false};
    std::thread::id worker_thread;
    std::thread::id completion_thread;
    const avui::WorkerHandle handle = runtime.spawn_worker(
        [&] {
            worker_thread = std::this_thread::get_id();
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        },
        [&](const avui::WorkerOutcome& outcome) {
            completion_thread = std::this_thread::get_id();
            EXPECT_TRUE(outcome.ok);
            EXPECT_TRUE(outcome.error.empty());
            completed.store(true);
        });
    ASSERT_TRUE(handle.valid());

    pump_until(runtime, [&] { return completed.load(); });
    EXPECT_TRUE(completed.load());
    EXPECT_NE(worker_thread, std::this_thread::get_id());
    EXPECT_EQ(completion_thread, std::this_thread::get_id());
    pump_until(runtime, [&] { return handle.done(); });
    EXPECT_TRUE(handle.done());
}

TEST(EmbeddingRuntime, WorkerFailureIsContainedIntoTheOutcome) {
    HeadlessFixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal(runtime, fixture.terminal_options());

    std::atomic<bool> completed{false};
    avui::WorkerOutcome observed;
    (void)runtime.spawn_worker(
        [] { throw std::runtime_error("boom from the worker"); },
        [&](const avui::WorkerOutcome& outcome) {
            observed = outcome;
            completed.store(true);
        });

    pump_until(runtime, [&] { return completed.load(); });
    ASSERT_TRUE(completed.load());
    EXPECT_FALSE(observed.ok);
    EXPECT_NE(observed.error.find("boom"), std::string::npos);
    // The application survived the worker failure.
    EXPECT_EQ(runtime.application().state(), avui::AppState::RUNNING);
}

TEST(EmbeddingRuntime, CancelledWorkerNeverDeliversCompletion) {
    HeadlessFixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal(runtime, fixture.terminal_options());

    std::mutex gate_mutex;
    std::condition_variable gate_cv;
    bool gate_open = false;
    std::atomic<bool> task_ran{false};
    std::atomic<bool> completion_called{false};

    const avui::WorkerHandle handle = runtime.spawn_worker(
        [&] {
            std::unique_lock<std::mutex> lock(gate_mutex);
            gate_cv.wait(lock, [&] { return gate_open; });
            task_ran.store(true);
        },
        [&](const avui::WorkerOutcome&) { completion_called.store(true); });

    // Cancel while the task is still parked; the task itself is not
    // preempted, but its completion is never delivered.
    EXPECT_TRUE(handle.cancel());
    {
        std::lock_guard<std::mutex> lock(gate_mutex);
        gate_open = true;
    }
    gate_cv.notify_all();

    pump_until(runtime, [&] { return handle.done(); });
    EXPECT_TRUE(handle.done());
    pump_until(runtime, [&] { return task_ran.load(); });
    EXPECT_TRUE(task_ran.load());
    // Drain a handful of cycles: no completion may arrive.
    for (int i = 0; i < 20; ++i) {
        (void)runtime.run_loop_once();
    }
    EXPECT_FALSE(completion_called.load());
    EXPECT_FALSE(handle.cancel()); // already finished: cancel reports false
}

TEST(EmbeddingRuntime, WorkerSaturationIsStructuredAndRetrySafe) {
    avui::RuntimeOptions options;
    options.app_id = "test.embedding";
    options.worker_executor = std::make_shared<avui::ThreadExecutor>(1, 1);
    avui::Runtime runtime(std::move(options));

    std::mutex gate_mutex;
    std::condition_variable gate_cv;
    bool started = false;
    bool release = false;

    (void)runtime.spawn_worker([&] {
        {
            std::lock_guard<std::mutex> lock(gate_mutex);
            started = true;
        }
        gate_cv.notify_all();
        std::unique_lock<std::mutex> lock(gate_mutex);
        gate_cv.wait(lock, [&] { return release; });
    });
    {
        std::unique_lock<std::mutex> lock(gate_mutex);
        ASSERT_TRUE(gate_cv.wait_for(lock, std::chrono::seconds(5),
                                     [&] { return started; }));
    }
    // One running + one queued fills the bounded submission queue.
    (void)runtime.spawn_worker([] {});
    // AVUI-PLG-025. Repeat the refusal before inspecting the live state.
    for (int attempt = 0; attempt < 2; ++attempt) {
        try {
            (void)runtime.spawn_worker([] {});
            ADD_FAILURE() << "saturated worker queue must throw";
        } catch (const Error& error) {
            EXPECT_EQ(error.code(), "runtime.worker_saturated");
            EXPECT_EQ(error.category(), ErrorCategory::Runtime);
            EXPECT_TRUE(error.retry_safe());
        }
    }
    {
        std::lock_guard<std::mutex> lock(gate_mutex);
        release = true;
    }
    gate_cv.notify_all();
}

TEST(EmbeddingRuntime, LogSinkReceivesBoundedRecords) {
    std::vector<avui::observability::LogRecord> records;
    HeadlessFixture fixture;
    fixture.options.log_sink =
        [&](const avui::observability::LogRecord& record) {
            records.push_back(record);
        };
    avui::Runtime runtime(fixture.options);
    {
        avui::TerminalSession terminal(runtime, fixture.terminal_options());
        runtime.log(avui::observability::LogCategory::Lifecycle,
                    avui::observability::LogLevel::Info, "host-visible note");
    }
    ASSERT_GE(records.size(), 2u); // acquisition + the explicit emission
    const auto& note = records.back();
    EXPECT_EQ(note.message, "host-visible note");
    EXPECT_EQ(note.level, avui::observability::LogLevel::Info);
    EXPECT_EQ(runtime.log_sink_failures(), 0u);
}

TEST(EmbeddingRuntime, ThrowingLogSinkIsContainedAndCounted) {
    HeadlessFixture fixture;
    fixture.options.log_sink =
        [](const avui::observability::LogRecord&) -> void {
        throw std::runtime_error("host sink failure");
    };
    avui::Runtime runtime(fixture.options);
    // Acquisition logging must not fault acquisition through a hostile sink.
    avui::TerminalSession terminal(runtime, fixture.terminal_options());
    EXPECT_TRUE(terminal.acquired());
    EXPECT_GT(runtime.log_sink_failures(), 0u);
}

} // namespace
