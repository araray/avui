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

#include <avui/core/error.hpp>
#include <cstdint>
#include <functional>
#include <map>
#include <mutex>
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
class CommandError : public Error {
public:
  explicit CommandError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.command_error";
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the command ID, arguments, or invocation context.";
            return options;
        }()) {}
};

// --- command identity ---

// Namespaced command IDs: dotted lowercase segments (`app.quit`,
// `table.sort`), same lexical discipline as event types (Schema 5.3).
bool valid_command_id(std::string_view id);

// Declarative command declaration IDs use the broader stable-identity grammar
// of file 07 (they may be simple names, imported paths, or mixed case). They
// are aliases to registered semantic command IDs, never handler identities.
bool valid_command_alias_id(std::string_view id);

// Capability requirements use bounded dotted lowercase authority names such
// as `process.execute` and `filesystem.write`.
bool valid_capability_id(std::string_view id);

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
void validate_args(const std::vector<ArgField> &schema,
                   const nlohmann::json &args);

// --- invocation context and results ---

// The explicit invocation context (AVUI-CMD-001): target + environment +
// correlation. `trace_id` correlates with the triggering event and with the
// emitted command.* records; empty means the registry assigns one.
struct CommandContext {
  nlohmann::json args = nlohmann::json::object();
  const events::Node *target = nullptr; // focused widget / clicked widget
  std::string view_id;
  std::string scope_id; // active focus scope
  std::string trace_id; // correlation/trace ID (AVUI-CMD-001)
  // Present for Table 9.8 group invocation. `target` remains the runtime
  // node, while this stable snapshot metadata lets handlers audit the
  // original member even when a declarative alias overrides `target`.
  struct GroupMember {
    std::string target_address;
    std::uint32_t member_rank = 0;
    // Named selection-set address; absent for an ephemeral query.
    std::optional<std::string> selection_address;
  };
  std::optional<GroupMember> group_member; // AVUI-TAG-022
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

// External agent exposure is explicit and deny-by-default. Safe commands use
// the command.invoke grant scoped to their public command ID. Provider-backed
// commands use provider.exec scoped to the named provider. Local commands are
// never invocable through the control plane even when they are addressable for
// operator inspection.
enum class CommandExposureKind : std::uint8_t { Local, Safe, Provider };

const char *to_string(CommandExposureKind value) noexcept;

struct CommandExposure {
  CommandExposureKind kind = CommandExposureKind::Local;
  std::string provider_id;

  void validate() const;
  static CommandExposure local_only();
  static CommandExposure safe();
  static CommandExposure provider(std::string provider_id);
};

struct AgentInvocationPlan {
  CommandExposure exposure;
  nlohmann::json effective_args = nlohmann::json::object();
  nlohmann::json redacted_args = nlohmann::json::object();
};

struct CommandInvocationPlan {
  nlohmann::json effective_args = nlohmann::json::object();
  nlohmann::json redacted_args = nlohmann::json::object();
  std::vector<std::string> capabilities;
};

// --- handler registration ---

// Precedence tiers (§5.6.7): the first enabled handler in this order wins.
enum class HandlerTier : std::uint8_t { Application, ViewScope, WidgetLocal };

using EnabledPredicate = std::function<bool(const CommandContext &)>;
using CommandHandler = std::function<CommandResult(const CommandContext &)>;
using DisabledReason = std::function<std::string(const CommandContext &)>;

struct EnablementResult {
  bool enabled = false;
  // Empty only when enabled. Disabled results always carry a stable,
  // display-safe explanation suitable for menus and command palettes.
  std::string reason;
};

// --- the registry ---

class CommandRegistry {
public:
  // The emitter stamps command.* events into the Application sequence
  // domain (source "command-router").
  explicit CommandRegistry(EventEmitter emitter)
      : emitter_(std::move(emitter)) {}
  // Emitted command.* events are delivered through this sink (routing is
  // `direct` per Table 5.9); tests and the router's journal subscribe here.
  void set_event_sink(std::function<void(const Event &)> sink) {
    sink_ = std::move(sink);
  }

  // Command-lifecycle observers (M3e, AVUI-WID-013): every emitted
  // command.* event (invoked/completed/failed/cancelled) is also fanned
  // out to registered observers, so widgets track asynchronous command
  // completion by correlation ID (e.g. a button's busy state) without
  // owning the single sink. Observers must not invoke commands.
  std::uint64_t add_observer(std::function<void(const Event &)> observer);
  bool remove_observer(std::uint64_t observer_id);

  // --- registration (metadata registry, AVUI-CMD-001) ---
  // Registers command metadata; false when the ID is taken or malformed.
  bool register_command(std::string id, std::string title,
                        std::vector<ArgField> arg_schema = {},
                        CommandExposure exposure = {},
                        std::vector<std::string> capabilities = {});
  bool is_registered(std::string_view id) const;
  struct Metadata {
    std::string id;
    std::string title;
    std::vector<ArgField> arg_schema;
    CommandExposure exposure;
    std::vector<std::string> capabilities;
  };
  const Metadata *lookup(std::string_view id) const;
  const std::vector<Metadata> &metadata() const noexcept { return commands_; }

  // Declarative command aliases are data-only adapters: fixed arguments and
  // an optional live target resolver forwarding to a registered semantic
  // command. Aliases may chain and shadow a semantic command of the same
  // spelling, implementing file 07 §8.2.2's document-first resolution.
  // Invocation resolves the complete chain before selecting one handler, so
  // async completion has one correlation record and one public alias ID.
  using AliasTargetResolver = std::function<const events::Node *()>;
  struct AliasMetadata {
    std::string id;
    std::string target;
    std::string title;
    std::string description;
    nlohmann::json fixed_args = nlohmann::json::object();
    CommandExposure exposure;
    std::vector<std::string> capabilities;
  };
  bool register_alias(std::string id, std::string target,
                      nlohmann::json fixed_args = nlohmann::json::object(),
                      AliasTargetResolver target_resolver = {},
                      std::string title = {}, std::string description = {},
                      CommandExposure exposure = {},
                      std::vector<std::string> capabilities = {});
  bool remove_alias(std::string_view id);
  bool is_alias(std::string_view id) const;
  const AliasMetadata *alias_metadata(std::string_view id) const;
  std::vector<AliasMetadata> alias_metadata() const;
  // Checks the full alias chain, target metadata, and merged fixed argument
  // schema without executing an enablement predicate or handler.
  bool validate_alias(std::string_view id, std::string &error) const;
  // Resolve aliases and validate the merged arguments without evaluating
  // enablement predicates or executing a handler. Group operations use
  // this for request-wide preflight before the first command executes.
  bool validate_invocation(std::string_view id, const nlohmann::json &args,
                           std::string &error) const;
  // Alias requirements are additive: this returns the stable union of every
  // alias in the chain followed by the final semantic command requirements.
  std::vector<std::string> effective_capabilities(std::string_view id) const;
  // Resolve fixed aliases, validate the final schema, and prepare the
  // redacted operator projection without querying enablement or executing.
  CommandInvocationPlan prepare_invocation(std::string_view id,
                                           const nlohmann::json &args) const;
  // Changes only the explicit control-plane exposure of a registered
  // command or alias. Admission readers use a separately synchronized
  // snapshot, so external requests may be validated before queueing without
  // racing the UI-writer-owned command vectors.
  bool set_agent_exposure(std::string_view id, CommandExposure exposure);
  // Thread-safe, non-executing admission preparation. Resolves fixed alias
  // arguments and the final typed schema, but never calls a live target
  // resolver, enablement predicate, or handler.
  AgentInvocationPlan
  prepare_agent_invocation(std::string_view id,
                           const nlohmann::json &args) const;

  // Registers a handler at a precedence tier. `scope_id` scopes ViewScope
  // handlers to a view/scope and WidgetLocal handlers to a widget ID
  // (empty = matches all contexts at that tier). `enabled` may be null
  // (always enabled). Handlers at the same (tier, scope) chain in
  // registration order.
  std::uint64_t add_handler(std::string command_id, HandlerTier tier,
                            std::string scope_id, EnabledPredicate enabled,
                            CommandHandler handler,
                            DisabledReason disabled_reason = {});
  bool remove_handler(std::uint64_t handler_id);

  // --- enablement query WITHOUT execution (AVUI-CMD-002) ---
  // True when some handler in precedence order reports enabled for the
  // context. Never runs a handler body.
  bool is_enabled(std::string_view id, const CommandContext &ctx) const;
  // Matching non-executing query with an honest disabled reason. Predicate
  // and reason failures are contained as unavailable state rather than
  // escaping into presentation code.
  EnablementResult query_enablement(std::string_view id,
                                    const CommandContext &ctx) const;

  // --- invocation ---
  // Validates args against the schema, selects the first enabled handler
  // in precedence order, and runs it (exceptions → command.failed, never
  // propagate; AVUI-EVT-007 analogue). Emits command.invoked, then
  // command.completed/failed for sync results; Pending results await
  // complete()/cancel() with the returned correlation ID.
  CommandResult invoke(std::string_view id, nlohmann::json args,
                       CommandContext ctx);

  // Attaches one terminal observer to a currently pending invocation.
  // Completion/cancellation invokes it exactly once after the corresponding
  // command.* event. Observer failures are contained by the registry.
  bool observe_pending(const std::string &correlation_id,
                       std::function<void(const CommandResult &)> observer);

  // Async completion/cancellation by correlation ID (AVUI-CMD-001).
  // Returns false when no such pending invocation exists.
  bool complete(const std::string &correlation_id, CommandResult result);
  bool cancel(const std::string &correlation_id, std::string reason);

  std::size_t pending_count() const { return pending_.size(); }

private:
  struct HandlerEntry {
    std::uint64_t id;
    HandlerTier tier;
    std::string scope_id;
    EnabledPredicate enabled; // may be null
    CommandHandler handler;
    DisabledReason disabled_reason; // may be null
  };

  struct PendingInvocation {
    std::string command_id;
    std::string correlation_id;
    std::function<void(const CommandResult &)> observer;
  };

  struct AdmissionCommand {
    std::vector<ArgField> arg_schema;
    CommandExposure exposure;
  };

  struct AdmissionAlias {
    std::string target;
    nlohmann::json fixed_args = nlohmann::json::object();
    CommandExposure exposure;
  };

  struct AliasEntry {
    AliasMetadata metadata;
    AliasTargetResolver target_resolver;
  };

  struct ResolvedInvocation {
    std::string command_id;
    nlohmann::json args;
    CommandContext context;
  };

  // First handler whose tier/scope matches and whose predicate reports
  // enabled; nullptr when disabled (AVUI-CMD-002).
  bool tier_matches(const HandlerEntry &h, const CommandContext &ctx) const;
  const AliasEntry *lookup_alias_entry(std::string_view id) const;
  std::optional<ResolvedInvocation>
  resolve_invocation(std::string_view id, nlohmann::json args,
                     CommandContext context, std::string &error) const;
  Event emit_command_event(std::string type, std::string_view command_id,
                           const std::string &correlation_id,
                           nlohmann::json extra);

  EventEmitter emitter_;
  std::function<void(const Event &)> sink_;
  std::vector<std::pair<std::uint64_t, std::function<void(const Event &)>>>
      observers_;
  std::uint64_t next_observer_id_ = 1;
  std::vector<Metadata> commands_;  // registration order
  std::vector<AliasEntry> aliases_; // declaration order; aliases shadow IDs
  std::vector<std::pair<std::string, HandlerEntry>> handlers_; // by cmd id
  std::uint64_t next_handler_id_ = 1;
  std::vector<PendingInvocation> pending_;
  mutable std::mutex admission_mutex_;
  std::map<std::string, AdmissionCommand> admission_commands_;
  std::map<std::string, AdmissionAlias> admission_aliases_;
  std::uint64_t correlation_counter_ = 0;
};

} // namespace avui::commands
