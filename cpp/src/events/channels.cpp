// events/channels.hpp implementation (§5.6.9, AVUI-EVT-013).
#include <avui/events/channels.hpp>

#include <algorithm>

namespace avui::events {
namespace {

// True when the event pattern can match the keyboard category
// (D01:EVT-022): Any, an exact input.key.* name, or a prefix glob covering
// it (`input.*`, `input.key.*`).
bool matches_keyboard(const tags::EventPattern& p) {
    switch (p.kind) {
    case tags::EventPattern::Kind::Any: return true;
    case tags::EventPattern::Kind::Exact:
        return p.value == "input.key.pressed" ||
               p.value == "input.key.unhandled";
    case tags::EventPattern::Kind::PrefixGlob:
        return p.value.empty() || p.value == "input" || p.value == "input.key";
    }
    return true;
}

tags::Diagnostic keyboard_rejection(std::string_view text) {
    return tags::Diagnostic{tags::DiagSeverity::Error,
                            "channel.keyboard",
                            std::string(text),
                            tags::kNoPosition,
                            "keyboard events never travel pub/sub channels",
                            "route keyboard input via avui::events::Router "
                            "(D01:EVT-022)"};
}

} // namespace

ChannelHub::SubscribeResult
ChannelHub::subscribe(Scope& lifetime, std::string_view selector_text,
                      const tags::TypeRegistry* types, Callback callback) {
    SubscribeResult result;
    tags::CombinedResult compiled =
        tags::compile_combined(selector_text, types);
    // Successful compilation may still carry lint warnings (for example an
    // unknown registered type). All selector consumers expose those shared
    // diagnostics; accepting the subscription must not discard them.
    result.diagnostics = std::move(compiled.diagnostics);
    if (!compiled.ok()) {
        return result;
    }
    if (matches_keyboard(compiled.selector->event)) {
        result.diagnostics.push_back(keyboard_rejection(selector_text));
        return result;
    }
    const SubscriptionId id = next_id_++;
    subscriptions_.push_back(
        Subscription{id, std::move(*compiled.selector), std::move(callback)});
    // Lifecycle-scoped (AVUI-EVT-013): cancelled with the scope per file 03
    // §4.4.2 teardown.
    lifetime.on_cleanup([this, id] { unsubscribe(id); });
    result.id = id;
    return result;
}

bool ChannelHub::unsubscribe(SubscriptionId id) {
    const auto it =
        std::find_if(subscriptions_.begin(), subscriptions_.end(),
                     [id](const Subscription& s) { return s.id == id; });
    if (it == subscriptions_.end()) {
        return false;
    }
    subscriptions_.erase(it);
    return true;
}

std::size_t ChannelHub::publish(const Event& event,
                                const tags::TaggableNode* origin) {
    event.validate();
    // Keyboard events are refused: routing is exactly the §5.6.6 chain.
    if (event.type == "input.key.pressed" ||
        event.type == "input.key.unhandled") {
        return 0;
    }
    std::size_t notified = 0;
    // Snapshot: callbacks may unsubscribe (their own scope tearing down).
    const std::vector<Subscription> snapshot = subscriptions_;
    for (const Subscription& s : snapshot) {
        const bool still_registered = std::any_of(
            subscriptions_.begin(), subscriptions_.end(),
            [&](const Subscription& cur) { return cur.id == s.id; });
        if (still_registered && s.selector.matches(event, origin)) {
            s.callback(event, origin);
            ++notified;
        }
    }
    return notified;
}

} // namespace avui::events
