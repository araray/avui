#include <avui/mcp/client.hpp>

#include <algorithm>
#include <set>

namespace avui::mcp {

const std::vector<std::string> kImportRiskCatalog = {"low", "moderate", "high"};

namespace {

bool bounded_text(const std::string &value, std::size_t maximum) {
  return !value.empty() && value.find('\0') == std::string::npos &&
         value.size() <= maximum;
}

const std::set<std::string> kSchemaKinds = {"string",  "integer", "number",
                                            "boolean", "object",  "array"};

std::vector<CommandToolField> fields_from_schema(const nlohmann::json &schema) {
  std::vector<CommandToolField> fields;
  if (!schema.is_object()) {
    return fields;
  }
  const auto properties = schema.find("properties");
  if (properties == schema.end() || !properties->is_object()) {
    return fields;
  }
  std::set<std::string> required_names;
  const auto required = schema.find("required");
  if (required != schema.end() && required->is_array()) {
    for (const nlohmann::json &item : *required) {
      if (item.is_string()) {
        required_names.insert(item.get<std::string>());
      }
    }
  }
  for (const auto &[name, body] : properties->items()) {
    std::string kind = "any";
    if (body.is_object()) {
      const auto declared = body.find("type");
      if (declared != body.end() && declared->is_string() &&
          kSchemaKinds.count(declared->get<std::string>()) != 0) {
        kind = declared->get<std::string>();
      }
    }
    CommandToolField field{name, kind, required_names.count(name) != 0};
    field.validate();
    fields.push_back(std::move(field));
  }
  return fields;
}

nlohmann::json
provenance_json(const std::map<std::string, std::string> &provenance) {
  nlohmann::json result = nlohmann::json::object();
  for (const auto &[key, value] : provenance) {
    result[key] = value;
  }
  return result;
}

} // namespace

void McpServerDescriptor::validate() const {
  if (!bounded_text(identifier, 128) || !bounded_text(name, 256) ||
      !bounded_text(version, 128) || !bounded_text(transport, 128) ||
      !bounded_text(origin, 256) || !bounded_text(requested_version, 32) ||
      !bounded_text(trust_risk, 16)) {
    throw McpClientError("server descriptor fields must be bounded text");
  }
  if (std::find(kImportRiskCatalog.begin(), kImportRiskCatalog.end(),
                trust_risk) == kImportRiskCatalog.end()) {
    throw McpClientError("server trust risk '" + trust_risk +
                         "' is outside the closed set");
  }
}

std::string
McpImportPolicy::assign_risk(const nlohmann::json &,
                             const McpServerDescriptor &descriptor) const {
  // Server-supplied metadata is never an input.
  return descriptor.trust_risk;
}

nlohmann::json ImportedTool::to_json() const {
  nlohmann::json schema = nlohmann::json::array();
  for (const CommandToolField &field : input_schema) {
    schema.push_back({{"name", field.name},
                      {"kind", field.kind},
                      {"required", field.required}});
  }
  return {{"name", name},
          {"description", description},
          {"provenance", provenance_json(provenance)},
          {"risk", risk},
          {"inputSchema", std::move(schema)}};
}

nlohmann::json ImportedResource::to_json() const {
  return {{"name", name},
          {"uri", uri},
          {"description", description},
          {"provenance", provenance_json(provenance)},
          {"risk", risk}};
}

nlohmann::json ImportedPrompt::to_json() const {
  return {{"name", name},
          {"description", description},
          {"provenance", provenance_json(provenance)}};
}

void McpClientStatus::transition(const std::string &to) {
  static const std::map<std::string, std::vector<std::string>> transitions = {
      {"starting", {"running", "failed"}},
      {"running", {"failed", "disconnected"}},
      {"failed", {"starting", "disconnected"}},
      {"disconnected", {"starting"}},
  };
  const auto it = transitions.find(state_);
  const bool allowed =
      it != transitions.end() &&
      std::find(it->second.begin(), it->second.end(), to) != it->second.end();
  if (!allowed) {
    throw McpClientError("provider lifecycle cannot move '" + state_ +
                         "' to '" + to + "'");
  }
  state_ = to;
}

McpClientCore::McpClientCore(McpServerDescriptor descriptor,
                             McpTransport transport,
                             std::shared_ptr<const McpImportPolicy> policy,
                             McpLimits limits, bool allow_compat)
    : descriptor_(std::move(descriptor)), transport_(std::move(transport)),
      policy_(std::move(policy)), limits_(limits), allow_compat_(allow_compat) {
  descriptor_.validate();
  limits_.validate();
  if (!transport_) {
    throw McpClientError("MCP client core requires a transport callable");
  }
  if (!policy_) {
    policy_ = std::make_shared<McpImportPolicy>();
  }
}

void McpClientCore::attach_session_api(control::AdapterSessionApi api) {
  api_ = std::move(api);
}

std::string McpClientCore::connect() {
  if (session_open_) {
    throw McpClientError("client is already connected");
  }
  status_.transition("running");
  std::string negotiated;
  try {
    negotiated = handshake();
  } catch (const McpClientError &) {
    fail("unsupported negotiated version");
    throw;
  }
  negotiated_version_ = negotiated;
  if (api_.has_value()) {
    const std::string session_id = peer_session_id();
    if (!api_->find_session(session_id).has_value()) {
      api_->connect(
          session_id,
          control::ClientIdentity{descriptor_.name, descriptor_.version,
                                  descriptor_.transport, descriptor_.origin},
          "mcp-client-connect-" + descriptor_.identifier);
      api_->authenticate(session_id,
                         "mcp-client-authenticate-" + descriptor_.identifier);
      api_->activate(session_id, {negotiated}, {},
                     "mcp-client-active-" + descriptor_.identifier);
    }
  }
  session_open_ = true;
  return negotiated;
}

void McpClientCore::close(const std::string &reason) {
  if (session_open_ && api_.has_value()) {
    const std::string session_id = peer_session_id();
    const std::optional<control::SessionRecord> record =
        api_->find_session(session_id);
    if (record.has_value() &&
        record->state != control::SessionState::Disconnected) {
      if (record->state == control::SessionState::Active ||
          record->state == control::SessionState::Paused ||
          record->state == control::SessionState::Quarantined) {
        api_->disconnect(session_id,
                         "mcp-client-disconnect-" + descriptor_.identifier,
                         reason);
      }
      // Pre-active states are unreachable: connect() activates the session
      // synchronously before session_open_ is set.
    }
  }
  session_open_ = false;
  if (status_.state() == "running") {
    status_.transition("disconnected");
  }
}

void McpClientCore::fail(const std::string &reason) {
  if (reason.empty() || reason.size() > 1'024) {
    throw McpClientError("failure reason must be bounded text");
  }
  if (status_.state() == "running" || status_.state() == "starting") {
    status_.transition("failed");
  }
  close("provider failed: " + reason);
}

std::string McpClientCore::handshake() {
  const nlohmann::json response = request(
      "initialize",
      {{"protocolVersion", descriptor_.requested_version},
       {"capabilities", nlohmann::json::object()},
       {"clientInfo", {{"name", "avui"}, {"version", descriptor_.version}}}});
  const auto result = response.find("result");
  if (result == response.end() || !result->is_object()) {
    throw McpClientError("initialize response carries no result");
  }
  try {
    return negotiate_version(result->value("protocolVersion", nlohmann::json()),
                             allow_compat_);
  } catch (const McpProtocolError &error) {
    throw McpClientError(std::string("server negotiated an unsupported "
                                     "version: ") +
                         error.what());
  }
}

nlohmann::json McpClientCore::request(const std::string &method,
                                      const nlohmann::json &params) {
  if (status_.state() != "running") {
    throw McpClientError("client relationship is '" + status_.state() +
                         "'; not running");
  }
  ++next_request_;
  const nlohmann::json message = {{"jsonrpc", "2.0"},
                                  {"id", next_request_},
                                  {"method", method},
                                  {"params", params}};
  nlohmann::json response;
  try {
    response = transport_(message);
  } catch (const std::exception &error) {
    fail(std::string("transport failure: ") + error.what());
    throw McpClientError("transport failure during '" + method + "'");
  }
  if (!response.is_object()) {
    fail("transport returned a non-object response");
    throw McpClientError("transport returned a non-object response");
  }
  if (response.contains("error")) {
    fail("remote rejected '" + method + "'");
    throw McpClientError("remote rejected '" + method +
                         "': " + response["error"].dump());
  }
  return response;
}

McpImportSurface McpClientCore::import_surface() {
  const std::map<std::string, std::string> provenance = {
      {"server", descriptor_.name},
      {"serverVersion", descriptor_.version},
      {"transport", descriptor_.transport},
      {"origin", descriptor_.origin},
      {"protocolVersion",
       negotiated_version_.value_or(descriptor_.requested_version)},
  };
  McpImportSurface surface;
  const nlohmann::json tools_response =
      request("tools/list", nlohmann::json::object());
  const auto tools_result = tools_response.find("result");
  if (tools_result == tools_response.end() || !tools_result->is_object()) {
    throw McpClientError("tools/list response carries no result");
  }
  const auto tools = tools_result->find("tools");
  if (tools == tools_result->end() || !tools->is_array() ||
      tools->size() > limits_.max_list_items) {
    throw McpClientError("tools/list response is unbounded or malformed");
  }
  for (const nlohmann::json &tool : *tools) {
    if (!tool.is_object()) {
      continue;
    }
    const auto name = tool.find("name");
    if (name == tool.end() || !name->is_string() ||
        name->get<std::string>().empty()) {
      continue;
    }
    const auto description = tool.find("description");
    surface.tools.push_back(ImportedTool{
        name->get<std::string>(),
        description != tool.end() && description->is_string()
            ? description->get<std::string>()
            : "",
        provenance, policy_->assign_risk(tool, descriptor_),
        fields_from_schema(tool.value("inputSchema", nlohmann::json()))});
  }

  const nlohmann::json resources_response =
      request("resources/list", nlohmann::json::object());
  const auto resources_result = resources_response.find("result");
  if (resources_result != resources_response.end() &&
      resources_result->is_object()) {
    const auto resources = resources_result->find("resources");
    if (resources != resources_result->end() && resources->is_array() &&
        resources->size() <= limits_.max_list_items) {
      for (const nlohmann::json &resource : *resources) {
        if (!resource.is_object()) {
          continue;
        }
        const auto name = resource.find("name");
        const auto uri = resource.find("uri");
        if (name == resource.end() || !name->is_string() ||
            uri == resource.end() || !uri->is_string()) {
          continue;
        }
        const auto description = resource.find("description");
        surface.resources.push_back(ImportedResource{
            name->get<std::string>(), uri->get<std::string>(),
            description != resource.end() && description->is_string()
                ? description->get<std::string>()
                : "",
            provenance, policy_->assign_risk(resource, descriptor_)});
      }
    }
  }

  const nlohmann::json prompts_response =
      request("prompts/list", nlohmann::json::object());
  const auto prompts_result = prompts_response.find("result");
  if (prompts_result != prompts_response.end() && prompts_result->is_object()) {
    const auto prompts = prompts_result->find("prompts");
    if (prompts != prompts_result->end() && prompts->is_array() &&
        prompts->size() <= limits_.max_list_items) {
      for (const nlohmann::json &prompt : *prompts) {
        if (!prompt.is_object()) {
          continue;
        }
        const auto name = prompt.find("name");
        if (name == prompt.end() || !name->is_string()) {
          continue;
        }
        const auto description = prompt.find("description");
        surface.prompts.push_back(ImportedPrompt{
            name->get<std::string>(),
            description != prompt.end() && description->is_string()
                ? description->get<std::string>()
                : "",
            provenance});
      }
    }
  }
  return surface;
}

nlohmann::json McpClientCore::invoke_tool(const std::string &name,
                                          const nlohmann::json &arguments) {
  if (name.empty()) {
    throw McpClientError("tool name must be bounded text");
  }
  if (!arguments.is_object()) {
    throw McpClientError("tool arguments must be an object");
  }
  const nlohmann::json response =
      request("tools/call", {{"name", name}, {"arguments", arguments}});
  const auto result = response.find("result");
  if (result == response.end() || !result->is_object()) {
    fail("tool response carries no result");
    throw McpClientError("tool response carries no result");
  }
  return *result;
}

nlohmann::json McpClientCore::read_resource(const std::string &uri) {
  if (uri.empty()) {
    throw McpClientError("resource uri must be text");
  }
  const nlohmann::json response = request("resources/read", {{"uri", uri}});
  const auto result = response.find("result");
  if (result == response.end() || !result->is_object()) {
    fail("resource response carries no result");
    throw McpClientError("resource response carries no result");
  }
  return *result;
}

// -- adapter ------------------------------------------------------------------

McpClientAdapter::McpClientAdapter(
    control::AdapterDescriptor descriptor, McpServerDescriptor server,
    McpTransport transport, std::shared_ptr<const McpImportPolicy> policy,
    McpLimits limits, bool allow_compat)
    : descriptor_(std::move(descriptor)),
      core_(std::make_unique<McpClientCore>(
          std::move(server), std::move(transport), std::move(policy), limits,
          allow_compat)) {
  descriptor_.validate();
}

void McpClientAdapter::start(control::AdapterSessionApi &api) {
  core_->attach_session_api(api);
}

void McpClientAdapter::stop() {
  if (core_ && core_->status() == "running") {
    core_->close("adapter stopped");
  }
}

} // namespace avui::mcp
