// Cross-consumer selector parity — AVUI-TAG-024. Styling, event channels,
// indexed diagnostics/devtools queries, and direct testing queries consume
// one committed corpus and must agree on membership and diagnostics.

#include <fstream>
#include <string>
#include <vector>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include <avui/events/channels.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/style/selector.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/predicate.hpp>

#include "mock_node.hpp"

namespace {

using avui::Event;
using avui::EventEmitter;
using avui::EventEmitterOrigin;
using avui::Scope;
using avui::ScopeKind;
using avui::VirtualClock;
using avui::events::ChannelHub;
using avui::tags::DiagSeverity;
using avui::tags::Diagnostic;
using avui::tags::Matcher;
using avui::tags::TagIndex;
using avui::tags::test::Fixture;
using avui::tags::test::MockNode;
using avui::tags::test::make_fixture;

std::string data_path(const std::string& name) {
    return std::string(AVUI_TAGS_DATA_DIR) + "/" + name;
}

bool has_diag(const std::vector<Diagnostic>& diagnostics,
              const std::string& code, DiagSeverity severity) {
    for (const Diagnostic& diagnostic : diagnostics) {
        if (diagnostic.code == code && diagnostic.severity == severity) {
            return true;
        }
    }
    return false;
}

std::vector<std::string>
direct_match_ids(const Matcher& matcher,
                 const std::vector<const MockNode*>& nodes) {
    std::vector<std::string> ids;
    for (const MockNode* node : nodes) {
        if (matcher.matches(*node)) {
            ids.emplace_back(node->id());
        }
    }
    return ids;
}

TEST(TagConsumerParity, SharedCorpus) {
    Fixture fixture = make_fixture();
    const std::vector<const MockNode*> nodes = fixture.doc_order();

    TagIndex index;
    index.notify_mounted(*fixture.tree);
    index.notify_mounted(*fixture.overlay);

    // The scope is destroyed before the hub, so its cleanup callbacks always
    // see a live subscription owner.
    ChannelHub hub;
    Scope scope{ScopeKind::Application, "consumer-parity"};
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter{[&seq] { return ++seq; }, clock, "consumer-parity",
                         EventEmitterOrigin::Application};

    std::ifstream input(data_path("consumer_parity.jsonl"));
    ASSERT_TRUE(input) << "consumer parity corpus file missing";

    std::string line;
    std::size_t cases = 0;
    std::size_t errors = 0;
    std::size_t warnings = 0;
    while (std::getline(input, line)) {
        if (line.empty()) {
            continue;
        }
        ++cases;
        const nlohmann::json row = nlohmann::json::parse(line);
        const std::string comment = row.at("comment").get<std::string>();
        const std::string query = row.at("query").get<std::string>();
        const std::string style_text = row.at("style").get<std::string>();

        auto direct = avui::tags::compile_query(query, &fixture.types);
        auto style = avui::style::compile_selector(style_text, &fixture.types);
        std::vector<std::string> event_ids;
        auto subscription = hub.subscribe(
            scope, "user.parity@" + query, &fixture.types,
            [&event_ids](const Event&, const avui::tags::TaggableNode* origin) {
                event_ids.emplace_back(origin->id());
            });

        if (row.contains("error")) {
            ++errors;
            const std::string code = row.at("error").get<std::string>();
            EXPECT_FALSE(direct.ok()) << comment;
            EXPECT_FALSE(style.ok()) << comment;
            EXPECT_FALSE(subscription.ok()) << comment;
            EXPECT_TRUE(has_diag(direct.diagnostics, code,
                                 DiagSeverity::Error))
                << comment;
            EXPECT_TRUE(has_diag(style.diagnostics, code,
                                 DiagSeverity::Error))
                << comment;
            EXPECT_TRUE(has_diag(subscription.diagnostics, code,
                                 DiagSeverity::Error))
                << comment;
            continue;
        }

        ASSERT_TRUE(direct.ok()) << comment;
        ASSERT_TRUE(style.ok()) << comment;
        ASSERT_TRUE(subscription.ok()) << comment;

        if (row.contains("warn")) {
            ++warnings;
            const std::string code = row.at("warn").get<std::string>();
            EXPECT_TRUE(has_diag(direct.diagnostics, code,
                                 DiagSeverity::Warning))
                << comment;
            EXPECT_TRUE(has_diag(style.diagnostics, code,
                                 DiagSeverity::Warning))
                << comment;
            EXPECT_TRUE(has_diag(subscription.diagnostics, code,
                                 DiagSeverity::Warning))
                << comment;
        }

        for (const MockNode* node : nodes) {
            hub.publish(emitter.emit("user.parity"), node);
        }
        ASSERT_TRUE(hub.unsubscribe(*subscription.id)) << comment;

        const std::vector<std::string> expected =
            row.at("expect").get<std::vector<std::string>>();
        const std::vector<std::string> direct_ids =
            direct_match_ids(*direct.matcher, nodes);
        const std::vector<std::string> indexed_ids =
            index.query(*direct.matcher).ids();
        std::vector<std::string> style_ids;
        for (const MockNode* node : nodes) {
            if (style.selector->matches(*node)) {
                style_ids.emplace_back(node->id());
            }
        }

        EXPECT_EQ(direct_ids, expected) << comment;
        EXPECT_EQ(indexed_ids, expected) << comment;
        EXPECT_EQ(style_ids, expected) << comment;
        EXPECT_EQ(event_ids, expected) << comment;
    }

    EXPECT_GE(cases, 12u);
    EXPECT_GE(errors, 1u);
    EXPECT_GE(warnings, 1u);
}

} // namespace
