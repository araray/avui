// AVUI-CMD-007 print-above seam: wrong-context emissions are no-ops with
// zero terminal writes and exactly one structured `avui.error/v1` failure,
// the closed per-line and queue bounds report over-budget and overflow
// losses, the UI writer drains accepted lines live, foreign threads queue
// until the resume drain (which runs before the terminal is reacquired),
// and the shared suspend/resume golden transcripts restore exactly (spec
// file 14 V4/V6).
//
// The failure corpus at tests/errors/avui_print_above_failures_v1.json is
// consumed byte-identically by python/tests/test_runtime_print_above.py
// (AVUI-TEST-035 cross-runtime parity posture).
#include <gtest/gtest.h>

#include <atomic>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/core/error.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/print_above.hpp>
#include <avui/runtime/session.hpp>

namespace {

using avui::runtime::kMaxPrintAboveLineBytes;
using avui::runtime::kMaxPrintAboveQueue;
using avui::runtime::print_above_t;

class TextRoot final : public avui::render::Paintable {
public:
    avui::Size measure(avui::Size available) override { return available; }
    void arrange(avui::Rect final_rect) override { rect_ = final_rect; }
    void paint(avui::Painter& painter) const override {
        painter.write_text(rect_.origin, text, avui::Style{});
    }

    std::string text = "ready";

private:
    avui::Rect rect_;
};

struct Fixture {
    avui::VirtualClock clock;
    avui::Application app{"runtime", clock};
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{avui::Size{20, 5}, "test", 32}};
    avui::render::FramePipeline pipeline{backend, clock};
    TextRoot root;

    Fixture() { pipeline.mount_ref("root", &root); }
};

nlohmann::json print_above_corpus() {
    std::ifstream input(std::string(AVUI_ERROR_DATA_DIR)
                        + "/avui_print_above_failures_v1.json");
    if (!input) {
        throw std::runtime_error("missing print-above failure corpus");
    }
    return nlohmann::json::parse(input);
}

nlohmann::json corpus_record(const std::string& name) {
    const nlohmann::json corpus = print_above_corpus();
    for (const auto& entry : corpus["failures"]) {
        if (entry["name"] == name) {
            return entry["record"];
        }
    }
    throw std::runtime_error("missing print-above corpus entry " + name);
}

// One canonical JSON object per line — emitted lines in sink order, then the
// restored frame — matching the Python realization's json.dumps(...,
// sort_keys=True, separators=(",", ":")) transcript byte for byte.
std::string suspend_resume_transcript(
    const std::vector<std::string>& written_lines,
    const std::string& plain_text) {
    std::string actual;
    for (const std::string& line : written_lines) {
        actual += nlohmann::json{{"line", line}, {"record", "print_above"}}
                      .dump();
        actual += '\n';
    }
    actual += nlohmann::json{{"plain_text", plain_text},
                            {"height", 6},
                            {"record", "restored_frame"},
                            {"width", 24}}
                  .dump();
    actual += '\n';
    return actual;
}

void expect_suspend_resume_golden(const std::string& name,
                                 const std::string& actual) {
    const std::string path =
        std::string(AVUI_SUSPEND_RESUME_GOLDEN_DIR) + "/" + name + ".jsonl";
    const char* update = std::getenv("AVUI_UPDATE_GOLDEN");
    if (update != nullptr && std::string(update) == "1") {
        std::ofstream out(path, std::ios::binary | std::ios::trunc);
        ASSERT_TRUE(out.good()) << "cannot write golden file " << path;
        out << actual;
        return;
    }
    std::ifstream in(path, std::ios::binary);
    ASSERT_TRUE(in.good())
        << "missing golden file " << path
        << " (regenerate with AVUI_UPDATE_GOLDEN=1)";
    std::ostringstream expected;
    expected << in.rdbuf();
    EXPECT_EQ(actual, expected.str())
        << "suspend/resume transcript diverged from " << path
        << " (regenerate with AVUI_UPDATE_GOLDEN=1)";
}

std::string utf8_two_byte_line(std::size_t code_points) {
    std::string line;
    line.reserve(2 * code_points);
    for (std::size_t i = 0; i < code_points; ++i) {
        line += "\xC3\xA9"; // "é"
    }
    return line;
}

TEST(PrintAboveLane, AppliesClosedLineByteBound) {
    std::vector<std::string> written;
    std::vector<avui::Error> failures;
    print_above_t lane(
        [&written](std::string_view line) { written.emplace_back(line); },
        [&failures](const avui::Error& failure) {
            failures.push_back(failure);
        });

    // Exactly at the closed bound is accepted.
    const std::string at_bound(kMaxPrintAboveLineBytes, 'x');
    EXPECT_TRUE(lane.emit(at_bound));
    EXPECT_EQ(lane.queued(), 1u);
    EXPECT_TRUE(failures.empty());

    // One byte over is rejected with exactly one structured failure.
    const std::string one_over(kMaxPrintAboveLineBytes + 1, 'y');
    EXPECT_FALSE(lane.emit(one_over));
    EXPECT_EQ(lane.queued(), 1u);
    ASSERT_EQ(failures.size(), 1u);
    EXPECT_EQ(failures[0].code(), "runtime.print_above.over_budget");
    const nlohmann::json over_record = failures[0].to_error_record();
    avui::Error::validate_error_record(over_record);
    EXPECT_EQ(over_record, corpus_record("over_budget"));

    // UTF-8 lines are bounded by encoded bytes, not code points.
    const std::string two_byte_at_bound = utf8_two_byte_line(32768);
    EXPECT_EQ(two_byte_at_bound.size(), kMaxPrintAboveLineBytes);
    EXPECT_TRUE(lane.emit(two_byte_at_bound));
    const std::string two_bytes_over = utf8_two_byte_line(32769);
    EXPECT_EQ(two_bytes_over.size(), kMaxPrintAboveLineBytes + 2);
    EXPECT_FALSE(lane.emit(two_bytes_over));
    ASSERT_EQ(failures.size(), 2u);
    EXPECT_EQ(failures[1].code(), "runtime.print_above.over_budget");
    avui::Error::validate_error_record(failures[1].to_error_record());

    EXPECT_EQ(lane.emitted(), 2u);
    EXPECT_EQ(lane.overflow_dropped(), 0u);
    EXPECT_EQ(lane.reported_failures(), 2u);
    lane.drain_on_resume();
    ASSERT_EQ(written.size(), 2u);
    EXPECT_EQ(written[0], at_bound);
    EXPECT_EQ(written[1], two_byte_at_bound);
    EXPECT_EQ(lane.drained(), 2u);
    EXPECT_EQ(lane.sink_failures(), 0u);
}

TEST(PrintAboveLane, FullQueueDropsOldestWithStructuredReport) {
    std::vector<std::string> written;
    std::vector<avui::Error> failures;
    print_above_t lane(
        [&written](std::string_view line) { written.emplace_back(line); },
        [&failures](const avui::Error& failure) {
            failures.push_back(failure);
        });

    for (std::size_t i = 0; i <= kMaxPrintAboveQueue; ++i) {
        EXPECT_TRUE(lane.emit("line " + std::to_string(i)));
    }
    EXPECT_EQ(lane.queued(), kMaxPrintAboveQueue);
    EXPECT_EQ(lane.overflow_dropped(), 1u);
    ASSERT_EQ(failures.size(), 1u);
    EXPECT_EQ(failures[0].code(), "runtime.print_above.queue_overflow");
    const nlohmann::json record = failures[0].to_error_record();
    avui::Error::validate_error_record(record);
    EXPECT_EQ(record, corpus_record("queue_overflow"));

    lane.drain_on_resume();
    ASSERT_EQ(written.size(), kMaxPrintAboveQueue);
    EXPECT_EQ(written.front(), "line 1"); // the oldest line was dropped
    EXPECT_EQ(written.back(), "line 1024");
    EXPECT_EQ(lane.emitted(), kMaxPrintAboveQueue + 1);
    EXPECT_EQ(lane.drained(), kMaxPrintAboveQueue);
    EXPECT_EQ(lane.sink_failures(), 0u);
}

TEST(RuntimePrintAbove, WrongContextOutsideSuspensionWritesNothingAndFailsOnce) {
    Fixture fixture;
    std::vector<std::string> written;
    std::vector<avui::Error> failures;
    avui::RuntimeSessionConfig config;
    config.print_above_write_sink =
        [&written](std::string_view line) { written.emplace_back(line); };
    config.print_above_failure_sink = [&failures](const avui::Error& failure) {
        failures.push_back(failure);
    };
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline,
                                 config};
    session.start();

    EXPECT_FALSE(session.suspension_in_progress());
    EXPECT_FALSE(session.print_above("orphan one"));
    EXPECT_FALSE(session.print_above("orphan two"));
    EXPECT_TRUE(written.empty());
    ASSERT_EQ(failures.size(), 2u);
    EXPECT_EQ(failures[0].code(), "runtime.print_above.wrong_context");
    const nlohmann::json record = failures[0].to_error_record();
    avui::Error::validate_error_record(record);
    EXPECT_EQ(record, corpus_record("wrong_context"));

    // The no-op left nothing queued: a full suspension cycle drains zero
    // lines and still performs zero terminal writes.
    session.suspend_for([] {});
    EXPECT_TRUE(written.empty());

    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

TEST(RuntimePrintAbove, OverBudgetLineInsideSuspensionFailsStructured) {
    Fixture fixture;
    std::vector<std::string> written;
    std::vector<avui::Error> failures;
    avui::RuntimeSessionConfig config;
    config.print_above_write_sink =
        [&written](std::string_view line) { written.emplace_back(line); };
    config.print_above_failure_sink = [&failures](const avui::Error& failure) {
        failures.push_back(failure);
    };
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline,
                                 config};
    session.start();

    session.suspend_for([&] {
        const std::string one_over(kMaxPrintAboveLineBytes + 1, 'y');
        EXPECT_FALSE(session.print_above(one_over));
        EXPECT_TRUE(written.empty());
    });
    ASSERT_EQ(failures.size(), 1u);
    const nlohmann::json record = failures[0].to_error_record();
    avui::Error::validate_error_record(record);
    EXPECT_EQ(record, corpus_record("over_budget"));
    EXPECT_TRUE(written.empty()); // the resume drain had nothing to write

    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

TEST(RuntimePrintAbove, WriterLinesDrainLiveDuringSuspension) {
    Fixture fixture;
    std::vector<std::string> written;
    std::vector<avui::Error> failures;
    avui::RuntimeSessionConfig config;
    config.print_above_write_sink =
        [&written](std::string_view line) { written.emplace_back(line); };
    config.print_above_failure_sink = [&failures](const avui::Error& failure) {
        failures.push_back(failure);
    };
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline,
                                 config};
    session.start();

    session.suspend_for([&] {
        EXPECT_TRUE(session.print_above("live one"));
        EXPECT_TRUE(session.print_above("live two"));
        // The writer thread's lines reach the sink immediately, without
        // waiting for the resume drain.
        EXPECT_EQ(written,
                  (std::vector<std::string>{"live one", "live two"}));
        fixture.backend.resize(avui::Size{24, 6});
        fixture.root.text = "resumed";
    });
    EXPECT_EQ(fixture.backend.plain_text(), "resumed\n\n\n\n\n");
    EXPECT_TRUE(failures.empty());
    expect_suspend_resume_golden(
        "print_above_writer",
        suspend_resume_transcript(written, fixture.backend.plain_text()));

    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

TEST(RuntimePrintAbove, ForeignThreadLinesQueueUntilResumeDrain) {
    Fixture fixture;
    std::vector<std::string> written;
    std::vector<avui::Error> failures;
    avui::RuntimeSessionConfig config;
    config.print_above_write_sink =
        [&written](std::string_view line) { written.emplace_back(line); };
    config.print_above_failure_sink = [&failures](const avui::Error& failure) {
        failures.push_back(failure);
    };
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline,
                                 config};
    std::vector<std::string> order;
    session.set_suspension_hooks(avui::RuntimeSuspensionHooks{
        [&] { order.push_back("pause"); },
        [&](const avui::backend::CapabilityProfile&) {
            // The resume drain already ran: every queued line has been
            // written before the terminal is reacquired.
            order.push_back("reacquired:" + std::to_string(written.size()));
        },
        [&] { order.push_back("resume"); },
    });
    session.start();

    session.suspend_for([&] {
        std::atomic<int> accepted{0};
        std::thread worker([&session, &accepted] {
            accepted += session.print_above("queued one") ? 1 : 0;
            accepted += session.print_above("queued two") ? 1 : 0;
            accepted += session.print_above("queued three") ? 1 : 0;
        });
        worker.join();
        EXPECT_EQ(accepted.load(), 3);
        // Foreign-thread lines stay queued: no terminal writes yet.
        EXPECT_TRUE(written.empty());
        fixture.backend.resize(avui::Size{24, 6});
        fixture.root.text = "resumed";
    });

    EXPECT_EQ(order, (std::vector<std::string>{"pause", "reacquired:3",
                                               "resume"}));
    EXPECT_EQ(written,
              (std::vector<std::string>{"queued one", "queued two",
                                        "queued three"}));
    EXPECT_TRUE(failures.empty());
    EXPECT_EQ(fixture.backend.plain_text(), "resumed\n\n\n\n\n");
    expect_suspend_resume_golden(
        "print_above_queued_resume",
        suspend_resume_transcript(written, fixture.backend.plain_text()));

    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

} // namespace
