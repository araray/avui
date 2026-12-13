// Shared completion service contracts (AVUI-WID-060) and the adversarial
// staleness/deadline corpus replay shared with the Python runtime.
#include <gtest/gtest.h>

#include <cstdint>
#include <fstream>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/input/completion.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/text/sanitize.hpp>

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "."
#endif

namespace avui::input::test {
namespace {

using input::kDefaultCompletionBudgetMs;
using input::kDefaultCompletionLimit;
using input::kMaxCompletionBudgetMs;
using input::kMaxCompletionDetailBytes;
using input::kMaxCompletionLimit;
using input::kMaxCompletionQueryBytes;
using input::kMaxCompletionRequestId;
using input::kMaxCompletionResultCandidates;
using input::kMaxCompletionTextBytes;

std::string repeated(char value, std::size_t count) {
    return std::string(count, value);
}

// --- byte-bounded candidates and budgeted requests --------------------------

TEST(InputCompletion, CandidateBoundsRejectOverBoundInputs) {
    EXPECT_THROW(CompletionCandidate(repeated('x', kMaxCompletionTextBytes + 1)),
                 std::invalid_argument);
    EXPECT_THROW(
        CompletionCandidate("ok", repeated('d', kMaxCompletionDetailBytes + 1)),
        std::invalid_argument);
    EXPECT_EQ(CompletionCandidate("hello", "detail").text, "hello");
}

TEST(InputCompletion, RequestBoundsRejectOutOfRangeValues) {
    EXPECT_THROW(CompletionRequest(0, "query"), std::invalid_argument);
    EXPECT_NO_THROW(CompletionRequest(kMaxCompletionRequestId, "q"));
    EXPECT_THROW(
        CompletionRequest(1, repeated('q', kMaxCompletionQueryBytes + 1)),
        std::invalid_argument);
    EXPECT_THROW(CompletionRequest(1, "q", 0), std::invalid_argument);
    EXPECT_THROW(CompletionRequest(1, "q", kMaxCompletionBudgetMs + 1),
                 std::invalid_argument);
    EXPECT_THROW(CompletionRequest(1, "q", 200, 0), std::invalid_argument);
    EXPECT_THROW(CompletionRequest(1, "q", 200, kMaxCompletionLimit + 1),
                 std::invalid_argument);
    const CompletionRequest bounded(7, "q");
    EXPECT_EQ(bounded.budget_ms, kDefaultCompletionBudgetMs);
    EXPECT_EQ(bounded.limit, kDefaultCompletionLimit);
}

TEST(InputCompletion, ResultStatusIsExclusiveAndBounded) {
    const CompletionResult good = CompletionResult::success(
        {CompletionCandidate("a"), CompletionCandidate("b")});
    EXPECT_TRUE(good.ok);
    EXPECT_EQ(good.candidates.size(), 2u);
    EXPECT_TRUE(good.error.empty());
    EXPECT_THROW(CompletionResult::failure(""), std::invalid_argument);
    std::vector<CompletionCandidate> too_many(
        kMaxCompletionResultCandidates + 1, CompletionCandidate("a"));
    EXPECT_THROW(CompletionResult::success(std::move(too_many)),
                 std::invalid_argument);
    const CompletionResult failed = CompletionResult::failure("boom");
    EXPECT_FALSE(failed.ok);
    EXPECT_TRUE(failed.candidates.empty());
    EXPECT_EQ(failed.error, "boom");
}

TEST(InputCompletion, RegistryRejectsDuplicatesAndUntypedNames) {
    CompletionRegistry registry;
    const auto hang = [](const CompletionRequest&,
                         CompletionRegistry::Sink) -> CompletionRegistry::Cancel {
        return {};
    };
    std::string error;
    EXPECT_TRUE(registry.add({"provider.a", "p1", hang}));
    EXPECT_FALSE(registry.add({"provider.a", "p1", hang}, &error));
    EXPECT_NE(error.find("duplicate"), std::string::npos);
    EXPECT_FALSE(registry.add({"bad name", "p1", hang}, &error));
    EXPECT_NE(error.find("stable name"), std::string::npos);
    EXPECT_FALSE(registry.add({"provider.b", "", hang}, &error));
    EXPECT_NE(error.find("provider ID"), std::string::npos);
    EXPECT_FALSE(registry.add({"provider.c", repeated('p', 257), hang},
                             &error));
    EXPECT_NE(error.find("provider ID"), std::string::npos);
    EXPECT_TRUE(registry.add({"provider.z", "p2", hang}));
    const std::vector<std::string> names = registry.names();
    EXPECT_EQ(names, (std::vector<std::string>{"provider.a", "provider.z"}));
    EXPECT_TRUE(registry.remove("provider.z"));
    EXPECT_NE(registry.lookup("provider.a"), nullptr);
    EXPECT_EQ(registry.lookup("missing"), nullptr);
}

// --- session machine -------------------------------------------------------

// Adapter that captures (request, sink) for later scripted delivery.
struct Capture {
    std::vector<std::pair<CompletionRequest, CompletionRegistry::Sink>> calls;

    CompletionRegistry::Cancel operator()(const CompletionRequest& request,
                                         CompletionRegistry::Sink sink) {
        calls.emplace_back(request, std::move(sink));
        return {};
    }
};

CompletionRegistry registry_with(const std::string& name,
                               const std::string& provider_id,
                               Capture& capture) {
    CompletionRegistry registry;
    registry.add({name, provider_id,
                   [&capture](const CompletionRequest& request,
                              CompletionRegistry::Sink sink) {
                       return capture(request, std::move(sink));
                   }});
    return registry;
}

struct SessionHarness {
    VirtualClock clock;
    Queue queue;
    Scheduler scheduler{clock, queue};
    CompletionService service;
    std::vector<CompletionOutcome> outcomes;
    CompletionSession session;

    SessionHarness(CompletionRegistry registry)
        : service(std::move(registry)),
          session(service.create_session(
              "test-consumer", scheduler, queue, nullptr,
              [this](const CompletionOutcome& outcome) {
                  outcomes.push_back(outcome);
              })) {}
};

std::vector<std::string> candidate_texts(const std::vector<CompletionCandidate>&
                                            candidates) {
    std::vector<std::string> texts;
    for (const CompletionCandidate& candidate : candidates) {
        texts.push_back(candidate.text);
    }
    return texts;
}

TEST(InputCompletion, SessionIsAtMostOneInFlightAndSupersedes) {
    Capture capture;
    std::vector<std::string> cancelled;
    CompletionRegistry registry;
    registry.add({"corpus.cancel", "c.provider",
                   [&](const CompletionRequest& request,
                       CompletionRegistry::Sink sink) -> CompletionRegistry::Cancel {
                       capture(request, std::move(sink));
                       return [&cancelled, id = request.request_id]() {
                           cancelled.push_back("cancel:" +
                                               std::to_string(id));
                       };
                   }});
    SessionHarness harness(std::move(registry));
    CompletionSession& session = harness.session;

    EXPECT_TRUE(session.request("first", "corpus.cancel"));
    ASSERT_TRUE(session.pending_request_id().has_value());
    EXPECT_EQ(*session.pending_request_id(), 1u);
    EXPECT_TRUE(session.request("second", "corpus.cancel"));
    ASSERT_TRUE(session.pending_request_id().has_value());
    EXPECT_EQ(*session.pending_request_id(), 2u);
    // The superseded request's cancellation ran before the new one issued.
    EXPECT_EQ(cancelled, (std::vector<std::string>{"cancel:1"}));
    EXPECT_TRUE(session.request("third", "corpus.cancel"));
    EXPECT_EQ(*session.pending_request_id(), 3u);
    EXPECT_EQ(cancelled, (std::vector<std::string>{"cancel:1", "cancel:2"}));
    session.cancel();
    EXPECT_FALSE(session.pending_request_id().has_value());
    EXPECT_EQ(cancelled, (std::vector<std::string>{"cancel:1", "cancel:2",
                                                   "cancel:3"}));
}

TEST(InputCompletion, UnknownAdapterIsNotARequest) {
    SessionHarness harness{CompletionRegistry()};
    EXPECT_FALSE(harness.session.request("q", "missing"));
    EXPECT_FALSE(harness.session.pending_request_id().has_value());
    EXPECT_TRUE(harness.outcomes.empty());
}

TEST(InputCompletion, DeliverReportsStaleDropOrdering) {
    Capture capture;
    SessionHarness harness(
        registry_with("corpus.capture", "cap.provider", capture));
    CompletionSession& session = harness.session;
    EXPECT_TRUE(session.request("a", "corpus.capture"));
    EXPECT_TRUE(session.request("b", "corpus.capture"));
    EXPECT_FALSE(session.deliver(
        1, CompletionResult::success({CompletionCandidate("late")})));
    EXPECT_TRUE(harness.outcomes.empty());
    EXPECT_TRUE(session.deliver(
        2, CompletionResult::success({CompletionCandidate("fresh")})));
    ASSERT_EQ(harness.outcomes.size(), 1u);
    EXPECT_EQ(harness.outcomes[0].request_id, 2u);
    EXPECT_EQ(candidate_texts(harness.outcomes[0].candidates),
             (std::vector<std::string>{"fresh"}));
    harness.queue.drain();
    EXPECT_EQ(harness.outcomes.size(), 1u);
}

TEST(InputCompletion, DeadlineExpiryYieldsStructuredDeadlineFailure) {
    CompletionRegistry registry;
    registry.add({"corpus.hang", "corpus.hang.provider",
                   [](const CompletionRequest&,
                      CompletionRegistry::Sink) -> CompletionRegistry::Cancel {
                       return {};
                   }});
    SessionHarness harness(std::move(registry));
    CompletionSession& session = harness.session;
    EXPECT_TRUE(session.request("prompt", "corpus.hang", 50));
    ASSERT_TRUE(session.pending_request_id().has_value());
    EXPECT_EQ(*session.pending_request_id(), 1u);
    harness.clock.advance_ms(60);
    harness.scheduler.run_due();
    harness.queue.drain();
    EXPECT_FALSE(session.pending_request_id().has_value());
    ASSERT_EQ(harness.outcomes.size(), 1u);
    const CompletionOutcome& outcome = harness.outcomes[0];
    EXPECT_FALSE(outcome.ok);
    EXPECT_TRUE(outcome.candidates.empty());
    ASSERT_TRUE(outcome.failure.has_value());
    EXPECT_EQ(outcome.failure->code(), "completion-deadline");
    EXPECT_EQ(outcome.failure->context().at("provider_id"),
              "corpus.hang.provider");
    EXPECT_EQ(outcome.failure->context().at("budget_ms"), 50);
    EXPECT_EQ(outcome.failure->context().at("request_id"), 1u);
    EXPECT_EQ(outcome.failure->to_error_record().at("code"),
              "completion-deadline");
}

TEST(InputCompletion, ProviderExceptionYieldsProviderAttributedFailure) {
    CompletionRegistry registry;
    registry.add({"corpus.raise", "corpus.raise.provider",
                   [](const CompletionRequest&,
                      CompletionRegistry::Sink) -> CompletionRegistry::Cancel {
                       throw std::runtime_error("corpus provider exploded");
                   }});
    SessionHarness harness(std::move(registry));
    EXPECT_FALSE(harness.session.request("prompt", "corpus.raise"));
    EXPECT_FALSE(harness.session.pending_request_id().has_value());
    ASSERT_EQ(harness.outcomes.size(), 1u);
    const CompletionOutcome& outcome = harness.outcomes[0];
    EXPECT_FALSE(outcome.ok);
    ASSERT_TRUE(outcome.failure.has_value());
    EXPECT_EQ(outcome.failure->code(), "completion-provider-failed");
    EXPECT_EQ(outcome.failure->context().at("provider_id"),
              "corpus.raise.provider");
}

TEST(InputCompletion, SanitizeControlCharactersDropsToEmpty) {
    // Ground truth for the over-bound corpus case: control-only text
    // sanitizes to nothing under the DROP policy.
    text::SanitizeOptions options;
    options.control = text::ControlPolicy::Drop;
    EXPECT_EQ(text::sanitize("\x07\x08\x0b", options), "");
}

TEST(InputCompletion, OverBoundCandidatesAreRejectedNotTruncated) {
    Capture capture;
    SessionHarness harness(
        registry_with("corpus.capture", "cap.provider", capture));
    CompletionSession& session = harness.session;
    EXPECT_TRUE(session.request("prompt", "corpus.capture"));
    CompletionCandidate hostile("\x07\x08\x0b");
    EXPECT_TRUE(session.deliver(1,
                               CompletionResult::success(
                                   {CompletionCandidate("kept"), hostile,
                                    CompletionCandidate("also kept")})));
    EXPECT_EQ(session.rejected_candidates(), 1u);
    ASSERT_EQ(harness.outcomes.size(), 1u);
    EXPECT_EQ(candidate_texts(harness.outcomes[0].candidates),
             (std::vector<std::string>{"kept", "also kept"}));
    // The over-bound candidate itself still carries its full stored bytes.
    EXPECT_EQ(hostile.text, "\x07\x08\x0b");
}

TEST(InputCompletion, BudgetLimitEnforcedOnDelivery) {
    Capture capture;
    SessionHarness harness(
        registry_with("corpus.capture", "cap.provider", capture));
    CompletionSession& session = harness.session;
    EXPECT_TRUE(session.request("prompt", "corpus.capture", std::nullopt, 3));
    EXPECT_TRUE(session.deliver(1, CompletionResult::success(
                                         {CompletionCandidate("one"),
                                          CompletionCandidate("two"),
                                          CompletionCandidate("three"),
                                          CompletionCandidate("four")})));
    EXPECT_EQ(candidate_texts(harness.outcomes[0].candidates),
             (std::vector<std::string>{"one", "two", "three"}));
}

TEST(InputCompletion, ClosedAdmissionCountsDroppedResults) {
    Capture capture;
    SessionHarness harness(
        registry_with("corpus.capture", "cap.provider", capture));
    CompletionSession& session = harness.session;
    EXPECT_TRUE(session.request("prompt", "corpus.capture"));
    CompletionRegistry::Sink sink = capture.calls.back().second;
    harness.queue.set_shutdown_admission(true);
    sink(CompletionResult::success({CompletionCandidate("unseen")}));
    EXPECT_EQ(session.dropped_results(), 1u);
    EXPECT_TRUE(harness.outcomes.empty());
    ASSERT_TRUE(session.pending_request_id().has_value());
    EXPECT_EQ(*session.pending_request_id(), 1u);
    harness.queue.set_shutdown_admission(false);
    session.cancel();
}

TEST(InputCompletion, SinkPostsCoalesceToLatestResult) {
    Capture capture;
    SessionHarness harness(
        registry_with("corpus.capture", "cap.provider", capture));
    CompletionSession& session = harness.session;
    EXPECT_TRUE(session.request("prompt", "corpus.capture"));
    CompletionRegistry::Sink sink = capture.calls.back().second;
    sink(CompletionResult::success({CompletionCandidate("early")}));
    sink(CompletionResult::success({CompletionCandidate("latest")}));
    harness.queue.drain();
    ASSERT_EQ(harness.outcomes.size(), 1u);
    EXPECT_EQ(candidate_texts(harness.outcomes[0].candidates),
             (std::vector<std::string>{"latest"}));
}

TEST(InputCompletion, CloseRejectsFurtherRequests) {
    Capture capture;
    SessionHarness harness(
        registry_with("corpus.capture", "cap.provider", capture));
    harness.session.close();
    EXPECT_TRUE(harness.session.closed());
    EXPECT_FALSE(harness.session.request("late", "corpus.capture"));
}

TEST(InputCompletion, ServiceSessionRequiresBoundedOwner) {
    CompletionService service;
    VirtualClock clock;
    Queue queue;
    Scheduler scheduler{clock, queue};
    EXPECT_THROW(service.create_session("", scheduler, queue),
                 std::invalid_argument);
    EXPECT_THROW(service.create_session(repeated('o', 257), scheduler, queue),
                 std::invalid_argument);
}

// --- adversarial corpus replay (shared with the Python runtime) -------------

nlohmann::json load_corpus() {
    const std::string path = std::string(AVUI_SOURCE_DIR) +
                             "/tests/input/completion_staleness_corpus.json";
    std::ifstream stream(path);
    EXPECT_TRUE(stream.good()) << path;
    return nlohmann::json::parse(stream);
}

class CorpusDriver {
  public:
    explicit CorpusDriver()
        : service_(make_registry(capture_)),
          session_(service_.create_session(
              "corpus-driver", scheduler_, queue_, nullptr,
              [this](const CompletionOutcome& outcome) {
                  outcomes_.push_back(outcome);
              })) {}

    void run_step(const nlohmann::json& step) {
        const std::string op = step.at("op").get<std::string>();
        if (op == "request") {
            const std::optional<std::int64_t> budget =
                step.contains("budget_ms")
                    ? std::optional<std::int64_t>(
                          step.at("budget_ms").get<std::int64_t>())
                    : std::nullopt;
            const std::optional<std::size_t> limit =
                step.contains("limit")
                    ? std::optional<std::size_t>(
                          step.at("limit").get<std::size_t>())
                    : std::nullopt;
            const bool issued = session_.request(
                step.at("query").get<std::string>(),
                step.at("adapter").get<std::string>(), budget, limit);
            EXPECT_EQ(issued, step.value("issued", true)) << step.dump();
        } else if (op == "sink") {
            CompletionRegistry::Sink selected = nullptr;
            for (auto it = capture_.calls.rbegin();
                 it != capture_.calls.rend(); ++it) {
                if (it->first.request_id ==
                    step.at("request_id").get<std::uint64_t>()) {
                    selected = it->second;
                    break;
                }
            }
            ASSERT_NE(selected, nullptr) << step.dump();
            selected(make_result(step));
        } else if (op == "deliver") {
            deliver_accepted_ = session_.deliver(
                step.at("request_id").get<std::uint64_t>(),
                make_result(step));
        } else if (op == "advance") {
            clock_.advance_ms(step.at("ms").get<std::int64_t>());
            scheduler_.run_due();
            queue_.drain();
        } else if (op == "cancel") {
            session_.cancel();
        } else if (op == "close_admission") {
            queue_.set_shutdown_admission(step.at("engaged").get<bool>());
        } else if (op == "expect") {
            check(step);
        } else {
            FAIL() << "unknown corpus op '" << op << "'";
        }
    }

  private:
    static CompletionResult make_result(const nlohmann::json& step) {
        if (step.at("ok").get<bool>()) {
            std::vector<CompletionCandidate> candidates;
            for (const auto& item :
                 step.value("candidates", nlohmann::json::array())) {
                candidates.emplace_back(item.at("text").get<std::string>());
            }
            return CompletionResult::success(std::move(candidates));
        }
        return CompletionResult::failure(step.at("error").get<std::string>());
    }

    static CompletionRegistry make_registry(Capture& capture) {
        CompletionRegistry registry;
        registry.add({"corpus.hang", "corpus.hang.provider",
                       [](const CompletionRequest&,
                          CompletionRegistry::Sink)
                           -> CompletionRegistry::Cancel { return {}; }});
        registry.add({"corpus.raise", "corpus.raise.provider",
                       [](const CompletionRequest&,
                          CompletionRegistry::Sink)
                           -> CompletionRegistry::Cancel {
                           throw std::runtime_error(
                               "corpus provider exploded");
                       }});
        registry.add({"corpus.capture", "corpus.capture.provider",
                       [&capture](const CompletionRequest& request,
                                  CompletionRegistry::Sink sink) {
                           return capture(request, std::move(sink));
                       }});
        return registry;
    }

    void check(const nlohmann::json& expect) {
        const std::string trace = expect.dump();
        if (expect.contains("deliver_accepted")) {
            ASSERT_TRUE(deliver_accepted_.has_value()) << trace;
            EXPECT_EQ(*deliver_accepted_,
                      expect.at("deliver_accepted").get<bool>())
                << trace;
        }
        if (expect.contains("pending_request_id")) {
            if (expect.at("pending_request_id").is_null()) {
                EXPECT_FALSE(session_.pending_request_id().has_value())
                    << trace;
            } else {
                ASSERT_TRUE(session_.pending_request_id().has_value()) << trace;
                EXPECT_EQ(*session_.pending_request_id(),
                          expect.at("pending_request_id")
                              .get<std::uint64_t>())
                    << trace;
            }
        }
        if (expect.contains("outcomes")) {
            EXPECT_EQ(outcomes_.size(),
                      expect.at("outcomes").get<std::size_t>())
                << trace;
        }
        if (expect.contains("dropped_results")) {
            EXPECT_EQ(session_.dropped_results(),
                      expect.at("dropped_results").get<std::uint64_t>())
                << trace;
        }
        if (expect.contains("rejected_candidates")) {
            EXPECT_EQ(session_.rejected_candidates(),
                      expect.at("rejected_candidates").get<std::uint64_t>())
                << trace;
        }
        if (expect.contains("last_ok")) {
            ASSERT_FALSE(outcomes_.empty()) << trace;
            const CompletionOutcome& last = outcomes_.back();
            EXPECT_EQ(last.ok, expect.at("last_ok").get<bool>()) << trace;
            if (expect.contains("last_code")) {
                ASSERT_TRUE(last.failure.has_value()) << trace;
                EXPECT_EQ(last.failure->code(),
                          expect.at("last_code").get<std::string>())
                    << trace;
            }
            if (expect.contains("last_context")) {
                ASSERT_TRUE(last.failure.has_value()) << trace;
                for (auto member = expect.at("last_context").begin();
                     member != expect.at("last_context").end(); ++member) {
                    EXPECT_EQ(last.failure->context().at(member.key()),
                              member.value())
                        << trace;
                }
            }
            if (expect.contains("last_request_id")) {
                EXPECT_EQ(last.request_id,
                          expect.at("last_request_id").get<std::uint64_t>())
                    << trace;
            }
            if (expect.contains("last_candidates")) {
                std::vector<std::string> texts;
                for (const auto& item : expect.at("last_candidates")) {
                    texts.push_back(item.at("text").get<std::string>());
                }
                EXPECT_EQ(candidate_texts(last.candidates), texts) << trace;
            }
            if (expect.contains("last_candidate_count")) {
                EXPECT_EQ(last.candidates.size(),
                          expect.at("last_candidate_count")
                              .get<std::size_t>())
                    << trace;
            }
        }
    }

    Capture capture_;
    VirtualClock clock_;
    Queue queue_;
    Scheduler scheduler_{clock_, queue_};
    CompletionService service_;
    std::vector<CompletionOutcome> outcomes_;
    CompletionSession session_;
    std::optional<bool> deliver_accepted_;
};

TEST(InputCompletion, AdversarialStalenessDeadlineCorpusReplays) {
    const nlohmann::json corpus = load_corpus();
    ASSERT_EQ(corpus.at("schema").get<std::string>(),
              "avui.completion-staleness/v1");
    const nlohmann::json& cases = corpus.at("cases");
    ASSERT_FALSE(cases.empty());
    for (const nlohmann::json& entry : cases) {
        SCOPED_TRACE(entry.at("id").get<std::string>());
        CorpusDriver driver;
        for (const nlohmann::json& step : entry.at("steps")) {
            driver.run_step(step);
        }
        // Every case ends with a final expect that already asserted state.
    }
}

} // namespace
} // namespace avui::input::test
