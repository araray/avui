// Reactive property tests — file 02 §3.4 (AVUI-STA-003/006): declaration
// shape, validation/normalization, change-detection policies, invalidation
// class marking, equal-assignment no-op, transaction batching, bounded and
// cycle-detected observer reentrancy.
#include <gtest/gtest.h>

#include <algorithm>
#include <string>
#include <utility>
#include <vector>

#include <avui/widget/property.hpp>

namespace avui::widget::test {
namespace {

struct PropertyFixture : ::testing::Test {
    PropertyCoordinator host;
    std::vector<std::pair<InvalidationClass, std::string>> invalidations;
    std::vector<std::string> diagnostics;

    PropertyFixture() {
        host.set_invalidation_sink(
            [this](InvalidationClass ic, const PropertyBase& p) {
                invalidations.emplace_back(ic, p.name());
            });
        host.set_diagnostic_sink(
            [this](std::string m) { diagnostics.push_back(std::move(m)); });
    }
};

TEST_F(PropertyFixture, DeclarationCarriesTypeDefaultAndFlags) {
    // AVUI-STA-003: value type + default, invalidation class, serialization
    // and config eligibility flags.
    PropertyDeclaration<int> decl;
    decl.initial = 7;
    decl.invalidation = InvalidationClass::Measure;
    decl.serializable = true;
    decl.config_eligible = true;
    Property<int> p(&host, "width", std::move(decl));

    EXPECT_EQ(p.get(), 7); // the declared default
    EXPECT_EQ(p.invalidation(), InvalidationClass::Measure);
    EXPECT_TRUE(p.serializable());
    EXPECT_TRUE(p.config_eligible());
    EXPECT_EQ(p.name(), "width");
}

TEST_F(PropertyFixture, CoordinatorSinksCanDetachThemselvesSafely) {
    Property<int> value(&host, "value");
    int invalidation_calls = 0;
    host.set_invalidation_sink(
        [&](InvalidationClass, const PropertyBase&) {
            host.set_invalidation_sink({});
            ++invalidation_calls;
        });
    EXPECT_TRUE(value.set(1));
    EXPECT_TRUE(value.set(2));
    EXPECT_EQ(invalidation_calls, 1);

    int diagnostic_calls = 0;
    host.set_diagnostic_sink([&](std::string) {
        host.set_diagnostic_sink({});
        ++diagnostic_calls;
    });
    value.add_observer(
        [&](const int&, const int& next) { (void)value.set(next + 1); });
    EXPECT_TRUE(value.set(3));
    EXPECT_TRUE(value.set(4));
    EXPECT_EQ(diagnostic_calls, 1);
    EXPECT_EQ(host.cycle_rejections(), 2u);
}

TEST_F(PropertyFixture, ValidationRejectsAndRetainsPreviousValue) {
    PropertyDeclaration<int> decl;
    decl.normalize = [](const int& v) -> int {
        if (v < 0 || v > 100) {
            throw PropertyError("width out of range [0, 100]");
        }
        return v;
    };
    Property<int> p(&host, "width", std::move(decl));
    ASSERT_TRUE(p.set(42));
    EXPECT_THROW(p.set(101), PropertyError);
    EXPECT_EQ(p.get(), 42); // rejected assignment retains the previous value
}

TEST_F(PropertyFixture, NormalizationAppliesBeforeStorage) {
    PropertyDeclaration<int> decl;
    decl.normalize = [](const int& v) { return std::clamp(v, 0, 10); };
    Property<int> p(&host, "level", std::move(decl));
    ASSERT_TRUE(p.set(250));
    EXPECT_EQ(p.get(), 10); // stored normalized
}

TEST_F(PropertyFixture, EqualNormalizedAssignmentDoesNotInvalidate) {
    // AVUI-STA-006: equal normalized assignment is a no-op by default.
    PropertyDeclaration<int> decl;
    decl.normalize = [](const int& v) { return std::clamp(v, 0, 10); };
    Property<int> p(&host, "level", std::move(decl));
    int observed = 0;
    p.add_observer([&observed](const int&, const int&) { ++observed; });

    ASSERT_TRUE(p.set(3));
    EXPECT_EQ(observed, 1);
    EXPECT_EQ(invalidations.size(), 1u);

    EXPECT_FALSE(p.set(3)); // equal: no observer, no invalidation
    EXPECT_EQ(observed, 1);
    EXPECT_EQ(invalidations.size(), 1u);

    ASSERT_TRUE(p.set(250)); // normalizes to 10 — a real change
    EXPECT_EQ(p.get(), 10);
    EXPECT_EQ(observed, 2);
    EXPECT_EQ(invalidations.size(), 2u);

    EXPECT_FALSE(p.set(50));  // equal AFTER normalization (clamps to 10)
    EXPECT_FALSE(p.set(10));  // equal
    EXPECT_EQ(observed, 2);
    EXPECT_EQ(invalidations.size(), 2u);
}

TEST_F(PropertyFixture, CustomChangeDetectionPolicy) {
    // Change detection is a declared policy (AVUI-STA-003): here, parity.
    PropertyDeclaration<int> decl;
    decl.equals = [](const int& a, const int& b) { return (a % 2) == (b % 2); };
    Property<int> p(&host, "parity", std::move(decl));

    EXPECT_FALSE(p.set(2)); // same parity as the 0 default: no change
    EXPECT_TRUE(invalidations.empty());
    EXPECT_TRUE(p.set(3)); // parity flips
    EXPECT_EQ(invalidations.size(), 1u);
}

TEST_F(PropertyFixture, AssignmentMarksDeclaredInvalidationClassOnly) {
    // AVUI-STA-003: assignment never performs terminal output — it marks
    // the declared class on the host and lets the runtime schedule.
    PropertyDeclaration<int> decl;
    decl.invalidation = InvalidationClass::Arrange;
    Property<int> p(&host, "gap", std::move(decl));
    ASSERT_TRUE(p.set(1));
    ASSERT_EQ(invalidations.size(), 1u);
    EXPECT_EQ(invalidations[0].first, InvalidationClass::Arrange);
    EXPECT_EQ(invalidations[0].second, "gap");
}

TEST_F(PropertyFixture, ObserverSeesOldAndNewValuesOnce) {
    Property<std::string> p(&host, "text");
    std::vector<std::pair<std::string, std::string>> seen;
    p.add_observer([&seen](const std::string& o, const std::string& n) {
        seen.emplace_back(o, n);
    });
    ASSERT_TRUE(p.set("hello"));
    ASSERT_TRUE(p.set("world"));
    ASSERT_EQ(seen.size(), 2u);
    EXPECT_EQ(seen[0], std::make_pair(std::string(""), std::string("hello")));
    EXPECT_EQ(seen[1],
              std::make_pair(std::string("hello"), std::string("world")));
}

TEST_F(PropertyFixture, RemovedObserverStopsFiring) {
    Property<int> p(&host, "v");
    int count = 0;
    const std::uint64_t id =
        p.add_observer([&count](const int&, const int&) { ++count; });
    ASSERT_TRUE(p.set(1));
    EXPECT_TRUE(p.remove_observer(id));
    ASSERT_TRUE(p.set(2));
    EXPECT_EQ(count, 1);
}

TEST_F(PropertyFixture, TransactionBatchesToCommittedResult) {
    // §3.4.2: observers and rendering see the committed result, not the
    // intermediate states.
    Property<int> a(&host, "a");
    Property<int> b(&host, "b");
    std::vector<std::pair<int, int>> seen_a;
    a.add_observer([&seen_a](const int& o, const int& n) {
        seen_a.emplace_back(o, n);
    });

    {
        PropertyTransaction tx(host);
        EXPECT_TRUE(host.transaction_active());
        a.set(1);
        a.set(2);
        a.set(3); // intermediate states never notify
        b.set(9);
        EXPECT_TRUE(seen_a.empty());
        EXPECT_TRUE(invalidations.empty());
    } // commit

    ASSERT_EQ(seen_a.size(), 1u);
    EXPECT_EQ(seen_a[0], std::make_pair(0, 3)); // committed result only
    ASSERT_EQ(invalidations.size(), 2u);        // one per property
    EXPECT_EQ(host.transactions_committed(), 1u);
}

TEST_F(PropertyFixture, TransactionNetZeroChangeNeverNotifies) {
    Property<int> a(&host, "a");
    int observed = 0;
    a.add_observer([&observed](const int&, const int&) { ++observed; });
    {
        PropertyTransaction tx(host);
        a.set(5);
        a.set(0); // back to the pre-transaction value
    }
    EXPECT_EQ(observed, 0);
    EXPECT_TRUE(invalidations.empty());
    EXPECT_EQ(a.get(), 0);
}

TEST_F(PropertyFixture, NestedTransactionsFlushAtOutermostCommit) {
    Property<int> a(&host, "a");
    Property<int> b(&host, "b");
    {
        PropertyTransaction outer(host);
        a.set(1);
        {
            PropertyTransaction inner(host);
            b.set(2);
        } // inner commit: nothing flushes yet
        EXPECT_TRUE(invalidations.empty());
        a.set(4);
    }
    EXPECT_EQ(invalidations.size(), 2u);
    EXPECT_EQ(host.transactions_committed(), 1u);
}

TEST_F(PropertyFixture, ObserverCycleIsDetectedAndRejected) {
    // AVUI-STA-006: observer reentrancy is cycle-detected with an
    // actionable diagnostic naming the property chain.
    Property<int> a(&host, "a");
    Property<int> b(&host, "b");
    Property<int>* pa = &a;
    Property<int>* pb = &b;
    pa->add_observer([pb](const int&, const int& n) { pb->set(n + 1); });
    pb->add_observer([pa](const int&, const int& n) { pa->set(n + 1); });

    ASSERT_TRUE(a.set(10));
    // a -> b -> a: the re-entry into `a` is rejected; state stays
    // consistent (a's rejected re-assignment does not apply).
    EXPECT_EQ(host.cycle_rejections(), 1u);
    ASSERT_EQ(diagnostics.size(), 1u);
    EXPECT_NE(diagnostics[0].find("property.cycle"), std::string::npos);
    EXPECT_NE(diagnostics[0].find("a"), std::string::npos);
    EXPECT_NE(diagnostics[0].find("b"), std::string::npos); // the chain
    EXPECT_EQ(a.get(), 10);
    EXPECT_EQ(b.get(), 11);
}

TEST_F(PropertyFixture, ObserverChainDepthIsBounded) {
    // AVUI-STA-006: reentrancy bounded at kMaxObserverChainDepth.
    constexpr std::size_t kChain = kMaxObserverChainDepth + 4;
    std::vector<std::unique_ptr<Property<int>>> props;
    for (std::size_t i = 0; i < kChain; ++i) {
        props.push_back(std::make_unique<Property<int>>(
            &host, "p" + std::to_string(i)));
    }
    for (std::size_t i = 0; i + 1 < kChain; ++i) {
        Property<int>* next = props[i + 1].get();
        props[i]->add_observer(
            [next](const int&, const int& n) { next->set(n + 1); });
    }
    ASSERT_TRUE(props[0]->set(1));
    EXPECT_EQ(host.depth_rejections(), 1u);
    ASSERT_EQ(diagnostics.size(), 1u);
    EXPECT_NE(diagnostics[0].find("property.reentrancy-depth"),
              std::string::npos);
    // The chain stopped at the bound rather than recursing unboundedly.
    EXPECT_EQ(props[kMaxObserverChainDepth]->get(), 0); // never assigned
}

TEST_F(PropertyFixture, HostlessPropertyStillValidates) {
    // A property without a host (declaration tests) still validates and
    // detects changes; invalidation simply has nowhere to go.
    Property<int> p(nullptr, "loose");
    EXPECT_TRUE(p.set(1));
    EXPECT_FALSE(p.set(1));
}

TEST_F(PropertyFixture, DeclarativeAssignmentIsTypedValidatedAndInspectable) {
    PropertyDeclaration<std::int64_t> count_decl;
    count_decl.initial = 2;
    count_decl.config_eligible = true;
    count_decl.normalize = [](std::int64_t value) {
        if (value < 0 || value > 10) {
            throw PropertyError("count outside [0, 10]");
        }
        return value;
    };
    Property<std::int64_t> count(&host, "count", std::move(count_decl));
    PropertyDeclaration<std::string> text_decl;
    text_decl.initial = "default";
    text_decl.config_eligible = true;
    Property<std::string> text(&host, "text", std::move(text_decl));
    Property<int> internal(&host, "internal");

    EXPECT_EQ(host.property_names(),
              (std::vector<std::string>{"count", "internal", "text"}));
    EXPECT_EQ(host.find("count"), &count);
    EXPECT_TRUE(host.assign_config("count", 7));
    EXPECT_TRUE(host.assign_config("text", "configured"));
    EXPECT_EQ(count.get(), 7);
    EXPECT_EQ(text.get(), "configured");
    EXPECT_EQ(host.config_values(),
              nlohmann::json({{"count", 7}, {"text", "configured"}}));

    EXPECT_THROW(host.assign_config("count", "seven"), PropertyError);
    EXPECT_THROW(host.assign_config("count", 11), PropertyError);
    EXPECT_THROW(host.assign_config("internal", 1), PropertyError);
    EXPECT_THROW(host.assign_config("missing", 1), PropertyError);
    EXPECT_EQ(count.get(), 7);
}

TEST_F(PropertyFixture, RuntimeJsonAssignmentUsesDeclarationWithoutConfigGate) {
    PropertyDeclaration<std::int64_t> declaration;
    declaration.initial = 2;
    declaration.normalize = [](std::int64_t value) {
        if (value < 0 || value > 10) {
            throw PropertyError("count outside [0, 10]");
        }
        return value;
    };
    Property<std::int64_t> count(&host, "count", std::move(declaration));
    PropertyBase* erased = host.find("count");
    ASSERT_NE(erased, nullptr);
    EXPECT_FALSE(count.config_eligible());

    EXPECT_EQ(erased->assign_json(7), PropertyAssignStatus::Changed);
    EXPECT_EQ(count.get(), 7);
    EXPECT_EQ(erased->assign_json(7), PropertyAssignStatus::Unchanged);
    EXPECT_THROW(erased->assign_json("seven"), PropertyError);
    EXPECT_THROW(erased->assign_json(11), PropertyError);
    EXPECT_EQ(count.get(), 7);
}

TEST_F(PropertyFixture, ObserverExceptionRollsBackAndRestoresNotifyStack) {
    Property<int> value(&host, "value");
    bool throw_now = true;
    value.add_observer([&throw_now](const int&, const int&) {
        if (throw_now) {
            throw std::runtime_error("observer fault");
        }
    });

    EXPECT_THROW(value.assign_json(4), std::runtime_error);
    EXPECT_EQ(value.get(), 0);
    EXPECT_TRUE(invalidations.empty());

    throw_now = false;
    EXPECT_EQ(value.assign_json(5), PropertyAssignStatus::Changed);
    EXPECT_EQ(value.get(), 5);
    EXPECT_EQ(host.cycle_rejections(), 0u);
    ASSERT_EQ(invalidations.size(), 1u);
    EXPECT_EQ(invalidations[0].second, "value");
}

TEST_F(PropertyFixture,
       TransactionObserverExceptionKeepsValueAndRoutesInvalidation) {
    Property<int> value(&host, "value");
    value.add_observer([](const int&, const int&) {
        throw std::runtime_error("transaction observer fault");
    });

    EXPECT_THROW(
        {
            PropertyTransaction transaction(host);
            EXPECT_TRUE(value.set(4));
            transaction.commit();
        },
        std::runtime_error);
    EXPECT_EQ(value.get(), 4);
    ASSERT_EQ(invalidations.size(), 1u);
    EXPECT_EQ(invalidations[0].second, "value");
}

TEST_F(PropertyFixture, PropertyLifetimeMaintainsCoordinatorRegistry) {
    EXPECT_TRUE(host.property_names().empty());
    {
        Property<int> first(&host, "value");
        EXPECT_EQ(host.find("value"), &first);
        EXPECT_THROW((Property<int>{&host, "value"}), PropertyError);
    }
    EXPECT_EQ(host.find("value"), nullptr);
    EXPECT_TRUE(host.property_names().empty());
}

} // namespace
} // namespace avui::widget::test
