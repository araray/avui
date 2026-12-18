// Named live and frozen selection sets — file 08 §9.4
// (AVUI-TAG-016/017/018).
//
// A SelectionManager is the Application-scoped registry. It compiles every
// query through the shared bounded predicate core, captures stable widget
// IDs in document order, and stamps creation from the Application sequence
// and monotonic-clock domains. Live sets lazily re-resolve when the tag-index
// generation changes; frozen sets preserve their captured membership and
// report later unmounts as dangling.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/tags/index.hpp>
#include <avui/tags/tag.hpp>

namespace avui {

class Application;

namespace tags {

enum class SelectionMode : std::uint8_t { Live, Frozen };
const char* to_string(SelectionMode mode) noexcept;

class SelectionError : public Error {
public:
    explicit SelectionError(std::string message)
        : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.widget_error";
            options.scope = ErrorScope::Widget;
            options.remediation = "Correct the widget identity, state, or tree operation.";
            return options;
        }()) {}
};

struct SelectionMember {
    std::string widget;
    std::string address;
    std::vector<std::string> reasons;
    std::uint32_t rank = 0;

    nlohmann::json to_json() const;
};

struct SelectionStats {
    std::uint32_t matched = 0;
    std::uint32_t dangling = 0;
};

// Resolves the canonical control address for a mounted node. The tag layer
// deliberately stays independent of Widget/WidgetTree; a widget host passes
// `[](const TaggableNode& n) { return static_cast<const Widget&>(n).address(); }`.
using SelectionAddressResolver =
    std::function<std::string(const TaggableNode&)>;

class SelectionSet {
public:
    static constexpr std::string_view kSchema = "avui.selection/v1";

    SelectionSet(const SelectionSet&) = delete;
    SelectionSet& operator=(const SelectionSet&) = delete;
    SelectionSet(SelectionSet&&) = delete;
    SelectionSet& operator=(SelectionSet&&) = delete;

    const std::string& id() const noexcept { return id_; }
    const std::string& name() const noexcept { return name_; }
    const std::string& address() const noexcept { return address_; }
    SelectionMode mode() const noexcept { return mode_; }
    const std::string& query() const noexcept {
        return matcher_.normalized_text();
    }
    Provenance provenance() const noexcept { return provenance_; }
    std::uint64_t created_sequence() const noexcept { return created_seq_; }
    std::int64_t created_timestamp_ms() const noexcept {
        return created_ts_ms_;
    }

    // Live-set observation points. Index-only matchers re-resolve at most
    // once per index generation; pseudo-state matchers re-evaluate on each
    // observation because focus and interaction state can change without an
    // index mutation. Frozen membership never changes; stats still count
    // nodes that have subsequently unmounted as dangling.
    std::uint64_t revision();
    std::uint64_t generation();
    const std::vector<SelectionMember>& members();
    SelectionStats stats();
    const QueryPlan& query_plan();
    bool contains(std::string_view widget_id);
    nlohmann::json to_json();

private:
    friend class SelectionManager;

    SelectionSet(std::string id, std::string name, std::string address,
                 SelectionMode mode, Matcher matcher, Provenance provenance,
                 std::uint64_t created_seq, std::int64_t created_ts_ms,
                 TagIndex& index, SelectionAddressResolver address_resolver);

    std::vector<SelectionMember>
    resolve_members(const QueryResult& result) const;
    void resolve_initial();
    void refresh_live();
    SelectionStats current_stats() const;

    std::string id_;
    std::string name_;
    std::string address_;
    SelectionMode mode_ = SelectionMode::Frozen;
    Matcher matcher_;
    Provenance provenance_ = Provenance::Code;
    std::uint64_t created_seq_ = 0;
    std::int64_t created_ts_ms_ = 0;
    TagIndex* index_ = nullptr;
    SelectionAddressResolver address_resolver_;
    std::uint64_t revision_ = 0;
    std::uint64_t generation_ = 0;
    std::vector<SelectionMember> members_;
    QueryPlan query_plan_;
};

class SelectionManager {
public:
    // `app` and `index` must outlive the manager. An Application admits one
    // manager at a time so name/ID uniqueness cannot be split across
    // competing registries.
    SelectionManager(Application& app, TagIndex& index,
                     SelectionAddressResolver address_resolver);
    ~SelectionManager();

    SelectionManager(const SelectionManager&) = delete;
    SelectionManager& operator=(const SelectionManager&) = delete;
    SelectionManager(SelectionManager&&) = delete;
    SelectionManager& operator=(SelectionManager&&) = delete;

    SelectionSet& create(std::string id, std::string name,
                         SelectionMode mode, std::string_view query,
                         Provenance provenance = Provenance::Code);
    SelectionSet& live(std::string name, std::string_view query,
                       Provenance provenance = Provenance::Code);
    SelectionSet& freeze(std::string name, std::string_view query,
                         Provenance provenance = Provenance::Code);

    SelectionSet* find_by_id(std::string_view id) const;
    SelectionSet* find_by_name(std::string_view name) const;
    SelectionSet& at_id(std::string_view id) const;
    SelectionSet& at_name(std::string_view name) const;
    bool remove_by_id(std::string_view id);
    std::vector<std::string> ids() const;
    std::size_t size() const noexcept { return by_id_.size(); }

private:
    Application* app_ = nullptr;
    TagIndex* index_ = nullptr;
    SelectionAddressResolver address_resolver_;
    std::map<std::string, std::unique_ptr<SelectionSet>> by_id_;
    std::map<std::string, std::string> id_by_name_;
};

} // namespace tags
} // namespace avui
