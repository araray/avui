#include <avui/mcp/server.hpp>

#include <algorithm>

#include <avui/core/address.hpp>

namespace avui::mcp {

namespace {

constexpr std::string_view kInitialize = "initialize";
constexpr std::string_view kDiscover = "server/discover";
constexpr std::string_view kPing = "ping";
constexpr std::string_view kToolsList = "tools/list";
constexpr std::string_view kToolsCall = "tools/call";
constexpr std::string_view kResourcesList = "resources/list";
constexpr std::string_view kResourcesRead = "resources/read";
constexpr std::string_view kResourcesSubscribe = "resources/subscribe";
constexpr std::string_view kResourcesUnsubscribe = "resources/unsubscribe";
constexpr std::string_view kPromptsList = "prompts/list";
constexpr std::string_view kPromptsGet = "prompts/get";
constexpr std::string_view kCancelledNotification = "notifications/cancelled";
constexpr std::string_view kInitializedNotification =
    "notifications/initialized";
constexpr std::string_view kResourceUpdatedNotification =
    "notifications/resources/updated";
constexpr std::string_view kProgressNotification = "notifications/progress";

constexpr std::size_t kMaxText = 256;
constexpr std::size_t kMaxTrace = 256;

std::string pending_key(const std::string &peer_id,
                        const nlohmann::json &request_id) {
  return peer_id + "\x1f" + request_id.dump();
}

} // namespace

void McpServerInfo::validate() const {
  if (name.empty() || name.size() > kMaxText ||
      name.find('\0') != std::string::npos) {
    throw McpServerError("server info name must be bounded non-empty text");
  }
  if (version.empty() || version.size() > kMaxText ||
      version.find('\0') != std::string::npos) {
    throw McpServerError("server info version must be bounded non-empty text");
  }
}

McpServerCore::McpServerCore(control::AdapterSessionApi api,
                             std::string app_address,
                             McpServerExposure exposure,
                             McpServerInfo server_info, McpLimits limits,
                             bool allow_compat, GrantIssuer grant_issuer,
                             CommandSourceProvider command_sources, PumpFn pump,
                             NotificationSink notification_sink,
                             CancelRequest cancel, RejectSession reject)
    : api_(std::move(api)), app_address_(std::move(app_address)),
      exposure_(std::move(exposure)), server_info_(std::move(server_info)),
      limits_(limits), allow_compat_(allow_compat),
      grant_issuer_(std::move(grant_issuer)),
      command_sources_(std::move(command_sources)), pump_(std::move(pump)),
      notification_sink_(std::move(notification_sink)),
      cancel_(std::move(cancel)), reject_(std::move(reject)) {
  limits_.validate();
  exposure_.validate();
  server_info_.validate();
  if (app_address_.rfind("avui://app/", 0) != 0) {
    throw McpServerError("server core requires a canonical application scope");
  }
}

McpServerCore::~McpServerCore() = default;

// -- lifecycle -------------------------------------------------------------

void McpServerCore::open_peer(const std::string &peer_id,
                              const control::ClientIdentity &identity) {
  if (closed_) {
    throw McpServerError("MCP server core is closed");
  }
  identity.validate();
  if (peers_.find(peer_id) != peers_.end()) {
    throw McpServerError("peer '" + peer_id + "' already holds a session");
  }
  api_.connect(peer_id, identity, "mcp-connect-" + peer_id);
  api_.authenticate(peer_id, "mcp-authenticate-" + peer_id);
  Peer peer;
  peer.identifier = peer_id;
  peer.identity = identity;
  peers_.emplace(peer_id, std::move(peer));
}

void McpServerCore::close_peer(const std::string &peer_id,
                               const std::string &reason) {
  const auto it = peers_.find(peer_id);
  if (it == peers_.end()) {
    return;
  }
  Peer peer = std::move(it->second);
  peers_.erase(it);
  if (cancel_) {
    for (const auto &[uri, token] : peer.subscriptions) {
      cancel_(token);
    }
  }
  cancel_pending(peer_id);
  const std::optional<control::SessionRecord> record =
      api_.find_session(peer_id);
  if (!record.has_value()) {
    return;
  }
  if (record->state == control::SessionState::Active ||
      record->state == control::SessionState::Paused ||
      record->state == control::SessionState::Quarantined) {
    api_.disconnect(peer_id, "mcp-disconnect-" + peer_id, reason);
  } else if (reject_) {
    // Pre-active sessions have no AdapterSessionApi verb; rejection is a
    // narrow SessionRegistry exposure (see server.hpp).
    reject_(peer_id, "mcp-reject-" + peer_id, reason);
  }
}

void McpServerCore::close() {
  if (closed_) {
    return;
  }
  closed_ = true;
  std::vector<std::string> peer_ids;
  for (const auto &[peer_id, peer] : peers_) {
    peer_ids.push_back(peer_id);
  }
  for (const std::string &peer_id : peer_ids) {
    close_peer(peer_id, "server closed");
  }
}

std::vector<std::pair<std::string, nlohmann::json>>
McpServerCore::take_ready() {
  std::vector<std::pair<std::string, nlohmann::json>> ready;
  ready.swap(ready_);
  return ready;
}

// -- session state ---------------------------------------------------------

std::optional<std::string>
McpServerCore::peer_state(const std::string &peer_id) const {
  const std::optional<control::SessionRecord> record =
      api_.find_session(peer_id);
  if (!record.has_value()) {
    return std::nullopt;
  }
  return control::to_string(record->state);
}

std::optional<std::string>
McpServerCore::negotiated_version(const std::string &peer_id) const {
  const auto it = peers_.find(peer_id);
  if (it == peers_.end()) {
    return std::nullopt;
  }
  return it->second.negotiated_version;
}

// -- request handling ------------------------------------------------------

std::optional<nlohmann::json>
McpServerCore::handle_message(const std::string &peer_id,
                              std::string_view payload) {
  nlohmann::json document;
  try {
    document = decode_message_bytes(payload, limits_);
  } catch (const McpProtocolError &failure) {
    if (closed_) {
      throw McpServerError("MCP server core is closed");
    }
    return error_from_protocol_failure(nullptr, failure);
  }
  return handle_message(peer_id, document);
}

std::optional<nlohmann::json>
McpServerCore::handle_message(const std::string &peer_id,
                              const nlohmann::json &payload) {
  if (closed_) {
    throw McpServerError("MCP server core is closed");
  }
  nlohmann::json document;
  try {
    document = decode_message(payload, limits_);
  } catch (const McpProtocolError &failure) {
    return error_from_protocol_failure(nullptr, failure);
  }
  const std::string method = document["method"].get<std::string>();
  const nlohmann::json id = request_id(document);
  try {
    const nlohmann::json params = document.contains("params")
                                      ? document["params"]
                                      : nlohmann::json::object();
    if (is_notification(document)) {
      handle_notification(peer_id, method, params);
      return std::nullopt;
    }
    Peer &peer = require_peer(peer_id);
    Handler handler = route(method);
    return (this->*handler)(peer, id, params);
  } catch (const McpProtocolError &failure) {
    return error_from_protocol_failure(id, failure);
  } catch (const std::exception &failure) {
    // Fail closed, never leak internals.
    return error_response(
        id, kJsonRpcInternalError,
        "MCP server core failed while handling the request",
        {{"reason", std::string(failure.what()).substr(0, 256)}});
  }
}

McpServerCore::Handler McpServerCore::route(const std::string &method) {
  if (method == kInitialize) {
    return &McpServerCore::handle_initialize;
  }
  if (method == kDiscover) {
    return &McpServerCore::handle_discover;
  }
  if (method == kPing) {
    return &McpServerCore::handle_ping;
  }
  if (method == kToolsList) {
    return &McpServerCore::handle_tools_list;
  }
  if (method == kToolsCall) {
    return &McpServerCore::handle_tools_call;
  }
  if (method == kResourcesList) {
    return &McpServerCore::handle_resources_list;
  }
  if (method == kResourcesRead) {
    return &McpServerCore::handle_resources_read;
  }
  if (method == kResourcesSubscribe) {
    return &McpServerCore::handle_resources_subscribe;
  }
  if (method == kResourcesUnsubscribe) {
    return &McpServerCore::handle_resources_unsubscribe;
  }
  if (method == kPromptsList) {
    return &McpServerCore::handle_prompts_list;
  }
  if (method == kPromptsGet) {
    return &McpServerCore::handle_prompts_get;
  }
  throw McpProtocolError(kJsonRpcMethodNotFound,
                         "unknown MCP method '" + method + "'");
}

McpServerCore::Peer &McpServerCore::require_peer(const std::string &peer_id) {
  const auto it = peers_.find(peer_id);
  if (it == peers_.end()) {
    throw McpServerError("unknown peer '" + peer_id + "'");
  }
  return it->second;
}

McpServerCore::Peer &McpServerCore::require_active(const std::string &peer_id) {
  Peer &peer = require_peer(peer_id);
  const std::optional<control::SessionRecord> record =
      api_.find_session(peer_id);
  if (!record.has_value() || record->state != control::SessionState::Active) {
    throw McpProtocolError(
        kJsonRpcInvalidRequest, "peer session is not active; initialize first",
        {{"code", "session.not-active"}, {"retryable", true}});
  }
  return peer;
}

// -- notifications ---------------------------------------------------------

void McpServerCore::handle_notification(const std::string &peer_id,
                                        const std::string &method,
                                        const nlohmann::json &params) {
  if (method == kCancelledNotification) {
    cancel_request(peer_id, params.value("requestId", nlohmann::json()));
    return;
  }
  if (method == kInitializedNotification) {
    return;
  }
  // Unknown notifications are ignored within bounds; the core never invents
  // semantics for them.
}

void McpServerCore::cancel_request(const std::string &peer_id,
                                   const nlohmann::json &request_id) {
  const auto it = pending_.find(pending_key(peer_id, request_id));
  if (it == pending_.end()) {
    return;
  }
  if (cancel_) {
    cancel_(it->second.cancellation_token);
  }
}

// -- initialize / discovery -------------------------------------------------

nlohmann::json McpServerCore::capabilities() const {
  return {
      {"tools", {{"listChanged", false}}},
      {"resources", {{"subscribe", true}, {"listChanged", false}}},
      {"prompts", {{"listChanged", false}}},
  };
}

std::vector<std::string> McpServerCore::protocol_versions() const {
  std::vector<std::string> versions = {kMcpBaseline};
  if (allow_compat_) {
    versions.emplace_back(kMcpCompat);
  }
  return versions;
}

nlohmann::json McpServerCore::server_description() const {
  return {
      {"name", server_info_.name},
      {"title", "AVUI application " + server_info_.name},
      {"version", server_info_.version},
  };
}

std::optional<nlohmann::json>
McpServerCore::handle_initialize(Peer &peer, const nlohmann::json &request_id,
                                 const nlohmann::json &params) {
  const std::optional<control::SessionRecord> record =
      api_.find_session(peer.identifier);
  if (!record.has_value()) {
    throw McpServerError("peer session vanished");
  }
  if (peer.negotiated_version.has_value()) {
    throw McpProtocolError(kJsonRpcInvalidRequest,
                           "peer already completed initialize");
  }
  // Client-supplied session metadata is surfaced only for audit; the core
  // never honors it as baseline behavior (AVUI-MCP-012).
  const nlohmann::json ignored_session = session_metadata(params);
  (void)ignored_session;
  const std::string negotiated =
      negotiate_version(request_protocol_version(params), allow_compat_);
  std::vector<control::CapabilityGrant> grants;
  if (grant_issuer_) {
    grants = grant_issuer_(peer.identity, negotiated);
  }
  const control::SessionActivation activation =
      api_.activate(peer.identifier, {negotiated}, std::move(grants),
                    "mcp-initialize-" + peer.identifier);
  peer.negotiated_version = negotiated;
  peer.token = activation.token.value;
  return result_response(request_id, {{"protocolVersion", negotiated},
                                      {"capabilities", capabilities()},
                                      {"serverInfo", server_description()}});
}

std::optional<nlohmann::json>
McpServerCore::handle_discover(Peer &peer, const nlohmann::json &request_id,
                               const nlohmann::json &) {
  require_active(peer.identifier);
  return result_response(request_id, {{"serverInfo", server_description()},
                                      {"protocolVersions", protocol_versions()},
                                      {"capabilities", capabilities()}});
}

std::optional<nlohmann::json>
McpServerCore::handle_ping(Peer &, const nlohmann::json &request_id,
                           const nlohmann::json &) {
  return result_response(request_id, nlohmann::json::object());
}

// -- tools ------------------------------------------------------------------

std::vector<nlohmann::json> McpServerCore::tools_catalog() {
  std::vector<nlohmann::json> descriptors;
  if (command_sources_) {
    for (const CommandToolSource &source : command_sources_()) {
      descriptors.push_back(command_tool_descriptor(source));
    }
  }
  std::vector<std::string> operations = exposure_.operation_tools;
  std::sort(operations.begin(), operations.end());
  for (const std::string &operation : operations) {
    descriptors.push_back(operation_tool_descriptor(operation));
  }
  std::sort(descriptors.begin(), descriptors.end(),
            [](const nlohmann::json &left, const nlohmann::json &right) {
              return left["name"].get<std::string>() <
                     right["name"].get<std::string>();
            });
  return descriptors;
}

std::pair<const nlohmann::json *, std::int64_t>
McpServerCore::page_arguments(const nlohmann::json &params) {
  const auto cursor = params.find("cursor");
  if (cursor == params.end() || cursor->is_null()) {
    return {nullptr, 0};
  }
  if (!cursor->is_string()) {
    throw McpProtocolError(kJsonRpcInvalidParams, "cursor must be a string");
  }
  return {&*cursor, 0};
}

std::int64_t McpServerCore::page_size(const nlohmann::json &params) {
  const auto size = params.find("pageSize");
  if (size == params.end() || size->is_null()) {
    return static_cast<std::int64_t>(limits_.max_list_page_items);
  }
  if (!size->is_number_integer()) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "pageSize must be an integer");
  }
  return size->get<std::int64_t>();
}

void McpServerCore::check_cursor_generation(const nlohmann::json &params,
                                            std::int64_t generation,
                                            std::int64_t &offset) {
  const auto [cursor, base] = page_arguments(params);
  offset = base;
  if (cursor == nullptr) {
    return;
  }
  const auto [cursor_generation, cursor_offset] = decode_page_cursor(*cursor);
  offset = cursor_offset;
  if (cursor_generation != generation) {
    throw McpProtocolError(
        kJsonRpcInvalidParams,
        "registry generation advanced; re-list from the first page",
        {{"generation", generation}, {"cursorGeneration", cursor_generation}});
  }
}

std::optional<nlohmann::json> McpServerCore::paged_result(
    const nlohmann::json &request_id, std::string_view list_key,
    const std::vector<nlohmann::json> &catalog, std::int64_t generation,
    const nlohmann::json &params) {
  std::int64_t offset = 0;
  check_cursor_generation(params, generation, offset);
  auto [page, next_cursor] =
      page_slice(catalog, generation, page_size(params), offset, limits_);
  nlohmann::json result = {{std::string(list_key), std::move(page)}};
  if (next_cursor.has_value()) {
    result["nextCursor"] = *next_cursor;
  }
  return result_response(request_id, std::move(result));
}

std::optional<nlohmann::json>
McpServerCore::handle_tools_list(Peer &peer, const nlohmann::json &request_id,
                                 const nlohmann::json &params) {
  require_active(peer.identifier);
  const std::vector<nlohmann::json> catalog = tools_catalog();
  std::vector<std::string> fingerprints;
  fingerprints.reserve(catalog.size());
  for (const nlohmann::json &tool : catalog) {
    fingerprints.push_back(tool.dump());
  }
  const std::int64_t generation = tool_generation_.observe(fingerprints);
  return paged_result(request_id, "tools", catalog, generation, params);
}

McpServerCore::AddressedTool
McpServerCore::resolve_tool(const std::string &name) {
  if (name.rfind(std::string(kOperationToolPrefix), 0) == 0) {
    const std::string operation =
        name.substr(std::string(kOperationToolPrefix).size());
    if (std::find(exposure_.operation_tools.begin(),
                  exposure_.operation_tools.end(),
                  operation) == exposure_.operation_tools.end()) {
      throw McpProtocolError(kJsonRpcInvalidParams,
                             "unknown tool '" + name + "'");
    }
    return AddressedTool{operation, std::nullopt, false};
  }
  if (command_sources_) {
    for (const CommandToolSource &source : command_sources_()) {
      if (source.identifier == name) {
        return AddressedTool{"command.invoke",
                             app_address_ + "/command/" + encode_segment(name),
                             true};
      }
    }
  }
  throw McpProtocolError(kJsonRpcInvalidParams, "unknown tool '" + name + "'");
}

std::string McpServerCore::trace_id(const nlohmann::json &requested,
                                    const std::string &fallback) {
  if (requested.is_string()) {
    const std::string value = requested.get<std::string>();
    if (!value.empty() && value.find('\0') == std::string::npos &&
        value.size() <= kMaxTrace) {
      return value;
    }
  }
  return fallback;
}

std::optional<std::uint32_t>
McpServerCore::timeout_ms(const nlohmann::json &requested) {
  if (requested.is_number_integer()) {
    const std::int64_t value = requested.get<std::int64_t>();
    if (value >= 500 && value <= 300'000) {
      return static_cast<std::uint32_t>(value);
    }
  }
  return std::nullopt;
}

void McpServerCore::submit_or_throw(
    control::ControlEnvelope envelope,
    control::ControlDispatcher::Completion completion,
    const char *backpressure_message) {
  if (!api_.submit(std::move(envelope), std::move(completion))) {
    throw McpServerError(backpressure_message);
  }
}

void McpServerCore::pump_queue() {
  if (pump_) {
    pump_();
  }
}

void McpServerCore::notify(const std::string &method,
                           const nlohmann::json &params) {
  if (notification_sink_) {
    notification_sink_(method, params);
  }
}

void McpServerCore::emit_progress(PendingCall &call, int progress,
                                  const std::string &message) {
  if (!notification_sink_) {
    return;
  }
  if (call.progress_events >= limits_.max_progress_events_per_call) {
    return;
  }
  ++call.progress_events;
  notify(std::string(kProgressNotification),
         {{"progressToken", call.request_id},
          {"progress", progress},
          {"total", 1},
          {"message", message},
          {"_meta", {{"avui.traceId", call.trace_id}}}});
}

std::optional<nlohmann::json>
McpServerCore::handle_tools_call(Peer &peer, const nlohmann::json &request_id,
                                 const nlohmann::json &params) {
  require_active(peer.identifier);
  const auto name = params.find("name");
  if (name == params.end() || !name->is_string() ||
      name->get<std::string>().empty()) {
    throw McpProtocolError(kJsonRpcInvalidParams, "tools/call requires name");
  }
  nlohmann::json arguments = nlohmann::json::object();
  const auto declared = params.find("arguments");
  if (declared != params.end() && !declared->is_null()) {
    if (!declared->is_object()) {
      throw McpProtocolError(kJsonRpcInvalidParams,
                             "tools/call arguments must be an object");
    }
    arguments = *declared;
  }
  const AddressedTool tool = resolve_tool(name->get<std::string>());
  ++next_envelope_;
  const std::uint64_t sequence = next_envelope_;
  const auto meta_entry = params.find("_meta");
  const nlohmann::json meta =
      (meta_entry != params.end() && meta_entry->is_object())
          ? *meta_entry
          : nlohmann::json::object();
  const std::string trace =
      trace_id(meta.value("avuiTraceId", nlohmann::json()),
               "mcp-trace-" + std::to_string(sequence));
  nlohmann::json envelope_arguments = nlohmann::json::object();
  std::string envelope_target;
  if (tool.is_command) {
    envelope_arguments = arguments;
    envelope_target = *tool.target;
  } else {
    const auto target_argument = arguments.find("target");
    if (target_argument == arguments.end() || !target_argument->is_string() ||
        target_argument->get<std::string>().empty()) {
      throw McpProtocolError(kJsonRpcInvalidParams,
                             "operation tools require a target address");
    }
    Address parsed;
    try {
      parsed = parse(target_argument->get<std::string>());
    } catch (const std::exception &error) {
      throw McpProtocolError(kJsonRpcInvalidParams,
                             "operation tool target is not an avui:// address");
    }
    if ("avui://app/" + parsed.app != app_address_) {
      throw McpProtocolError(kJsonRpcInvalidParams,
                             "operation tool target escapes this application");
    }
    envelope_target = target_argument->get<std::string>();
    for (const auto &[key, value] : arguments.items()) {
      if (key != "target") {
        envelope_arguments[key] = value;
      }
    }
  }
  control::ControlEnvelope envelope;
  envelope.id = "mcp-" + std::to_string(sequence);
  envelope.method = tool.method;
  envelope.target = envelope_target;
  envelope.arguments = std::move(envelope_arguments);
  envelope.trace_id = trace;
  envelope.capability_token = peer.token;
  envelope.session_id = peer.identifier;
  envelope.cancellation_token = "mcp-cancel-" + std::to_string(sequence);
  envelope.timeout_ms =
      timeout_ms(meta.value("avuiTimeoutMs", nlohmann::json()));
  try {
    envelope.descriptor();
    encode_control_envelope(envelope);
  } catch (const std::exception &error) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           std::string("tool call is not a valid envelope: ") +
                               error.what());
  }

  const std::string key = pending_key(peer.identifier, request_id);
  PendingCall call{peer.identifier, request_id, name->get<std::string>(), trace,
                   *envelope.cancellation_token};
  pending_.emplace(key, call);

  control::ControlDispatcher::Completion complete =
      [this, key, request_id, tool_name = call.name, trace,
       peer_id = peer.identifier](control::ControlOutcome outcome) {
        const auto it = pending_.find(key);
        if (it == pending_.end()) {
          return;
        }
        PendingCall &pending = it->second;
        if (outcome.error.has_value() &&
            outcome.error->code == control::ControlErrorCode::ConsentRequired) {
          // Non-terminal consent notification: report operator-consent
          // pending through trace-correlated progress. The pending call
          // stays registered so a later MCP cancellation can reach it.
          std::string approval;
          std::string capability;
          if (outcome.error->context.has_value() &&
              outcome.error->context->is_object()) {
            const nlohmann::json &context = *outcome.error->context;
            if (context.value("approval", nlohmann::json()).is_string()) {
              approval = context["approval"].get<std::string>();
            }
            if (context.value("capability", nlohmann::json()).is_string()) {
              capability = context["capability"].get<std::string>();
            }
          }
          notify(std::string(kProgressNotification),
                 {{"progressToken", request_id},
                  {"progress", 0},
                  {"total", 1},
                  {"message", "consent required"},
                  {"_meta",
                   {{"avui.traceId", trace},
                    {"avui.consent", approval},
                    {"avui.capability", capability}}}});
          return;
        }
        PendingCall finished = std::move(pending);
        pending_.erase(it);
        emit_progress(finished, 1, "terminal");
        ready_.emplace_back(peer_id,
                            tool_call_response(request_id, tool_name, outcome));
      };

  {
    const auto it = pending_.find(key);
    emit_progress(it->second, 0, "accepted");
  }
  submit_or_throw(std::move(envelope), std::move(complete),
                  "tool call hit queue backpressure");
  pump_queue();
  std::vector<std::pair<std::string, nlohmann::json>> ready = take_ready();
  for (std::size_t index = 0; index < ready.size(); ++index) {
    if (ready[index].first == peer.identifier &&
        ready[index].second.value("id", nlohmann::json()) == request_id) {
      nlohmann::json response = std::move(ready[index].second);
      ready.erase(ready.begin() + index);
      ready_ = std::move(ready);
      return response;
    }
  }
  ready_ = std::move(ready);
  return std::nullopt;
}

nlohmann::json
McpServerCore::tool_call_response(const nlohmann::json &request_id,
                                  const std::string &name,
                                  const control::ControlOutcome &outcome) {
  if (outcome.ok() && outcome.result.has_value()) {
    return result_response(request_id,
                           tool_result_payload(*outcome.result, limits_));
  }
  if (!outcome.error.has_value()) {
    return error_response(request_id, kJsonRpcInternalError,
                          "tool '" + name + "' completed without a result");
  }
  // Structured errors keep their code and retryable flag (AVUI-MCP-007).
  return error_from_control(request_id, outcome.error->to_json());
}

// -- resources ----------------------------------------------------------------

std::vector<std::string> McpServerCore::registry_addresses(const Peer &peer) {
  const std::int64_t page =
      std::min<std::int64_t>(1000, limits_.max_list_page_items);
  std::vector<std::string> addresses;
  std::optional<std::string> cursor;
  for (int page_index = 0; page_index < 1024; ++page_index) {
    nlohmann::json arguments = {{"pageSize", page}};
    if (cursor.has_value()) {
      arguments["cursor"] = *cursor;
    }
    const control::ControlOutcome outcome =
        dispatch_sync("list", app_address_, arguments, peer);
    if (!outcome.ok() || !outcome.result.has_value()) {
      throw McpServerError("registry listing failed");
    }
    const auto listed = outcome.result->find("addresses");
    if (listed == outcome.result->end() || !listed->is_array()) {
      throw McpServerError("registry listing returned no addresses");
    }
    for (const nlohmann::json &item : *listed) {
      if (item.is_string()) {
        addresses.push_back(item.get<std::string>());
      }
    }
    const auto next = outcome.result->find("cursor");
    if (next != outcome.result->end() && next->is_string()) {
      cursor = next->get<std::string>();
    } else {
      cursor = std::nullopt;
      break;
    }
  }
  if (addresses.size() > limits_.max_list_items) {
    addresses.resize(limits_.max_list_items);
  }
  std::vector<std::string> catalog;
  for (const std::string &address : addresses) {
    const std::string object_class = parse(address).object_class();
    if (!exposure_.admits_resource_class(object_class)) {
      continue;
    }
    catalog.push_back(address);
    if (object_class == "view" && catalog.size() < limits_.max_list_items) {
      for (const std::string &widget : view_widgets(peer, address)) {
        catalog.push_back(widget);
      }
    }
  }
  if (catalog.size() > limits_.max_list_items) {
    catalog.resize(limits_.max_list_items);
  }
  return catalog;
}

std::vector<std::string>
McpServerCore::view_widgets(const Peer &peer, const std::string &view_address) {
  const control::ControlOutcome outcome = dispatch_sync(
      "list", view_address,
      {{"pageSize", std::min<std::int64_t>(1000, limits_.max_list_page_items)}},
      peer);
  if (!outcome.ok() || !outcome.result.has_value()) {
    return {};
  }
  const auto listed = outcome.result->find("addresses");
  if (listed == outcome.result->end() || !listed->is_array()) {
    return {};
  }
  std::vector<std::string> widgets;
  for (const nlohmann::json &item : *listed) {
    if (item.is_string() &&
        parse(item.get<std::string>()).object_class() == "widget") {
      widgets.push_back(item.get<std::string>());
    }
  }
  return widgets;
}

std::optional<nlohmann::json>
McpServerCore::handle_resources_list(Peer &peer,
                                     const nlohmann::json &request_id,
                                     const nlohmann::json &params) {
  require_active(peer.identifier);
  const std::vector<std::string> addresses = registry_addresses(peer);
  std::vector<nlohmann::json> catalog;
  catalog.reserve(addresses.size());
  for (const std::string &address : addresses) {
    const std::string object_class = parse(address).object_class();
    catalog.push_back(
        resource_descriptor(address, object_class, "AVUI " + object_class));
  }
  const std::int64_t generation = resource_generation_.observe(addresses);
  return paged_result(request_id, "resources", catalog, generation, params);
}

control::ControlOutcome McpServerCore::dispatch_sync(
    const std::string &method, const std::string &target,
    const nlohmann::json &arguments, const Peer &peer) {
  ++next_envelope_;
  const std::uint64_t sequence = next_envelope_;
  control::ControlEnvelope envelope;
  envelope.id = "mcp-" + std::to_string(sequence);
  envelope.method = method;
  envelope.target = target;
  envelope.arguments = arguments;
  envelope.trace_id = "mcp-trace-" + std::to_string(sequence);
  envelope.capability_token = peer.token;
  envelope.session_id = peer.identifier;
  std::optional<control::ControlOutcome> completed;
  submit_or_throw(
      std::move(envelope),
      [&completed](control::ControlOutcome outcome) {
        completed = std::move(outcome);
      },
      "control submission hit queue backpressure");
  pump_queue();
  if (!completed.has_value()) {
    throw McpServerError("control submission did not complete");
  }
  return std::move(*completed);
}

std::string McpServerCore::resource_class(const nlohmann::json &uri) const {
  if (!uri.is_string() || uri.get<std::string>().rfind("avui://", 0) != 0) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "resource uri must be an avui:// address");
  }
  Address parsed;
  try {
    parsed = parse(uri.get<std::string>());
  } catch (const std::exception &) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "resource uri is not an avui:// address");
  }
  if ("avui://app/" + parsed.app != app_address_) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "resource uri escapes this application");
  }
  const std::string object_class = parsed.object_class();
  if (!exposure_.admits_resource_class(object_class)) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "resource class '" + object_class +
                               "' is not author-exposed");
  }
  return object_class;
}

std::optional<nlohmann::json>
McpServerCore::handle_resources_read(Peer &peer,
                                     const nlohmann::json &request_id,
                                     const nlohmann::json &params) {
  require_active(peer.identifier);
  const std::string object_class =
      resource_class(params.value("uri", nlohmann::json()));
  const std::string uri = params["uri"].get<std::string>();
  const control::ControlOutcome outcome =
      dispatch_sync(resource_read_operation(object_class), uri,
                    nlohmann::json::object(), peer);
  if (!outcome.ok() || !outcome.result.has_value()) {
    return error_from_control(request_id, outcome.error->to_json());
  }
  std::string text = outcome.result->dump();
  if (text.size() > limits_.max_content_text_characters) {
    text.resize(limits_.max_content_text_characters);
  }
  return result_response(
      request_id,
      {{"contents", nlohmann::json::array({{{"uri", uri},
                                            {"mimeType", "application/json"},
                                            {"text", std::move(text)}}})}});
}

std::optional<nlohmann::json>
McpServerCore::handle_resources_subscribe(Peer &peer,
                                          const nlohmann::json &request_id,
                                          const nlohmann::json &params) {
  require_active(peer.identifier);
  const std::string object_class =
      resource_class(params.value("uri", nlohmann::json()));
  const std::string uri = params["uri"].get<std::string>();
  if (!resource_watch_admitted(object_class)) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "class '" + object_class +
                               "' does not admit watch subscriptions");
  }
  if (peer.subscriptions.find(uri) != peer.subscriptions.end()) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "resource already subscribed");
  }
  if (peer.subscriptions.size() >= limits_.max_subscriptions_per_peer) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "peer subscription bound is full");
  }
  ++next_envelope_;
  const std::uint64_t sequence = next_envelope_;
  const std::string cancellation = "mcp-watch-" + std::to_string(sequence);
  control::ControlEnvelope envelope;
  envelope.id = cancellation;
  envelope.method = "watch";
  envelope.target = uri;
  envelope.arguments = nlohmann::json::object();
  envelope.trace_id = "mcp-trace-watch-" + std::to_string(sequence);
  envelope.capability_token = peer.token;
  envelope.session_id = peer.identifier;
  envelope.cancellation_token = cancellation;

  auto open = std::make_shared<bool>(true);
  const std::string peer_id = peer.identifier;
  control::ControlDispatcher::Completion complete =
      [this, open, request_id, uri, peer_id](control::ControlOutcome outcome) {
        if (*open) {
          *open = false;
          if (!outcome.ok() || !outcome.result.has_value()) {
            ready_.emplace_back(
                peer_id,
                error_from_control(request_id, outcome.error->to_json()));
            return;
          }
          ready_.emplace_back(
              peer_id, result_response(request_id, nlohmann::json::object()));
          return;
        }
        if (outcome.ok() && outcome.result.has_value() &&
            outcome.result->is_object()) {
          const auto kind = outcome.result->find("kind");
          if (kind != outcome.result->end() && *kind == "changed") {
            notify(
                std::string(kResourceUpdatedNotification),
                {{"uri", uri},
                 {"subscriptionId",
                  outcome.result->value("subscriptionId", nlohmann::json())}});
          }
        }
      };

  submit_or_throw(std::move(envelope), std::move(complete),
                  "resource subscription hit queue backpressure");
  pump_queue();
  peers_.at(peer_id).subscriptions.emplace(uri, cancellation);
  std::vector<std::pair<std::string, nlohmann::json>> ready = take_ready();
  for (std::size_t index = 0; index < ready.size(); ++index) {
    if (ready[index].first == peer_id &&
        ready[index].second.value("id", nlohmann::json()) == request_id) {
      nlohmann::json response = std::move(ready[index].second);
      ready.erase(ready.begin() + index);
      ready_ = std::move(ready);
      return response;
    }
  }
  ready_ = std::move(ready);
  return std::nullopt;
}

std::optional<nlohmann::json>
McpServerCore::handle_resources_unsubscribe(Peer &peer,
                                            const nlohmann::json &request_id,
                                            const nlohmann::json &params) {
  require_active(peer.identifier);
  const auto uri = params.find("uri");
  if (uri == params.end() || !uri->is_string()) {
    throw McpProtocolError(kJsonRpcInvalidParams, "unknown subscription");
  }
  const auto subscription = peer.subscriptions.find(uri->get<std::string>());
  if (subscription == peer.subscriptions.end()) {
    throw McpProtocolError(kJsonRpcInvalidParams, "unknown subscription");
  }
  const std::string token = subscription->second;
  peer.subscriptions.erase(subscription);
  if (cancel_) {
    cancel_(token);
  }
  pump_queue();
  return result_response(request_id, nlohmann::json::object());
}

// -- prompts ------------------------------------------------------------------

std::optional<nlohmann::json>
McpServerCore::handle_prompts_list(Peer &peer, const nlohmann::json &request_id,
                                   const nlohmann::json &params) {
  require_active(peer.identifier);
  std::vector<McpPromptTemplate> templates = exposure_.prompts;
  std::sort(templates.begin(), templates.end(),
            [](const McpPromptTemplate &left, const McpPromptTemplate &right) {
              return left.name < right.name;
            });
  std::vector<nlohmann::json> catalog;
  std::vector<std::string> fingerprints;
  for (const McpPromptTemplate &prompt : templates) {
    catalog.push_back(prompt_descriptor(prompt));
    fingerprints.push_back(catalog.back().dump());
  }
  const std::int64_t generation = prompt_generation_.observe(fingerprints);
  return paged_result(request_id, "prompts", catalog, generation, params);
}

std::optional<nlohmann::json>
McpServerCore::handle_prompts_get(Peer &peer, const nlohmann::json &request_id,
                                  const nlohmann::json &params) {
  require_active(peer.identifier);
  const auto name = params.find("name");
  if (name == params.end() || !name->is_string()) {
    throw McpProtocolError(kJsonRpcInvalidParams, "prompts/get requires name");
  }
  const McpPromptTemplate *selected = nullptr;
  for (const McpPromptTemplate &prompt : exposure_.prompts) {
    if (prompt.name == name->get<std::string>()) {
      selected = &prompt;
      break;
    }
  }
  if (selected == nullptr) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "unknown prompt '" + name->get<std::string>() + "'");
  }
  nlohmann::json arguments = nlohmann::json::object();
  const auto declared = params.find("arguments");
  if (declared != params.end() && !declared->is_null()) {
    if (!declared->is_object()) {
      throw McpProtocolError(kJsonRpcInvalidParams,
                             "prompt arguments must be an object");
    }
    arguments = *declared;
  }
  return result_response(request_id,
                         expand_prompt(*selected, arguments, limits_));
}

// -- helpers
// --------------------------------------------------------------------

void McpServerCore::cancel_pending(const std::string &peer_id) {
  std::vector<std::string> keys;
  for (const auto &[key, call] : pending_) {
    if (call.peer_id == peer_id) {
      keys.push_back(key);
    }
  }
  for (const std::string &key : keys) {
    const std::string token = pending_.at(key).cancellation_token;
    pending_.erase(key);
    if (cancel_) {
      cancel_(token);
    }
  }
}

// -- adapter
// --------------------------------------------------------------------

McpServerAdapter::McpServerAdapter(control::AdapterDescriptor descriptor,
                                   std::string app_address,
                                   McpServerExposure exposure,
                                   McpServerInfo server_info, McpLimits limits,
                                   bool allow_compat, GrantIssuer grant_issuer,
                                   CommandSourceProvider command_sources,
                                   PumpFn pump,
                                   NotificationSink notification_sink,
                                   CancelRequest cancel, RejectSession reject)
    : descriptor_(std::move(descriptor)), app_address_(std::move(app_address)),
      exposure_(std::move(exposure)), server_info_(std::move(server_info)),
      limits_(limits), allow_compat_(allow_compat),
      grant_issuer_(std::move(grant_issuer)),
      command_sources_(std::move(command_sources)), pump_(std::move(pump)),
      notification_sink_(std::move(notification_sink)),
      cancel_(std::move(cancel)), reject_(std::move(reject)) {
  descriptor_.validate();
}

void McpServerAdapter::start(control::AdapterSessionApi &api) {
  if (core_) {
    return;
  }
  core_ = std::make_unique<McpServerCore>(
      api, app_address_, exposure_, server_info_, limits_, allow_compat_,
      grant_issuer_, command_sources_, pump_, notification_sink_, cancel_,
      reject_);
}

void McpServerAdapter::stop() {
  if (!core_) {
    return;
  }
  core_->close();
  core_.reset();
}

} // namespace avui::mcp
