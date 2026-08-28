// AVUI semantic command system (§5.6.7, AVUI-CMD-001/002) — behavior is
// invoked through semantic commands, not raw key handling. A command has a
// namespaced ID (`app.quit`, `view.next`, `table.sort`), typed argument
// schema, an explicit invocation context, an enablement predicate queryable
// WITHOUT executing (AVUI-CMD-002 — menus, palette, and the control plane
// render availability honestly), a synchronous or asynchronous handler, and
// cancellation with a correlation/trace ID.
//
// Handler precedence (§5.6.7): application-global → view/scope →
// widget-local; the first enabled handler in precedence order wins. This is
// a distinct mechanism from keymap-layer precedence (Table 5.10,
// commands/keymap.hpp): the keymap decides which binding fires for a key,
// handler precedence decides which registered handler executes the
// dispatched command.
//
// Command execution emits the command.* events of Table 5.9 (invoked /
// completed / failed / cancelled) with the correlation trace ID, so the
// inspector, audit log, and control plane observe the same invocation
// history. Declarative configurations reference commands by registered name
// only (file 07) — no serialized callables.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/events/node.hpp>
#include <avui/runtime/event.hpp>

namespace avui::commands {

// Typed command error (registration/lookup/argument validation).
class CommandError : public std::runtime_error {
  public:
    using std::runtime_error::runtime_error;
};

// --- command identity ---

// Namespaced command IDs: dotted lowercase segments (`app.quit`,
// `table.sort`), same lexical discipline as event types (Schema 5.3).
bool valid_command_id(std::string_view id);

// --- typed argument schema (AVUI-CMD-001) ---

enum class ArgKind : std::uint8_t {
    String,
    Integer,
    Number,
    Boolean,
    Object,
    Array,
    Any, // accepts any JSON value
};

struct ArgField {
    std::string name;
    ArgKind kind = ArgKind::Any;
    bool required = false;
    // Sensitive arguments reach the selected handler unchanged, but their
    // command.invoked projection is an explicit redaction marker.
    bool sensitive = false;
};

// Validate `args` against the schema: unknown argument, missing required
// field, or kind mismatch → CommandError naming the field. (Interpretation:
// unknown arguments are rejected — the schema is the command's contract.)
void validate_args(const std::vector<ArgField>& schema,
                   const nlohmann::json& args);

// --- invocation context and results ---

// The explicit invocation context (AVUI-CMD-001): target + environment +
// correlation. `trace_id` correlates with the triggering event and with the
// emitted command.* records; empty means the registry assigns one.
struct CommandContext {
    nlohmann::json args = nlohmann::json::object();
    const events::Node* target = nullptr; // focused widget / clicked widget
    std::string view_id;
    std::string scope_id; // active focus scope
    std::string trace_id; // correlation/trace ID (AVUI-CMD-001)
};

enum class CommandStatus : std::uint8_t {
    Completed,
    Failed,
    Cancelled,
    Pending,  // async handler in flight; completion arrives via complete()
    Disabled, // no enabled handler in precedence order
    Unknown,  // unregistered command ID
};

struct CommandResult {
    CommandStatus status = CommandStatus::Completed;
    nlohmann::json value = nullptr; // result payload (Completed)
    std::string error;              // error digest (Failed)
    std::string correlation_id;     // the invocation's trace/correlation ID

    static CommandResult completed(nlohmann::json value = nullptr);
    static CommandResult failed(std::string error);
    static CommandResult pending();
};

// --- handler registration ---

// Precedence tiers (§5.6.7): the first enabled handler in this order wins.
enum class HandlerTier : std::uint8_t { Application, ViewScope, WidgetLocal };

using EnabledPredicate = std::function<bool(const CommandContext&)>;
using CommandHandler = std::function<CommandResult(const CommandContext&)>;

// --- the registry ---

class CommandRegistry {
  public:
    // The emitter stamps command.* events into the Application sequence
    // domain (source "command-router").
    explicit CommandRegistry(EventEmitter emitter)
        : emitter_(std::move(emitter)) {}
    // Emitted command.* events are delivered through this sink (routing is
    // `direct` per Table 5.9); tests and the router's journal subscribe here.
    void set_event_sink(std::function<void(const Event&)> sink) {
        sink_ = std::move(sink);
    }

    // Command-lifecycle observers (M3e, AVUI-WID-013): every emitted
    // command.* event (invoked/completed/failed/cancelled) is also fanned
    // out to registered observers, so widgets track asynchronous command
    // completion by correlation ID (e.g. a button's busy state) without
    // owning the single sink. Observers must not invoke commands.
    std::uint64_t add_observer(std::function<void(const Event&)> observer);
    bool remove_observer(std::uint64_t observer_id);

    // --- registration (metadata registry, AVUI-CMD-001) ---
    // Registers command metadata; false when the ID is taken or malformed.
    bool register_command(std::string id, std::string title,
                          std::vector<ArgField> arg_schema = {});
    bool is_registered(std::string_view id) const;
    struct Metadata {
        std::string id;
        std::string title;
        std::vector<ArgField> arg_schema;
    };
    const Metadata* lookup(std::string_view id) const;

    // Registers a handler at a precedence tier. `scope_id` scopes ViewScope
    // handlers to a view/scope and WidgetLocal handlers to a widget ID
    // (empty = matches all contexts at that tier). `enabled` may be null
    // (always enabled). Handlers at the same (tier, scope) chain in
    // registration order.
    std::uint64_t add_handler(std::string command_id, HandlerTier tier,
                              std::string scope_id, EnabledPredicate enabled,
                              CommandHandler handler);
    bool remove_handler(std::uint64_t handler_id);

    // --- enablement query WITHOUT execution (AVUI-CMD-002) ---
    // True when some handler in precedence order reports enabled for the
    // context. Never runs a handler body.
    bool is_enabled(std::string_view id, const CommandContext& ctx) const;

    // --- invocation ---
    // Validates args against the schema, selects the first enabled handler
    // in precedence order, and runs it (exceptions → command.failed, never
    // propagate; AVUI-EVT-007 analogue). Emits command.invoked, then
    // command.completed/failed for sync results; Pending results await
    // complete()/cancel() with the returned correlation ID.
    CommandResult invoke(std::string_view id, nlohmann::json args,
                         CommandContext ctx);

    // Async completion/cancellation by correlation ID (AVUI-CMD-001).
    // Returns false when no such pending invocation exists.
    bool complete(const std::string& correlation_id, CommandResult result);
    bool cancel(const std::string& correlation_id, std::string reason);

    std::size_t pending_count() const { return pending_.size(); }

  private:
    struct HandlerEntry {
        std::uint64_t id;
        HandlerTier tier;
        std::string scope_id;
        EnabledPredicate enabled; // may be null
        CommandHandler handler;
    };

    struct PendingInvocation {
        std::string command_id;
        std::string correlation_id;
    };

    // First handler whose tier/scope matches and whose predicate reports
    // enabled; nullptr when disabled (AVUI-CMD-002).
    bool tier_matches(const HandlerEntry& h, const CommandContext& ctx) const;
    Event emit_command_event(std::string type, std::string_view command_id,
                             const std::string& correlation_id,
                             nlohmann::json extra);

    EventEmitter emitter_;
    std::function<void(const Event&)> sink_;
    std::vector<std::pair<std::uint64_t, std::function<void(const Event&)>>>
        observers_;
    std::uint64_t next_observer_id_ = 1;
    std::vector<Metadata> commands_; // registration order
    std::vector<std::pair<std::string, HandlerEntry>> handlers_; // by cmd id
    std::uint64_t next_handler_id_ = 1;
    std::vector<PendingInvocation> pending_;
    std::uint64_t correlation_counter_ = 0;
};

} // namespace avui::commands
