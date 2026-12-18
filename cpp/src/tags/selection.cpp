// Named live and frozen selection sets — file 08 §9.4
// (AVUI-TAG-016/017/018).

#include <avui/tags/selection.hpp>

#include <algorithm>
#include <limits>
#include <utility>

#include <avui/core/address.hpp>
#include <avui/runtime/application.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>

namespace avui::tags {

namespace {

std::uint32_t checked_u32(std::size_t value, std::string_view field) {
    if (value > std::numeric_limits<std::uint32_t>::max()) {
        throw SelectionError("selection.schema: '" + std::string(field) +
                             "' exceeds uint32 range (avui.selection/v1)");
    }
    return static_cast<std::uint32_t>(value);
}

std::vector<std::string>
member_ids(const std::vector<SelectionMember>& members) {
    std::vector<std::string> ids;
    ids.reserve(members.size());
    for (const SelectionMember& member : members)
        ids.push_back(member.widget);
    return ids;
}

bool same_membership(const std::vector<SelectionMember>& left,
                     const std::vector<SelectionMember>& right) {
    std::vector<std::string> left_ids = member_ids(left);
    std::vector<std::string> right_ids = member_ids(right);
    std::sort(left_ids.begin(), left_ids.end());
    std::sort(right_ids.begin(), right_ids.end());
    return left_ids == right_ids;
}

std::string compile_failure(const CompileResult& result) {
    for (const Diagnostic& diagnostic : result.diagnostics) {
        if (diagnostic.severity == DiagSeverity::Error) {
            const std::string position =
                diagnostic.position == kNoPosition
                    ? std::string{}
                    : " at " + std::to_string(diagnostic.position);
            return "selection.query: " + diagnostic.code + position + ": " +
                   diagnostic.message;
        }
    }
    return "selection.query: query compilation failed";
}

} // namespace

const char* to_string(SelectionMode mode) noexcept {
    return mode == SelectionMode::Live ? "live" : "frozen";
}

nlohmann::json SelectionMember::to_json() const {
    return nlohmann::json{{"address", address},
                          {"rank", rank},
                          {"reasons", reasons},
                          {"widget", widget}};
}

SelectionSet::SelectionSet(std::string id, std::string name,
                           std::string address, SelectionMode mode,
                           Matcher matcher, Provenance provenance,
                           std::uint64_t created_seq,
                           std::int64_t created_ts_ms, TagIndex& index,
                           SelectionAddressResolver address_resolver)
    : id_(std::move(id)), name_(std::move(name)),
      address_(std::move(address)), mode_(mode), matcher_(std::move(matcher)),
      provenance_(provenance), created_seq_(created_seq),
      created_ts_ms_(created_ts_ms), index_(&index),
      address_resolver_(std::move(address_resolver)) {}

std::vector<SelectionMember>
SelectionSet::resolve_members(const QueryResult& result) const {
    std::vector<SelectionMember> resolved;
    resolved.reserve(result.nodes.size());
    const Address selection_address = ::avui::parse(address_);
    for (const TaggableNode* node : result.nodes) {
        const std::optional<std::size_t> rank = index_->document_rank(*node);
        if (!rank) {
            throw SelectionError(
                "selection.resolve: query returned an unmounted widget '" +
                std::string(node->id()) + "'");
        }
        std::string member_address = address_resolver_(*node);
        Address parsed_member;
        try {
            parsed_member = ::avui::parse(member_address);
        } catch (const AddressError&) {
            throw SelectionError(
                "selection.resolve: widget '" + std::string(node->id()) +
                "' produced invalid address '" + member_address + "'");
        }
        if (parsed_member.app != selection_address.app ||
            parsed_member.object_class() != "widget" ||
            parsed_member.chain.back().second != node->id()) {
            throw SelectionError(
                "selection.resolve: widget '" + std::string(node->id()) +
                "' address does not identify that widget in Application '" +
                selection_address.app + "'");
        }
        member_address = ::avui::to_string(parsed_member);
        resolved.push_back(SelectionMember{
            std::string(node->id()), std::move(member_address),
            matcher_.match_reasons(*node), checked_u32(*rank, "members.rank")});
    }
    (void)checked_u32(resolved.size(), "stats.matched");
    return resolved;
}

void SelectionSet::resolve_initial() {
    QueryResult result = index_->query(matcher_);
    generation_ = result.plan.generation;
    query_plan_ = result.plan;
    members_ = resolve_members(result);
}

void SelectionSet::refresh_live() {
    if (mode_ != SelectionMode::Live ||
        (generation_ == index_->generation() &&
         !matcher_.observes_runtime_state()))
        return;
    QueryResult result = index_->query(matcher_);
    std::vector<SelectionMember> resolved = resolve_members(result);
    if (!same_membership(resolved, members_))
        ++revision_;
    members_ = std::move(resolved);
    generation_ = result.plan.generation;
    query_plan_ = std::move(result.plan);
}

SelectionStats SelectionSet::current_stats() const {
    std::size_t dangling = 0;
    if (mode_ == SelectionMode::Frozen) {
        for (const SelectionMember& member : members_) {
            if (index_->find(member.widget) == nullptr)
                ++dangling;
        }
    }
    return SelectionStats{
        checked_u32(members_.size() - dangling, "stats.matched"),
        checked_u32(dangling, "stats.dangling")};
}

std::uint64_t SelectionSet::revision() {
    refresh_live();
    return revision_;
}

std::uint64_t SelectionSet::generation() {
    refresh_live();
    return generation_;
}

const std::vector<SelectionMember>& SelectionSet::members() {
    refresh_live();
    return members_;
}

SelectionStats SelectionSet::stats() {
    refresh_live();
    return current_stats();
}

const QueryPlan& SelectionSet::query_plan() {
    refresh_live();
    return query_plan_;
}

bool SelectionSet::contains(std::string_view widget_id) {
    refresh_live();
    return std::any_of(members_.begin(), members_.end(),
                       [widget_id](const SelectionMember& member) {
                           return member.widget == widget_id;
                       });
}

nlohmann::json SelectionSet::to_json() {
    refresh_live();
    nlohmann::json serialized_members = nlohmann::json::array();
    for (const SelectionMember& member : members_)
        serialized_members.push_back(member.to_json());
    const SelectionStats current = current_stats();
    return nlohmann::json{
        {"$schema", kSchema},
        {"address", address_},
        {"created", {{"seq", created_seq_}, {"ts_ms", created_ts_ms_}}},
        {"generation", generation_},
        {"id", id_},
        {"members", std::move(serialized_members)},
        {"mode", to_string(mode_)},
        {"name", name_},
        {"provenance", tags::to_string(provenance_)},
        {"query", matcher_.normalized_text()},
        {"revision", revision_},
        {"stats", {{"dangling", current.dangling},
                   {"matched", current.matched}}},
    };
}

SelectionManager::SelectionManager(Application& app, TagIndex& index,
                                   SelectionAddressResolver address_resolver)
    : app_(&app), index_(&index),
      address_resolver_(std::move(address_resolver)) {
    if (!address_resolver_)
        throw SelectionError("selection.registry: address resolver is required");
    if (!app_->claim_selection_manager()) {
        throw SelectionError(
            "selection.registry: Application already has a selection manager");
    }
}

SelectionManager::~SelectionManager() { app_->release_selection_manager(); }

SelectionSet& SelectionManager::create(std::string id, std::string name,
                                       SelectionMode mode,
                                       std::string_view query,
                                       Provenance provenance) {
    if (id.empty() || name.empty()) {
        throw SelectionError(
            "selection.identity: id and name must both be non-empty");
    }
    if (!text::is_valid_utf8(name)) {
        throw SelectionError(
            "selection.identity: name must be well-formed UTF-8");
    }
    if (const SelectionSet* existing = find_by_id(id)) {
        throw SelectionError(
            "selection.duplicate-id: existing claimant {id='" +
            existing->id() + "', name='" + existing->name() +
            "'}, incoming claimant {id='" + id + "', name='" + name + "'}");
    }
    if (const SelectionSet* existing = find_by_name(name)) {
        throw SelectionError(
            "selection.duplicate-name: existing claimant {id='" +
            existing->id() + "', name='" + existing->name() +
            "'}, incoming claimant {id='" + id + "', name='" + name + "'}");
    }

    CompileResult compiled = compile_widget_targeting(query, &index_->types());
    if (!compiled.ok())
        throw SelectionError(text::sanitize(compile_failure(compiled)));

    const std::string address =
        "avui://app/" + encode_segment(app_->app_id()) + "/selection/" +
        encode_segment(id);
    if (!::avui::validate(address)) {
        throw SelectionError("selection.identity: id '" + id +
                             "' cannot form an avui address");
    }

    auto selection = std::unique_ptr<SelectionSet>(new SelectionSet(
        id, name, address, mode, std::move(*compiled.matcher), provenance,
        app_->next_sequence(), app_->clock().now_ms(), *index_,
        address_resolver_));
    selection->resolve_initial();
    SelectionSet& ref = *selection;
    id_by_name_.emplace(name, id);
    by_id_.emplace(std::move(id), std::move(selection));
    return ref;
}

SelectionSet& SelectionManager::live(std::string name, std::string_view query,
                                     Provenance provenance) {
    const std::string id = name;
    return create(id, std::move(name), SelectionMode::Live, query, provenance);
}

SelectionSet& SelectionManager::freeze(std::string name,
                                       std::string_view query,
                                       Provenance provenance) {
    const std::string id = name;
    return create(id, std::move(name), SelectionMode::Frozen, query,
                  provenance);
}

SelectionSet* SelectionManager::find_by_id(std::string_view id) const {
    const auto it = by_id_.find(std::string(id));
    return it == by_id_.end() ? nullptr : it->second.get();
}

SelectionSet* SelectionManager::find_by_name(std::string_view name) const {
    const auto it = id_by_name_.find(std::string(name));
    return it == id_by_name_.end() ? nullptr : find_by_id(it->second);
}

SelectionSet& SelectionManager::at_id(std::string_view id) const {
    SelectionSet* selection = find_by_id(id);
    if (selection == nullptr)
        throw SelectionError("selection.lookup: unknown id '" +
                             std::string(id) + "'");
    return *selection;
}

SelectionSet& SelectionManager::at_name(std::string_view name) const {
    SelectionSet* selection = find_by_name(name);
    if (selection == nullptr)
        throw SelectionError("selection.lookup: unknown name '" +
                             std::string(name) + "'");
    return *selection;
}

std::vector<std::string> SelectionManager::ids() const {
    std::vector<std::string> result;
    result.reserve(by_id_.size());
    for (const auto& [identifier, ignored] : by_id_) {
        (void)ignored;
        result.push_back(identifier);
    }
    return result;
}

bool SelectionManager::remove_by_id(std::string_view id) {
    const auto it = by_id_.find(std::string(id));
    if (it == by_id_.end())
        return false;
    id_by_name_.erase(it->second->name());
    by_id_.erase(it);
    return true;
}

} // namespace avui::tags
