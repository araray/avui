#include <avui/mcp/projection.hpp>

#include <algorithm>
#include <set>

namespace avui::mcp {

const std::vector<std::string> kMcpResourceClasses = {
    "binding",   "command",  "diagnostic", "model", "provider", "selection",
    "semantree", "snapshot", "tag",        "view",  "widget"};

const std::vector<std::string> kNonToolOperations = {"command.invoke", "watch",
                                                     "inspect", "list"};

namespace {

const std::vector<std::pair<std::string_view, std::string_view>> kToolKindJson =
    {{"string", "string"},   {"integer", "integer"}, {"number", "number"},
     {"boolean", "boolean"}, {"object", "object"},   {"array", "array"},
     {"any", "object"}};

bool contains(const std::vector<std::string> &values, std::string_view needle) {
  return std::find(values.begin(), values.end(), needle) != values.end();
}

bool bounded_text(const std::string &value, std::size_t maximum,
                  bool allow_empty) {
  return (allow_empty || !value.empty()) &&
         value.find('\0') == std::string::npos && value.size() <= maximum;
}

bool unique_texts(const std::vector<std::string> &values) {
  std::set<std::string> seen(values.begin(), values.end());
  return seen.size() == values.size();
}

std::vector<std::string> operation_names() {
  std::vector<std::string> names;
  for (const control::OperationDescriptor &descriptor :
       control::operation_catalog().descriptors()) {
    names.push_back(descriptor.name);
  }
  return names;
}

std::string json_text(const nlohmann::json &value) { return value.dump(); }

// Python str() spelling for scalar substitution values: the shared corpus
// pins Python's rendering, so booleans and nulls use Python's words.
std::string prompt_text(const nlohmann::json &value, const McpLimits &limits) {
  std::string rendered;
  if (value.is_null()) {
    rendered = "";
  } else if (value.is_boolean()) {
    rendered = value.get<bool>() ? "True" : "False";
  } else if (value.is_number_integer()) {
    rendered = std::to_string(value.get<long long>());
  } else if (value.is_number()) {
    rendered = value.dump();
  } else if (value.is_string()) {
    rendered = value.get<std::string>();
  } else {
    rendered = json_text(value);
  }
  rendered.erase(std::remove(rendered.begin(), rendered.end(), '\0'),
                 rendered.end());
  if (rendered.size() > limits.max_content_text_characters) {
    rendered.resize(limits.max_content_text_characters);
  }
  return rendered;
}

} // namespace

void CommandToolField::validate() const {
  if (!bounded_text(name, 256, false)) {
    throw McpProjectionError(
        "command argument field name must be bounded non-empty");
  }
  bool known = false;
  for (const auto &[kind, json_kind] : kToolKindJson) {
    if (kind == this->kind) {
      known = true;
      break;
    }
  }
  if (!known) {
    throw McpProjectionError("command argument kind is unknown");
  }
}

void CommandToolSource::validate() const {
  if (!bounded_text(identifier, 128, false)) {
    throw McpProjectionError(
        "command tool identifier must be bounded non-empty text");
  }
  if (!bounded_text(title, 256, true) ||
      !bounded_text(description, 1'024, true) ||
      !bounded_text(provider_id, 128, true)) {
    throw McpProjectionError("command tool text fields must be bounded");
  }
  for (const CommandToolField &field : arg_schema) {
    field.validate();
  }
}

void McpPromptArgument::validate() const {
  if (!bounded_text(name, 128, false)) {
    throw McpProjectionError("prompt argument name must be bounded non-empty");
  }
  if (!bounded_text(description, 512, true)) {
    throw McpProjectionError("prompt argument description must be bounded");
  }
}

void McpPromptTemplate::validate() const {
  if (!bounded_text(name, 128, false) ||
      name.rfind(std::string(kOperationToolPrefix), 0) == 0) {
    throw McpProjectionError(
        "prompt name must be bounded text and not tool-reserved");
  }
  if (!bounded_text(description, 1'024, true) ||
      !bounded_text(template_text, 16'384, true)) {
    throw McpProjectionError("prompt text fields must be bounded");
  }
  if (arguments.size() > 32) {
    throw McpProjectionError("prompt declares too many arguments");
  }
  std::set<std::string> names;
  for (const McpPromptArgument &argument : arguments) {
    argument.validate();
    names.insert(argument.name);
  }
  if (names.size() != arguments.size()) {
    throw McpProjectionError("prompt argument names must be unique");
  }
}

void McpServerExposure::validate() const {
  if (!unique_texts(resource_classes)) {
    throw McpProjectionError("MCP exposure resource_classes must be unique");
  }
  for (const std::string &object_class : resource_classes) {
    if (!contains(kMcpResourceClasses, object_class)) {
      throw McpProjectionError(
          "MCP exposure resource_classes contains unknown value");
    }
  }
  if (!unique_texts(operation_tools)) {
    throw McpProjectionError("MCP exposure operation_tools must be unique");
  }
  const std::vector<std::string> catalog = operation_names();
  for (const std::string &operation : operation_tools) {
    if (!contains(catalog, operation)) {
      throw McpProjectionError(
          "MCP exposure operation_tools contains unknown value");
    }
    if (contains(kNonToolOperations, operation)) {
      throw McpProjectionError("operation is never projected as a tool: " +
                               operation);
    }
  }
  std::set<std::string> prompt_names;
  for (const McpPromptTemplate &prompt : prompts) {
    prompt.validate();
    prompt_names.insert(prompt.name);
  }
  if (prompt_names.size() != prompts.size()) {
    throw McpProjectionError("MCP exposure prompt names must be unique");
  }
}

bool McpServerExposure::admits_resource_class(
    std::string_view object_class) const {
  return contains(resource_classes, object_class);
}

nlohmann::json annotations_for(const control::OperationDescriptor &descriptor) {
  const bool read_only =
      descriptor.side_effect == control::SideEffectLevel::Read;
  const bool destructive =
      descriptor.side_effect == control::SideEffectLevel::Mutating ||
      descriptor.side_effect == control::SideEffectLevel::Critical;
  return {
      {"readOnlyHint", read_only},
      {"destructiveHint", destructive},
      {"idempotentHint", descriptor.idempotent},
      {"openWorldHint",
       descriptor.side_effect == control::SideEffectLevel::Critical},
  };
}

namespace {

std::string_view tool_kind_json(std::string_view kind) {
  for (const auto &[name, json_kind] : kToolKindJson) {
    if (name == kind) {
      return json_kind;
    }
  }
  return "object";
}

nlohmann::json
input_schema_from_fields(const std::vector<CommandToolField> &fields,
                         bool include_target) {
  nlohmann::json properties = nlohmann::json::object();
  std::vector<std::string> required;
  if (include_target) {
    properties["target"] = {{"type", "string"},
                            {"description", kToolAddressDescription}};
    required.emplace_back("target");
  }
  for (const CommandToolField &field : fields) {
    properties[field.name] = {{"type", tool_kind_json(field.kind)}};
    if (field.required) {
      required.push_back(field.name);
    }
  }
  nlohmann::json schema = {{"type", "object"},
                           {"properties", std::move(properties)},
                           {"additionalProperties", false}};
  if (!required.empty()) {
    std::sort(required.begin(), required.end());
    schema["required"] = std::move(required);
  }
  return schema;
}

} // namespace

nlohmann::json command_tool_descriptor(const CommandToolSource &source) {
  source.validate();
  if (source.identifier.size() > 128) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "command tool identifier exceeds its bound");
  }
  const control::OperationDescriptor &descriptor =
      control::operation_catalog().descriptor("command.invoke");
  nlohmann::json tool = {
      {"name", source.identifier},
      {"title", source.title.empty() ? source.identifier : source.title},
      {"description",
       !source.description.empty()
           ? source.description
           : (!source.title.empty() ? source.title : source.identifier)},
      {"inputSchema", input_schema_from_fields(source.arg_schema, false)},
      {"annotations", annotations_for(descriptor)},
      {"avuiCapability",
       source.provider_id.empty() ? "command.invoke" : "provider.exec"},
  };
  return tool;
}

namespace {

// Frozen per-operation argument projection (AVUI-MCP-015): an empty object
// schema means the argument accepts any JSON value.
const std::vector<std::pair<std::string_view, nlohmann::json>>
    kOperationArgumentSchemas = {
        {"inspect", nlohmann::json::object()},
        {"list",
         {{"cursor", {{"type", "string"}}},
          {"pageSize", {{"type", "integer"}}}}},
        {"get", nlohmann::json::object()},
        {"property.set",
         {{"property", {{"type", "string"}}},
          {"value", nlohmann::json::object()}}},
        {"focus.set", nlohmann::json::object()},
        {"selection.apply", {{"ranges", {{"type", "array"}}}}},
        {"scroll.to",
         {{"offset", {{"type", "object"}}},
          {"anchor", nlohmann::json::object()},
          {"column", {{"type", "integer"}}}}},
        {"input.inject", {{"events", {{"type", "array"}}}}},
        {"provider.refresh", nlohmann::json::object()},
        {"binding.update", nlohmann::json::object()},
        {"model.export",
         {{"format", {{"type", "string"}}},
          {"destination", {{"type", "string"}}},
          {"scope", {{"type", "string"}}},
          {"force", {{"type", "boolean"}}},
          {"presentation", {{"type", "string"}}}}},
        {"snapshot.capture", nlohmann::json::object()},
        {"snapshot.restore", {{"snapshot", {{"type", "string"}}}}},
        {"approval.decide",
         {{"outcome", {{"type", "string"}}}, {"scope", {{"type", "string"}}}}},
        {"lifecycle.control",
         {{"action", {{"type", "string"}}}, {"reason", {{"type", "string"}}}}},
        {"config.reload",
         {{"document", {{"type", "object"}}},
          {"documentDigest", {{"type", "string"}}},
          {"allow", {{"type", "object"}}}}},
};

const std::vector<std::pair<std::string_view, std::vector<std::string>>>
    kOperationRequiredArguments = {
        {"list", {}},
        {"property.set", {"property", "value"}},
        {"selection.apply", {"ranges"}},
        {"scroll.to", {}},
        {"input.inject", {"events"}},
        {"model.export", {"format", "destination", "scope", "force"}},
        {"snapshot.restore", {"snapshot"}},
        {"approval.decide", {"outcome"}},
        {"lifecycle.control", {"action"}},
        {"config.reload", {"document", "documentDigest", "allow"}},
};

const nlohmann::json &operation_argument_schema(std::string_view operation) {
  for (const auto &[name, schema] : kOperationArgumentSchemas) {
    if (name == operation) {
      return schema;
    }
  }
  throw McpProjectionError("operation argument schema is not frozen");
}

std::vector<std::string> operation_required(std::string_view operation) {
  for (const auto &[name, required] : kOperationRequiredArguments) {
    if (name == operation) {
      return required;
    }
  }
  return {};
}

nlohmann::json
capability_label(const control::OperationDescriptor &descriptor) {
  if (descriptor.required_capabilities.size() == 1) {
    return descriptor.required_capabilities.front();
  }
  return descriptor.required_capabilities;
}

} // namespace

nlohmann::json operation_tool_descriptor(std::string_view operation) {
  const control::OperationDescriptor &descriptor =
      control::operation_catalog().descriptor(operation);
  if (descriptor.capability_mode == control::CapabilityMode::None) {
    throw McpProjectionError("operation carries no capability surface: " +
                             std::string(operation));
  }
  nlohmann::json properties = nlohmann::json::object();
  properties["target"] = {{"type", "string"},
                          {"description", kToolAddressDescription}};
  for (const auto &[name, schema] :
       operation_argument_schema(operation).items()) {
    properties[name] = schema;
  }
  nlohmann::json input_schema = {{"type", "object"},
                                 {"properties", std::move(properties)},
                                 {"additionalProperties", false}};
  std::vector<std::string> required = operation_required(operation);
  if (!required.empty()) {
    required.emplace_back("target");
    std::sort(required.begin(), required.end());
    input_schema["required"] = std::move(required);
  }
  const std::string description =
      "Invokes the AVUI control-plane operation '" + std::string(operation) +
      "' (side effect " + control::to_string(descriptor.side_effect) +
      ", default timeout " + std::to_string(descriptor.timeout.default_ms) +
      " ms, cancellation " + control::to_string(descriptor.cancellation) +
      "). Authorization derives from the neutral capability policy; these "
      "annotations are hints only.";
  return {
      {"name", std::string(kOperationToolPrefix) + std::string(operation)},
      {"title", "AVUI control operation " + std::string(operation)},
      {"description", description},
      {"inputSchema", std::move(input_schema)},
      {"annotations", annotations_for(descriptor)},
      {"avuiCapability", capability_label(descriptor)},
  };
}

nlohmann::json resource_descriptor(std::string_view address,
                                   std::string_view object_class,
                                   std::string_view summary) {
  if (address.rfind("avui://", 0) != 0) {
    throw McpProjectionError("resource uri must be an avui:// address");
  }
  const std::string text(address);
  const std::string leaf = text.substr(text.rfind('/') + 1);
  return {
      {"uri", text},
      {"name", leaf.empty() ? text : leaf},
      {"title", "AVUI " + std::string(object_class) + " " + leaf},
      {"description", std::string(summary)},
      {"mimeType", "application/json"},
      {"avuiClass", std::string(object_class)},
  };
}

std::string resource_read_operation(std::string_view object_class) {
  const control::OperationDescriptor &descriptor =
      control::operation_catalog().descriptor("get");
  if (descriptor.admits_target(object_class)) {
    return "get";
  }
  return "inspect";
}

bool resource_watch_admitted(std::string_view object_class) {
  return control::operation_catalog().descriptor("watch").admits_target(
      object_class);
}

nlohmann::json prompt_descriptor(const McpPromptTemplate &prompt_template) {
  nlohmann::json arguments = nlohmann::json::array();
  for (const McpPromptArgument &argument : prompt_template.arguments) {
    arguments.push_back({{"name", argument.name},
                         {"description", argument.description},
                         {"required", argument.required}});
  }
  return {{"name", prompt_template.name},
          {"description", prompt_template.description},
          {"arguments", std::move(arguments)}};
}

nlohmann::json expand_prompt(const McpPromptTemplate &prompt_template,
                             const nlohmann::json &arguments,
                             const McpLimits &limits) {
  prompt_template.validate();
  if (!arguments.is_object()) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "prompt arguments must be an object");
  }
  std::set<std::string> declared;
  for (const McpPromptArgument &argument : prompt_template.arguments) {
    declared.insert(argument.name);
  }
  std::vector<std::string> unknown;
  for (const auto &[name, value] : arguments.items()) {
    if (declared.find(name) == declared.end()) {
      unknown.push_back(name);
    }
  }
  std::sort(unknown.begin(), unknown.end());
  if (!unknown.empty()) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "unknown prompt argument '" + unknown.front() + "'");
  }
  for (const McpPromptArgument &argument : prompt_template.arguments) {
    if (argument.required && arguments.find(argument.name) == arguments.end()) {
      throw McpProtocolError(kJsonRpcInvalidParams,
                             "required prompt argument '" + argument.name +
                                 "' missing");
    }
  }
  std::string rendered = prompt_template.template_text;
  for (const std::string &name : declared) {
    const std::string placeholder = "{" + name + "}";
    if (rendered.find(placeholder) == std::string::npos) {
      continue;
    }
    const auto value = arguments.find(name);
    const std::string substitute = prompt_text(
        value == arguments.end() ? nlohmann::json() : *value, limits);
    std::size_t position = 0;
    while ((position = rendered.find(placeholder, position)) !=
           std::string::npos) {
      rendered.replace(position, placeholder.size(), substitute);
      position += substitute.size();
    }
  }
  if (rendered.size() > limits.max_content_text_characters) {
    rendered.resize(limits.max_content_text_characters);
  }
  return {
      {"description", prompt_template.description},
      {"messages",
       nlohmann::json::array(
           {{{"role", "user"},
             {"content", {{"type", "text"}, {"text", std::move(rendered)}}}}})},
  };
}

std::string render_result_text(const nlohmann::json &result,
                               const McpLimits &limits) {
  std::string text;
  const auto status = result.find("status");
  if (status != result.end() && status->is_string()) {
    text += "status: " + status->get<std::string>();
    const auto correlation = result.find("correlationId");
    if (correlation != result.end() && correlation->is_string() &&
        !correlation->get<std::string>().empty()) {
      text += "\ncorrelationId: " + correlation->get<std::string>();
    }
    const auto diagnostic = result.find("diagnostic");
    if (diagnostic != result.end() && diagnostic->is_string() &&
        !diagnostic->get<std::string>().empty()) {
      text += "\ndiagnostic: " + diagnostic->get<std::string>();
    }
    const auto value = result.find("value");
    if (value != result.end() && !value->is_null()) {
      text += "\nvalue: " + json_text(*value);
    }
  } else {
    text = json_text(result);
  }
  if (text.size() > limits.max_content_text_characters) {
    text.resize(limits.max_content_text_characters);
  }
  if (text.size() == limits.max_content_text_characters) {
    text.resize(limits.max_content_text_characters - 3);
    while (!text.empty() && (text.back() == ' ' || text.back() == '\t' ||
                             text.back() == '\n' || text.back() == '\r' ||
                             text.back() == '\f' || text.back() == '\v')) {
      text.pop_back();
    }
    text += "...";
  }
  return text;
}

nlohmann::json tool_result_payload(const nlohmann::json &result,
                                   const McpLimits &limits) {
  return {
      {"content",
       nlohmann::json::array(
           {{{"type", "text"}, {"text", render_result_text(result, limits)}}})},
      {"structuredContent", result},
      {"isError", false},
  };
}

std::string encode_page_cursor(std::int64_t generation, std::int64_t offset) {
  if (generation < 0 || offset < 0) {
    throw McpProjectionError(
        "page cursor generation and offset must be non-negative");
  }
  return "avui-mcp-1:" + std::to_string(generation) + ":" +
         std::to_string(offset);
}

std::pair<std::int64_t, std::int64_t>
decode_page_cursor(const nlohmann::json &cursor) {
  static constexpr std::string_view prefix = "avui-mcp-1:";
  if (!cursor.is_string()) {
    throw McpProtocolError(kJsonRpcInvalidParams, "MCP cursor is invalid");
  }
  const std::string text = cursor.get<std::string>();
  if (text.rfind(std::string(prefix), 0) != 0 || text.size() > 128) {
    throw McpProtocolError(kJsonRpcInvalidParams, "MCP cursor is invalid");
  }
  const std::string body = text.substr(prefix.size());
  const std::size_t divider = body.find(':');
  if (divider == std::string::npos ||
      body.find(':', divider + 1) != std::string::npos) {
    throw McpProtocolError(kJsonRpcInvalidParams, "MCP cursor is invalid");
  }
  const std::string first = body.substr(0, divider);
  const std::string second = body.substr(divider + 1);
  const auto digits = [](const std::string &part) {
    return !part.empty() && part.size() <= 18 &&
           std::all_of(part.begin(), part.end(),
                       [](char c) { return c >= '0' && c <= '9'; });
  };
  if (!digits(first) || !digits(second)) {
    throw McpProtocolError(kJsonRpcInvalidParams, "MCP cursor is invalid");
  }
  return {std::stoll(first), std::stoll(second)};
}

McpPageSlice page_slice(const std::vector<nlohmann::json> &items,
                        std::int64_t generation, std::int64_t page_size,
                        std::int64_t offset, const McpLimits &limits) {
  if (page_size < 1 ||
      page_size > static_cast<std::int64_t>(limits.max_list_page_items)) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "pageSize must be an integer in [1, " +
                               std::to_string(limits.max_list_page_items) +
                               "]");
  }
  if (offset < 0) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "page offset must be bounded");
  }
  if (offset > static_cast<std::int64_t>(items.size())) {
    throw McpProtocolError(kJsonRpcInvalidParams,
                           "page offset is past the end of the registry");
  }
  const std::size_t begin = static_cast<std::size_t>(offset);
  const std::size_t count = std::min<std::size_t>(
      static_cast<std::size_t>(page_size), items.size() - begin);
  std::vector<nlohmann::json> page(items.begin() + begin,
                                   items.begin() + begin + count);
  const std::int64_t next_offset = offset + page_size;
  std::optional<std::string> next_cursor;
  if (next_offset < static_cast<std::int64_t>(items.size())) {
    next_cursor = encode_page_cursor(generation, next_offset);
  }
  return {std::move(page), std::move(next_cursor)};
}

std::int64_t
McpRegistryGeneration::observe(const std::vector<std::string> &catalog) {
  if (!fingerprint_.has_value() || *fingerprint_ != catalog) {
    ++generation_;
    fingerprint_ = catalog;
  }
  return generation_;
}

} // namespace avui::mcp
