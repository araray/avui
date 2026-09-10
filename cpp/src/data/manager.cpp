// Provider manager implementation — AVUI-DAT-001/003/004/007.
#include <avui/data/manager.hpp>

#include <algorithm>
#include <exception>
#include <limits>

#include <avui/core/address.hpp>
#include <avui/data/buffers.hpp>

#include "i18n_messages.hpp"

namespace avui::data {
namespace {

constexpr std::size_t kAppendConcatMaxRecords = RecordBuffer::kDefaultCapacity;

int quality_rank(SampleQuality quality) {
    switch (quality) {
    case SampleQuality::Good:
        return 0;
    case SampleQuality::Stale:
        return 1;
    case SampleQuality::Degraded:
        return 2;
    case SampleQuality::Error:
        return 3;
    }
    return 0;
}

std::uint64_t metadata_count(const nlohmann::json& metadata,
                             std::string_view key, std::uint64_t fallback = 0) {
    const auto value = metadata.find(std::string(key));
    if (value == metadata.end()) {
        return fallback;
    }
    if (value->is_number_unsigned()) {
        return value->get<std::uint64_t>();
    }
    if (value->is_number_integer()) {
        const std::int64_t number = value->get<std::int64_t>();
        return number >= 0 ? static_cast<std::uint64_t>(number) : fallback;
    }
    return fallback;
}

std::uint64_t saturated_add(std::uint64_t left, std::uint64_t right,
                            bool& saturated) {
    if (right > std::numeric_limits<std::uint64_t>::max() - left) {
        saturated = true;
        return std::numeric_limits<std::uint64_t>::max();
    }
    return left + right;
}

void saturated_increment(std::uint64_t& value) noexcept {
    if (value != std::numeric_limits<std::uint64_t>::max()) {
        ++value;
    }
}

Sample append_concat(const Sample& first, const Sample& latest) {
    Sample combined = latest;
    combined.value = first.value;
    combined.value.insert(combined.value.end(), latest.value.begin(),
                          latest.value.end());
    if (quality_rank(first.quality) > quality_rank(combined.quality)) {
        combined.quality = first.quality;
    }

    nlohmann::json metadata = latest.metadata;
    bool saturated = false;
    metadata["coalesced_batches"] = saturated_add(
        metadata_count(first.metadata, "coalesced_batches", 1),
        metadata_count(latest.metadata, "coalesced_batches", 1), saturated);
    metadata["sequence_first"] =
        metadata_count(first.metadata, "sequence_first", first.sequence);
    metadata["sequence_last"] = latest.sequence;
    metadata["records"] = combined.value.size();
    for (const std::string_view key : {"malformed", "skipped", "short_rows"}) {
        const std::uint64_t count =
            saturated_add(metadata_count(first.metadata, key),
                          metadata_count(latest.metadata, key), saturated);
        if (count > 0) {
            metadata[std::string(key)] = count;
        }
    }
    if (saturated) {
        metadata["counter_saturated"] = true;
    }
    combined.metadata = std::move(metadata);
    return combined;
}

} // namespace

nlohmann::json ProviderManagerCounters::to_json() const {
    return {{"sample_queue_rejected", sample_queue_rejected},
            {"state_queue_rejected", state_queue_rejected},
            {"sample_recovered", sample_recovered},
            {"state_recovered", state_recovered},
            {"ordered_dropped", ordered_dropped},
            {"state_dropped", state_dropped},
            {"flow_pauses", flow_pauses},
            {"flow_resumes", flow_resumes},
            {"flow_deferred", flow_deferred},
            {"sample_callback_failures", sample_callback_failures},
            {"state_callback_failures", state_callback_failures},
            {"state_observer_failures", state_observer_failures}};
}

ProviderManager::ProviderManager(Application& app)
    : app_(app),
      emitter_([this] { return app_.next_sequence(); }, app.clock(),
               "runtime:provider-manager") {}

ProviderManager::~ProviderManager() noexcept {
    *alive_ = false;
    state_observer_ = {};
    for (auto& [id, entry] : providers_) {
        (void)id;
        discard_pending_samples(entry);
        entry.sample_subs.clear();
        entry.state_subs.clear();
    }
    try {
        shutdown();
    } catch (...) {
        // Destruction is a best-effort cleanup boundary. Explicit shutdown
        // reports failures; a destructor must never terminate the process.
    }
    for (auto& [id, entry] : providers_) {
        (void)id;
        if (entry.fanout_timer != 0) {
            app_.scheduler().cancel(entry.fanout_timer);
            entry.fanout_timer = 0;
        }
    }
}

void ProviderManager::add(std::unique_ptr<Provider> provider) {
    if (provider == nullptr) {
        throw ProviderError("-", "register null provider", "-");
    }
    const std::string id = provider->id();
    if (shutdown_) {
        throw ProviderError("-", "register after manager shutdown", id);
    }
    if (app_.root_scope().torn_down()) {
        throw ProviderError("-", "register after application scope teardown",
                            id);
    }
    if (providers_.count(id) != 0) {
        // Duplicate acquisition requires an explicitly declared second
        // provider instance with its own identity (D01:DAT-022).
        throw ProviderError("CREATED", "register (duplicate id)", id);
    }
    // Assign the avui:// address (file 02 §3.5); validate the round-trip so
    // an id that cannot survive segment encoding fails at registration.
    const std::string address = "avui://app/" + encode_segment(app_.app_id()) +
                                "/provider/" + encode_segment(id);
    if (!::avui::validate(address)) {
        throw ProviderError("CREATED", "register (id not address-safe)", id);
    }
    provider->set_address(address);
    Entry entry;
    entry.provider = std::move(provider);
    entry.scope =
        &app_.root_scope().create_child(ScopeKind::Provider, "provider:" + id);
    providers_.emplace(id, std::move(entry));
}

Provider* ProviderManager::lookup(std::string_view id) const {
    const auto it = providers_.find(std::string(id));
    return it == providers_.end() ? nullptr : it->second.provider.get();
}

std::string ProviderManager::address_of(std::string_view id) const {
    const Provider* p = lookup(id);
    if (p == nullptr) {
        throw ProviderError("-", "address lookup (unknown provider)",
                            std::string(id));
    }
    return p->address();
}

std::vector<std::string> ProviderManager::provider_ids() const {
    std::vector<std::string> ids;
    ids.reserve(providers_.size());
    for (const auto& [id, entry] : providers_) {
        ids.push_back(id);
    }
    return ids;
}

ProviderManager::Entry& ProviderManager::entry_of(std::string_view id) {
    auto it = providers_.find(std::string(id));
    if (it == providers_.end()) {
        throw ProviderError("-", "access (unknown provider)", std::string(id));
    }
    return it->second;
}

ProviderManager::Entry& ProviderManager::entry_of(const Provider& provider) {
    return entry_of(provider.id());
}

ProviderContext ProviderManager::make_context(Entry& entry) {
    ProviderContext ctx;
    ctx.scheduler = &app_.scheduler();
    ctx.queue = &app_.queue();
    ctx.scope = entry.scope;
    ctx.uniform = [this] {
        return std::uniform_real_distribution<double>(0.0, 1.0)(jitter_engine_);
    };
    ctx.on_state_change = [this](Provider& p, const ProviderStateChange& c) {
        publish_state_change(p, c);
    };
    ctx.on_deliver = [this](Provider& p, PollResult result) {
        publish_sample(p, std::move(result));
    };
    return ctx;
}

void ProviderManager::start(std::string_view id) {
    if (shutdown_) {
        throw ProviderError("-", "start after manager shutdown",
                            std::string(id));
    }
    if (app_.root_scope().torn_down()) {
        throw ProviderError("-", "start after application scope teardown",
                            std::string(id));
    }
    Entry& entry = entry_of(id);
    Provider& p = *entry.provider;
    if (p.state() == ProviderState::STOPPED) {
        // Explicit re-start (Table 7.3): fresh acquisition cycle — a fresh
        // provider scope replaces the cancelled one (the torn-down scope
        // stays as an inert child of the root scope; the M0 Scope has no
        // remove-child, same caveat as M3a widget scopes).
        entry.scope = &app_.root_scope().create_child(ScopeKind::Provider,
                                                      "provider:" + p.id());
    }
    p.start(make_context(entry));
}

void ProviderManager::stop(std::string_view id, std::string reason) {
    Entry& entry = entry_of(id);
    std::exception_ptr failure;
    try {
        entry.provider->stop(std::move(reason));
    } catch (...) {
        failure = std::current_exception();
    }
    discard_pending_samples(entry);
    try {
        maybe_cancel_fanout_recovery(entry);
    } catch (...) {
        if (!failure) {
            failure = std::current_exception();
        }
    }
    // The application root owns provider scopes. A normal application
    // shutdown tears down and destroys those children before an embedding
    // necessarily destroys its ProviderManager. The provider's registered
    // scope cleanup has already stopped it in that state, so consult the
    // still-live root marker before touching the non-owning child pointer
    // (AVUI-RUN-035/036, AVUI-DAT-003).
    if (!app_.root_scope().torn_down() && entry.scope != nullptr &&
        !entry.scope->torn_down()) {
        try {
            entry.scope->teardown();
        } catch (...) {
            if (!failure) {
                failure = std::current_exception();
            }
        }
    }
    if (app_.root_scope().torn_down()) {
        entry.scope = nullptr;
    }
    if (failure) {
        std::rethrow_exception(failure);
    }
}

void ProviderManager::discard_pending_samples(Entry& entry) {
    if (entry.pending.has_value()) {
        entry.provider->note_dropped_post();
    }
    for (std::size_t index = 0; index < entry.ordered_samples.size(); ++index) {
        entry.provider->note_dropped_post();
    }
    entry.pending.reset();
    entry.append_concat_sealed = false;
    entry.ordered_samples.clear();
    for (auto& subscription : entry.sample_subs) {
        if (subscription.deferred.has_value()) {
            entry.provider->note_dropped_post();
            subscription.deferred.reset();
        }
    }
}

ProviderRefreshResult ProviderManager::request_refresh(std::string_view id) {
    if (shutdown_ || app_.root_scope().torn_down()) {
        return ProviderRefreshResult::failed(
            l10n::translate("data.provider.manager_shutdown"));
    }
    Entry& entry = entry_of(id);
    Provider& provider = *entry.provider;
    if (!provider.supports_manual_refresh()) {
        return ProviderRefreshResult::failed(l10n::translate(
            "data.provider.not_manually_refreshable",
            {{"provider", i18n::Argument::text("'" + provider.id() + "'")}}));
    }
    if (provider.state() == ProviderState::CREATED ||
        provider.state() == ProviderState::STOPPED) {
        start(id);
    }
    return provider.request_refresh();
}

void ProviderManager::start_all() {
    for (const auto& id : provider_ids()) {
        start(id);
    }
}

void ProviderManager::stop_all() {
    std::exception_ptr failure;
    for (const auto& id : provider_ids()) {
        try {
            stop(id);
        } catch (...) {
            if (!failure) {
                failure = std::current_exception();
            }
        }
    }
    if (failure) {
        std::rethrow_exception(failure);
    }
}

void ProviderManager::shutdown() {
    if (shutdown_) {
        return;
    }
    shutdown_ = true;
    stop_all();
}

ProviderManager::SubscriptionId
ProviderManager::subscribe(std::string_view provider_id,
                           std::function<void(const Sample&)> callback) {
    Entry& entry = entry_of(provider_id);
    if (!callback) {
        throw ProviderError(to_string(entry.provider->state()),
                            "subscribe empty sample callback",
                            entry.provider->id());
    }
    const SubscriptionId id = next_subscription_id();
    entry.sample_subs.push_back(Entry::SampleSubscription{
        id,
        [callback = std::move(callback)](const Sample& sample) {
            callback(sample);
            return SampleDisposition::Accepted;
        },
        std::nullopt});
    return id;
}

ProviderManager::SubscriptionId ProviderManager::subscribe_flow(
    std::string_view provider_id,
    std::function<SampleDisposition(const Sample&)> callback) {
    Entry& entry = entry_of(provider_id);
    if (!callback) {
        throw ProviderError(to_string(entry.provider->state()),
                            "subscribe empty flow callback",
                            entry.provider->id());
    }
    if (!entry.provider->supports_flow_control()) {
        throw ProviderError(to_string(entry.provider->state()),
                            "subscribe with pause-upstream (flow control "
                            "unsupported)",
                            entry.provider->id());
    }
    const SubscriptionId id = next_subscription_id();
    entry.sample_subs.push_back(
        Entry::SampleSubscription{id, std::move(callback), std::nullopt});
    return id;
}

bool ProviderManager::resume(SubscriptionId id) {
    for (auto& [provider_id, entry] : providers_) {
        (void)provider_id;
        auto found =
            std::find_if(entry.sample_subs.begin(), entry.sample_subs.end(),
                         [id](const Entry::SampleSubscription& sub) {
                             return sub.id == id;
                         });
        if (found == entry.sample_subs.end() || !found->deferred.has_value()) {
            continue;
        }
        const Sample sample = *found->deferred;
        const auto callback = found->callback;
        SampleDisposition disposition = SampleDisposition::Accepted;
        try {
            disposition = callback(sample);
        } catch (...) {
            saturated_increment(counters_.sample_callback_failures);
        }
        if (entry.provider->state() == ProviderState::STOPPING ||
            entry.provider->state() == ProviderState::STOPPED) {
            return false;
        }
        if (disposition == SampleDisposition::Pause) {
            return false;
        }
        found = std::find_if(entry.sample_subs.begin(), entry.sample_subs.end(),
                             [id](const Entry::SampleSubscription& sub) {
                                 return sub.id == id;
                             });
        if (found != entry.sample_subs.end()) {
            found->deferred.reset();
        }
        resume_provider_if_clear(entry);
        return true;
    }
    return false;
}

ProviderManager::SubscriptionId
ProviderManager::subscribe_state(std::string_view provider_id,
                                 std::function<void(const Event&)> callback) {
    Entry& entry = entry_of(provider_id);
    if (!callback) {
        throw ProviderError(to_string(entry.provider->state()),
                            "subscribe empty state callback",
                            entry.provider->id());
    }
    const SubscriptionId id = next_subscription_id();
    entry.state_subs.emplace_back(id, std::move(callback));
    return id;
}

ProviderManager::SubscriptionId ProviderManager::next_subscription_id() {
    if (next_sub_id_ == 0) {
        throw ProviderError("-", "allocate subscription id (exhausted)", "*");
    }
    const SubscriptionId id = next_sub_id_;
    if (next_sub_id_ == std::numeric_limits<SubscriptionId>::max()) {
        next_sub_id_ = 0;
    } else {
        ++next_sub_id_;
    }
    return id;
}

bool ProviderManager::unsubscribe(SubscriptionId id) {
    for (auto& [pid, entry] : providers_) {
        (void)pid;
        const auto sample =
            std::find_if(entry.sample_subs.begin(), entry.sample_subs.end(),
                         [id](const Entry::SampleSubscription& sub) {
                             return sub.id == id;
                         });
        if (sample != entry.sample_subs.end()) {
            entry.sample_subs.erase(sample);
            resume_provider_if_clear(entry);
            return true;
        }
        const auto state =
            std::find_if(entry.state_subs.begin(), entry.state_subs.end(),
                         [id](const auto& sub) { return sub.first == id; });
        if (state != entry.state_subs.end()) {
            entry.state_subs.erase(state);
            return true;
        }
    }
    return false;
}

void ProviderManager::publish_state_change(Provider& provider,
                                           const ProviderStateChange& change) {
    // AVUI-DAT-007: every transition publishes provider.state.changed with
    // the provider address, previous/current state, reason code, and error
    // digest where applicable.
    Entry& entry = entry_of(provider);
    if (change.to == ProviderState::STOPPED) {
        discard_pending_samples(entry);
    }
    if (entry.pending_states.size() == kProviderStateFanoutCapacity) {
        entry.pending_states.pop_front();
        entry.provider->note_dropped_post();
        saturated_increment(counters_.state_dropped);
    }
    nlohmann::json payload = {
        {"provider", provider.address()},
        {"provider_id", provider.id()},
        {"from", json_spelling(change.from)},
        {"to", json_spelling(change.to)},
        {"reason", change.reason},
        {"error", change.error_digest.empty()
                      ? nlohmann::json(nullptr)
                      : nlohmann::json(change.error_digest)},
        {"restarts", change.restart_count}};
    if (change.to == ProviderState::STOPPED) {
        payload["counters"] = provider.counters().to_json();
    }
    const Event event =
        emitter_.emit("provider.state.changed", payload, provider.address());
    const auto state_observer = state_observer_;
    if (state_observer) {
        try {
            state_observer(event);
        } catch (...) {
            saturated_increment(counters_.state_observer_failures);
        }
    }
    // The bindable fan-out rides lane 2 like every provider-originated
    // delivery (AVUI-DAT-001).
    if (entry.state_subs.empty()) {
        return;
    }
    entry.pending_states.push_back(event);
    post_state_fanout(provider.id());
    arm_fanout_recovery(provider.id());
}

void ProviderManager::post_state_fanout(std::string_view provider_id) {
    Entry& entry = entry_of(provider_id);
    if (entry.pending_states.empty()) {
        return;
    }
    const std::uint64_t expected_sequence = entry.pending_states.back().seq;
    const std::string id(provider_id);
    std::weak_ptr<bool> alive(alive_);
    Message message;
    message.lane = Lane::Provider;
    message.fn = [this, alive, id, expected_sequence] {
        auto keep = alive.lock();
        if (keep && *keep) {
            deliver_state_fanout(id, false, expected_sequence);
        }
    };
    if (app_.queue().post(std::move(message)) == PostResult::Rejected) {
        saturated_increment(counters_.state_queue_rejected);
    }
}

void ProviderManager::deliver_state_fanout(std::string_view provider_id,
                                           bool recovered,
                                           std::uint64_t expected_sequence) {
    auto found = providers_.find(std::string(provider_id));
    if (found == providers_.end()) {
        return;
    }
    Entry& entry = found->second;
    if (!recovered && (entry.pending_states.empty() ||
                       entry.pending_states.front().seq != expected_sequence)) {
        return;
    }
    std::vector<Event> events;
    const std::size_t take =
        recovered ? entry.pending_states.size() : std::size_t{1};
    events.reserve(take);
    for (std::size_t index = 0; index < take; ++index) {
        events.push_back(std::move(entry.pending_states.front()));
        entry.pending_states.pop_front();
    }
    if (recovered && !events.empty()) {
        saturated_increment(counters_.state_recovered);
    }
    for (const Event& event : events) {
        const auto subscribers = entry.state_subs;
        for (const auto& [subscription_id, callback] : subscribers) {
            (void)subscription_id;
            try {
                callback(event);
            } catch (...) {
                saturated_increment(counters_.state_callback_failures);
            }
        }
    }
    maybe_cancel_fanout_recovery(entry);
}

std::uint64_t ProviderManager::enqueue_ordered_sample(Entry& entry,
                                                      Sample sample) {
    if (entry.ordered_samples.size() == kProviderOrderedFanoutCapacity) {
        entry.ordered_samples.pop_front();
        entry.provider->note_dropped_post();
        saturated_increment(counters_.ordered_dropped);
    }
    const std::uint64_t sequence = sample.sequence;
    entry.ordered_samples.push_back(std::move(sample));
    return sequence;
}

void ProviderManager::post_ordered_fanout(std::string_view provider_id,
                                          std::uint64_t expected_sequence) {
    Entry& entry = entry_of(provider_id);
    if (entry.ordered_samples.empty()) {
        return;
    }
    const std::string id(provider_id);
    std::weak_ptr<bool> alive(alive_);
    Message message;
    message.lane = Lane::Provider;
    message.fn = [this, alive, id, expected_sequence] {
        auto keep = alive.lock();
        if (keep && *keep) {
            deliver_ordered_fanout(id, false, expected_sequence);
        }
    };
    if (app_.queue().post(std::move(message)) == PostResult::Rejected) {
        saturated_increment(counters_.sample_queue_rejected);
    }
}

void ProviderManager::deliver_ordered_fanout(std::string_view provider_id,
                                             bool recovered,
                                             std::uint64_t expected_sequence) {
    auto found = providers_.find(std::string(provider_id));
    if (found == providers_.end()) {
        return;
    }
    Entry& entry = found->second;
    if (entry.provider->flow_paused() || entry.pending.has_value()) {
        maybe_cancel_fanout_recovery(entry);
        return;
    }
    if (!recovered &&
        (entry.ordered_samples.empty() ||
         entry.ordered_samples.front().sequence != expected_sequence)) {
        return;
    }

    const std::size_t take = recovered ? std::min(kProviderOrderedFanoutBatch,
                                                  entry.ordered_samples.size())
                                       : std::size_t{1};
    bool delivered = false;
    for (std::size_t index = 0; index < take; ++index) {
        if (entry.provider->flow_paused()) {
            break;
        }
        Sample sample = std::move(entry.ordered_samples.front());
        entry.ordered_samples.pop_front();
        if (entry.provider->state() == ProviderState::STOPPING ||
            entry.provider->state() == ProviderState::STOPPED) {
            entry.provider->note_dropped_post();
            continue;
        }
        entry.provider->note_sample_posted();
        fanout_sample(entry, sample);
        delivered = true;
    }
    if (recovered && delivered) {
        saturated_increment(counters_.sample_recovered);
    }
    maybe_cancel_fanout_recovery(entry);
}

void ProviderManager::deliver_pending_sample(std::string_view provider_id,
                                             bool recovered) {
    auto found = providers_.find(std::string(provider_id));
    if (found == providers_.end() || !found->second.pending.has_value()) {
        return;
    }
    Entry& entry = found->second;
    if (entry.provider->flow_paused()) {
        maybe_cancel_fanout_recovery(entry);
        return;
    }
    Sample sample = std::move(*entry.pending);
    entry.pending.reset();
    entry.append_concat_sealed = false;
    if (entry.provider->state() == ProviderState::STOPPING ||
        entry.provider->state() == ProviderState::STOPPED) {
        entry.provider->note_dropped_post();
    } else {
        if (recovered) {
            saturated_increment(counters_.sample_recovered);
        }
        entry.provider->note_sample_posted();
        fanout_sample(entry, sample);
    }
    maybe_cancel_fanout_recovery(entry);
}

void ProviderManager::fanout_sample(Entry& entry, const Sample& sample) {
    std::vector<SubscriptionId> ids;
    ids.reserve(entry.sample_subs.size());
    for (const auto& sub : entry.sample_subs) {
        ids.push_back(sub.id);
    }
    for (const SubscriptionId id : ids) {
        auto found =
            std::find_if(entry.sample_subs.begin(), entry.sample_subs.end(),
                         [id](const Entry::SampleSubscription& sub) {
                             return sub.id == id;
                         });
        if (found == entry.sample_subs.end()) {
            continue;
        }
        if (found->deferred.has_value()) {
            // A flow-controlled provider cannot legally produce another
            // sample until this subscription resumes.
            entry.provider->note_dropped_post();
            continue;
        }
        const auto callback = found->callback;
        SampleDisposition disposition = SampleDisposition::Accepted;
        try {
            disposition = callback(sample);
        } catch (...) {
            saturated_increment(counters_.sample_callback_failures);
        }
        if (entry.provider->state() == ProviderState::STOPPING ||
            entry.provider->state() == ProviderState::STOPPED) {
            return;
        }
        if (disposition != SampleDisposition::Pause) {
            continue;
        }
        found = std::find_if(entry.sample_subs.begin(), entry.sample_subs.end(),
                             [id](const Entry::SampleSubscription& sub) {
                                 return sub.id == id;
                             });
        if (found == entry.sample_subs.end()) {
            continue;
        }
        found->deferred = sample;
        saturated_increment(counters_.flow_deferred);
        if (!entry.provider->flow_paused() && entry.provider->pause_flow()) {
            saturated_increment(counters_.flow_pauses);
        }
    }
}

void ProviderManager::resume_provider_if_clear(Entry& entry) {
    const bool blocked =
        std::any_of(entry.sample_subs.begin(), entry.sample_subs.end(),
                    [](const Entry::SampleSubscription& sub) {
                        return sub.deferred.has_value();
                    });
    if (!blocked && entry.provider->flow_paused() &&
        entry.provider->resume_flow()) {
        saturated_increment(counters_.flow_resumes);
        post_resumed_fanout(entry.provider->id());
    }
}

void ProviderManager::post_resumed_fanout(std::string_view provider_id) {
    Entry& entry = entry_of(provider_id);
    if (!entry.pending.has_value() && entry.ordered_samples.empty()) {
        return;
    }
    const std::string id(provider_id);
    std::weak_ptr<bool> alive(alive_);
    Message message;
    message.lane = Lane::Provider;
    message.coalesce_key = "provider-resumed:" + id;
    message.fn = [this, alive, id] {
        auto keep = alive.lock();
        if (keep && *keep) {
            deliver_resumed_fanout(id);
        }
    };
    if (app_.queue().post(std::move(message)) == PostResult::Rejected) {
        saturated_increment(counters_.sample_queue_rejected);
    }
    arm_fanout_recovery(id);
}

void ProviderManager::deliver_resumed_fanout(std::string_view provider_id) {
    auto found = providers_.find(std::string(provider_id));
    if (found == providers_.end() || found->second.provider->flow_paused()) {
        return;
    }
    Entry& entry = found->second;
    if (entry.pending.has_value()) {
        deliver_pending_sample(provider_id, true);
    }
    if (!entry.provider->flow_paused() && !entry.ordered_samples.empty() &&
        !entry.pending.has_value()) {
        deliver_ordered_fanout(provider_id, true);
    }
    arm_fanout_recovery(provider_id);
}

void ProviderManager::arm_fanout_recovery(std::string_view provider_id) {
    Entry& entry = entry_of(provider_id);
    const bool samples_recoverable =
        !entry.provider->flow_paused() &&
        (entry.pending.has_value() || !entry.ordered_samples.empty());
    if (entry.fanout_timer != 0 ||
        (!samples_recoverable && entry.pending_states.empty())) {
        return;
    }
    const std::string id(provider_id);
    std::weak_ptr<bool> alive(alive_);
    entry.fanout_timer = app_.scheduler().call_later(
        kProviderFanoutRecoveryMs, [this, alive, id] {
            auto keep = alive.lock();
            if (keep && *keep) {
                recover_fanout(id);
            }
        }, entry.scope);
}

void ProviderManager::maybe_cancel_fanout_recovery(Entry& entry) {
    const bool samples_recoverable =
        !entry.provider->flow_paused() &&
        (entry.pending.has_value() || !entry.ordered_samples.empty());
    if (entry.fanout_timer == 0 || samples_recoverable ||
        !entry.pending_states.empty()) {
        return;
    }
    // Once a due timer has moved to lane 3 it can no longer be cancelled.
    // Keep its id until that harmless callback runs so a second timer is not
    // armed and then accidentally cleared by the first callback.
    if (app_.scheduler().cancel(entry.fanout_timer)) {
        entry.fanout_timer = 0;
    }
}

void ProviderManager::recover_fanout(std::string_view provider_id) {
    auto found = providers_.find(std::string(provider_id));
    if (found == providers_.end()) {
        return;
    }
    Entry& entry = found->second;
    entry.fanout_timer = 0;
    if (!entry.pending_states.empty()) {
        deliver_state_fanout(provider_id, true);
    }
    if (!entry.provider->flow_paused() && entry.pending.has_value()) {
        deliver_pending_sample(provider_id, true);
    }
    if (!entry.provider->flow_paused() && !entry.ordered_samples.empty() &&
        !entry.pending.has_value()) {
        deliver_ordered_fanout(provider_id, true);
    }
    arm_fanout_recovery(provider_id);
}

void ProviderManager::publish_sample(Provider& provider, PollResult result) {
    Entry& entry = entry_of(provider);
    // Table 7.3 STOPPING cleanup: queue posts from the provider's context
    // are rejected after stop (counted, never delivered).
    if (provider.state() == ProviderState::STOPPING ||
        provider.state() == ProviderState::STOPPED) {
        provider.note_dropped_post();
        return;
    }

    // The manager normalizes envelope wrapping + error classification
    // (§7.1.1): quality is assigned from lifecycle state and the result
    // (Table 7.5).
    Sample sample;
    sample.value = result.value;
    sample.timestamp_ms = app_.clock().now_ms(); // monotonic (AVUI-DAT-009)
    sample.sequence = provider.next_sequence();
    sample.source_id = provider.address();
    sample.quality = !result.ok        ? SampleQuality::Error
                     : result.degraded ? SampleQuality::Degraded
                                       : SampleQuality::Good;
    sample.metadata = result.metadata.is_object() ? result.metadata
                                                  : nlohmann::json::object();
    if (result.exit_code.has_value()) {
        sample.metadata["exit_code"] = *result.exit_code;
    }
    if (result.duration_ms.has_value()) {
        sample.metadata["duration_ms"] = *result.duration_ms;
    }
    if (result.malformed > 0) {
        sample.metadata["malformed"] = result.malformed;
    }
    if (!result.ok) {
        sample.metadata["error"] = result.error;
    }

    if (entry.sample_subs.empty()) {
        return; // no consumers: the acquisition still ran (AVUI-DAT-004)
    }

    const std::string id = provider.id();
    std::optional<std::uint64_t> ordered_sequence;
    if (provider.config().coalesce == CoalesceMode::LatestValue) {
        // Latest-value coalescing (Table 7.9 `coalesce`): the pending slot
        // always carries the NEWEST envelope, so a coalesced post upgrades
        // the queued delivery instead of resurrecting a stale one.
        entry.pending = sample;
        std::weak_ptr<bool> alive(alive_);
        Message message;
        message.lane = Lane::Provider;
        message.coalesce_key = "provider-sample:" + id;
        message.fn = [this, alive, id] {
            auto keep = alive.lock();
            if (keep && *keep) {
                deliver_pending_sample(id, false);
            }
        };
        if (app_.queue().post(std::move(message)) == PostResult::Rejected) {
            saturated_increment(counters_.sample_queue_rejected);
        }
        arm_fanout_recovery(id);
        return;
    } else if (provider.config().coalesce == CoalesceMode::AppendConcat &&
               sample.value.is_array()) {
        bool use_pending = false;
        if (!entry.ordered_samples.empty()) {
            ordered_sequence = enqueue_ordered_sample(entry, std::move(sample));
        } else if (!entry.pending.has_value()) {
            entry.pending = sample;
            entry.append_concat_sealed =
                sample.value.size() >= kAppendConcatMaxRecords;
            use_pending = true;
        } else if (!entry.append_concat_sealed) {
            const std::size_t pending_size = entry.pending->value.size();
            const std::size_t incoming_size = sample.value.size();
            if (pending_size <= kAppendConcatMaxRecords &&
                incoming_size <= kAppendConcatMaxRecords - pending_size) {
                entry.pending = append_concat(*entry.pending, sample);
                entry.append_concat_sealed =
                    entry.pending->value.size() >= kAppendConcatMaxRecords;
                use_pending = true;
            } else {
                entry.append_concat_sealed = true;
                ordered_sequence =
                    enqueue_ordered_sample(entry, std::move(sample));
            }
        } else {
            ordered_sequence = enqueue_ordered_sample(entry, std::move(sample));
        }
        if (use_pending) {
            std::weak_ptr<bool> alive(alive_);
            Message message;
            message.lane = Lane::Provider;
            message.coalesce_key = "provider-batch:" + id;
            message.fn = [this, alive, id] {
                auto keep = alive.lock();
                if (keep && *keep) {
                    deliver_pending_sample(id, false);
                }
            };
            if (app_.queue().post(std::move(message)) == PostResult::Rejected) {
                saturated_increment(counters_.sample_queue_rejected);
            }
        }
    } else {
        ordered_sequence = enqueue_ordered_sample(entry, std::move(sample));
    }
    if (ordered_sequence.has_value()) {
        post_ordered_fanout(id, *ordered_sequence);
    }
    arm_fanout_recovery(id);
}

} // namespace avui::data
