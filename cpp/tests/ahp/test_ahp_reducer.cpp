// AHP pure-core tests: SemVer negotiation, the shared reducer corpus
// (determinism and expected states), host-side preconditions, channel-log
// bounds/compaction/idempotency, stale rejection with the current head, and
// peer-message documents (AVUI-AHP-002/003/008/011).
#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>

#include <avui/ahp/channel.hpp>
#include <avui/ahp/version.hpp>

namespace avui::ahp::test {
namespace {

nlohmann::json load_corpus(std::string_view name) {
  const std::filesystem::path path =
      std::filesystem::path(AVUI_AHP_DATA_DIR) / std::string(name);
  std::ifstream stream(path);
  EXPECT_TRUE(stream.good()) << path;
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return nlohmann::json::parse(buffer.str());
}

// Canonical transcript reducer shared with AVUI/Python (tests/ahp corpus).
nlohmann::json transcript_reducer(const nlohmann::json &state,
                                  const ChannelAction &action) {
  nlohmann::json next = state;
  if (action.kind == "message.append") {
    next["messages"].push_back({{"id", action.payload.at("id")},
                                {"text", action.payload.at("text")},
                                {"origin", action.origin.to_json()}});
  } else if (action.kind == "message.retract") {
    const std::string id = action.payload.at("id").get<std::string>();
    auto &messages = next["messages"];
    messages.erase(std::remove_if(messages.begin(), messages.end(),
                                  [&](const nlohmann::json &message) {
                                    return message.at("id") == id;
                                  }),
                   messages.end());
  } else if (action.kind == "system.note") {
    next["system"].push_back(action.payload);
  }
  return next;
}

// Host-side precondition: a retract is lawful only while the target message
// exists and is not pinned.
bool transcript_precondition(const nlohmann::json &state,
                             const ChannelAction &action) {
  if (action.kind != "message.retract") {
    return true;
  }
  const std::string id = action.payload.at("id").get<std::string>();
  for (const nlohmann::json &message : state.at("messages")) {
    if (message.at("id") == id) {
      return !message.value("pinned", false);
    }
  }
  return false;
}

ChannelLog make_log(ReducerBounds bounds = {}) {
  return ChannelLog("ahp://session/s1/channel/transcript", 1,
                    transcript_reducer, transcript_precondition,
                    {{"messages", nlohmann::json::array()},
                     {"system", nlohmann::json::array()}},
                    std::move(bounds));
}

ChannelAction action(std::string client, std::uint64_t ordinal,
                     std::uint64_t base, std::string kind,
                     nlohmann::json payload) {
  return ChannelAction{
      {std::move(client), ordinal}, base, std::move(kind), std::move(payload)};
}

TEST(AhpVersion, StrictParsing) {
  const auto version = SemanticVersion::parse("0.8.0");
  ASSERT_TRUE(version.has_value());
  EXPECT_EQ(version->major, 0u);
  EXPECT_EQ(version->minor, 8u);
  EXPECT_EQ(version->patch, 0u);
  EXPECT_EQ(version->to_string(), "0.8.0");
  EXPECT_EQ(version->to_json(), "0.8.0");

  for (const char *bad : {"", "0.8", "0.8.0.1", "v0.8.0", "0.8.x", "0.08.0",
                          "0.8.-1", "10000.0.0", "0.8.0 ", " 0.8.0"}) {
    EXPECT_FALSE(SemanticVersion::parse(bad).has_value()) << bad;
  }
  EXPECT_FALSE(SemanticVersion::parse(std::string(64, '9')).has_value());
}

TEST(AhpVersion, NegotiationMatrix) {
  // Covers AVUI-AHP-008: negotiation proceeds at the highest
  // mutually supported version; an empty intersection fails.
  const VersionRange pinned = VersionRange::pinned({0, 8, 0});
  // Highest mutually supported version wins.
  const auto highest = negotiate_version(VersionRange{{0, 8, 0}, {0, 9, 2}},
                                         VersionRange{{0, 7, 0}, {0, 8, 5}});
  ASSERT_TRUE(highest.has_value());
  EXPECT_EQ(*highest, (SemanticVersion{0, 8, 5}));
  EXPECT_EQ(negotiate_version(pinned, pinned), SemanticVersion({0, 8, 0}));
  // Empty intersection fails negotiation.
  EXPECT_FALSE(
      negotiate_version(VersionRange::pinned({0, 9, 0}), pinned).has_value());
  EXPECT_FALSE(negotiate_version(VersionRange{{0, 6, 0}, {0, 7, 4}}, pinned)
                   .has_value());
  // Client wider than host proceeds at the host maximum.
  EXPECT_EQ(negotiate_version(VersionRange{{0, 1, 0}, {0, 99, 0}}, pinned),
            SemanticVersion({0, 8, 0}));
  EXPECT_THROW(VersionRange::parse("0.9.0", "0.8.0"), AhpError);
  EXPECT_THROW(VersionRange::parse("0.8", "0.8.0"), AhpError);
}

TEST(AhpReducer, CorpusCasesMatchExactly) {
  // Covers AVUI-AHP-003: pure reducers, no hidden state; identical
  // (state, action) inputs produce identical next state.
  const nlohmann::json corpus = load_corpus("reducer_corpus.json");
  for (const nlohmann::json &entry : corpus.at("cases")) {
    const ChannelAction act = ChannelAction::from_json(entry.at("action"));
    const nlohmann::json initial = entry.at("initial");
    // Determinism: identical inputs reduce identically, repeatedly.
    const nlohmann::json first = transcript_reducer(initial, act);
    for (int repeat = 0; repeat < 8; ++repeat) {
      EXPECT_EQ(transcript_reducer(initial, act), first) << entry.at("name");
    }
    EXPECT_EQ(first, entry.at("expected")) << entry.at("name");
  }
}

TEST(AhpReducer, CorpusPreconditions) {
  const nlohmann::json corpus = load_corpus("reducer_corpus.json");
  for (const nlohmann::json &entry : corpus.at("preconditions")) {
    const ChannelAction act = ChannelAction::from_json(entry.at("action"));
    EXPECT_EQ(transcript_precondition(entry.at("state"), act),
              entry.at("allowed").get<bool>())
        << entry.at("name");
  }
}

TEST(AhpChannel, SnapshotThenOrderedStreamReconstructs) {
  ChannelLog log = make_log();
  const auto first = log.apply(
      action("C", 1, 0, "message.append", {{"id", "c1"}, {"text", "hello"}}));
  ASSERT_TRUE(first.accepted);
  EXPECT_EQ(first.action.sequence, 1u);
  const auto second = log.apply(
      action("D", 1, 1, "message.append", {{"id", "d1"}, {"text", "hi"}}));
  ASSERT_TRUE(second.accepted);
  EXPECT_EQ(second.action.sequence, 2u);
  EXPECT_EQ(log.head(), 2u);

  // Snapshot at a declared sequence plus the ordered stream after a join
  // base reconstructs the same state.
  const ChannelCatchUp fresh = log.catch_up(0);
  EXPECT_EQ(fresh.snapshot.sequence, 2u);
  ASSERT_EQ(fresh.actions.size(), 2u);
  nlohmann::json rebuilt = {{"messages", nlohmann::json::array()},
                            {"system", nlohmann::json::array()}};
  for (const AcceptedAction &accepted : fresh.actions) {
    rebuilt = transcript_reducer(rebuilt, accepted.action);
  }
  EXPECT_EQ(rebuilt, log.state());
  // A current client needs no replay.
  EXPECT_TRUE(log.catch_up(2).actions.empty());
  EXPECT_EQ(log.catch_up(1).actions.size(), 1u);
}

TEST(AhpChannel, StaleBaseCarriesCurrentHeadAndPreconditionInvalidation) {
  // Covers AVUI-AHP-011: a stale base or an invalidated
  // precondition is rejected with the current head in context.
  ChannelLog log = make_log();
  ASSERT_TRUE(log.apply(action("C", 1, 0, "message.append",
                               {{"id", "m1"}, {"text", "draft"}}))
                  .accepted);
  // Base mismatch: rejected stale, carrying the current head, retryable.
  const auto stale = log.apply(
      action("C", 2, 0, "message.append", {{"id", "c2"}, {"text", "late"}}));
  EXPECT_FALSE(stale.accepted);
  EXPECT_EQ(stale.error.code, control::ControlErrorCode::ActionStale);
  EXPECT_TRUE(stale.error.retryable);
  ASSERT_TRUE(stale.error.context.has_value());
  EXPECT_EQ(stale.error.context->at("currentHead"), 1u);
  EXPECT_EQ(log.head(), 1u);
  // Precondition invalidation at a matching base is also stale.
  const auto pinned =
      log.apply(action("host", 1, 1, "message.append",
                       {{"id", "p1"}, {"text", "pinned"}, {"pinned", true}}));
  ASSERT_TRUE(pinned.accepted);
  // Host reducer stores payload extra keys? No: the reducer projects id/text
  // only, so retract of p1 sees no "pinned" flag; use a missing id instead.
  const auto missing =
      log.apply(action("D", 1, 2, "message.retract", {{"id", "ghost"}}));
  EXPECT_FALSE(missing.accepted);
  EXPECT_EQ(missing.error.code, control::ControlErrorCode::ActionStale);
  EXPECT_EQ(missing.error.context->at("currentHead"), 2u);
}

TEST(AhpChannel, DegradedChannelIsReadOnly) {
  ChannelLog log = make_log();
  log.set_degraded(true, "stability index advanced incompatibly");
  const auto outcome = log.apply(
      action("C", 1, 0, "message.append", {{"id", "c1"}, {"text", "x"}}));
  EXPECT_FALSE(outcome.accepted);
  EXPECT_EQ(outcome.error.code, control::ControlErrorCode::ValidationFailed);
  EXPECT_NE(outcome.error.message.find("degraded"), std::string::npos);
  EXPECT_EQ(log.head(), 0u);
  log.set_degraded(false);
  EXPECT_TRUE(log.apply(action("C", 1, 0, "message.append",
                               {{"id", "c1"}, {"text", "x"}}))
                  .accepted);
}

TEST(AhpChannel, StateByteBoundRejectsWithoutMutation) {
  ReducerBounds bounds;
  bounds.max_state_bytes = 256;
  ChannelLog log = make_log(std::move(bounds));
  const auto outcome =
      log.apply(action("C", 1, 0, "message.append",
                       {{"id", "big"}, {"text", std::string(4096, 'x')}}));
  EXPECT_FALSE(outcome.accepted);
  EXPECT_EQ(outcome.error.code, control::ControlErrorCode::ValidationFailed);
  EXPECT_EQ(log.head(), 0u);
  EXPECT_EQ(log.state().at("messages").size(), 0u);
}

TEST(AhpChannel, CompactionRetainsBoundedOriginsForIdempotentResubmission) {
  ReducerBounds bounds;
  bounds.max_log_actions = 2;
  bounds.max_compacted_origins = 4;
  ChannelLog log = make_log(std::move(bounds));
  for (std::uint64_t i = 1; i <= 5; ++i) {
    ASSERT_TRUE(
        log.apply(action("C", i, i - 1, "message.append",
                         {{"id", "m" + std::to_string(i)}, {"text", "x"}}))
            .accepted)
        << i;
  }
  EXPECT_EQ(log.head(), 5u);
  // Log auto-compacted at the bound; catch-up is snapshot-first.
  const ChannelCatchUp catch_up = log.catch_up(0);
  EXPECT_EQ(catch_up.snapshot.sequence, 5u);
  EXPECT_EQ(catch_up.snapshot.state, log.state());
  // Resubmitting a compacted origin is an idempotent duplicate: accepted
  // without re-applying or advancing the head.
  const auto duplicate = log.apply(
      action("C", 1, 0, "message.append", {{"id", "m1"}, {"text", "x"}}));
  EXPECT_TRUE(duplicate.accepted);
  EXPECT_TRUE(duplicate.duplicate);
  EXPECT_EQ(log.head(), 5u);
  EXPECT_EQ(log.state().at("messages").size(), 5u);
  // A retained (uncompacted) origin reports its original sequence.
  const auto retained = log.apply(
      action("C", 5, 4, "message.append", {{"id", "m5"}, {"text", "x"}}));
  EXPECT_TRUE(retained.duplicate);
  EXPECT_EQ(retained.action.sequence, 5u);
}

TEST(AhpChannel, PeerMessageRoundTripAndMalformedRejection) {
  ChannelLog log = make_log();
  ASSERT_TRUE(log.apply(action("C", 9, 0, "message.append",
                               {{"id", "c9"}, {"text", "hello"}}))
                  .accepted);

  PeerMessage action_message;
  action_message.type = std::string(PeerMessage::kAction);
  action_message.channel = log.uri();
  action_message.action = log.catch_up(0).actions.at(0);
  const PeerMessage parsed_action =
      PeerMessage::from_json(action_message.to_json());
  ASSERT_TRUE(parsed_action.action.has_value());
  EXPECT_EQ(parsed_action.action->sequence, 1u);
  EXPECT_EQ(parsed_action.action->action.origin, (ActionOrigin{"C", 9}));

  PeerMessage rejected_message;
  rejected_message.type = std::string(PeerMessage::kRejected);
  rejected_message.channel = log.uri();
  rejected_message.origin = ActionOrigin{"C", 10};
  rejected_message.error = stale_action_error(1);
  const PeerMessage parsed_rejected =
      PeerMessage::from_json(rejected_message.to_json());
  ASSERT_TRUE(parsed_rejected.error.has_value());
  EXPECT_EQ(parsed_rejected.error->code,
            control::ControlErrorCode::ActionStale);
  EXPECT_EQ(parsed_rejected.error->context->at("currentHead"), 1u);

  PeerMessage catchup_message;
  catchup_message.type = std::string(PeerMessage::kCatchUp);
  catchup_message.channel = log.uri();
  catchup_message.catch_up = log.catch_up(0);
  const PeerMessage parsed_catchup =
      PeerMessage::from_json(catchup_message.to_json());
  ASSERT_TRUE(parsed_catchup.catch_up.has_value());
  EXPECT_EQ(parsed_catchup.catch_up->snapshot.sequence, 1u);
  EXPECT_EQ(parsed_catchup.catch_up->actions.size(), 1u);

  EXPECT_THROW(
      PeerMessage::from_json({{"type", "ahp.bogus"}, {"channel", "ahp://x"}}),
      AhpError);
  EXPECT_THROW(PeerMessage::from_json(nlohmann::json::array()), AhpError);
  EXPECT_THROW(
      PeerMessage::from_json({{"type", "ahp.action"}, {"channel", "ahp://x"}}),
      AhpError);
  EXPECT_THROW(ChannelAction::from_json({{"kind", "k"}}), AhpError);
}

TEST(AhpChannel, UriAndActionValidationBounds) {
  EXPECT_THROW(make_log().apply(action(std::string(65, 'c'), 1, 0, "k", {})),
               AhpError);
  EXPECT_THROW(ChannelLog("not-ahp", 1, transcript_reducer), AhpError);
  EXPECT_THROW(ChannelLog("ahp://", 1, transcript_reducer), AhpError);
  ChannelLog log = make_log();
  EXPECT_THROW(log.apply(action("C", 1, 0, std::string(65, 'k'), {})),
               AhpError);
  EXPECT_THROW(
      log.apply(action("C", 1, 0, "message.append",
                       {{"id", "x"}, {"text", std::string(70 * 1024, 'y')}})),
      AhpError);
}

} // namespace
} // namespace avui::ahp::test
