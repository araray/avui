// Pure legacy configuration migration — native side of B02-M2. See
// migration.hpp for the contract; the message strings and transformation
// order mirror python/avui/config/migration.py so the frozen migration
// corpus (tests/migration/) stays byte-equivalent across runtimes.

#include <avui/config/migration.hpp>

#include <avui/config/schema.hpp>
#include <avui/messages.hpp>
#include <avui/config/source.hpp>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cstdio>
#include <cstring>
#include <set>
#include <stdexcept>
#include <utility>

#include <nlohmann/json.hpp>

#if !defined(_WIN32)
#include <fcntl.h>
#include <unistd.h>
#else
#include <fcntl.h>
#include <io.h>
#include <sys/stat.h>
#endif

namespace avui::config {
namespace {

constexpr std::size_t kMaxActionText = 512;
constexpr std::size_t kMaxSourceLabel = 4096;
constexpr std::size_t kMaxNameLength = 128;

const char *kShellExecutables[] = {
    "bash", "cmd",        "cmd.exe",        "csh",  "dash",     "fish",
    "ksh",  "powershell", "powershell.exe", "pwsh", "pwsh.exe", "sh",
    "tcsh", "zsh"};
const char *kShellWrappers[] = {"busybox", "command", "doas",   "env",
                                "env.exe", "nice",    "nohup",  "setsid",
                                "start",   "sudo",    "timeout"};

const char *kCallbackKeys[] = {"action",   "callback", "callbacks",
                               "function", "handler",  "on_click"};

struct LegacyWidgetType {
  const char *legacy;
  const char *v1;
};

const LegacyWidgetType kComponentClasses[] = {
    {"ButtonComponent", "button"},  {"LabelComponent", "label"},
    {"ListComponent", "list-view"}, {"ProgressBarComponent", "progress-bar"},
    {"TableComponent", "table"},    {"TextBoxComponent", "text-view"},
};

const char *kExtensionSources[][2] = {
    {"position", "x-avui2-position"},
    {"size", "x-avui2-size"},
    {"state", "x-avui2-state"},
    {"visible", "x-avui2-visible"},
    {"foreground_color", "x-avui2-foreground-color"},
    {"background_color", "x-avui2-background-color"},
    {"frame", "x-avui2-frame"},
};

bool in_string_list(const char *const *list, std::size_t count,
                    const std::string &value) {
  for (std::size_t index = 0; index < count; ++index) {
    if (value == list[index]) {
      return true;
    }
  }
  return false;
}

bool is_callback_key(const std::string &key) {
  if (key.rfind("on_", 0) == 0) {
    return true;
  }
  return in_string_list(kCallbackKeys,
                        sizeof(kCallbackKeys) / sizeof(*kCallbackKeys), key);
}

std::string bound(const std::string &text, std::size_t maximum) {
  if (text.size() <= maximum) {
    return text;
  }
  return text.substr(0, maximum);
}

// Bounded context string: never echoes hostile content beyond the bound.
nlohmann::json bounded_text(const std::string &text) {
  return bound(text, 256);
}

// Python str.strip() over the ASCII whitespace set.
std::string py_strip(const std::string &text) {
  const char *whitespace = " \t\n\r\v\f";
  const std::size_t begin = text.find_first_not_of(whitespace);
  if (begin == std::string::npos) {
    return "";
  }
  const std::size_t end = text.find_last_not_of(whitespace);
  return text.substr(begin, end - begin + 1);
}

// Python repr() of a plain ASCII-ish string (single-quote preference).
std::string py_repr(const std::string &text) {
  std::string out = "'";
  char buffer[8];
  for (const char character : text) {
    switch (character) {
    case '\\':
      out += "\\\\";
      break;
    case '\'':
      out += "\\'";
      break;
    case '\n':
      out += "\\n";
      break;
    case '\r':
      out += "\\r";
      break;
    case '\t':
      out += "\\t";
      break;
    default:
      if (static_cast<unsigned char>(character) < 0x20 ||
          static_cast<unsigned char>(character) == 0x7f) {
        std::snprintf(buffer, sizeof(buffer), "\\x%02x",
                      static_cast<unsigned char>(character));
        out += buffer;
      } else {
        out += character;
      }
    }
  }
  out += "'";
  return out;
}

// Python str() for scalar values; containers fall back to "" (their
// str() spelling never feeds a corpus artifact).
std::string py_str(const nlohmann::json &value) {
  if (value.is_string()) {
    return value.get<std::string>();
  }
  if (value.is_boolean()) {
    return value.get<bool>() ? "True" : "False";
  }
  if (value.is_null()) {
    return "None";
  }
  if (value.is_number_integer()) {
    return std::to_string(value.get<std::int64_t>());
  }
  if (value.is_number_float()) {
    return nlohmann::json(value.get<double>()).dump();
  }
  return "";
}

std::string python_type_name(const nlohmann::json &value) {
  if (value.is_object()) {
    return "dict";
  }
  if (value.is_array()) {
    return "list";
  }
  if (value.is_string()) {
    return "str";
  }
  if (value.is_boolean()) {
    return "bool";
  }
  if (value.is_number_integer()) {
    return "int";
  }
  if (value.is_number_float()) {
    return "float";
  }
  if (value.is_null()) {
    return "NoneType";
  }
  return "object";
}

const nlohmann::json *as_mapping(const nlohmann::json &value) {
  return value.is_object() ? &value : nullptr;
}

const nlohmann::json *as_sequence(const nlohmann::json &value) {
  return value.is_array() ? &value : nullptr;
}

std::string text_value(const nlohmann::json &value, std::string fallback = "") {
  if (value.is_string()) {
    return value.get<std::string>();
  }
  return fallback;
}

bool is_plain_number(const nlohmann::json &value) {
  return value.is_number() && !value.is_boolean();
}

std::vector<std::string> tag_values(const nlohmann::json &value) {
  std::vector<std::string> result;
  const auto *sequence = as_sequence(value);
  if (sequence == nullptr) {
    return result;
  }
  for (const auto &item : *sequence) {
    if (item.is_string()) {
      const std::string &tag = item.get_ref<const std::string &>();
      if (!tag.empty() &&
          std::find(result.begin(), result.end(), tag) == result.end()) {
        result.push_back(tag);
      }
    }
  }
  return result;
}

nlohmann::json legacy_extensions(const nlohmann::json &source) {
  nlohmann::json result = nlohmann::json::object();
  for (const auto &mapping : kExtensionSources) {
    const auto found = source.find(mapping[0]);
    if (found != source.end()) {
      result[mapping[1]] = *found;
    }
  }
  return result;
}

// Deterministic identifier allocator mirroring the Python `_Names`.
class NameAllocator {
public:
  std::string allocate(const nlohmann::json &value,
                       const std::string &fallback) {
    std::string spelling;
    if (!value.is_null()) {
      spelling = py_strip(py_str(value));
    }
    std::string candidate = substitute(spelling);
    if (candidate.empty() || !is_ascii_alpha(candidate[0])) {
      candidate = fallback;
    }
    candidate = candidate.substr(0, kMaxNameLength);
    if (!is_identifier(candidate)) {
      candidate = substitute(fallback).substr(0, kMaxNameLength);
    }
    const std::string base = candidate;
    int suffix = 2;
    while (used_.find(candidate) != used_.end()) {
      const std::string trailer = "-" + std::to_string(suffix);
      candidate = base.substr(0, kMaxNameLength - trailer.size()) + trailer;
      ++suffix;
    }
    used_.insert(candidate);
    return candidate;
  }

private:
  static bool is_ascii_alpha(char character) {
    return (character >= 'A' && character <= 'Z') ||
           (character >= 'a' && character <= 'z');
  }

  static bool is_name_character(char character) {
    return is_ascii_alpha(character) ||
           (character >= '0' && character <= '9') || character == '.' ||
           character == '_' || character == '/' || character == '-';
  }

  static std::string substitute(const std::string &text) {
    std::string out;
    bool pending_dash = false;
    for (const char character : text) {
      if (is_name_character(character)) {
        if (pending_dash) {
          out += '-';
          pending_dash = false;
        }
        out += character;
      } else if (!out.empty()) {
        pending_dash = true;
      }
    }
    // Python: re.sub(...)+.strip("-./_") collapses each run to one '-'
    // and then strips the strip-set from both ends.
    while (!out.empty() && (out.back() == '-' || out.back() == '.' ||
                            out.back() == '/' || out.back() == '_')) {
      out.pop_back();
    }
    return out;
  }

  static bool is_identifier(const std::string &text) {
    if (text.empty() || text.size() > kMaxNameLength ||
        !is_ascii_alpha(text[0])) {
      return false;
    }
    for (const char character : text) {
      if (!is_name_character(character)) {
        return false;
      }
    }
    return true;
  }

  std::set<std::string> used_;
};

// ---------------------------------------------------------------------------
// shlex.split replicas (CPython Lib/shlex.py, whitespace_split=True,
// commenters cleared): posix=True for the converted argv, posix=False for
// shell-interpreter detection with quote characters retained.
// ---------------------------------------------------------------------------

struct SplitOutcome {
  bool ok = true;
  std::vector<std::string> tokens;
};

class ShlexSplitter {
public:
  explicit ShlexSplitter(const std::string &input) : input_(input) {}

  SplitOutcome run(bool posix) {
    SplitOutcome outcome;
    posix_ = posix;
    std::size_t cursor = 0;
    while (true) {
      std::string token;
      bool quoted = false;
      char state = ' ';
      char escapedstate = ' ';
      bool emitted = false;
      bool eof = false;
      while (!emitted) {
        bool at_eof = false;
        char nextchar = '\0';
        if (cursor < input_.size()) {
          nextchar = input_[cursor++];
        } else {
          at_eof = true;
        }
        if (at_eof) {
          if (state == 'a' && (!token.empty() || (posix_ && quoted))) {
            // CPython emits the pending token at end of input.
            emitted = true;
            continue;
          }
          if (state == ' ' || state == 'a') {
            eof = true;
            break;
          }
          if (state == '\'' || state == '"') {
            outcome.ok = false;
            return outcome; // ValueError: No closing quotation
          }
          // Escape state is only reachable in posix mode.
          outcome.ok = false;
          return outcome; // ValueError: No escaped character
        }
        if (state == ' ') {
          if (nextchar == '\0') {
            eof = true;
            break;
          }
          if (is_whitespace(nextchar)) {
            if (!token.empty() || (posix_ && quoted)) {
              emitted = true;
            }
            continue;
          }
          if (posix_ && nextchar == '\\') {
            escapedstate = 'a';
            state = '\\';
            continue;
          }
          if (nextchar == '\'' || nextchar == '"') {
            if (!posix_) {
              token = nextchar;
            }
            state = nextchar;
            continue;
          }
          token = nextchar;
          state = 'a';
          continue;
        }
        if (state == '\'' || state == '"') {
          quoted = true;
          if (nextchar == '\0') {
            outcome.ok = false;
            return outcome; // ValueError: No closing quotation
          }
          if (nextchar == state) {
            if (!posix_) {
              token += nextchar;
              state = ' ';
              emitted = true;
            } else {
              state = 'a';
            }
            continue;
          }
          if (posix_ && nextchar == '\\' && state == '"') {
            escapedstate = '"';
            state = '\\';
            continue;
          }
          token += nextchar;
          continue;
        }
        if (state == '\\') {
          if (nextchar == '\0') {
            outcome.ok = false;
            return outcome; // ValueError: No escaped character
          }
          if (escapedstate == '"' && nextchar != '\\' && nextchar != '"') {
            token += '\\';
          }
          token += nextchar;
          state = escapedstate;
          continue;
        }
        // state 'a'
        if (nextchar == '\0') {
          eof = true;
          break;
        }
        if (is_whitespace(nextchar)) {
          state = ' ';
          if (!token.empty() || (posix_ && quoted)) {
            emitted = true;
          }
          continue;
        }
        if (posix_ && (nextchar == '\'' || nextchar == '"')) {
          state = nextchar;
          continue;
        }
        if (posix_ && nextchar == '\\') {
          escapedstate = 'a';
          state = '\\';
          continue;
        }
        token += nextchar;
      }
      if (eof) {
        break;
      }
      outcome.tokens.push_back(std::move(token));
    }
    return outcome;
  }

private:
  static bool is_whitespace(char character) {
    return character == ' ' || character == '\t' || character == '\r' ||
           character == '\n';
  }

  const std::string &input_;
  bool posix_ = true;
};

SplitOutcome shlex_split(const std::string &input, bool posix) {
  return ShlexSplitter(input).run(posix);
}

bool contains_unsafe_shell(const std::string &command) {
  for (std::size_t index = 0; index < command.size(); ++index) {
    const char character = command[index];
    if (character == '\n' || character == '\r' || character == '|' ||
        character == ';' || character == '&' || character == '<' ||
        character == '>' || character == '`') {
      return true;
    }
    if (character == '$' && index + 1 < command.size()) {
      const char next = command[index + 1];
      if (next == '(' || next == '{' || (next >= 'A' && next <= 'Z') ||
          (next >= 'a' && next <= 'z') || next == '_') {
        return true;
      }
    }
  }
  return false;
}

std::string path_basename(const std::string &token) {
  std::string path = token;
  while (path.size() > 1 && path.back() == '/') {
    path.pop_back();
  }
  const std::size_t slash = path.find_last_of('/');
  if (slash == std::string::npos) {
    return path;
  }
  return path.substr(slash + 1);
}

std::string ascii_lower(const std::string &text) {
  std::string out = text;
  for (char &character : out) {
    if (character >= 'A' && character <= 'Z') {
      character = static_cast<char>(character - 'A' + 'a');
    }
  }
  return out;
}

std::string shell_invocation_reason(const std::vector<std::string> &argv) {
  if (argv.empty()) {
    return "";
  }
  std::vector<std::string> names;
  names.reserve(argv.size());
  for (const std::string &token : argv) {
    std::string stripped = token;
    std::size_t begin = 0;
    std::size_t end = stripped.size();
    while (begin < end && (stripped[begin] == '"' || stripped[begin] == '\'')) {
      ++begin;
    }
    while (end > begin &&
           (stripped[end - 1] == '"' || stripped[end - 1] == '\'')) {
      --end;
    }
    stripped = stripped.substr(begin, end - begin);
    std::replace(stripped.begin(), stripped.end(), '\\', '/');
    names.push_back(ascii_lower(path_basename(stripped)));
  }
  if (in_string_list(kShellExecutables,
                     sizeof(kShellExecutables) / sizeof(*kShellExecutables),
                     names[0])) {
    return "invokes a shell interpreter";
  }
  if (in_string_list(kShellWrappers,
                     sizeof(kShellWrappers) / sizeof(*kShellWrappers),
                     names[0])) {
    for (std::size_t index = 1; index < names.size(); ++index) {
      if (in_string_list(kShellExecutables,
                         sizeof(kShellExecutables) / sizeof(*kShellExecutables),
                         names[index])) {
        return "invokes a shell interpreter through " + names[0];
      }
    }
  }
  return "";
}

struct CommandArgv {
  std::vector<std::string> argv;
  std::string reason; // empty when the conversion succeeded
};

CommandArgv command_argv(const std::string &command) {
  if (py_strip(command).empty()) {
    return {{}, "empty command"};
  }
  if (contains_unsafe_shell(command)) {
    return {{}, "contains shell syntax"};
  }
  const SplitOutcome detection = shlex_split(command, false);
  if (detection.ok) {
    const std::string reason = shell_invocation_reason(detection.tokens);
    if (!reason.empty()) {
      return {{}, reason};
    }
  }
  const SplitOutcome outcome = shlex_split(command, true);
  if (!outcome.ok) {
    return {{}, "cannot be tokenized without a shell"};
  }
  if (outcome.tokens.empty()) {
    return {{}, "empty command"};
  }
  const std::string reason = shell_invocation_reason(outcome.tokens);
  if (!reason.empty()) {
    return {{}, reason};
  }
  return {outcome.tokens, ""};
}

bool command_text_is_safe(const std::string &command) {
  return command_argv(command).reason.empty();
}

// ---------------------------------------------------------------------------
// Report assembly
// ---------------------------------------------------------------------------

MigrationAction make_action(std::string code, MigrationConfidence confidence,
                            std::string object_path, std::string message,
                            bool manual) {
  return MigrationAction{std::move(code), confidence,
                         bound(std::move(object_path), kMaxActionText),
                         bound(std::move(message), kMaxActionText), manual};
}

void preserve_unmapped(const nlohmann::json &source,
                       const std::set<std::string> &known,
                       nlohmann::json &target, const std::string &path,
                       std::vector<MigrationAction> &actions) {
  nlohmann::json unmapped = nlohmann::json::object();
  for (auto member = source.begin(); member != source.end(); ++member) {
    const std::string &key = member.key();
    if (known.find(key) == known.end() && !is_callback_key(key)) {
      unmapped[key] = member.value();
    }
  }
  if (unmapped.empty()) {
    return;
  }
  target["x-avui2-unmapped"] = std::move(unmapped);
  std::vector<std::string> names;
  // Re-derive the preserved key set from the retained object.
  const auto &retained = target["x-avui2-unmapped"];
  for (auto member = retained.begin(); member != retained.end(); ++member) {
    names.push_back(member.key());
  }
  std::sort(names.begin(), names.end());
  std::string message =
      "unmapped legacy fields were preserved as disabled extension data: ";
  for (std::size_t index = 0; index < names.size(); ++index) {
    if (index != 0) {
      message += ", ";
    }
    message += names[index];
  }
  actions.push_back(make_action("legacy.field.manual", MigrationConfidence::Low,
                                path, std::move(message), true));
}

void callback_actions(const nlohmann::json &source, const std::string &path,
                      std::vector<MigrationAction> &actions) {
  std::vector<std::string> keys;
  for (auto member = source.begin(); member != source.end(); ++member) {
    if (is_callback_key(member.key())) {
      keys.push_back(member.key());
    }
  }
  std::sort(keys.begin(), keys.end());
  for (const std::string &key : keys) {
    actions.push_back(make_action(
        "legacy.behavior.manual", MigrationConfidence::Low, path + "/" + key,
        "legacy behavior field " + py_repr(key) +
            " was not serialized into executable v1 behavior",
        true));
  }
}

const char *component_target_type(const std::string &legacy_type) {
  for (const auto &entry : kComponentClasses) {
    if (legacy_type == entry.legacy) {
      return entry.v1;
    }
  }
  return nullptr;
}

std::string list_item_text(const nlohmann::json &value) {
  if (value.is_string()) {
    return value.get<std::string>();
  }
  if (value.is_null() || value.is_boolean() || value.is_number()) {
    return py_str(value);
  }
  return py_repr(value.dump());
}

// ---------------------------------------------------------------------------
// Migration engine (mirrors the Python transformation order exactly)
// ---------------------------------------------------------------------------

struct MigrationEngine {
  NameAllocator names;
  nlohmann::json providers = nlohmann::json::object();
  nlohmann::json models = nlohmann::json::object();
  std::vector<nlohmann::json> bindings;
  std::vector<MigrationAction> actions;
};

void migrate_command(const nlohmann::json &legacy, const std::string &path,
                     nlohmann::json &widget, const std::string &widget_type,
                     const std::string &widget_id, MigrationEngine &engine) {
  const auto command_pointer = legacy.find("command");
  if (command_pointer == legacy.end() || !command_pointer->is_object()) {
    return;
  }
  const nlohmann::json &command = *command_pointer;
  const auto raw = command.find("cmd");
  const std::string command_type =
      command.contains("type") && (*command.find("type")).is_string()
          ? command["type"].get<std::string>()
          : "unknown";
  if (raw == command.end() || !raw->is_string()) {
    engine.actions.push_back(make_action(
        "legacy.command.manual", MigrationConfidence::Low, path + "/command",
        "legacy command has no textual cmd and requires manual reconstruction",
        true));
    return;
  }
  const std::string command_text = raw->get<std::string>();
  if (widget_type == "button") {
    widget["x-avui2-quarantined-command"] = {
        {"enabled", false}, {"cmd", command_text}, {"type", command_type}};
    engine.actions.push_back(make_action(
        "legacy.command.quarantined", MigrationConfidence::High,
        path + "/command",
        "interactive legacy command was preserved as disabled extension data",
        true));
    return;
  }
  const CommandArgv converted = command_argv(command_text);
  if (!converted.reason.empty()) {
    widget["x-avui2-quarantined-command"] = {{"enabled", false},
                                             {"cmd", command_text},
                                             {"type", command_type},
                                             {"reason", converted.reason}};
    engine.actions.push_back(make_action(
        "legacy.command.quarantined", MigrationConfidence::High,
        path + "/command",
        "shell-requiring command was quarantined: " + converted.reason, true));
    return;
  }

  const std::string provider_name =
      engine.names.allocate(widget_id + "-source", "legacy-source");
  nlohmann::json provider = {{"type", "command"},
                             {"argv", converted.argv},
                             {"parser", {{"kind", "raw"}}}};
  nlohmann::json command_unmapped = nlohmann::json::object();
  for (auto member = command.begin(); member != command.end(); ++member) {
    const std::string &key = member.key();
    if (key != "cmd" && key != "type" && key != "update_interval") {
      command_unmapped[key] = member.value();
    }
  }
  if (!command_unmapped.empty()) {
    provider["x-avui2-unmapped"] = std::move(command_unmapped);
    engine.actions.push_back(make_action(
        "legacy.command.field.manual", MigrationConfidence::Low,
        path + "/command",
        "unmapped command fields were preserved as provider extension data",
        true));
  }
  const auto interval_member = command.find("update_interval");
  if (interval_member != command.end() && is_plain_number(*interval_member) &&
      interval_member->get<double>() > 0.0) {
    provider["interval"] = *interval_member;
    const double interval = interval_member->get<double>();
    provider["stale_after"] = std::max(interval * 2.5, interval + 0.1);
  }
  nlohmann::json binding = {
      {"id", engine.names.allocate(widget_id + "-feed", "legacy-feed")},
      {"source", "provider:" + provider_name},
      {"target", "widget:" + widget_id + ".text"},
      {"transform", nlohmann::json::array({"value[0].line"})}};
  if (widget_type == "progress-bar" && command_type == "current_value") {
    binding["target"] = "widget:" + widget_id + ".value";
    binding["transform"].push_back("to_number");
    binding["type"] = "number";
  } else if (widget_type == "table" && command_type == "rows") {
    std::string model_name;
    const auto model_reference = widget.find("model");
    if (model_reference != widget.end() && model_reference->is_string()) {
      const std::string reference = model_reference->get<std::string>();
      if (reference.rfind("model:", 0) == 0) {
        model_name = reference.substr(6);
      }
    }
    nlohmann::json columns = nlohmann::json::array();
    const auto model = engine.models.find(model_name);
    if (model != engine.models.end() && model->is_object()) {
      const auto found = model->find("columns");
      if (found != model->end() && found->is_array()) {
        columns = *found;
      }
    }
    nlohmann::json parser_names = nlohmann::json::array();
    for (const auto &column : columns) {
      if (column.is_object() && column.contains("key") &&
          column["key"].is_string()) {
        parser_names.push_back(column["key"]);
      }
    }
    provider["parser"] = {{"kind", "columns"}, {"names", parser_names}};
    binding["target"] = "model:" + model_name;
    binding["merge"] = "replace";
    binding.erase("transform");
  } else if (widget_type != "label") {
    engine.actions.push_back(make_action(
        "legacy.command.manual", MigrationConfidence::Low, path + "/command",
        "legacy command type " + py_repr(command_type) +
            " has no safe automatic target",
        true));
    return;
  }
  engine.providers[provider_name] = provider;
  engine.bindings.push_back(std::move(binding));
  engine.actions.push_back(make_action(
      "legacy.command.argv", MigrationConfidence::Medium, path + "/command",
      "command was converted to an argv-based provider with shell execution "
      "disabled",
      false));
}

struct ComponentOutcome {
  nlohmann::json widget;
  bool focusable = false;
};

// Returns std::nullopt when an unknown serialized class was flagged
// instead of migrated (original-AVUI save_layout mode).
std::optional<ComponentOutcome> migrate_component(const nlohmann::json &source,
                                                  const std::string &path,
                                                  bool flag_unknown,
                                                  MigrationEngine &engine) {
  std::string legacy_type = text_value(source.value("type", nlohmann::json()));
  if (legacy_type.empty()) {
    legacy_type = text_value(source.value("class", nlohmann::json()));
  }
  const std::string widget_id = engine.names.allocate(
      source.value("id", nlohmann::json()), "legacy-widget");
  const char *target_type = component_target_type(legacy_type);
  if (target_type == nullptr) {
    if (flag_unknown) {
      engine.actions.push_back(make_action(
          "legacy.widget.manual", MigrationConfidence::Low, path,
          "unknown serialized class " + py_repr(legacy_type) +
              " was flagged for manual migration; no placeholder was "
              "emitted and the component was retained as extension data",
          true));
      return std::nullopt;
    }
    throw ConfigMigrationError(
        "unsupported legacy widget class " + py_repr(legacy_type),
        "config.migration_widget_unsupported",
        nlohmann::json{{"object_path", bounded_text(path)},
                       {"legacy_type", bounded_text(legacy_type)}},
        "Register and migrate the custom widget explicitly, or remove it "
        "from a copy of the legacy source before retrying.");
  }
  const std::string widget_type = target_type;
  nlohmann::json widget = {{"type", widget_type}, {"id", widget_id}};
  const std::vector<std::string> tags =
      tag_values(source.value("tags", nlohmann::json()));
  if (!tags.empty()) {
    widget["tags"] = tags;
  }
  const nlohmann::json extensions = legacy_extensions(source);
  for (auto member = extensions.begin(); member != extensions.end(); ++member) {
    widget[member.key()] = member.value();
  }

  if (widget_type == "label") {
    widget["text"] = text_value(source.value("text", nlohmann::json()));
    const std::string alignment =
        ascii_lower(text_value(source.value("alignment", nlohmann::json())));
    if (alignment == "left" || alignment == "center" || alignment == "right") {
      widget["align"] = alignment;
    }
    const auto max_length = source.find("max_length");
    if (max_length != source.end() && max_length->is_number_integer() &&
        !max_length->is_boolean() && max_length->get<std::int64_t>() >= 0) {
      widget["max_length"] = *max_length;
    }
    const auto marquee = source.find("marquee");
    if (marquee != source.end() && marquee->is_boolean()) {
      widget["marquee"] = *marquee;
    }
  } else if (widget_type == "button") {
    widget["text"] =
        text_value(source.value("label", nlohmann::json()),
                   text_value(source.value("text", nlohmann::json())));
    widget["disabled"] = true;
    const auto enabled = source.find("enabled");
    if (enabled != source.end() && enabled->is_boolean()) {
      widget["x-avui2-enabled"] = *enabled;
    }
    if (source.find("action") == source.end()) {
      widget["x-avui2-action-unresolved"] = true;
      engine.actions.push_back(make_action(
          "legacy.behavior.manual", MigrationConfidence::High, path + "/action",
          "AVUI2 omitted the Button action while saving; the migrated "
          "button was disabled until a registered command is assigned",
          true));
    }
  } else if (widget_type == "list-view") {
    nlohmann::json list_values = nlohmann::json::array();
    const auto items = source.find("items");
    if (items != source.end() && items->is_array()) {
      std::size_t index = 0;
      for (const auto &legacy_item : *items) {
        list_values.push_back(
            {{"legacy_item_id",
              widget_id + "-item-" + std::to_string(index + 1)},
             {"label", list_item_text(legacy_item)}});
        ++index;
      }
    }
    const std::string model_name =
        engine.names.allocate(widget_id + "-model", "legacy-list-model");
    engine.models[model_name] = {{"type", "keyed-list"},
                                 {"key", "legacy_item_id"},
                                 {"values", list_values}};
    widget["model"] = "model:" + model_name;
    widget["row_key"] = "legacy_item_id";
    widget["selection"] = "multi";
    for (const char *member : {"current_index", "selection"}) {
      const auto found = source.find(member);
      if (found != source.end()) {
        std::string key = member;
        std::replace(key.begin(), key.end(), '_', '-');
        widget["x-avui2-" + key] = *found;
      }
    }
    if (source.contains("current_index") || source.contains("selection")) {
      engine.actions.push_back(make_action(
          "legacy.list-state.manual", MigrationConfidence::Medium, path,
          "legacy index-based cursor and selection were retained as "
          "extension data; restore them by stable item key after review",
          true));
    }
  } else if (widget_type == "progress-bar") {
    widget["min"] =
        source.contains("min_value") && is_plain_number(source["min_value"])
            ? source["min_value"]
            : nlohmann::json(0);
    widget["max"] =
        source.contains("max_value") && is_plain_number(source["max_value"])
            ? source["max_value"]
            : nlohmann::json(100);
    widget["value"] = source.contains("current_value") &&
                              is_plain_number(source["current_value"])
                          ? source["current_value"]
                          : nlohmann::json(0);
  } else if (widget_type == "table") {
    nlohmann::json columns = nlohmann::json::array();
    NameAllocator column_names;
    const auto raw_columns = source.find("columns");
    if (raw_columns != source.end() && raw_columns->is_array()) {
      std::size_t index = 0;
      for (const auto &raw_column : *raw_columns) {
        if (!raw_column.is_object()) {
          ++index;
          continue;
        }
        const std::string title =
            text_value(raw_column.value("name", nlohmann::json()),
                       "Column " + std::to_string(index + 1));
        nlohmann::json column_item = {
            {"key",
             column_names.allocate(ascii_lower(title),
                                   "column-" + std::to_string(index + 1))},
            {"name", title}};
        const auto width = raw_column.find("width");
        if (width != raw_column.end() &&
            (width->is_string() || is_plain_number(*width))) {
          column_item["width"] = *width;
        }
        nlohmann::json column_unmapped = nlohmann::json::object();
        for (auto member = raw_column.begin(); member != raw_column.end();
             ++member) {
          if (member.key() != "name" && member.key() != "width") {
            column_unmapped[member.key()] = member.value();
          }
        }
        if (!column_unmapped.empty()) {
          column_item["x-avui2-unmapped"] = std::move(column_unmapped);
          engine.actions.push_back(make_action(
              "legacy.table-column.manual", MigrationConfidence::Low,
              path + "/columns/" + std::to_string(index),
              "unmapped table-column fields were preserved as "
              "extension data",
              true));
        }
        columns.push_back(std::move(column_item));
        ++index;
      }
    }
    if (columns.empty()) {
      columns = nlohmann::json::array({{{"key", "value"}, {"name", "Value"}}});
    }
    const auto command = source.find("command");
    const bool has_row_command =
        command != source.end() && command->is_object() &&
        command->contains("type") && (*command)["type"] == "rows" &&
        command->contains("cmd") && (*command)["cmd"].is_string() &&
        command_text_is_safe((*command)["cmd"].get<std::string>());
    std::string row_key;
    if (has_row_command) {
      row_key = columns[0]["key"].get<std::string>();
    } else {
      row_key = "legacy_row_id";
      for (const auto &column : columns) {
        if (column["key"] == row_key) {
          row_key = "avui2_legacy_row_id";
          break;
        }
      }
      columns.insert(columns.begin(), nlohmann::json{{"key", row_key},
                                                     {"name", "Legacy row"},
                                                     {"hidden", true},
                                                     {"sortable", false},
                                                     {"filterable", false}});
    }
    nlohmann::json table_values = nlohmann::json::array();
    std::vector<nlohmann::json> data_columns;
    if (has_row_command) {
      for (const auto &column : columns) {
        data_columns.push_back(column);
      }
    } else {
      for (const auto &column : columns) {
        if (column["key"] != row_key) {
          data_columns.push_back(column);
        }
      }
    }
    const auto rows = source.find("rows");
    if (rows != source.end() && rows->is_array()) {
      std::size_t row_index = 0;
      for (const auto &raw_row : *rows) {
        const nlohmann::json *row_values =
            raw_row.is_array() ? &raw_row : nullptr;
        const std::size_t width =
            row_values != nullptr ? row_values->size() : 0;
        nlohmann::json record = nlohmann::json::object();
        for (std::size_t column_index = 0; column_index < data_columns.size();
             ++column_index) {
          if (column_index < width) {
            record[data_columns[column_index]["key"].get<std::string>()] =
                (*row_values)[column_index];
          }
        }
        if (!has_row_command) {
          record[row_key] = widget_id + "-row-" + std::to_string(row_index + 1);
        }
        if (width > data_columns.size()) {
          nlohmann::json extra = nlohmann::json::array();
          for (std::size_t cell = data_columns.size(); cell < width; ++cell) {
            extra.push_back((*row_values)[cell]);
          }
          record["x-avui2-extra-cells"] = std::move(extra);
          engine.actions.push_back(make_action(
              "legacy.table-row.manual", MigrationConfidence::Low,
              path + "/rows/" + std::to_string(row_index),
              "cells without a declared legacy column were retained "
              "in the row as extension data",
              true));
        }
        table_values.push_back(std::move(record));
        ++row_index;
      }
    }
    const std::string model_name =
        engine.names.allocate(widget_id + "-model", "legacy-table-model");
    engine.models[model_name] = {{"type", "table"},
                                 {"key", row_key},
                                 {"columns", columns},
                                 {"values", table_values}};
    widget["model"] = "model:" + model_name;
    std::optional<bool> show_headers;
    if (source.contains("show_headers")) {
      const auto &value = source["show_headers"];
      if (value.is_boolean()) {
        show_headers = value.get<bool>();
      }
    } else if (source.contains("show_header")) {
      const auto &value = source["show_header"];
      if (value.is_boolean()) {
        show_headers = value.get<bool>();
      }
    }
    if (show_headers.has_value()) {
      widget["header"] = *show_headers;
    }
    if (source.contains("grid_visible") &&
        source["grid_visible"].is_boolean()) {
      widget["grid"] = source["grid_visible"];
    }
    const auto selection = source.find("selection");
    if (selection != source.end() && selection->is_array() &&
        !selection->empty()) {
      widget["selection"] = selection->size() > 1 ? "multi_row" : "row";
    }
    if (selection != source.end()) {
      widget["x-avui2-selection"] = *selection;
    }
    for (const char *member : {"current_row", "selected_row"}) {
      const auto found = source.find(member);
      if (found != source.end()) {
        std::string key = member;
        std::replace(key.begin(), key.end(), '_', '-');
        widget["x-avui2-" + key] = *found;
      }
    }
    if (source.contains("current_row") || source.contains("selected_row") ||
        source.contains("selection")) {
      engine.actions.push_back(make_action(
          "legacy.table-state.manual", MigrationConfidence::Medium, path,
          "legacy index-based table cursor and selection were retained "
          "as extension data; restore them by stable row key after "
          "review",
          true));
    }
  } else if (widget_type == "text-view") {
    const std::string content =
        text_value(source.value("content", nlohmann::json()));
    const std::string model_name =
        engine.names.allocate(widget_id + "-model", "legacy-text-model");
    std::size_t lines = 1;
    if (!content.empty()) {
      lines = 1;
      for (const char character : content) {
        if (character == '\n') {
          ++lines;
        }
      }
      if (content.back() == '\n') {
        --lines; // splitlines() does not count a trailing break
      }
    }
    nlohmann::json values = nlohmann::json::array();
    if (!content.empty()) {
      values.push_back(content);
    }
    engine.models[model_name] = {
        {"type", "stream"},
        {"buffer", {{"capacity", lines}, {"eviction", "drop-oldest"}}},
        {"values", values}};
    widget["model"] = "model:" + model_name;
    bool wrap_word = true;
    if (source.contains("wrap_text")) {
      wrap_word = source["wrap_text"].is_boolean()
                      ? source["wrap_text"].get<bool>()
                      : true;
    }
    widget["wrap"] = wrap_word ? "word" : "none";
    if (source.contains("read_only") && source["read_only"].is_boolean() &&
        !source["read_only"].get<bool>()) {
      widget["x-avui2-editable"] = true;
      engine.actions.push_back(make_action(
          "legacy.text-editing.manual", MigrationConfidence::Medium, path,
          "legacy editable TextBox content was preserved in a read-only "
          "TextView; choose an application-owned TextArea buffer before "
          "re-enabling edits",
          true));
    }
  }

  for (const char *member : {"filters", "sort_key"}) {
    const auto found = source.find(member);
    if (found == source.end() || found->is_null()) {
      continue;
    }
    if (found->is_string() && found->get<std::string>().empty()) {
      continue;
    }
    if (found->is_array() && found->empty()) {
      continue;
    }
    if (found->is_object() && found->empty()) {
      continue;
    }
    std::string key = member;
    std::replace(key.begin(), key.end(), '_', '-');
    widget["x-avui2-" + key] = *found;
    engine.actions.push_back(make_action(
        "legacy.behavior.manual", MigrationConfidence::Low, path + "/" + member,
        std::string("legacy ") + py_repr(member) +
            " behavior was retained as inert extension data and requires a "
            "registered v1 equivalent",
        true));
  }

  engine.actions.push_back(make_action(
      "legacy.widget.mapped", MigrationConfidence::High, path,
      legacy_type + " was mapped to v1 widget type " + widget_type, false));

  static const char *kKnownFields[] = {"alignment",
                                       "background_color",
                                       "class",
                                       "columns",
                                       "command",
                                       "content",
                                       "current_index",
                                       "current_row",
                                       "current_value",
                                       "enabled",
                                       "filters",
                                       "foreground_color",
                                       "frame",
                                       "grid_visible",
                                       "id",
                                       "items",
                                       "label",
                                       "marquee",
                                       "max_length",
                                       "max_value",
                                       "min_value",
                                       "position",
                                       "read_only",
                                       "rows",
                                       "selection",
                                       "selected_row",
                                       "show_header",
                                       "show_headers",
                                       "size",
                                       "sort_key",
                                       "state",
                                       "tags",
                                       "text",
                                       "type",
                                       "visible",
                                       "wrap_text"};
  std::set<std::string> known_fields(std::begin(kKnownFields),
                                     std::end(kKnownFields));
  preserve_unmapped(source, known_fields, widget, path, engine.actions);

  if (source.contains("position") || source.contains("size")) {
    engine.actions.push_back(make_action(
        "legacy.geometry.responsive", MigrationConfidence::Medium, path,
        "absolute geometry was retained as extension metadata; the widget "
        "now participates in responsive Stack layout",
        true));
  }
  if (source.contains("foreground_color") ||
      source.contains("background_color")) {
    engine.actions.push_back(make_action(
        "legacy.style.manual", MigrationConfidence::Medium, path,
        "legacy enum/raw color values were retained as extension metadata "
        "and need semantic theme mapping",
        true));
  }
  if (source.contains("state") || source.contains("visible")) {
    engine.actions.push_back(make_action(
        "legacy.state.manual", MigrationConfidence::Medium, path,
        "monolithic legacy state/visibility was retained as extension "
        "metadata for orthogonal-state review",
        true));
  }
  callback_actions(source, path, engine.actions);
  migrate_command(source, path, widget, widget_type, widget_id, engine);

  const bool focusable =
      widget_type == "list-view" || widget_type == "table" ||
      widget_type == "text-view" ||
      (widget_type == "button" &&
       (!widget.contains("disabled") || !widget["disabled"].is_boolean() ||
        !widget["disabled"].get<bool>()));
  return ComponentOutcome{std::move(widget), focusable};
}

} // namespace
} // namespace avui::config

namespace avui::config {

// ---------------------------------------------------------------------------
// Document assembly
// ---------------------------------------------------------------------------

namespace {

struct WindowGeometrySort {
  bool operator()(
      const std::pair<std::size_t, const nlohmann::json *> &left,
      const std::pair<std::size_t, const nlohmann::json *> &right) const {
    const double left_key = geometry_key(left.first, left.second);
    const double right_key = geometry_key(right.first, right.second);
    if (left_key != right_key) {
      return left_key < right_key;
    }
    return left.first < right.first;
  }

private:
  static double geometry_key(std::size_t index,
                             const nlohmann::json *component) {
    if (component != nullptr && component->is_object()) {
      const auto position = component->find("position");
      if (position != component->end() && position->is_array() &&
          position->size() > 1) {
        const nlohmann::json &key = (*position)[1];
        if (key.is_number_float()) {
          return key.get<double>();
        }
        if (key.is_number_integer()) {
          return static_cast<double>(key.get<std::int64_t>());
        }
        if (key.is_boolean()) {
          return key.get<bool>() ? 1.0 : 0.0;
        }
      }
    }
    return static_cast<double>(index);
  }
};

MigrationResult assemble_avui2_document(const nlohmann::json &root,
                                        std::string source,
                                        const std::string &canonical_target,
                                        LegacyDialect dialect) {
  const bool system_monitor = dialect == LegacyDialect::SystemMonitor;
  MigrationEngine engine;
  std::vector<const nlohmann::json *> legacy_windows;
  if (system_monitor) {
    const auto windows = root.find("windows");
    if (windows != root.end() && windows->is_array()) {
      for (const auto &window : *windows) {
        legacy_windows.push_back(&window);
      }
    }
  } else {
    legacy_windows.push_back(&root);
  }
  engine.actions.push_back(make_action(
      "legacy.dialect.detected", MigrationConfidence::High, "",
      std::string("recognized ") + legacy_dialect_name(dialect), false));
  std::string app_name = "Migrated AVUI2 application";
  nlohmann::json views = nlohmann::json::object();

  for (std::size_t window_index = 0; window_index < legacy_windows.size();
       ++window_index) {
    const nlohmann::json *raw_window = legacy_windows[window_index];
    if (!raw_window->is_object()) {
      throw ConfigMigrationError(
          "legacy window entry must be a mapping",
          "config.migration_source_invalid",
          nlohmann::json{{"window_index", window_index}});
    }
    const nlohmann::json &window = *raw_window;
    if (window_index == 0) {
      app_name = text_value(window.value("name", nlohmann::json()), app_name);
    }
    const std::string window_path =
        system_monitor ? "/windows/" + std::to_string(window_index) : "";
    const std::string view_name =
        engine.names.allocate(window.value("id", nlohmann::json()),
                              "window-" + std::to_string(window_index + 1));
    nlohmann::json children = nlohmann::json::array();
    nlohmann::json child_tracks = nlohmann::json::array();
    std::string focus;
    const auto components = window.find("components");
    std::vector<std::pair<std::size_t, const nlohmann::json *>> indexed;
    if (components != window.end() && components->is_array()) {
      for (std::size_t index = 0; index < components->size(); ++index) {
        indexed.emplace_back(index, &(*components)[index]);
      }
    }
    std::stable_sort(indexed.begin(), indexed.end(), WindowGeometrySort());
    for (const auto &entry : indexed) {
      const std::size_t component_index = entry.first;
      const nlohmann::json *raw_component = entry.second;
      if (!raw_component->is_object()) {
        engine.actions.push_back(make_action(
            "legacy.widget.manual", MigrationConfidence::Low,
            window_path + "/components/" + std::to_string(component_index),
            "non-mapping component was omitted", true));
        continue;
      }
      ComponentOutcome outcome =
          migrate_component(*raw_component,
                            window_path + "/components/" +
                                std::to_string(component_index),
                            false, engine)
              .value();
      children.push_back(std::move(outcome.widget));
      std::optional<std::int64_t> legacy_height;
      if (raw_component->is_object()) {
        const auto size = raw_component->find("size");
        if (size != raw_component->end() && size->is_array() &&
            size->size() > 1) {
          const nlohmann::json &height = (*size)[1];
          if (height.is_number_integer() && !height.is_boolean()) {
            legacy_height = height.get<std::int64_t>();
          }
        }
      }
      if (legacy_height.has_value() && *legacy_height > 0) {
        child_tracks.push_back(
            "cells(" +
            std::to_string(std::min<std::int64_t>(*legacy_height, 4096)) + ")");
      } else {
        child_tracks.push_back("auto");
      }
      if (focus.empty() && outcome.focusable) {
        focus = children.back()["id"].get<std::string>();
      }
    }
    const std::string stack_id =
        engine.names.allocate(view_name + "-content", "legacy-content");
    const std::string frame_id =
        engine.names.allocate(view_name + "-frame", "legacy-frame");
    nlohmann::json stack = {{"type", "stack"},        {"id", stack_id},
                            {"axis", "vertical"},     {"gap", 1},
                            {"tracks", child_tracks}, {"children", children}};
    nlohmann::json frame = {
        {"type", "frame"},
        {"id", frame_id},
        {"title",
         text_value(window.value("name", nlohmann::json()), view_name)},
        {"children", nlohmann::json::array({std::move(stack)})}};
    const std::vector<std::string> window_tags =
        tag_values(window.value("tags", nlohmann::json()));
    if (!window_tags.empty()) {
      frame["tags"] = window_tags;
    }
    nlohmann::json view = {
        {"id", view_name},
        {"children", nlohmann::json::array({std::move(frame)})}};
    if (!focus.empty()) {
      view["focus"] = focus;
    }
    const nlohmann::json window_extensions = legacy_extensions(window);
    for (auto member = window_extensions.begin();
         member != window_extensions.end(); ++member) {
      view[member.key()] = member.value();
    }
    preserve_unmapped(window,
                      {"components", "id", "name", "position", "size", "tags"},
                      view, window_path, engine.actions);
    views[view_name] = std::move(view);
    if (window.contains("position") || window.contains("size")) {
      engine.actions.push_back(make_action(
          "legacy.window.responsive", MigrationConfidence::Medium, window_path,
          "window geometry was retained as extension metadata and "
          "mapped to a responsive view",
          true));
    }
  }

  nlohmann::json document = {
      {"schema", canonical_target},
      {"application",
       {{"name", app_name},
        {"id", "local.avui2-migration"},
        {"profile", "dashboard"},
        {"metadata",
         {{"legacy_dialect", legacy_dialect_name(dialect)},
          {"legacy_source", source}}}}},
      {"views", std::move(views)}};
  if (!engine.providers.empty()) {
    document["providers"] = engine.providers;
  }
  if (!engine.models.empty()) {
    document["models"] = engine.models;
  }
  if (!engine.bindings.empty()) {
    document["bindings"] = engine.bindings;
  }
  MigrationReport report;
  report.source = std::move(source);
  report.target = canonical_target;
  report.dialect = dialect;
  report.actions = std::move(engine.actions);
  MigrationResult result;
  result.document = std::move(document);
  result.report = std::move(report);
  return result;
}

} // namespace

} // namespace avui::config

namespace avui::config {
namespace {

nlohmann::json root_metadata(const std::string &source, LegacyDialect dialect) {
  return {{"legacy_dialect", legacy_dialect_name(dialect)},
          {"legacy_source", source}};
}

// Python truthiness of a decoded JSON value (the `or` idiom in
// _migrate_avui1_window).
bool python_truthy(const nlohmann::json &value) {
  if (value.is_null()) {
    return false;
  }
  if (value.is_boolean()) {
    return value.get<bool>();
  }
  if (value.is_number()) {
    return value.get<double>() != 0.0;
  }
  if (value.is_string()) {
    return !value.get<std::string>().empty();
  }
  if (value.is_array() || value.is_object()) {
    return !value.empty();
  }
  return true;
}

// Python `_bounded_text(value, limit)`: str values pass through, anything
// else falls back to repr(); overlong text is truncated with an ellipsis.
std::string py_bounded_text(const std::string &text, std::size_t limit) {
  if (text.size() > limit) {
    return text.substr(0, limit - 3) + "...";
  }
  return text;
}

std::string py_bounded_json(const nlohmann::json &value, std::size_t limit) {
  std::string text;
  if (value.is_string()) {
    text = value.get<std::string>();
  } else if (value.is_null() || value.is_boolean() || value.is_number()) {
    text = py_str(value);
  } else {
    text = py_repr(value.dump());
  }
  return py_bounded_text(text, limit);
}

MigrationResult finish_document(nlohmann::json document, MigrationEngine engine,
                                std::string source,
                                const std::string &canonical_target,
                                LegacyDialect dialect) {
  if (!engine.providers.empty()) {
    document["providers"] = engine.providers;
  }
  if (!engine.models.empty()) {
    document["models"] = engine.models;
  }
  if (!engine.bindings.empty()) {
    document["bindings"] = engine.bindings;
  }
  MigrationReport report;
  report.source = std::move(source);
  report.target = canonical_target;
  report.dialect = dialect;
  report.actions = std::move(engine.actions);
  MigrationResult result;
  result.document = std::move(document);
  result.report = std::move(report);
  return result;
}

// Original-AVUI 1.x: serialized `save_layout` layouts and handler maps
// (Table 16.16 rows 1-10/13-14/21/23, row 25 and Table 16.17 row 3). Both
// forms share one transformation (Python `_migrate_avui1_document`): handler
// references are never rewritten, imported, or evaluated; unknown serialized
// classes are flagged and retained as inert extension data (never replaced
// by placeholders and never dropped); geometry/state/focus data is retained
// as extension metadata and reported.
void avui1_handler_actions(const nlohmann::json &handlers,
                           std::vector<MigrationAction> &actions) {
  std::vector<std::string> names;
  for (auto member = handlers.begin(); member != handlers.end(); ++member) {
    names.push_back(member.key());
  }
  std::sort(names.begin(), names.end());
  for (const std::string &name : names) {
    const nlohmann::json &reference = handlers[name];
    std::string detail;
    if (reference.is_string()) {
      const std::string spelling = reference.get<std::string>();
      const std::string bounded = py_bounded_text(spelling, 160);
      if (ascii_lower(spelling).find("pickle") != std::string::npos) {
        detail = "serialized pickle/IPC handler reference " + py_repr(bounded) +
                 " is forbidden in avui.app/v1";
      } else {
        detail = "serialized handler reference " + py_repr(bounded) +
                 " requires an arbitrary import";
      }
    } else {
      detail = "non-textual serialized handler value cannot be migrated";
    }
    actions.push_back(make_action(
        "legacy.behavior.manual", MigrationConfidence::Low,
        "/handlers/" + py_bounded_text(name, 64),
        detail + "; it was retained as inert extension data, never imported "
                 "or evaluated, and must be replaced by a registered "
                 "allowlisted handler name (AVUI-MAINT-024)",
        true));
  }
}

void avui1_state_action(const nlohmann::json &state, const std::string &path,
                        std::vector<MigrationAction> &actions) {
  if (!state.is_object() || state.empty()) {
    return;
  }
  std::vector<std::string> fields;
  for (auto member = state.begin(); member != state.end(); ++member) {
    fields.push_back(member.key());
  }
  std::sort(fields.begin(), fields.end());
  std::string joined;
  for (std::size_t index = 0; index < fields.size(); ++index) {
    if (index != 0) {
      joined += ", ";
    }
    joined += fields[index];
  }
  actions.push_back(make_action(
      "legacy.state.manual", MigrationConfidence::Medium, path,
      "monolithic ComponentState fields (" + bound(joined, 200) +
          ") were retained as extension data; map them to orthogonal "
          "lifecycle/visibility/enablement/availability/focus dimensions "
          "after review",
      true));
}

void migrate_avui1_window(const nlohmann::json &raw_window,
                          std::size_t window_index,
                          const std::string &window_path,
                          MigrationEngine &engine, nlohmann::json &views) {
  const nlohmann::json *window = as_mapping(raw_window);
  if (window == nullptr) {
    throw ConfigMigrationError(
        "legacy window entry must be a mapping",
        "config.migration_source_invalid",
        nlohmann::json{{"window_index", window_index}});
  }
  const nlohmann::json &name_value =
      window->contains("id") && python_truthy((*window)["id"])
          ? (*window)["id"]
          : (window->contains("title") && python_truthy((*window)["title"])
                 ? (*window)["title"]
                 : nlohmann::json());
  const std::string view_name = engine.names.allocate(
      name_value, "window-" + std::to_string(window_index + 1));
  const std::string frame_id =
      engine.names.allocate(view_name + "-frame", "legacy-frame");
  const std::string stack_id =
      engine.names.allocate(view_name + "-content", "legacy-content");
  nlohmann::json children = nlohmann::json::array();
  nlohmann::json child_tracks = nlohmann::json::array();
  std::string focus;
  nlohmann::json unmapped = nlohmann::json::object();
  const auto window_class = window->find("class");
  if (window_class != window->end() && window_class->is_string()) {
    const std::string &spelling = window_class->get_ref<const std::string &>();
    if (spelling != "" && spelling != "Window") {
      unmapped["class"] = *window_class;
    }
  }
  static const char *const kMappedWindowKeys[] = {
      "class", "components", "dim", "id", "pos", "tags", "title"};
  for (auto member = window->begin(); member != window->end(); ++member) {
    const std::string &key = member.key();
    if (std::find(std::begin(kMappedWindowKeys), std::end(kMappedWindowKeys),
                  key) == std::end(kMappedWindowKeys)) {
      unmapped[key] = member.value();
    }
  }
  nlohmann::json retained_components = nlohmann::json::array();
  const auto components = window->find("components");
  if (components != window->end() && components->is_array()) {
    for (std::size_t component_index = 0; component_index < components->size();
         ++component_index) {
      const nlohmann::json &component = (*components)[component_index];
      const std::string component_path =
          window_path + "/components/" + std::to_string(component_index);
      if (!component.is_object()) {
        engine.actions.push_back(make_action(
            "legacy.widget.manual", MigrationConfidence::Low, component_path,
            "non-mapping serialized component was omitted and requires "
            "manual reconstruction",
            true));
        continue;
      }
      const std::string legacy_class =
          text_value(component.value("class", nlohmann::json()));
      if (component_target_type(legacy_class) != nullptr) {
        // pos/dim are adapted to position/size and removed from the
        // unmapped remainder, mirroring the Python adaptation step.
        nlohmann::json adapted = nlohmann::json::object();
        for (auto member = component.begin(); member != component.end();
             ++member) {
          if (member.key() != "pos" && member.key() != "dim") {
            adapted[member.key()] = member.value();
          }
        }
        if (component.contains("pos")) {
          adapted["position"] = component["pos"];
        }
        if (component.contains("dim")) {
          adapted["size"] = component["dim"];
        }
        ComponentOutcome outcome =
            migrate_component(adapted, component_path, false, engine).value();
        children.push_back(std::move(outcome.widget));
        std::optional<std::int64_t> legacy_height;
        const auto dim = component.find("dim");
        if (dim != component.end() && dim->is_array() && dim->size() > 1 &&
            (*dim)[1].is_number_integer() && !(*dim)[1].is_boolean()) {
          legacy_height = (*dim)[1].get<std::int64_t>();
        }
        if (legacy_height.has_value() && *legacy_height > 0) {
          child_tracks.push_back(
              "cells(" +
              std::to_string(std::min<std::int64_t>(*legacy_height, 4096)) +
              ")");
        } else {
          child_tracks.push_back("auto");
        }
        if (focus.empty() && outcome.focusable) {
          focus = children.back()["id"].get<std::string>();
        }
        continue;
      }
      const std::string detail =
          legacy_class.empty()
              ? std::string("serialized component without a class")
              : "unknown serialized class " + py_repr(legacy_class);
      engine.actions.push_back(make_action(
          "legacy.widget.manual", MigrationConfidence::Low, component_path,
          detail + " was flagged for manual migration, retained as inert "
                   "extension data, and never emitted as a placeholder "
                   "(Table 16.16 save_layout row)",
          true));
      const auto state = component.find("state");
      if (state != component.end()) {
        avui1_state_action(*state, component_path + "/state", engine.actions);
      }
      if (component.contains("pos") || component.contains("dim")) {
        engine.actions.push_back(make_action(
            "legacy.geometry.responsive", MigrationConfidence::Medium,
            component_path,
            "absolute component geometry was retained as extension data; "
            "the component requires manual migration and responsive "
            "layout review",
            true));
      }
      retained_components.push_back(component);
    }
  }
  if (!retained_components.empty()) {
    unmapped["components"] = std::move(retained_components);
  }
  nlohmann::json stack = {{"type", "stack"},        {"id", stack_id},
                          {"axis", "vertical"},     {"gap", 1},
                          {"tracks", child_tracks}, {"children", children}};
  nlohmann::json frame = {
      {"type", "frame"},
      {"id", frame_id},
      {"title",
       text_value(window->value("title", nlohmann::json()), view_name)},
      {"children", nlohmann::json::array({std::move(stack)})}};
  const std::vector<std::string> window_tags =
      tag_values(window->value("tags", nlohmann::json()));
  if (!window_tags.empty()) {
    frame["tags"] = window_tags;
  }
  nlohmann::json view = {
      {"id", view_name},
      {"children", nlohmann::json::array({std::move(frame)})}};
  if (!focus.empty()) {
    view["focus"] = focus;
  }
  if (window->contains("pos")) {
    view["x-avui2-position"] = (*window)["pos"];
  }
  if (window->contains("dim")) {
    view["x-avui2-size"] = (*window)["dim"];
  }
  if (window->contains("pos") || window->contains("dim")) {
    engine.actions.push_back(make_action(
        "legacy.window.responsive", MigrationConfidence::Medium, window_path,
        "window geometry (pos, dim) was retained as extension metadata and "
        "mapped to a responsive view",
        true));
  }
  engine.actions.push_back(make_action(
      "legacy.behavior.manual", MigrationConfidence::Medium, window_path,
      "legacy Window was mapped to a View with a Frame by inferred role; "
      "review the role assignment (Table 16.16 Window row)",
      true));
  if (!unmapped.empty()) {
    view["x-avui2-unmapped"] = std::move(unmapped);
  }
  views[view_name] = std::move(view);
}

MigrationResult migrate_avui1_document(const nlohmann::json &root,
                                       std::string source,
                                       const std::string &canonical_target) {
  MigrationEngine engine;
  engine.actions.push_back(make_action("legacy.dialect.detected",
                                       MigrationConfidence::High, "",
                                       "recognized avui1-legacy", false));
  nlohmann::json unmapped = nlohmann::json::object();
  for (auto member = root.begin(); member != root.end(); ++member) {
    const std::string &key = member.key();
    if (key != "application" && key != "handlers" && key != "windows") {
      unmapped[key] = member.value();
    }
  }
  const auto handlers = root.find("handlers");
  if (handlers != root.end() && handlers->is_object()) {
    avui1_handler_actions(*handlers, engine.actions);
    unmapped["handlers"] = *handlers;
  }
  const auto focus_order = unmapped.find("focus_order");
  if (focus_order != unmapped.end()) {
    std::string order;
    if (focus_order->is_array()) {
      for (std::size_t index = 0; index < focus_order->size(); ++index) {
        if (index != 0) {
          order += ", ";
        }
        order += py_bounded_json((*focus_order)[index], 64);
      }
    }
    engine.actions.push_back(make_action(
        "legacy.state.manual", MigrationConfidence::Medium, "/focus_order",
        "example-managed focus list (" + bound(order, 200) +
            ") was removed; the centralized focus manager owns traversal "
            "and the order requires AC-05 review",
        true));
  }
  nlohmann::json views = nlohmann::json::object();
  const auto windows = root.find("windows");
  if (windows != root.end() && windows->is_array()) {
    for (std::size_t window_index = 0; window_index < windows->size();
         ++window_index) {
      migrate_avui1_window((*windows)[window_index], window_index,
                           "/windows/" + std::to_string(window_index), engine,
                           views);
    }
  }
  nlohmann::json application = {
      {"name", text_value(root.value("application", nlohmann::json()),
                          "Migrated AVUI1 application")},
      {"id", "local.avui1-migration"},
      {"profile", "dashboard"},
      {"metadata", root_metadata(source, LegacyDialect::Avui1Legacy)}};
  if (!unmapped.empty()) {
    application["x-avui2-unmapped"] = std::move(unmapped);
  }
  nlohmann::json document = {
      {"schema", canonical_target},
      {"application", std::move(application)},
      {"views", std::move(views)}};
  return finish_document(std::move(document), std::move(engine),
                         std::move(source), canonical_target,
                         LegacyDialect::Avui1Legacy);
}

} // namespace
} // namespace avui::config

namespace avui::config {
namespace {

nlohmann::json action_to_json(const MigrationAction &action) {
  return {{"code", action.code},
          {"confidence", migration_confidence_name(action.confidence)},
          {"object_path", action.object_path},
          {"message", action.message},
          {"manual", action.manual}};
}

const nlohmann::json *detect_avui1_form(const nlohmann::json &root) {
  // save_layout: windows sequence whose window entries carry a serialized
  // `class` (e.g. "Window") — structurally distinct from both AVUI2
  // dialects, whose window entries carry id/name/components only.
  const auto windows = root.find("windows");
  if (windows != root.end() && windows->is_array() && !windows->empty()) {
    for (const auto &window : *windows) {
      if (window.is_object() && window.contains("class")) {
        return &root;
      }
    }
  }
  // Handler maps: any mapping under `handlers` marks the avui1-legacy
  // dialect (empty mappings included), mirroring the Python detection.
  const auto handlers = root.find("handlers");
  if (handlers != root.end() && handlers->is_object()) {
    return &root;
  }
  return nullptr;
}

} // namespace

const char *migration_confidence_name(MigrationConfidence confidence) noexcept {
  switch (confidence) {
  case MigrationConfidence::High:
    return "high";
  case MigrationConfidence::Medium:
    return "medium";
  case MigrationConfidence::Low:
    return "low";
  }
  return "high";
}

const char *legacy_dialect_name(LegacyDialect dialect) noexcept {
  switch (dialect) {
  case LegacyDialect::WindowLayout:
    return "avui2-window-layout";
  case LegacyDialect::SystemMonitor:
    return "avui2-system-monitor";
  case LegacyDialect::Avui1Legacy:
    return "avui1-legacy";
  }
  return "avui2-window-layout";
}

nlohmann::json MigrationAction::to_json() const {
  return action_to_json(*this);
}

nlohmann::json MigrationReport::to_json() const {
  std::size_t manual = 0;
  for (const MigrationAction &action : actions) {
    if (action.manual) {
      ++manual;
    }
  }
  nlohmann::json action_array = nlohmann::json::array();
  for (const MigrationAction &action : actions) {
    action_array.push_back(action_to_json(action));
  }
  return {{"schema", std::string(kMigrationReportSchema)},
          {"source", source},
          {"target", target},
          {"dialect", legacy_dialect_name(dialect)},
          {"applied_migrations",
           nlohmann::json::array(
               {std::string(legacy_dialect_name(dialect)) + "->" + target})},
          {"summary",
           {{"actions", actions.size()},
            {"automatic", actions.size() - manual},
            {"manual", manual}}},
          {"actions", std::move(action_array)}};
}

ConfigMigrationError::ConfigMigrationError(std::string message,
                                           std::string code,
                                           nlohmann::json context,
                                           std::string remediation)
    : avui::Error(std::move(message), [&] {
        Options options;
        options.code = std::move(code);
        options.category = ErrorCategory::Config;
        options.retry_safe = true;
        options.context = std::move(context);
        options.remediation = remediation.empty()
                                  ? "Correct the legacy source or choose a "
                                    "supported migration target, then retry."
                                  : std::move(remediation);
        return options;
      }()) {}

LegacyDialect detect_legacy_dialect(const nlohmann::json &value) {
  const nlohmann::json *root = as_mapping(value);
  if (root == nullptr) {
    throw ConfigMigrationError(
        messages::translate("config.migration.source_not_mapping").text,
        "config.migration_source_invalid",
        nlohmann::json{{"actual_type", python_type_name(value)}});
  }
  // Source-identification contract: a document that declares a `schema:`
  // identifier is a versioned document, never a legacy document (AVUI-CFG-
  // 004/012). Shape heuristics must not override the declaration.
  const auto declared = root->find("schema");
  if (declared != root->end()) {
    std::string identifier;
    if (declared->is_string()) {
      identifier = declared->get<std::string>();
    } else {
      identifier = declared->dump();
    }
    throw ConfigMigrationError(
        messages::translate("config.migration.declared_schema",
                  {{"schema",
                    i18n::Argument::text(
                        py_repr(bound(identifier, 128)))}})
            .text,
        "config.migration_source_invalid",
        nlohmann::json{{"declared_schema", bounded_text(identifier)}},
        "Migrate only documents without a schema identifier; a declared "
        "identifier is matched exactly by the versioned pipeline.");
  }
  if (detect_avui1_form(*root) != nullptr) {
    return LegacyDialect::Avui1Legacy;
  }
  const auto windows = root->find("windows");
  if (windows != root->end() && windows->is_array() && !windows->empty()) {
    for (const auto &window : *windows) {
      if (!window.is_object()) {
        continue;
      }
      const auto components = window.find("components");
      if (components == window.end() || !components->is_array()) {
        continue;
      }
      for (const auto &component : *components) {
        if (component.is_object() && component.contains("type")) {
          return LegacyDialect::SystemMonitor;
        }
      }
    }
  }
  const auto components = root->find("components");
  if (components != root->end() && components->is_array()) {
    for (const auto &component : *components) {
      if (component.is_object() && component.contains("class")) {
        return LegacyDialect::WindowLayout;
      }
    }
  }
  std::vector<std::string> top_level_keys;
  for (auto member = root->begin(); member != root->end(); ++member) {
    if (top_level_keys.size() >= 64) {
      break;
    }
    top_level_keys.push_back(member.key());
  }
  std::sort(top_level_keys.begin(), top_level_keys.end());
  nlohmann::json keys = nlohmann::json::array();
  for (const std::string &key : top_level_keys) {
    keys.push_back(key);
  }
  throw ConfigMigrationError(
      "configuration does not match a documented AVUI2 legacy dialect",
      "config.migration_dialect_unknown",
      nlohmann::json{{"top_level_keys", std::move(keys)}},
      "Supply an AVUI2 serialized window layout or runnable system-monitor "
      "YAML file.");
}

std::string canonical_target_for(const std::string &target) {
  if (target == "1" || target == "v1" ||
      target == std::string(kMigrationTargetSchema)) {
    return std::string(kMigrationTargetSchema);
  }
  throw ConfigMigrationError(
      messages::translate(
          "config.migration.target_unsupported",
          {{"target", i18n::Argument::text(py_repr(bound(target, 128)))}})
          .text,
      "config.migration_target_unsupported",
      nlohmann::json{{"target", bounded_text(target)},
                     {"supported", nlohmann::json::array(
                                       {std::string(kMigrationTargetSchema)})}},
      "Use --to avui.app/v1.");
}

MigrationResult migrate_legacy_document(const nlohmann::json &value,
                                        std::string source,
                                        std::string target) {
  const std::string canonical_target = canonical_target_for(target);
  const LegacyDialect dialect = detect_legacy_dialect(value);
  if (dialect == LegacyDialect::Avui1Legacy) {
    return migrate_avui1_document(value, std::move(source), canonical_target);
  }
  return assemble_avui2_document(value, std::move(source), canonical_target,
                                 dialect);
}

} // namespace avui::config

namespace avui::config {
namespace {

const nlohmann::json &resolve_schema_reference(const nlohmann::json &rule,
                                               const nlohmann::json &root) {
  const auto reference = rule.find("$ref");
  if (reference == rule.end() || !reference->is_string()) {
    return rule;
  }
  const std::string spelling = reference->get<std::string>();
  const std::string prefix = "#/$defs/";
  if (spelling.rfind(prefix, 0) != 0) {
    return rule;
  }
  const auto definitions = root.find("$defs");
  if (definitions == root.end() || !definitions->is_object()) {
    return rule;
  }
  const auto resolved = definitions->find(spelling.substr(prefix.size()));
  if (resolved == definitions->end() || !resolved->is_object()) {
    return rule;
  }
  return *resolved;
}

nlohmann::json materialize_schema_defaults(const nlohmann::json &value,
                                           const nlohmann::json &rule_in,
                                           const nlohmann::json &root) {
  const nlohmann::json &rule = resolve_schema_reference(rule_in, root);
  nlohmann::json result = value;
  if (result.is_object()) {
    const auto properties = rule.find("properties");
    if (properties == rule.end() || !properties->is_object()) {
      return result;
    }
    for (auto property = properties->begin(); property != properties->end();
         ++property) {
      auto found = result.find(property.key());
      if (found == result.end()) {
        const auto initial = property->find("default");
        if (initial != property->end()) {
          result[property.key()] = *initial;
        }
        continue;
      }
      result[property.key()] =
          materialize_schema_defaults(*found, *property, root);
    }
  } else if (result.is_array()) {
    const auto items = rule.find("items");
    if (items != rule.end() && items->is_object()) {
      nlohmann::json materialized = nlohmann::json::array();
      for (const auto &item : result) {
        materialized.push_back(materialize_schema_defaults(item, *items, root));
      }
      result = std::move(materialized);
    }
  }
  return result;
}

std::string pointer_token(const std::string &raw) {
  std::string token;
  token.reserve(raw.size());
  for (std::size_t index = 0; index < raw.size(); ++index) {
    if (raw[index] == '~' && index + 1 < raw.size()) {
      if (raw[index + 1] == '1') {
        token += '/';
        ++index;
        continue;
      }
      if (raw[index + 1] == '0') {
        token += '~';
        ++index;
        continue;
      }
    }
    token += raw[index];
  }
  return token;
}

nlohmann::json *
resolve_pointer_parent(nlohmann::json &root,
                       const std::vector<std::string> &segments) {
  nlohmann::json *current = &root;
  for (std::size_t index = 0; index + 1 < segments.size(); ++index) {
    const std::string &raw = segments[index];
    if (current->is_array()) {
      const std::size_t position = static_cast<std::size_t>(std::stoul(raw));
      if (position >= current->size()) {
        return nullptr;
      }
      current = &(*current)[position];
      continue;
    }
    if (!current->is_object()) {
      return nullptr;
    }
    auto found = current->find(raw);
    if (found == current->end()) {
      return nullptr;
    }
    current = &(*current)[raw];
  }
  return current;
}

} // namespace

std::string migration_canonical_text(const nlohmann::json &document) {
  return document.dump(2) + "\n";
}

nlohmann::json normalize_app_document(const ConstructionResult &result) {
  if (!result.plan.has_value() || !result.source.document.has_value() ||
      result.source.has_errors()) {
    throw std::invalid_argument(
        "normalization requires a parseable, error-free construction plan");
  }
  nlohmann::json normalized = result.source.document->value;
  if (!normalized.is_object()) {
    throw std::invalid_argument("normalization requires an application object");
  }
  const nlohmann::json &plan = result.plan->value;
  const auto application = plan.find("application");
  if (application != plan.end() && application->is_object()) {
    normalized["application"] = *application;
  }
  const auto settings = plan.find("effective_settings");
  if (settings != plan.end() && settings->is_object()) {
    normalized["settings"] = *settings;
  }
  const auto widgets = plan.find("widgets");
  if (widgets != plan.end() && widgets->is_array()) {
    for (const auto &widget : *widgets) {
      if (!widget.is_object()) {
        continue;
      }
      const auto object_path = widget.find("object_path");
      const auto config = widget.find("config");
      if (object_path == widget.end() || !object_path->is_string() ||
          config == widget.end() || !config->is_object()) {
        continue;
      }
      const std::string path = object_path->get<std::string>();
      if (path.empty()) {
        throw std::invalid_argument(
            "the normalized root cannot be replaced by a widget");
      }
      std::vector<std::string> segments;
      std::size_t begin = 0;
      std::string effective = path;
      if (effective.rfind("/", 0) == 0) {
        effective.erase(0, 1);
      }
      while (true) {
        const std::size_t slash = effective.find('/', begin);
        if (slash == std::string::npos) {
          segments.push_back(pointer_token(effective.substr(begin)));
          break;
        }
        segments.push_back(
            pointer_token(effective.substr(begin, slash - begin)));
        begin = slash + 1;
      }
      nlohmann::json *parent = resolve_pointer_parent(normalized, segments);
      if (parent == nullptr) {
        throw std::invalid_argument(
            "planned widget object path does not resolve in the source");
      }
      const std::string &last = segments.back();
      if (parent->is_array()) {
        const std::size_t position = static_cast<std::size_t>(std::stoul(last));
        if (position >= parent->size()) {
          throw std::invalid_argument(
              "planned widget object path does not resolve in the source");
        }
        (*parent)[position] = *config;
      } else if (parent->is_object()) {
        (*parent)[last] = *config;
      } else {
        throw std::invalid_argument(
            "planned widget object path does not resolve in the source");
      }
    }
  }
  const nlohmann::json &schema = app_schema_document();
  nlohmann::json materialized =
      materialize_schema_defaults(normalized, schema, schema);
  if (!materialized.is_object()) {
    throw std::invalid_argument("normalized application must remain an object");
  }
  return materialized;
}

std::filesystem::path
migration_default_destination(const std::filesystem::path &source_path) {
  std::string suffix = ".yaml";
  if (source_path.has_extension() &&
      ascii_lower(source_path.extension().string()) == ".json") {
    suffix = ".json";
  }
  return source_path.parent_path() /
         (source_path.stem().string() + ".avui" + suffix);
}

MigrationPublication publish_migrated_document(
    const std::filesystem::path &source_path, const nlohmann::json &migrated,
    const MigrationReport &report, const std::filesystem::path &destination) {
  std::error_code fs_error;
  const std::filesystem::path resolved_source =
      std::filesystem::weakly_canonical(source_path, fs_error);
  const std::filesystem::path resolved_destination =
      std::filesystem::weakly_canonical(destination, fs_error);
  if (!resolved_source.empty() && !resolved_destination.empty() &&
      resolved_source == resolved_destination) {
    throw ConfigMigrationError(
        "config migrate refuses to overwrite its input",
        "config.migration_failed",
        nlohmann::json{{"reason", "output-equals-input"},
                       {"destination", bounded_text(destination.string())}},
        "Choose a destination path that differs from the input.");
  }
  if (std::filesystem::exists(destination, fs_error) && !fs_error) {
    throw ConfigMigrationError(
        "config migrate refuses to overwrite existing output: " +
            destination.string(),
        "config.migration_failed",
        nlohmann::json{{"reason", "output-exists"},
                       {"destination", bounded_text(destination.string())}},
        "Choose a fresh destination path.");
  }

  // Full ten-stage v1 validation of the migrated document (the ordinary
  // pipeline, strict unknown keys, inspect-only trust, shell disabled).
  const std::string staged_text = migration_canonical_text(migrated);
  SourceResult parsed = parse_data_source(staged_text, source_path.string());
  auto fail = [](const SourceResult &stage) {
    nlohmann::json codes = nlohmann::json::array();
    std::string first_path;
    for (const Diagnostic &diagnostic : stage.diagnostics) {
      if (diagnostic.severity != DiagnosticSeverity::Error ||
          codes.size() >= 8) {
        continue;
      }
      codes.push_back(diagnostic.code);
      if (first_path.empty()) {
        first_path = diagnostic.object_path;
      }
    }
    throw ConfigMigrationError(
        "migrated output failed current v1 validation",
        "config.migration_failed",
        nlohmann::json{{"diagnostic_codes", std::move(codes)},
                       {"object_path", bounded_text(first_path)}},
        "Review the reported diagnostics; the destination was not modified.");
  };
  auto has_error = [](const SourceResult &stage) {
    for (const Diagnostic &diagnostic : stage.diagnostics) {
      if (diagnostic.severity == DiagnosticSeverity::Error) {
        return true;
      }
    }
    return false;
  };
  if (!parsed.document.has_value() || has_error(parsed)) {
    fail(parsed);
  }
  SourceDocument document = std::move(*parsed.document);
  parsed.document.reset();
  auto run_stage = [&document, &fail, &has_error](SourceResult stage) {
    if (!stage.document.has_value() || has_error(stage)) {
      fail(stage);
    }
    document = std::move(*stage.document);
  };
  StructuralValidationOptions structural_options;
  structural_options.strict_unknown_keys = true;
  run_stage(validate_app_structure(std::move(document), structural_options));
  run_stage(validate_app_registry(std::move(document)));
  run_stage(validate_app_references(std::move(document)));
  SemanticValidationOptions semantic_options;
  semantic_options.strict = false;
  run_stage(validate_app_semantics(std::move(document), semantic_options));
  SecurityValidationOptions security_options;
  security_options.trust = TrustStance::InspectOnly;
  security_options.no_shell = true;
  run_stage(validate_app_security(std::move(document), security_options));
  ConstructionPlanOptions construction_options;
  construction_options.strict_unknown_keys = true;
  ConstructionResult construction =
      build_app_construction_plan(std::move(document), construction_options);
  if (construction.source.has_errors() || !construction.plan.has_value()) {
    fail(construction.source);
  }

  const std::string contents =
      migration_canonical_text(normalize_app_document(construction));

  const std::filesystem::path parent = destination.parent_path();
  if (!parent.empty()) {
    std::filesystem::create_directories(parent, fs_error);
    if (fs_error) {
      throw std::system_error(fs_error);
    }
  }
  static std::atomic<unsigned long long> sequence{0};
  std::filesystem::path temporary;
  try {
#if !defined(_WIN32)
    const std::string unique = std::to_string(::getpid()) + "-" +
                               std::to_string(sequence.fetch_add(1));
    temporary = parent /
                ("." + destination.filename().string() + "." + unique + ".tmp");
    const int descriptor =
        ::open(temporary.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC,
               static_cast<mode_t>(0600));
    if (descriptor < 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot create migration temporary file");
    }
    std::size_t offset = 0;
    while (offset < contents.size()) {
      const ssize_t count = ::write(descriptor, contents.data() + offset,
                                    contents.size() - offset);
      if (count < 0 && errno == EINTR) {
        continue;
      }
      if (count <= 0) {
        const int saved = count < 0 ? errno : EIO;
        (void)::close(descriptor);
        throw std::system_error(saved, std::generic_category(),
                                "cannot write migration temporary file");
      }
      offset += static_cast<std::size_t>(count);
    }
    const int sync_result = ::fsync(descriptor);
    const int sync_error = errno;
    const int close_result = ::close(descriptor);
    if (sync_result != 0 || close_result != 0) {
      throw std::system_error(sync_result != 0 ? sync_error : errno,
                              std::generic_category(),
                              "cannot sync migration temporary file");
    }
    // No-replace publication: the hard link fails when a destination
    // appeared concurrently, so no existing file is ever replaced.
    std::error_code link_error;
    std::filesystem::create_hard_link(temporary, destination, link_error);
    if (link_error) {
      throw std::system_error(link_error);
    }
    std::filesystem::remove(temporary, fs_error);
#else
    temporary = parent / ("." + destination.filename().string() + ".tmp");
    const int descriptor =
        ::_wopen(temporary.c_str(), _O_BINARY | _O_WRONLY | _O_CREAT | _O_EXCL, _S_IWRITE);
    if (descriptor < 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot create migration temporary file");
    }
    std::size_t offset = 0;
    while (offset < contents.size()) {
      const int count =
          ::_write(descriptor, contents.data() + offset,
                   static_cast<unsigned>(contents.size() - offset));
      if (count <= 0) {
        (void)::_close(descriptor);
        throw std::system_error(EIO, std::generic_category(),
                                "cannot write migration temporary file");
      }
      offset += static_cast<std::size_t>(count);
    }
    if (::_commit(descriptor) != 0 || ::_close(descriptor) != 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot sync migration temporary file");
    }
    std::error_code link_error;
    std::filesystem::rename(temporary, destination, link_error);
    if (link_error) {
      std::error_code ignored;
      std::filesystem::remove(temporary, ignored);
      throw std::system_error(link_error);
    }
#endif
  } catch (...) {
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
    throw;
  }
  MigrationPublication publication;
  publication.report = report;
  publication.output = destination;
  return publication;
}

} // namespace avui::config
