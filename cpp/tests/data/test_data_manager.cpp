// Provider manager tests — AVUI-DAT-001/003/004: fan-out from a single
// acquisition, address assignment, envelope normalization, lane-2
// coalescing, and stop/restart semantics.
#include <gtest/gtest.h>

#include <limits>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/core/address.hpp>
#include <avui/data/buffers.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/providers.hpp>
#include <avui/runtime/application.hpp>

namespace avui::data::test {
namespace {

class ManualPush final : public Provider {
  public:
    explicit ManualPush(ProviderConfig config)
        : Provider(std::move(config)) {
        mutable_config().mode = ProviderMode::Push;
    }
    void emit(PollResult result) { deliver(std::move(result)); }
};

class FlowPush final : public Provider {
  public:
    explicit FlowPush(ProviderConfig config) : Provider(std::move(config)) {
        mutable_config().mode = ProviderMode::Push;
    }
    void emit(PollResult result) { deliver(std::move(result)); }
    bool supports_flow_control() const override { return true; }
    void exhaust_sequence() {
        inject_sequence_gap(std::numeric_limits<std::uint64_t>::max());
    }
};

class StopProbe final : public Provider {
  public:
    StopProbe(ProviderConfig config, std::vector<std::string>& stopped,
              bool fail)
        : Provider(std::move(config)), stopped_(&stopped), fail_(fail) {
        mutable_config().mode = ProviderMode::Push;
    }

  protected:
    void on_stop() override {
        stopped_->push_back(id());
        if (fail_) {
            throw std::runtime_error("hostile stop");
        }
    }

  private:
    std::vector<std::string>* stopped_;
    bool fail_;
};

struct ManagerFixture : ::testing::Test {
    VirtualClock clock;
    Application app{"ops", clock};
    ProviderManager manager{app};

    void pump() { app.drain(4096); }

    void add_static(std::string id, nlohmann::json value) {
        ProviderConfig config;
        config.id = std::move(id);
        manager.add(std::make_unique<StaticProvider>(std::move(config),
                                                     std::move(value)));
    }

    ManualPush* add_push(std::string id) {
        ProviderConfig config;
        config.id = std::move(id);
        auto p = std::make_unique<ManualPush>(std::move(config));
        auto* raw = p.get();
        manager.add(std::move(p));
        return raw;
    }
};

void evict_oldest_provider_message(Application& app) {
    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        Message filler;
        filler.lane = Lane::Provider;
        filler.coalesce_key = "fanout-filler:" + std::to_string(index);
        filler.fn = [] {};
        ASSERT_EQ(app.queue().post(std::move(filler)), PostResult::Accepted);
    }
}

TEST_F(ManagerFixture, AddressAssignment) {
    // file 02 §3.5: providers are addressable as
    // avui://app/{app}/provider/{id}.
    add_static("container_stats", 1);
    const std::string address = manager.address_of("container_stats");
    EXPECT_EQ(address, "avui://app/ops/provider/container_stats");
    ASSERT_TRUE(::avui::validate(address));
    EXPECT_EQ(::avui::parse(address).object_class(), "provider");
    EXPECT_EQ(manager.lookup("container_stats")->address(), address);
}

TEST_F(ManagerFixture, DuplicateIdRejected) {
    // D01:DAT-022: a second acquisition needs an explicitly declared second
    // instance — under its own identity.
    add_static("a", 1);
    ProviderConfig config;
    config.id = "a";
    EXPECT_THROW(
        manager.add(std::make_unique<StaticProvider>(std::move(config), 2)),
        ProviderError);
}

TEST_F(ManagerFixture, NullProviderRejected) {
    EXPECT_THROW(manager.add(nullptr), ProviderError);
    EXPECT_EQ(manager.size(), 0u);
}

TEST_F(ManagerFixture, UnknownProviderAccessThrows) {
    EXPECT_THROW(manager.start("ghost"), ProviderError);
    EXPECT_THROW(manager.stop("ghost"), ProviderError);
    EXPECT_THROW(manager.address_of("ghost"), ProviderError);
    EXPECT_THROW(manager.subscribe("ghost", [](const Sample&) {}),
                 ProviderError);
    EXPECT_EQ(manager.lookup("ghost"), nullptr);
}

TEST_F(ManagerFixture, FanOutFromOneAcquisition) {
    // AVUI-DAT-004: N subscribers, exactly ONE acquisition.
    add_static("fixed", 42);
    std::vector<Sample> a, b, c;
    manager.subscribe("fixed", [&a](const Sample& s) { a.push_back(s); });
    manager.subscribe("fixed", [&b](const Sample& s) { b.push_back(s); });
    manager.subscribe("fixed", [&c](const Sample& s) { c.push_back(s); });
    manager.start("fixed");
    pump();

    EXPECT_EQ(manager.lookup("fixed")->counters().polls, 1u); // one acquisition
    ASSERT_EQ(a.size(), 1u);
    ASSERT_EQ(b.size(), 1u);
    ASSERT_EQ(c.size(), 1u);
    // Same envelope to every consumer (provenance survives fan-out).
    EXPECT_EQ(a[0].serialize(), b[0].serialize());
    EXPECT_EQ(b[0].serialize(), c[0].serialize());
}

TEST_F(ManagerFixture, EnvelopeWrappingIsManagerNormalized) {
    // §7.1.1 + Table 7.5: the manager normalizes envelope wrapping and
    // quality classification.
    clock.set_ms(777);
    add_static("norm", {{"k", "v"}});
    std::vector<Sample> got;
    manager.subscribe("norm", [&got](const Sample& s) { got.push_back(s); });
    manager.start("norm");
    pump();

    ASSERT_EQ(got.size(), 1u);
    const Sample& s = got[0];
    EXPECT_EQ(s.value, nlohmann::json({{"k", "v"}}));
    EXPECT_EQ(s.sequence, 1u); // strictly monotonic per provider instance
    EXPECT_EQ(s.source_id, "avui://app/ops/provider/norm");
    EXPECT_EQ(s.quality, SampleQuality::Good);
    EXPECT_EQ(s.timestamp_ms, 777); // monotonic clock, not wall time
    EXPECT_NO_THROW(s.validate());
}

TEST_F(ManagerFixture, LatestValueCoalescingDeliversNewestOnce) {
    // Table 7.9 `coalesce`: latest-value for scalars — two posts before the
    // drain collapse and subscribers see only the NEWEST envelope.
    ManualPush* p = add_push("scalar");
    std::vector<Sample> got;
    manager.subscribe("scalar", [&got](const Sample& s) { got.push_back(s); });
    manager.start("scalar");
    p->emit(PollResult::good("old"));
    p->emit(PollResult::good("new"));
    pump();

    ASSERT_EQ(got.size(), 1u);
    EXPECT_EQ(got[0].value, "new");
    EXPECT_EQ(app.queue().counters(Lane::Provider).coalesced, 1u);
    // The delivered envelope carries the latest sequence.
    EXPECT_EQ(got[0].sequence, 2u);
}

TEST_F(ManagerFixture, AppendStreamsNeverCoalesce) {
    // Explicit none preserves every append envelope exactly.
    ProviderConfig config;
    config.id = "stream";
    config.coalesce = CoalesceMode::None;
    config.default_merge = "append";
    auto p = std::make_unique<ManualPush>(std::move(config));
    auto* raw = p.get();
    manager.add(std::move(p));
    std::vector<Sample> got;
    manager.subscribe("stream", [&got](const Sample& s) { got.push_back(s); });
    manager.start("stream");
    raw->emit(PollResult::good("r1", /*replace=*/false));
    raw->emit(PollResult::good("r2", /*replace=*/false));
    pump();

    ASSERT_EQ(got.size(), 2u);
    EXPECT_EQ(got[0].value, "r1");
    EXPECT_EQ(got[1].value, "r2");
    EXPECT_EQ(got[0].sequence, 1u);
    EXPECT_EQ(got[1].sequence, 2u);
}

TEST_F(ManagerFixture, AppendConcatCoalescesRecordBatchesInOrder) {
    ProviderConfig config;
    config.id = "batches";
    config.coalesce = CoalesceMode::AppendConcat;
    config.default_merge = "append";
    auto provider = std::make_unique<ManualPush>(std::move(config));
    auto* raw = provider.get();
    manager.add(std::move(provider));
    std::vector<Sample> got;
    manager.subscribe("batches", [&got](const Sample& s) { got.push_back(s); });
    manager.start("batches");

    PollResult first = PollResult::good(
        nlohmann::json::array({{{"id", 1}}, {{"id", 2}}}), false);
    first.degraded = true;
    first.malformed = 1;
    first.metadata["skipped"] = 2;
    raw->emit(std::move(first));
    PollResult second =
        PollResult::good(nlohmann::json::array({{{"id", 3}}}), false);
    second.metadata["short_rows"] = 1;
    raw->emit(std::move(second));
    pump();

    ASSERT_EQ(got.size(), 1u);
    EXPECT_EQ(got[0].value,
              nlohmann::json::array({{{"id", 1}}, {{"id", 2}}, {{"id", 3}}}));
    EXPECT_EQ(got[0].sequence, 2u);
    EXPECT_EQ(got[0].quality, SampleQuality::Degraded);
    EXPECT_EQ(got[0].metadata.at("coalesced_batches"), 2);
    EXPECT_EQ(got[0].metadata.at("sequence_first"), 1);
    EXPECT_EQ(got[0].metadata.at("sequence_last"), 2);
    EXPECT_EQ(got[0].metadata.at("records"), 3);
    EXPECT_EQ(got[0].metadata.at("malformed"), 1);
    EXPECT_EQ(got[0].metadata.at("skipped"), 2);
    EXPECT_EQ(got[0].metadata.at("short_rows"), 1);
    EXPECT_EQ(app.queue().counters(Lane::Provider).coalesced, 1u);
}

TEST_F(ManagerFixture, AppendConcatSealsAtTheRecordBufferBound) {
    ProviderConfig config;
    config.id = "bounded-batches";
    config.coalesce = CoalesceMode::AppendConcat;
    config.default_merge = "append";
    auto provider = std::make_unique<ManualPush>(std::move(config));
    auto* raw = provider.get();
    manager.add(std::move(provider));
    std::vector<Sample> got;
    manager.subscribe("bounded-batches",
                      [&got](const Sample& s) { got.push_back(s); });
    manager.start("bounded-batches");

    nlohmann::json full = std::vector<int>(RecordBuffer::kDefaultCapacity, 0);
    raw->emit(PollResult::good(std::move(full), false));
    raw->emit(PollResult::good(nlohmann::json::array({1}), false));
    pump();

    ASSERT_EQ(got.size(), 2u);
    EXPECT_EQ(got[0].value.size(), RecordBuffer::kDefaultCapacity);
    EXPECT_EQ(got[1].value, nlohmann::json::array({1}));
    EXPECT_EQ(app.queue().counters(Lane::Provider).coalesced, 0u);
}

TEST_F(ManagerFixture, AppendConcatPreservesNonBatchEnvelopes) {
    ProviderConfig config;
    config.id = "mixed-stream";
    config.coalesce = CoalesceMode::AppendConcat;
    config.default_merge = "append";
    auto provider = std::make_unique<ManualPush>(std::move(config));
    auto* raw = provider.get();
    manager.add(std::move(provider));
    std::vector<Sample> got;
    manager.subscribe("mixed-stream",
                      [&got](const Sample& s) { got.push_back(s); });
    manager.start("mixed-stream");
    raw->emit(PollResult::good("notice-1", false));
    raw->emit(PollResult::good("notice-2", false));
    pump();

    ASSERT_EQ(got.size(), 2u);
    EXPECT_EQ(got[0].value, "notice-1");
    EXPECT_EQ(got[1].value, "notice-2");
}

TEST_F(ManagerFixture, LatestFanoutRecoversAfterAdmittedCallbackIsEvicted) {
    ManualPush* provider = add_push("latest-recovery");
    std::vector<Sample> got;
    manager.subscribe("latest-recovery",
                      [&got](const Sample& sample) { got.push_back(sample); });
    manager.start("latest-recovery");
    pump();

    provider->emit(PollResult::good("kept"));
    evict_oldest_provider_message(app);
    clock.advance_ms(kProviderFanoutRecoveryMs);
    pump();

    ASSERT_EQ(got.size(), 1u);
    EXPECT_EQ(got[0].value, "kept");
    EXPECT_EQ(manager.counters().sample_recovered, 1u);
}

TEST_F(ManagerFixture, LatestFanoutRecoversAfterQueueRejection) {
    ManualPush* provider = add_push("latest-rejection");
    std::vector<Sample> got;
    manager.subscribe("latest-rejection",
                      [&got](const Sample& sample) { got.push_back(sample); });
    manager.start("latest-rejection");
    pump();

    app.queue().set_shutdown_admission(true);
    provider->emit(PollResult::good("retained"));
    EXPECT_EQ(manager.counters().sample_queue_rejected, 1u);
    app.queue().set_shutdown_admission(false);
    clock.advance_ms(kProviderFanoutRecoveryMs);
    pump();

    ASSERT_EQ(got.size(), 1u);
    EXPECT_EQ(got[0].value, "retained");
    EXPECT_EQ(manager.counters().sample_recovered, 1u);
}

TEST_F(ManagerFixture, StateFanoutRecoversEvictedTransitionsInOrder) {
    add_static("state-recovery", 1);
    std::vector<Event> got;
    manager.subscribe_state(
        "state-recovery", [&got](const Event& event) { got.push_back(event); });

    manager.start("state-recovery");
    evict_oldest_provider_message(app);
    clock.advance_ms(kProviderFanoutRecoveryMs);
    pump();

    ASSERT_EQ(got.size(), 2u);
    EXPECT_EQ(got[0].payload.at("to"), "starting");
    EXPECT_EQ(got[1].payload.at("to"), "ready");
    EXPECT_EQ(manager.counters().state_recovered, 1u);
}

TEST_F(ManagerFixture, AppendFanoutRecoversPendingBeforeOrderedOverflow) {
    ProviderConfig config;
    config.id = "append-recovery";
    config.coalesce = CoalesceMode::AppendConcat;
    config.default_merge = "append";
    auto provider = std::make_unique<ManualPush>(std::move(config));
    auto* raw = provider.get();
    manager.add(std::move(provider));
    std::vector<Sample> got;
    manager.subscribe("append-recovery",
                      [&got](const Sample& sample) { got.push_back(sample); });
    manager.start("append-recovery");
    pump();

    raw->emit(PollResult::good(
        std::vector<int>(RecordBuffer::kDefaultCapacity, 0), false));
    raw->emit(PollResult::good(nlohmann::json::array({1}), false));
    evict_oldest_provider_message(app);
    clock.advance_ms(kProviderFanoutRecoveryMs);
    pump();

    ASSERT_EQ(got.size(), 2u);
    EXPECT_EQ(got[0].value.size(), RecordBuffer::kDefaultCapacity);
    EXPECT_EQ(got[1].value, nlohmann::json::array({1}));
    EXPECT_GE(manager.counters().sample_recovered, 1u);
}

TEST_F(ManagerFixture, StopDiscardsPendingAndQueuedSamplesWithAccounting) {
    ProviderConfig config;
    config.id = "stopping-stream";
    config.coalesce = CoalesceMode::AppendConcat;
    config.default_merge = "append";
    auto provider = std::make_unique<ManualPush>(std::move(config));
    auto* raw = provider.get();
    manager.add(std::move(provider));
    std::vector<Sample> got;
    manager.subscribe("stopping-stream",
                      [&got](const Sample& s) { got.push_back(s); });
    manager.start("stopping-stream");
    raw->emit(PollResult::good(nlohmann::json::array({1}), false));
    manager.stop("stopping-stream");
    raw->emit(PollResult::good(nlohmann::json::array({2}), false));
    pump();

    EXPECT_TRUE(got.empty());
    EXPECT_EQ(raw->counters().dropped, 2u);
}

TEST_F(ManagerFixture, ErrorSamplesCarryErrorQualityAndDigest) {
    // Table 7.5/§7.6.5: failed runs still deliver an envelope with
    // quality error so bindings can apply their error policy.
    ManualPush* p = add_push("bad");
    std::vector<Sample> got;
    manager.subscribe("bad", [&got](const Sample& s) { got.push_back(s); });
    manager.start("bad");
    PollResult r = PollResult::failure("exit 3");
    r.exit_code = 3;
    p->emit(std::move(r));
    pump();

    ASSERT_EQ(got.size(), 1u);
    EXPECT_EQ(got[0].quality, SampleQuality::Error);
    EXPECT_EQ(got[0].metadata.at("error"), "exit 3");
    EXPECT_EQ(got[0].metadata.at("exit_code"), 3);
    EXPECT_EQ(manager.lookup("bad")->state(), ProviderState::DEGRADED);
}

TEST_F(ManagerFixture, StateSubscriberFanOutOverLane2) {
    // The transition stream is bindable like any other event source
    // (D01:DAT-009); delivery is queue-mediated.
    add_static("st", 1);
    std::vector<Event> changes;
    manager.subscribe_state(
        "st", [&changes](const Event& e) { changes.push_back(e); });
    manager.start("st");
    EXPECT_TRUE(changes.empty()); // nothing until the queue drains
    pump();
    ASSERT_EQ(changes.size(), 2u);
    EXPECT_EQ(changes[0].type, "provider.state.changed");
    EXPECT_EQ(changes[1].payload.at("to"), "ready");
}

TEST_F(ManagerFixture, CallbackFailuresAreContainedAndCounted) {
    ManualPush* provider = add_push("callback-failures");
    std::vector<Sample> samples;
    std::vector<Event> states;
    manager.set_state_observer(
        [](const Event&) { throw std::runtime_error("observer failed"); });
    manager.subscribe_state(
        "callback-failures",
        [](const Event&) { throw std::runtime_error("state failed"); });
    manager.subscribe_state(
        "callback-failures",
        [&states](const Event& event) { states.push_back(event); });
    manager.subscribe(
        "callback-failures",
        [](const Sample&) { throw std::runtime_error("sample failed"); });
    manager.subscribe(
        "callback-failures",
        [&samples](const Sample& sample) { samples.push_back(sample); });

    manager.start("callback-failures");
    provider->emit(PollResult::good(7));
    pump();

    EXPECT_EQ(states.size(), 2u);
    EXPECT_EQ(samples.size(), 1u);
    EXPECT_EQ(manager.counters().state_observer_failures, 2u);
    EXPECT_EQ(manager.counters().state_callback_failures, 2u);
    EXPECT_EQ(manager.counters().sample_callback_failures, 1u);
}

TEST_F(ManagerFixture, StopDropsDeferredSampleAndFlushesFinalCounters) {
    ProviderConfig config;
    config.id = "deferred-stop";
    auto provider = std::make_unique<FlowPush>(std::move(config));
    FlowPush* raw = provider.get();
    manager.add(std::move(provider));
    std::vector<Event> events;
    manager.set_state_observer(
        [&events](const Event& event) { events.push_back(event); });
    const auto subscription = manager.subscribe_flow(
        "deferred-stop", [](const Sample&) { return SampleDisposition::Pause; });
    manager.start("deferred-stop");
    raw->emit(PollResult::good("deferred"));
    pump();
    ASSERT_TRUE(raw->flow_paused());

    manager.stop("deferred-stop");

    EXPECT_FALSE(raw->flow_paused());
    EXPECT_FALSE(manager.resume(subscription));
    EXPECT_EQ(raw->counters().dropped, 1u);
    ASSERT_FALSE(events.empty());
    EXPECT_EQ(events.back().payload.at("to"), "stopped");
    EXPECT_EQ(events.back().payload.at("counters"), raw->counters().to_json());
}

TEST_F(ManagerFixture, SampleCallbackShutdownAbortsRemainingFanout) {
    ProviderConfig config;
    config.id = "callback-shutdown";
    auto provider = std::make_unique<FlowPush>(std::move(config));
    FlowPush* raw = provider.get();
    manager.add(std::move(provider));
    std::vector<Sample> later_samples;
    const auto subscription = manager.subscribe_flow(
        "callback-shutdown", [this](const Sample&) {
            manager.shutdown();
            return SampleDisposition::Pause;
        });
    manager.subscribe("callback-shutdown", [&later_samples](const Sample& sample) {
        later_samples.push_back(sample);
    });
    manager.start("callback-shutdown");

    raw->emit(PollResult::good("stop-now"));
    pump();

    EXPECT_EQ(raw->state(), ProviderState::STOPPED);
    EXPECT_FALSE(raw->flow_paused());
    EXPECT_FALSE(manager.resume(subscription));
    EXPECT_TRUE(later_samples.empty());
}

TEST_F(ManagerFixture, EmptyCallbacksAreRejectedBeforeRegistration) {
    add_static("empty-callback", 1);
    EXPECT_THROW(
        manager.subscribe("empty-callback", std::function<void(const Sample&)>{}),
        ProviderError);
    EXPECT_THROW(manager.subscribe_state(
                     "empty-callback", std::function<void(const Event&)>{}),
                 ProviderError);
}

TEST_F(ManagerFixture, ProviderSampleSequenceNeverWraps) {
    ProviderConfig config;
    config.id = "bounded-sequence";
    auto provider = std::make_unique<FlowPush>(std::move(config));
    FlowPush* raw = provider.get();
    manager.add(std::move(provider));
    raw->exhaust_sequence();
    EXPECT_THROW(raw->next_sequence(), ProviderError);
}

TEST_F(ManagerFixture, ShutdownContinuesAfterHostileProviderStop) {
    std::vector<std::string> stopped;
    ProviderConfig hostile_config;
    hostile_config.id = "alpha";
    manager.add(std::make_unique<StopProbe>(std::move(hostile_config), stopped,
                                            true));
    ProviderConfig healthy_config;
    healthy_config.id = "beta";
    manager.add(std::make_unique<StopProbe>(std::move(healthy_config), stopped,
                                            false));
    manager.start_all();

    EXPECT_THROW(manager.shutdown(), std::runtime_error);

    EXPECT_EQ(stopped, (std::vector<std::string>{"alpha", "beta"}));
    EXPECT_EQ(manager.lookup("alpha")->state(), ProviderState::STOPPED);
    EXPECT_EQ(manager.lookup("beta")->state(), ProviderState::STOPPED);
}

TEST_F(ManagerFixture, UnsubscribeStopsDelivery) {
    ManualPush* p = add_push("u");
    std::vector<Sample> got;
    const auto sub =
        manager.subscribe("u", [&got](const Sample& s) { got.push_back(s); });
    manager.start("u");
    p->emit(PollResult::good(1));
    pump();
    ASSERT_EQ(got.size(), 1u);
    EXPECT_TRUE(manager.unsubscribe(sub));
    p->emit(PollResult::good(2));
    pump();
    EXPECT_EQ(got.size(), 1u);
    EXPECT_FALSE(manager.unsubscribe(sub)); // already gone
}

TEST_F(ManagerFixture, EnumerationIsDeterministic) {
    add_static("zeta", 1);
    add_static("alpha", 2);
    add_static("mid", 3);
    EXPECT_EQ(manager.provider_ids(),
              (std::vector<std::string>{"alpha", "mid", "zeta"}));
}

TEST_F(ManagerFixture, StopAllThenManagerShutdownIsIdempotent) {
    add_static("one", 1);
    add_static("two", 2);
    manager.start_all();
    pump();
    manager.shutdown();
    EXPECT_EQ(manager.lookup("one")->state(), ProviderState::STOPPED);
    EXPECT_EQ(manager.lookup("two")->state(), ProviderState::STOPPED);
    manager.shutdown(); // idempotent
    // The fixture's manager destructor also shuts down — no double-stop.
}

TEST_F(ManagerFixture, ShutdownRejectsNewOrRestartedProviders) {
    add_static("existing", 1);
    manager.shutdown();

    EXPECT_THROW(manager.start("existing"), ProviderError);
    ProviderConfig config;
    config.id = "late";
    EXPECT_THROW(
        manager.add(std::make_unique<StaticProvider>(std::move(config), 2)),
        ProviderError);
    EXPECT_EQ(manager.size(), 1u);
    EXPECT_EQ(manager.request_refresh("existing").status,
              ProviderRefreshStatus::Failed);
    EXPECT_EQ(manager.request_refresh("missing").status,
              ProviderRefreshStatus::Failed);
}

TEST_F(ManagerFixture, ApplicationTeardownRejectsNewOrStartedProviders) {
    add_static("existing", 1);
    app.root_scope().teardown();

    EXPECT_THROW(manager.start("existing"), ProviderError);
    ProviderConfig config;
    config.id = "late";
    EXPECT_THROW(
        manager.add(std::make_unique<StaticProvider>(std::move(config), 2)),
        ProviderError);
    EXPECT_EQ(manager.size(), 1u);
    EXPECT_EQ(manager.request_refresh("existing").status,
              ProviderRefreshStatus::Failed);
    EXPECT_EQ(manager.request_refresh("missing").status,
              ProviderRefreshStatus::Failed);
}

} // namespace
} // namespace avui::data::test
