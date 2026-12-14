// Composed operations catalog for the ordinary CommandPalette — file 09
// §10.5.3 (ungated portion of AVUI-AGT-023).
//
// The catalog projects command metadata, live providers, and mounted widgets
// into one bounded KeyedListModel. Every object is matched by the shared file
// 08 predicate engine; the palette therefore does not own a second selector
// grammar. Only provider/safe-exposed commands surface (AVUI-CMD-010);
// local-only commands stay addressable but invisible. Command enablement is
// queried without execution and disabled rows remain present with an exact
// reason. Declared capabilities remain searchable and the optional command
// policy routes unmet authority through the shared approval registry before
// an audited invocation.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <set>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/data/models.hpp>
#include <avui/tags/predicate.hpp>

namespace avui {
class WidgetTree;
namespace control {
class ApprovalRegistry;
class AuditLog;
}
namespace data {
class ProviderManager;
}
namespace widgets {

class CommandPalette;

inline constexpr std::size_t kDefaultOperationsRecentCapacity = 20;
inline constexpr std::size_t kMaxOperationsRecentCapacity = 256;
inline constexpr std::size_t kDefaultOperationsCatalogItems = 64;
inline constexpr std::size_t kMaxOperationsCatalogItems = 65'536;

enum class OperationObjectKind : std::uint8_t {
    Command,
    Provider,
    Widget,
};

const char* to_string(OperationObjectKind kind) noexcept;

struct OperationsPaletteOptions {
    std::size_t recent_capacity = kDefaultOperationsRecentCapacity;
    std::size_t max_items = kDefaultOperationsCatalogItems;
};

struct OperationsPaletteProjection {
    std::vector<nlohmann::json> records;
    std::vector<tags::Diagnostic> diagnostics;
    std::size_t command_count = 0;
    std::size_t provider_count = 0;
    std::size_t widget_count = 0;
    bool truncated = false;
    std::size_t overflow_count = 0;
    bool query_valid = true;

    bool ok() const noexcept { return query_valid; }
};

struct OperationsCapabilityStatus {
    bool granted = false;
    std::string reason;
};

struct OperationsPaletteCommandPolicyState;

class OperationsPaletteCommandPolicy {
  public:
    using SessionIdProvider = std::function<std::string()>;

    OperationsPaletteCommandPolicy(
        commands::CommandRegistry& commands, std::string app_address,
        control::ApprovalRegistry& approvals, control::AuditLog& audit,
        std::set<std::string> granted_capabilities = {},
        SessionIdProvider session_id = {});
    ~OperationsPaletteCommandPolicy();

    OperationsPaletteCommandPolicy(const OperationsPaletteCommandPolicy&) =
        delete;
    OperationsPaletteCommandPolicy&
    operator=(const OperationsPaletteCommandPolicy&) = delete;

    OperationsCapabilityStatus
    capability_status(std::string_view command_id,
                      std::string_view capability,
                      const commands::CommandContext& context = {}) const;
    commands::CommandResult invoke(std::string_view command_id,
                                   nlohmann::json arguments,
                                   commands::CommandContext context);
    commands::CommandRegistry* commands() const noexcept;
    void close() noexcept;

  private:
    std::shared_ptr<OperationsPaletteCommandPolicyState> state_;
};

class OperationsPaletteCatalog {
  public:
    // All supplied services are non-owning and must outlive the catalog.
    // Provider/tree sources are optional so embedders can expose the command
    // slice independently without fabricating unavailable objects.
    OperationsPaletteCatalog(commands::CommandRegistry& commands,
                             const data::ProviderManager* providers = nullptr,
                             const WidgetTree* widgets = nullptr,
                             OperationsPaletteOptions options = {},
                             OperationsPaletteCommandPolicy* command_policy =
                                 nullptr);
    ~OperationsPaletteCatalog();

    OperationsPaletteCatalog(const OperationsPaletteCatalog&) = delete;
    OperationsPaletteCatalog&
    operator=(const OperationsPaletteCatalog&) = delete;

    OperationsPaletteProjection
    project(std::string_view query,
            const commands::CommandContext& context = {}) const;
    OperationsPaletteProjection
    populate(data::KeyedListModel& model, std::string_view query,
             const commands::CommandContext& context = {}) const;

    const std::vector<std::string>& recent_commands() const noexcept {
        return recent_commands_;
    }
    const OperationsPaletteOptions& options() const noexcept {
        return options_;
    }
    OperationsPaletteCommandPolicy* command_policy() const noexcept {
        return command_policy_;
    }

  private:
    void observe(const Event& event);

    commands::CommandRegistry& commands_;
    const data::ProviderManager* providers_ = nullptr;
    const WidgetTree* widgets_ = nullptr;
    OperationsPaletteOptions options_;
    OperationsPaletteCommandPolicy* command_policy_ = nullptr;
    std::uint64_t observer_id_ = 0;
    std::vector<std::string> recent_commands_; // newest first, bounded
};

class OperationsPaletteBinding {
  public:
    using ContextProvider = std::function<commands::CommandContext()>;

    // Catalog and palette are non-owning and must outlive this binding.
    OperationsPaletteBinding(OperationsPaletteCatalog& catalog,
                             CommandPalette& palette,
                             ContextProvider context = {});
    ~OperationsPaletteBinding();

    OperationsPaletteBinding(const OperationsPaletteBinding&) = delete;
    OperationsPaletteBinding&
    operator=(const OperationsPaletteBinding&) = delete;

    const OperationsPaletteProjection& refresh();
    const OperationsPaletteProjection& last_projection() const noexcept {
        return last_projection_;
    }

  private:
    OperationsPaletteCatalog& catalog_;
    CommandPalette& palette_;
    ContextProvider context_;
    OperationsPaletteCommandPolicy* command_policy_ = nullptr;
    std::uint64_t filter_observer_ = 0;
    OperationsPaletteProjection last_projection_;
};

} // namespace widgets
} // namespace avui
