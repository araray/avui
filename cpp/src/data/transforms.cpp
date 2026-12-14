// Safe transforms implementation — §7.6.3 (AVUI-DAT-035/036, D-15).
#include <avui/data/transforms.hpp>

#include <algorithm>
#include <charconv>
#include <cctype>
#include <cmath>
#include <ctime>
#include <iomanip>
#include <limits>
#include <sstream>
#include <system_error>
#include <unordered_set>
#include <utility>
#include <vector>

#include <avui/data/models.hpp> // json_type_name / json_path_get / split_path
#include <avui/data/regex_lite.hpp>
#include <avui/text/utf8.hpp>

namespace avui::data {

namespace {

constexpr std::size_t kMaxTransformJsonDepth = 64;
constexpr std::size_t kMaxTransformJsonNodes = 100000;

bool exact_transform_json(const nlohmann::json& value, std::size_t depth,
                          std::size_t& nodes, std::string& error) {
    ++nodes;
    if (nodes > kMaxTransformJsonNodes || depth > kMaxTransformJsonDepth) {
        error = "JSON value exceeds structural bounds";
        return false;
    }
    if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
        value.is_number_unsigned()) {
        return true;
    }
    if (value.is_number_float()) {
        if (!std::isfinite(value.get<double>())) {
            error = "non-finite JSON number";
            return false;
        }
        return true;
    }
    if (value.is_string()) {
        if (!text::is_valid_utf8(value.get_ref<const std::string&>())) {
            error = "invalid UTF-8 JSON string";
            return false;
        }
        return true;
    }
    if (value.is_array()) {
        for (const auto& item : value) {
            if (!exact_transform_json(item, depth + 1, nodes, error)) {
                return false;
            }
        }
        return true;
    }
    if (value.is_object()) {
        for (const auto& [key, item] : value.items()) {
            if (!text::is_valid_utf8(key)) {
                error = "invalid UTF-8 JSON object key";
                return false;
            }
            if (!exact_transform_json(item, depth + 1, nodes, error)) {
                return false;
            }
        }
        return true;
    }
    error = "unsupported JSON value";
    return false;
}

bool exact_transform_json(const nlohmann::json& value, std::string& error) {
    std::size_t nodes = 0;
    return exact_transform_json(value, 0, nodes, error);
}

std::size_t utf8_scalar_count(std::string_view value) {
    std::size_t count = 0;
    for (std::size_t offset = 0; offset < value.size();) {
        const text::DecodeResult decoded = text::decode_one(value, offset);
        offset += decoded.length;
        ++count;
    }
    return count;
}

TransformResult apply_checked_transform(std::string_view name,
                                        const TransformFn& fn,
                                        const nlohmann::json& input,
                                        const nlohmann::json& args) {
    if (!args.is_object()) {
        return TransformResult::failure(
            "transform.args: transform arguments must be an object");
    }
    std::string validation_error;
    if (!exact_transform_json(input, validation_error)) {
        return TransformResult::failure("transform.value: " +
                                        validation_error);
    }
    if (!exact_transform_json(args, validation_error)) {
        return TransformResult::failure("transform.args: " +
                                        validation_error);
    }
    try {
        TransformResult result = fn(input, args);
        if (!result.ok && result.error.empty()) {
            return TransformResult::failure(
                "transform.failure: '" + std::string(name) +
                "' returned no diagnostic");
        }
        if (result.ok &&
            !exact_transform_json(result.value, validation_error)) {
            return TransformResult::failure("transform.value: " +
                                            validation_error);
        }
        return result;
    } catch (const std::exception& error) {
        return TransformResult::failure("transform.failure: '" +
                                        std::string(name) + "' raised: " +
                                        error.what());
    } catch (...) {
        return TransformResult::failure(
            "transform.failure: '" + std::string(name) +
            "' raised an unknown exception");
    }
}

} // namespace

// --- TransformRegistry ---

void TransformRegistry::add(std::string name, TransformFn fn,
                            std::string description, bool overwrite,
                            TransformPlacement placement) {
    if (name.empty() || fn == nullptr) {
        throw TransformError("transform registry: name and fn are required");
    }
    if (!overwrite && transforms_.count(name) != 0) {
        throw TransformError("transform registry: duplicate transform '" +
                             name + "'");
    }
    transforms_[std::move(name)] =
        Entry{std::move(fn), std::move(description), placement};
}

const TransformFn* TransformRegistry::lookup(std::string_view name) const {
    const auto it = transforms_.find(std::string(name));
    return it != transforms_.end() ? &it->second.fn : nullptr;
}

std::optional<TransformFn>
TransformRegistry::checked_function(std::string_view name) const {
    const TransformFn* fn = lookup(name);
    if (fn == nullptr) {
        return std::nullopt;
    }
    const std::string owned_name(name);
    return TransformFn(
        [owned_name, copied = *fn](const nlohmann::json& input,
                                   const nlohmann::json& args) {
            return apply_checked_transform(owned_name, copied, input, args);
        });
}

std::optional<TransformPlacement>
TransformRegistry::placement(std::string_view name) const {
    const auto it = transforms_.find(std::string(name));
    if (it == transforms_.end()) {
        return std::nullopt;
    }
    return it->second.placement;
}

TransformResult TransformRegistry::apply(std::string_view name,
                                         const nlohmann::json& input,
                                         const nlohmann::json& args) const {
    const TransformFn* fn = lookup(name);
    if (fn == nullptr) {
        return TransformResult::failure("transform.unknown: no registered "
                                        "transform named '" +
                                        std::string(name) + "'");
    }
    const TransformFn selected = *fn;
    return apply_checked_transform(name, selected, input, args);
}

std::vector<std::string> TransformRegistry::names() const {
    std::vector<std::string> out;
    out.reserve(transforms_.size());
    for (const auto& entry : transforms_) {
        out.push_back(entry.first);
    }
    return out;
}

// --- built-in transforms (§7.6.3 source 1) ---
// Every built-in is a total function: type mismatches are error values.

namespace {

using nlohmann::json;

constexpr std::size_t kMaxTransformPath = 512;
constexpr std::size_t kMaxTransformPathSegments = 128;

TransformResult need_number(const json& v, std::string_view fn) {
    return TransformResult::failure("transform.type: " + std::string(fn) +
                                    " expects a number, got " +
                                    json_type_name(v));
}

double as_double(const json& v) {
    return v.is_number_unsigned() ? static_cast<double>(v.get<std::uint64_t>())
                                  : v.get<double>();
}

// Formatting helper: fixed-precision decimal. False means the arithmetic
// escaped the finite JSON number domain.
bool fixed(double value, int precision, std::string& output) {
    if (!std::isfinite(value)) {
        return false;
    }
    if (precision < 0) {
        precision = 0;
    }
    if (precision > 9) {
        precision = 9; // bounded output (P-7)
    }
    const double scale = std::pow(10.0, static_cast<double>(precision));
    const double scaled = value * scale;
    if (!std::isfinite(scaled)) {
        return false;
    }
    const double rounded = std::round(scaled) / scale;
    if (!std::isfinite(rounded)) {
        return false;
    }
    std::string s = std::to_string(rounded);
    const std::size_t dot = s.find('.');
    if (precision == 0) {
        output = dot == std::string::npos ? s : s.substr(0, dot);
        return true;
    }
    if (dot == std::string::npos) {
        s += '.';
        s.append(static_cast<std::size_t>(precision), '0');
        output = std::move(s);
        return true;
    }
    const std::size_t have = s.size() - dot - 1;
    if (have > static_cast<std::size_t>(precision)) {
        output = s.substr(0, dot + 1 + static_cast<std::size_t>(precision));
        return true;
    }
    s.append(static_cast<std::size_t>(precision) - have, '0');
    output = std::move(s);
    return true;
}

int arg_int(const json& args, std::string_view key, int fallback) {
    const auto it = args.find(std::string(key));
    if (it == args.end() || !it->is_number()) {
        return fallback;
    }
    if (it->is_number_unsigned()) {
        const std::uint64_t value = it->get<std::uint64_t>();
        return value > static_cast<std::uint64_t>(
                           std::numeric_limits<int>::max())
                   ? std::numeric_limits<int>::max()
                   : static_cast<int>(value);
    }
    if (it->is_number_integer()) {
        const std::int64_t value = it->get<std::int64_t>();
        if (value < std::numeric_limits<int>::min()) {
            return std::numeric_limits<int>::min();
        }
        if (value > std::numeric_limits<int>::max()) {
            return std::numeric_limits<int>::max();
        }
        return static_cast<int>(value);
    }
    const double value = it->get<double>();
    if (!std::isfinite(value)) {
        return fallback;
    }
    if (value <= static_cast<double>(std::numeric_limits<int>::min())) {
        return std::numeric_limits<int>::min();
    }
    if (value >= static_cast<double>(std::numeric_limits<int>::max())) {
        return std::numeric_limits<int>::max();
    }
    return static_cast<int>(value);
}

double arg_number(const json& args, std::string_view key, bool& present) {
    const auto it = args.find(std::string(key));
    if (it == args.end() || !it->is_number()) {
        present = false;
        return 0.0;
    }
    present = true;
    return as_double(*it);
}

std::string arg_string(const json& args, std::string_view key) {
    const auto it = args.find(std::string(key));
    return it != args.end() && it->is_string() ? it->get<std::string>() : "";
}

// --- render transforms (16.4; OBS-031/032) --------------------------
// Deterministic, monochrome, type-tagged renderers over JSON-shaped data.
// Every elision is a visible marker, never a silent truncation (DP-05);
// both render only what the capture/ingestion path already sanitized
// (invariant 9: never widens trust).

constexpr std::size_t kPrettyDepth = 8;
constexpr std::size_t kPrettyBreadth = 32;
constexpr std::size_t kTracebackChain = 16;
constexpr std::size_t kTracebackFrames = 32;
constexpr std::size_t kTracebackFramesEdge = 16;
constexpr std::size_t kTracebackLocals = 10;
constexpr std::size_t kTracebackLocalBytes = 80;

std::string display_bounded(std::string_view text, std::size_t maximum) {
    if (text.size() <= maximum) {
        return std::string(text);
    }
    std::string clipped(text.substr(0, maximum - 3));
    while (!clipped.empty() &&
           (static_cast<unsigned char>(clipped.back()) & 0xC0) == 0x80) {
        clipped.pop_back();
    }
    if (!clipped.empty() &&
        static_cast<unsigned char>(clipped.back()) >= 0xC0) {
        clipped.pop_back();
    }
    return clipped + "…";
}

std::string pretty_escape(std::string_view text) {
    std::string out = "\"";
    for (const char c : text) {
        const unsigned char byte = static_cast<unsigned char>(c);
        if (byte >= 0x80) {
            out += c;
            continue;
        }
        switch (byte) {
        case '"':
            out += "\\\"";
            break;
        case '\\':
            out += "\\\\";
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
            if (byte < 0x20 || byte == 0x7F) {
                continue;
            }
            out += c;
        }
    }
    out += "\"";
    return out;
}

bool pretty_scalar(const json& value, std::string& out) {
    if (value.is_null()) {
        out = "null";
        return true;
    }
    if (value.is_boolean()) {
        out = value.get<bool>() ? "bool true" : "bool false";
        return true;
    }
    if (value.is_number_unsigned()) {
        out = "int " + std::to_string(value.get<std::uint64_t>());
        return true;
    }
    if (value.is_number_integer()) {
        out = "int " + std::to_string(value.get<std::int64_t>());
        return true;
    }
    if (value.is_number_float()) {
        out = "float " + value.dump();
        return true;
    }
    if (value.is_string()) {
        out = "string " + pretty_escape(value.get<std::string>());
        return true;
    }
    return false;
}

void pretty_render(const json& value, std::size_t depth,
                  const std::string& label, std::vector<std::string>& lines,
                  std::unordered_set<const json*>& active) {
    std::string scalar;
    if (pretty_scalar(value, scalar)) {
        lines.push_back(label + scalar);
        return;
    }
    const bool is_array = value.is_array();
    const std::string tag = is_array ? "array" : "object";
    if (active.count(&value) != 0) {
        lines.push_back(label + "(repeat)");
        return;
    }
    if (depth >= kPrettyDepth) {
        lines.push_back(label + tag + " …");
        return;
    }
    active.insert(&value);
    struct Child {
        std::string label;
        const json* value;
    };
    std::vector<Child> children;
    if (is_array) {
        children.reserve(value.size());
        for (std::size_t index = 0; index < value.size(); ++index) {
            children.push_back(
                {"[" + std::to_string(index) + "] ", &value[index]});
        }
    } else {
        children.reserve(value.size());
        for (auto item = value.begin(); item != value.end(); ++item) {
            children.push_back({item.key() + ": ", &(*item)});
        }
    }
    lines.push_back(label + tag + " (" + std::to_string(children.size()) +
                    ")");
    const std::string child_indent((depth + 1) * 2, ' ');
    const std::size_t shown =
        children.size() < kPrettyBreadth ? children.size() : kPrettyBreadth;
    for (std::size_t index = 0; index < shown; ++index) {
        pretty_render(*children[index].value, depth + 1,
                     child_indent + children[index].label, lines, active);
    }
    const std::size_t hidden = children.size() - shown;
    if (hidden > 0) {
        lines.push_back(child_indent + "… +" + std::to_string(hidden) +
                        " more");
    }
}

std::string traceback_flat_line(std::string_view value) {
    std::string out;
    out.reserve(value.size());
    for (const char c : value) {
        if (c == '\r' || c == '\n') {
            out += ' ';
        } else {
            out += c;
        }
    }
    return out;
}

std::string traceback_scalar_text(const json& value) {
    if (value.is_null()) {
        return "null";
    }
    if (value.is_boolean()) {
        return value.get<bool>() ? "true" : "false";
    }
    if (value.is_number_unsigned()) {
        return std::to_string(value.get<std::uint64_t>());
    }
    if (value.is_number_integer()) {
        return std::to_string(value.get<std::int64_t>());
    }
    if (value.is_number_float()) {
        return value.dump();
    }
    return pretty_escape(value.get<std::string>());
}

std::string traceback_check_scalars(const json& mapping, std::size_t index,
                                   std::string_view key) {
    const std::string prefix =
        "transform.type: traceback record " + std::to_string(index);
    if (!mapping.is_object()) {
        return prefix + " key '" + std::string(key) +
               "' must be an object";
    }
    for (const auto& item : mapping.items()) {
        const json& item_value = item.value();
        if (!(item_value.is_null() || item_value.is_boolean() ||
              item_value.is_number() || item_value.is_string())) {
            return prefix + " '" + std::string(key) +
                   "' values must be scalars";
        }
    }
    return "";
}

std::string traceback_check_frames(const json& frames, std::size_t index) {
    const std::string prefix =
        "transform.type: traceback frame of record " + std::to_string(index);
    if (!frames.is_array()) {
        return "transform.type: traceback record " + std::to_string(index) +
               " key 'frames' must be an array";
    }
    for (const auto& frame : frames) {
        if (!frame.is_object()) {
            return prefix + " must be an object";
        }
        for (const auto& item : frame.items()) {
            if (item.key() != "location" && item.key() != "function" &&
                item.key() != "locals") {
                return prefix + " has unknown key '" + item.key() + "'";
            }
        }
        for (const char* key : {"location", "function"}) {
            const auto it = frame.find(key);
            if (it != frame.end() && !it->is_string()) {
                return prefix + " key '" + std::string(key) +
                       "' must be a string";
            }
        }
        const auto locals = frame.find("locals");
        if (locals != frame.end()) {
            const std::string failure =
                traceback_check_scalars(*locals, index, "locals");
            if (!failure.empty()) {
                return failure;
            }
        }
    }
    return "";
}

struct CheckedRecord {
    const json* nested;
};

std::string traceback_check_record(const json& record, std::size_t index,
                                  CheckedRecord& checked) {
    const std::string prefix =
        "transform.type: traceback record " + std::to_string(index);
    if (!record.is_object()) {
        return prefix + " must be an object";
    }
    for (const auto& item : record.items()) {
        const std::string& key = item.key();
        if (key != "type" && key != "code" && key != "category" &&
            key != "summary" && key != "detail" && key != "source" &&
            key != "remediation" && key != "retrySafe" &&
            key != "sanitized" && key != "context" && key != "notes" &&
            key != "frames" && key != "exceptions") {
            return prefix + " has unknown key '" + key + "'";
        }
    }
    static const char* required_strings[] = {
        "type", "code", "category", "summary", "detail", "source",
        "remediation",
    };
    for (const char* key : required_strings) {
        const auto it = record.find(key);
        if (it == record.end()) {
            return prefix + " is missing key '" + std::string(key) + "'";
        }
        if (!it->is_string()) {
            return prefix + " key '" + std::string(key) +
                   "' must be a string";
        }
    }
    for (const char* key : {"retrySafe", "sanitized"}) {
        const auto it = record.find(key);
        if (it == record.end()) {
            return prefix + " is missing key '" + std::string(key) + "'";
        }
        if (!it->is_boolean()) {
            return prefix + " key '" + std::string(key) +
                   "' must be a boolean";
        }
    }
    const auto sanitized = record.find("sanitized");
    if (!sanitized->get<bool>()) {
        return prefix + " is not marked sanitized";
    }
    const auto context = record.find("context");
    if (context == record.end()) {
        // Mirrors the Python twin: the missing required object key raises
        // through the registry's contained-exception path.
        return "transform.failure: 'traceback' raised KeyError: 'context'";
    }
    const std::string context_failure =
        traceback_check_scalars(*context, index, "context");
    if (!context_failure.empty()) {
        return context_failure;
    }
    checked.nested = nullptr;
    const auto notes = record.find("notes");
    if (notes != record.end()) {
        bool valid = notes->is_array();
        if (valid) {
            for (const auto& note : *notes) {
                if (!note.is_string()) {
                    valid = false;
                    break;
                }
            }
        }
        if (!valid) {
            return prefix + " key 'notes' must be an array of strings";
        }
    }
    const auto frames = record.find("frames");
    if (frames != record.end()) {
        const std::string frames_failure =
            traceback_check_frames(*frames, index);
        if (!frames_failure.empty()) {
            return frames_failure;
        }
    }
    const auto exceptions = record.find("exceptions");
    if (exceptions != record.end()) {
        if (!exceptions->is_array()) {
            return prefix + " key 'exceptions' must be an array";
        }
        checked.nested = &(*exceptions);
    }
    return "";
}

std::string traceback_walk(const json& records, std::size_t depth,
                          std::vector<std::pair<const json*, std::size_t>>& out) {
    for (const auto& record : records) {
        const std::size_t index = out.size() + 1;
        CheckedRecord checked{nullptr};
        const std::string failure =
            traceback_check_record(record, index, checked);
        if (!failure.empty()) {
            return failure;
        }
        out.emplace_back(&record, depth);
        if (out.size() > kTracebackChain) {
            return "transform.bounds: traceback chain exceeds " +
                   std::to_string(kTracebackChain) + " records";
        }
        if (checked.nested != nullptr && !checked.nested->empty()) {
            const std::string nested_failure =
                traceback_walk(*checked.nested, depth + 1, out);
            if (!nested_failure.empty()) {
                return nested_failure;
            }
        }
    }
    return "";
}

void traceback_mapping(const json& mapping, std::size_t depth,
                      std::vector<std::string>& lines) {
    const std::string pad((depth + 1) * 2, ' ');
    std::size_t shown = 0;
    for (auto item = mapping.begin();
         item != mapping.end() && shown < kTracebackLocals; ++item, ++shown) {
        lines.push_back(pad + item.key() + " = " +
                        display_bounded(traceback_scalar_text(item.value()),
                                        kTracebackLocalBytes));
    }
    const std::size_t hidden = mapping.size() - shown;
    if (hidden > 0) {
        lines.push_back(pad + "… +" + std::to_string(hidden) + " more");
    }
}

void traceback_frame_line(std::size_t index, const json& frame,
                         std::size_t depth, std::vector<std::string>& lines) {
    const std::string body((depth + 1) * 2, ' ');
    const auto location = frame.find("location");
    const auto function = frame.find("function");
    const std::string location_text =
        location != frame.end() && !location->get<std::string>().empty()
            ? location->get<std::string>()
            : "-";
    const std::string function_text =
        function != frame.end() && !function->get<std::string>().empty()
            ? function->get<std::string>()
            : "-";
    lines.push_back(body + "frame " + std::to_string(index) + ": " +
                    location_text + " in " + function_text);
    const auto locals = frame.find("locals");
    if (locals != frame.end() && !locals->empty()) {
        traceback_mapping(*locals, depth + 1, lines);
    }
}

void traceback_frames(const json& frames, std::size_t depth,
                     std::vector<std::string>& lines) {
    const std::string body((depth + 1) * 2, ' ');
    const std::size_t total = frames.size();
    if (total <= kTracebackFrames) {
        for (std::size_t index = 0; index < total; ++index) {
            traceback_frame_line(index + 1, frames[index], depth, lines);
        }
        return;
    }
    for (std::size_t index = 0; index < kTracebackFramesEdge; ++index) {
        traceback_frame_line(index + 1, frames[index], depth, lines);
    }
    lines.push_back(body + "… " + std::to_string(total - 2 * kTracebackFramesEdge) +
                    " frames elided");
    for (std::size_t offset = 0; offset < kTracebackFramesEdge; ++offset) {
        traceback_frame_line(total - kTracebackFramesEdge + offset + 1,
                             frames[total - kTracebackFramesEdge + offset], depth,
                             lines);
    }
}

bool checked_nested_nonempty(const json& record) {
    const auto exceptions = record.find("exceptions");
    return exceptions != record.end() && !exceptions->empty();
}

TransformResult traceback_result(const json& value) {
    if (!value.is_array()) {
        return TransformResult::failure(
            "transform.type: traceback expects an array of exception records");
    }
    std::vector<std::pair<const json*, std::size_t>> flattened;
    const std::string walk_failure = traceback_walk(value, 0, flattened);
    if (!walk_failure.empty()) {
        return TransformResult::failure(walk_failure);
    }
    const std::size_t count = flattened.size();
    std::vector<std::string> lines;
    lines.push_back("traceback (" + std::to_string(count) + " exceptions)");
    for (std::size_t position = 0; position < count; ++position) {
        const json& record = *flattened[position].first;
        const std::size_t depth = flattened[position].second;
        const std::string pad(depth * 2, ' ');
        const std::string body((depth + 1) * 2, ' ');
        lines.push_back(
            pad + "exception " + std::to_string(position + 1) + "/" +
            std::to_string(count) + " " +
            record["type"].get<std::string>() + " " +
            record["code"].get<std::string>() + " (" +
            record["category"].get<std::string>() + ")");
        lines.push_back(body + "summary: " +
                        traceback_flat_line(record["summary"].get<std::string>()));
        lines.push_back(body + "source: " +
                        traceback_flat_line(record["source"].get<std::string>()));
        const std::string detail = record["detail"].get<std::string>();
        if (!detail.empty()) {
            lines.push_back(body + "detail:");
            std::vector<std::string> detail_lines;
            std::size_t start = 0;
            while (start <= detail.size()) {
                const std::size_t newline = detail.find('\n', start);
                if (newline == std::string::npos) {
                    detail_lines.push_back(detail.substr(start));
                    break;
                }
                detail_lines.push_back(detail.substr(start, newline - start));
                start = newline + 1;
            }
            while (!detail_lines.empty() && detail_lines.back().empty()) {
                detail_lines.pop_back();
            }
            const std::string detail_pad((depth + 2) * 2, ' ');
            for (const std::string& detail_line : detail_lines) {
                lines.push_back(detail_pad + detail_line);
            }
        }
        const auto notes = record.find("notes");
        if (notes != record.end()) {
            for (const auto& note : *notes) {
                lines.push_back(
                    body + "note: " +
                    traceback_flat_line(note.get<std::string>()));
            }
        }
        const auto frames = record.find("frames");
        if (frames != record.end() && !frames->empty()) {
            traceback_frames(*frames, depth, lines);
        }
        if (!record["context"].empty()) {
            traceback_mapping(record["context"], depth, lines);
        }
        const std::string remediation =
            record["remediation"].get<std::string>();
        if (!remediation.empty()) {
            lines.push_back(body + "remediation: " +
                            traceback_flat_line(remediation));
        }
        if (checked_nested_nonempty(record)) {
            lines.push_back(
                body + "group (" +
                std::to_string(record["exceptions"].size()) +
                " nested exceptions)");
        }
    }
    std::string text;
    for (std::size_t index = 0; index < lines.size(); ++index) {
        if (index != 0) {
            text += '\n';
        }
        text += lines[index];
    }
    return TransformResult::success(json(text));
}

// --- progress record transforms (16.2, OBS-026/028) --------------------
// Each progress.* built-in formats the bounded record emitted by
// ProgressBar::progress_record(); indeterminate records render the
// absent marker and a malformed record is a typed failure.

bool progress_fields(const json& value, const std::string& fn,
                     const json*& record, std::string& error) {
    if (!value.is_object()) {
        error = "transform.type: " + fn + " expects a progress record, " +
                "got " + json_type_name(value);
        return false;
    }
    std::string missing;
    const auto append_missing = [&missing](std::string_view key) {
        if (!missing.empty()) {
            missing += ", ";
        }
        missing.append(key.data(), key.size());
    };
    for (const char* key :
         {"value", "minimum", "maximum", "indeterminate", "elapsed_ms",
          "speed"}) {
        if (value.find(key) == value.end()) {
            append_missing(key);
        }
    }
    if (value.find("eta_ms") == value.end()) {
        append_missing("eta_ms");
    }
    if (!missing.empty()) {
        error = "transform.type: " + fn +
                " expects a progress record with " + missing;
        return false;
    }
    for (const char* key :
         {"value", "minimum", "maximum", "elapsed_ms", "speed"}) {
        const json& item = *value.find(key);
        if (!item.is_number() || !std::isfinite(as_double(item))) {
            error = "transform.type: " + fn + " expects a number at "
                    "progress record key '" + std::string(key) + "'";
            return false;
        }
    }
    if (!value.find("indeterminate")->is_boolean()) {
        error = "transform.type: " + fn + " expects a boolean at "
                "progress record key 'indeterminate'";
        return false;
    }
    const json& eta = *value.find("eta_ms");
    if (!eta.is_null() &&
        !(eta.is_number() && std::isfinite(as_double(eta)))) {
        error = "transform.type: " + fn + " expects a number or null at "
                "progress record key 'eta_ms'";
        return false;
    }
    record = &value;
    return true;
}

std::string progress_pad2(long long value) {
    std::string text = std::to_string(value);
    if (text.size() < 2) {
        text.insert(0, 2 - text.size(), '0');
    }
    return text;
}

std::string progress_duration(double milliseconds) {
    const double total_seconds =
        std::floor(std::max(0.0, milliseconds)) / 1000.0;
    constexpr long long kMaxDurationSeconds =
        std::numeric_limits<long long>::max();
    long long seconds =
        total_seconds >= static_cast<double>(kMaxDurationSeconds)
            ? kMaxDurationSeconds
            : static_cast<long long>(total_seconds);
    long long minutes = seconds / 60;
    seconds %= 60;
    long long hours = minutes / 60;
    minutes %= 60;
    const long long days = hours / 24;
    hours %= 24;
    if (days != 0) {
        return std::to_string(days) + ":" + progress_pad2(hours) + ":" +
               progress_pad2(minutes) + ":" + progress_pad2(seconds);
    }
    if (hours != 0) {
        return std::to_string(hours) + ":" + progress_pad2(minutes) + ":" +
               progress_pad2(seconds);
    }
    return std::to_string(minutes) + ":" + progress_pad2(seconds);
}

std::string progress_compact(double value) {
    std::ostringstream out;
    out << std::setprecision(12) << value;
    return out.str();
}

bool progress_bytes_parts(double value, std::string& text,
                         std::string& unit) {
    static const char* kProgressUnits[] = {"B", "KiB", "MiB", "GiB",
                                           "TiB"};
    double converted = value;
    std::size_t index = 0;
    while (converted >= 1024.0 && index + 1 < 5) {
        converted /= 1024.0;
        ++index;
    }
    if (!fixed(converted, index == 0 ? 0 : 1, text)) {
        return false;
    }
    unit = kProgressUnits[index];
    return true;
}

} // namespace

std::shared_ptr<TransformRegistry> TransformRegistry::with_builtins() {
    auto reg = std::make_shared<TransformRegistry>();
    auto& r = *reg;

    // --- numeric conversion / rounding / scaling / clamping ---
    r.add("to_number", [](const json& in, const json&) {
        if (in.is_number()) {
            return TransformResult::success(in);
        }
        if (in.is_boolean()) {
            return TransformResult::success(json(in.get<bool>() ? 1 : 0));
        }
        if (in.is_string()) {
            try {
                std::size_t used = 0;
                const double d = std::stod(in.get<std::string>(), &used);
                if (used != in.get<std::string>().size()) {
                    return TransformResult::failure(
                        "transform.type: to_number trailing characters in '" +
                        in.get<std::string>() + "'");
                }
                return TransformResult::success(json(d));
            } catch (...) {
                return TransformResult::failure(
                    "transform.type: to_number cannot parse '" +
                    in.get<std::string>() + "'");
            }
        }
        return TransformResult::failure("transform.type: to_number expects "
                                        "number/string/bool, got " +
                                        json_type_name(in));
    });
    r.add("round", [](const json& in, const json& args) {
        if (!in.is_number()) {
            return need_number(in, "round");
        }
        const int digits =
            std::clamp(arg_int(args, "digits", 0), -308, 308);
        const double scale = std::pow(10.0, static_cast<double>(digits));
        return TransformResult::success(
            json(std::round(as_double(in) * scale) / scale));
    });
    r.add("scale", [](const json& in, const json& args) {
        if (!in.is_number()) {
            return need_number(in, "scale");
        }
        bool has_factor = false, has_offset = false;
        const double factor = arg_number(args, "factor", has_factor);
        const double offset = arg_number(args, "offset", has_offset);
        return TransformResult::success(
            json(as_double(in) * (has_factor ? factor : 1.0) +
                 (has_offset ? offset : 0.0)));
    });
    r.add("clamp", [](const json& in, const json& args) {
        if (!in.is_number()) {
            return need_number(in, "clamp");
        }
        bool has_min = false, has_max = false;
        const double lo = arg_number(args, "min", has_min);
        const double hi = arg_number(args, "max", has_max);
        double v = as_double(in);
        if (has_min) {
            v = std::max(v, lo);
        }
        if (has_max) {
            v = std::min(v, hi);
        }
        return TransformResult::success(json(v));
    });

    // --- formatting / units / percentages ---
    r.add("format_fixed", [](const json& in, const json& args) {
        if (!in.is_number()) {
            return need_number(in, "format_fixed");
        }
        std::string output;
        if (!fixed(as_double(in), arg_int(args, "precision", 1), output)) {
            return TransformResult::failure(
                "transform.value: format_fixed produced a non-finite number");
        }
        return TransformResult::success(json(std::move(output)));
    });
    r.add("percent", [](const json& in, const json& args) {
        if (!in.is_number()) {
            return need_number(in, "percent");
        }
        bool has_total = false;
        const double total = arg_number(args, "total", has_total);
        const double pct =
            has_total ? (total != 0.0 ? as_double(in) / total * 100.0 : 0.0)
                      : as_double(in);
        std::string output;
        if (!fixed(pct, arg_int(args, "precision", 0), output)) {
            return TransformResult::failure(
                "transform.value: percent produced a non-finite number");
        }
        return TransformResult::success(json(output + "%"));
    });
    r.add("format_bytes", [](const json& in, const json&) {
        if (!in.is_number()) {
            return need_number(in, "format_bytes");
        }
        static const char* kUnits[] = {"B", "KiB", "MiB", "GiB", "TiB"};
        double v = as_double(in);
        std::size_t unit = 0;
        while (v >= 1024.0 && unit + 1 < 5) {
            v /= 1024.0;
            ++unit;
        }
        std::string output;
        if (!fixed(v, unit == 0 ? 0 : 1, output)) {
            return TransformResult::failure(
                "transform.value: format_bytes produced a non-finite number");
        }
        return TransformResult::success(json(output + " " + kUnits[unit]));
    });
    r.add("format_time", [](const json& in, const json& args) {
        // Timestamp formatting: input is epoch MILLISECONDS (display-only
        // wall time, Schema 7.1 wall_timestamp_ms); format is a strftime
        // pattern (default "%H:%M:%S"), rendered in UTC for determinism.
        if (!in.is_number()) {
            return need_number(in, "format_time");
        }
        const std::string fmt = arg_string(args, "format").empty()
                                    ? "%H:%M:%S"
                                    : arg_string(args, "format");
        if (fmt.size() > 128) {
            return TransformResult::failure(
                "transform.value: format_time pattern exceeds 128 characters");
        }
        const long double seconds =
            static_cast<long double>(as_double(in)) / 1000.0L;
        if (seconds < static_cast<long double>(
                          std::numeric_limits<std::time_t>::lowest()) ||
            seconds > static_cast<long double>(
                          std::numeric_limits<std::time_t>::max())) {
            return TransformResult::failure("transform.value: format_time "
                                            "cannot convert the timestamp");
        }
        const std::time_t t = static_cast<std::time_t>(seconds);
        std::tm tm{};
#ifdef _WIN32
        if (::gmtime_s(&tm, &t) != 0)
#else
        if (::gmtime_r(&t, &tm) == nullptr)
#endif
        {
            return TransformResult::failure("transform.value: format_time "
                                            "cannot convert the timestamp");
        }
        char buf[128];
        if (std::strftime(buf, sizeof(buf), fmt.c_str(), &tm) == 0) {
            return TransformResult::failure("transform.value: format_time "
                                            "pattern produced no output");
        }
        return TransformResult::success(json(std::string(buf)));
    });

    // --- progress record transforms (16.2, OBS-026/028) ---
    r.add("progress.count", [](const json& in, const json&) {
        const json* record = nullptr;
        std::string error;
        if (!progress_fields(in, "progress.count", record, error)) {
            return TransformResult::failure(error);
        }
        if (record->at("indeterminate").get<bool>()) {
            return TransformResult::success(json("--"));
        }
        return TransformResult::success(json(
            progress_compact(as_double(record->at("value"))) + " of " +
            progress_compact(as_double(record->at("maximum")))));
    });
    r.add("progress.ratio", [](const json& in, const json&) {
        const json* record = nullptr;
        std::string error;
        if (!progress_fields(in, "progress.ratio", record, error)) {
            return TransformResult::failure(error);
        }
        if (record->at("indeterminate").get<bool>() ||
            as_double(record->at("maximum")) <=
                as_double(record->at("minimum"))) {
            return TransformResult::success(json("--"));
        }
        const double ratio =
            (as_double(record->at("value")) -
             as_double(record->at("minimum"))) /
            (as_double(record->at("maximum")) -
             as_double(record->at("minimum")));
        std::string output;
        if (!fixed(ratio, 2, output)) {
            return TransformResult::failure(
                "transform.value: progress.ratio produced a non-finite "
                "number");
        }
        return TransformResult::success(json(output));
    });
    r.add("progress.elapsed", [](const json& in, const json&) {
        const json* record = nullptr;
        std::string error;
        if (!progress_fields(in, "progress.elapsed", record, error)) {
            return TransformResult::failure(error);
        }
        if (record->at("indeterminate").get<bool>()) {
            return TransformResult::success(json("--"));
        }
        return TransformResult::success(
            json(progress_duration(as_double(record->at("elapsed_ms")))));
    });
    r.add("progress.eta", [](const json& in, const json&) {
        const json* record = nullptr;
        std::string error;
        if (!progress_fields(in, "progress.eta", record, error)) {
            return TransformResult::failure(error);
        }
        const json& eta = record->at("eta_ms");
        if (record->at("indeterminate").get<bool>() || eta.is_null()) {
            return TransformResult::success(json("--"));
        }
        return TransformResult::success(json(progress_duration(as_double(eta))));
    });
    r.add("progress.speed", [](const json& in, const json&) {
        const json* record = nullptr;
        std::string error;
        if (!progress_fields(in, "progress.speed", record, error)) {
            return TransformResult::failure(error);
        }
        const double speed = as_double(record->at("speed"));
        if (record->at("indeterminate").get<bool>() || speed <= 0.0) {
            return TransformResult::success(json("--"));
        }
        std::string output;
        if (!fixed(speed * 1000.0, 1, output)) {
            return TransformResult::failure(
                "transform.value: progress.speed produced a non-finite "
                "number");
        }
        return TransformResult::success(json(output + "/s"));
    });
    r.add("progress.size", [](const json& in, const json&) {
        const json* record = nullptr;
        std::string error;
        if (!progress_fields(in, "progress.size", record, error)) {
            return TransformResult::failure(error);
        }
        if (record->at("indeterminate").get<bool>()) {
            return TransformResult::success(json("--"));
        }
        std::string value_text;
        std::string value_unit;
        if (!progress_bytes_parts(as_double(record->at("value")), value_text,
                                 value_unit)) {
            return TransformResult::failure(
                "transform.value: progress.size produced a non-finite "
                "number");
        }
        std::string total_text;
        std::string total_unit;
        if (!progress_bytes_parts(as_double(record->at("maximum")), total_text,
                                 total_unit)) {
            return TransformResult::failure(
                "transform.value: progress.size produced a non-finite "
                "number");
        }
        if (value_unit == total_unit) {
            return TransformResult::success(json(
                value_text + "/" + total_text + " " + value_unit));
        }
        return TransformResult::success(json(
            value_text + " " + value_unit + "/" + total_text + " " +
            total_unit));
    });

    // --- safe path selection / default-coalesce ---
    r.add("path", [](const json& in, const json& args) {
        const std::string p = arg_string(args, "path");
        if (utf8_scalar_count(p) > kMaxTransformPath) {
            return TransformResult::failure(
                "transform.path: model path exceeds 512 characters");
        }
        try {
            const auto path = split_path(p);
            if (path.size() > kMaxTransformPathSegments) {
                return TransformResult::failure(
                    "transform.path: model path exceeds the segment ceiling "
                    "(128)");
            }
            const json* hit = json_path_get(in, path);
            if (hit == nullptr) {
                return TransformResult::success(json()); // missing → null
            }
            return TransformResult::success(*hit);
        } catch (const ModelError& e) {
            return TransformResult::failure(std::string("transform.path: ") +
                                            e.what());
        }
    });
    r.add("coalesce", [](const json& in, const json& args) {
        if (!in.is_null()) {
            return TransformResult::success(in);
        }
        const auto it = args.find("default");
        return TransformResult::success(it != args.end() ? *it : json());
    });

    // --- render transforms (16.4; OBS-031/032) ----------------------
    // Deterministic, monochrome, type-tagged renderers over JSON-shaped
    // data; both registries carry identical names and bytes (invariant 10).
    r.add("pretty", [](const json& in, const json&) {
        std::vector<std::string> lines;
        std::unordered_set<const json*> active;
        pretty_render(in, 0, "", lines, active);
        std::string text;
        for (std::size_t index = 0; index < lines.size(); ++index) {
            if (index != 0) {
                text += '\n';
            }
            text += lines[index];
        }
        return TransformResult::success(json(text));
    });
    r.add("traceback", [](const json& in, const json&) {
        return traceback_result(in);
    });

    // --- list map/filter over registered predicates (§7.6.3) ---
    // map/filter compose only other REGISTERED names — never ad-hoc code.
    // They resolve through a weak self-reference, so predicates added after
    // with_builtins() are visible too.
    std::weak_ptr<TransformRegistry> self(reg);
    r.add("map", [self](const json& in, const json& args) {
        if (!in.is_array()) {
            return TransformResult::failure(
                "transform.type: map expects an array input");
        }
        const std::string name = arg_string(args, "transform");
        const auto locked = self.lock();
        if (locked == nullptr || name.empty() || !locked->contains(name)) {
            return TransformResult::failure(
                "transform.config: map expects args.transform naming a "
                "registered transform");
        }
        json out = json::array();
        for (const json& element : in) {
            TransformResult res = locked->apply(name, element);
            if (!res.ok) {
                return res;
            }
            out.push_back(std::move(res.value));
        }
        return TransformResult::success(out);
    });
    r.add("filter", [self](const json& in, const json& args) {
        if (!in.is_array()) {
            return TransformResult::failure(
                "transform.type: filter expects an array input");
        }
        const std::string name = arg_string(args, "predicate");
        const auto locked = self.lock();
        if (locked == nullptr || name.empty() || !locked->contains(name)) {
            return TransformResult::failure(
                "transform.config: filter expects args.predicate naming a "
                "registered transform");
        }
        json out = json::array();
        for (const json& element : in) {
            TransformResult res = locked->apply(name, element);
            if (!res.ok) {
                return res;
            }
            // Truthiness mirrors the grammar: null/false drop, rest keep.
            const bool keep = res.value.is_boolean()
                                  ? res.value.get<bool>()
                                  : !res.value.is_null();
            if (keep) {
                out.push_back(element);
            }
        }
        return TransformResult::success(out);
    });
    r.add("project", [](const json& in, const json& args) {
        // Table row projection: keep only the declared columns.
        const auto it = args.find("columns");
        if (it == args.end() || !it->is_array()) {
            return TransformResult::failure(
                "transform.config: project expects args.columns (array)");
        }
        auto project_one = [&it](const json& row) {
            json out = json::object();
            if (row.is_object()) {
                for (const json& col : *it) {
                    if (col.is_string() && row.contains(col.get<std::string>())) {
                        out[col.get<std::string>()] = row[col.get<std::string>()];
                    }
                }
            }
            return out;
        };
        if (in.is_array()) {
            json out = json::array();
            for (const json& row : in) {
                out.push_back(project_one(row));
            }
            return TransformResult::success(out);
        }
        if (in.is_object()) {
            return TransformResult::success(project_one(in));
        }
        return TransformResult::failure(
            "transform.type: project expects an object or array of objects");
    });

    // --- boolean composition ---
    // Truthiness mirrors the grammar's and/or/not: null is falsy, booleans
    // keep their value, everything else is truthy.
    r.add("not", [](const json& in, const json&) {
        const bool truthy =
            in.is_boolean() ? in.get<bool>() : !in.is_null();
        return TransformResult::success(json(!truthy));
    });

    return reg;
}

// --- the restricted value-transform grammar (§7.6.3 source 2) ---

const std::vector<std::string>& transform_function_whitelist() {
    static const std::vector<std::string> kWhitelist = {
        "len", "abs", "min", "max", "round", "startswith", "match",
    };
    return kWhitelist;
}

namespace {

struct Token {
    enum class Kind : std::uint8_t {
        End,
        Number,
        String,
        Ident,
        LParen,
        RParen,
        Comma,
        Dot,
        LBracket,
        RBracket,
        Eq,
        Ne,
        Lt,
        Le,
        Gt,
        Ge,
    };
    Kind kind = Kind::End;
    std::string text;           // Ident text / raw number / unescaped string
    nlohmann::json number = 0;  // Number, retaining exact integer storage
    bool integer = false;  // Number: integral literal
    std::size_t pos = 0;   // byte offset
};

struct Lexer {
    std::string_view src;
    std::size_t pos = 0;
    TransformCompileError error;

    bool fail(std::string message, std::size_t at) {
        error.message = std::move(message);
        error.position = at;
        return false;
    }

    static bool ident_start(char c) {
        return std::isalpha(static_cast<unsigned char>(c)) || c == '_';
    }
    static bool ident_char(char c) {
        return std::isalnum(static_cast<unsigned char>(c)) || c == '_';
    }

    bool next(Token& out) {
        while (pos < src.size() &&
               std::isspace(static_cast<unsigned char>(src[pos]))) {
            ++pos;
        }
        out.pos = pos;
        if (pos >= src.size()) {
            out.kind = Token::Kind::End;
            return true;
        }
        const char c = src[pos];
        // Numbers (a leading '-' belongs to the literal only when directly
        // followed by a digit: there is no unary-minus operator, §7.6.3).
        if (std::isdigit(static_cast<unsigned char>(c)) ||
            (c == '-' && pos + 1 < src.size() &&
             std::isdigit(static_cast<unsigned char>(src[pos + 1])))) {
            const std::size_t start = pos;
            if (src[pos] == '-') {
                ++pos;
            }
            while (pos < src.size() &&
                   std::isdigit(static_cast<unsigned char>(src[pos]))) {
                ++pos;
            }
            out.integer = true;
            if (pos < src.size() && src[pos] == '.') {
                out.integer = false;
                ++pos;
                const std::size_t fraction_start = pos;
                while (pos < src.size() &&
                       std::isdigit(static_cast<unsigned char>(src[pos]))) {
                    ++pos;
                }
                if (pos == fraction_start) {
                    return fail("transform grammar: malformed number '" +
                                    std::string(src.substr(start, pos - start)) +
                                    "'",
                                start);
                }
            }
            if (pos < src.size() && (src[pos] == 'e' || src[pos] == 'E')) {
                out.integer = false;
                ++pos;
                if (pos < src.size() && (src[pos] == '+' || src[pos] == '-')) {
                    ++pos;
                }
                const std::size_t exponent_start = pos;
                while (pos < src.size() &&
                       std::isdigit(static_cast<unsigned char>(src[pos]))) {
                    ++pos;
                }
                if (pos == exponent_start) {
                    return fail("transform grammar: malformed number '" +
                                    std::string(src.substr(start, pos - start)) +
                                    "'",
                                start);
                }
            }
            out.kind = Token::Kind::Number;
            out.text = std::string(src.substr(start, pos - start));
            const char* first = out.text.data();
            const char* last = first + out.text.size();
            if (out.integer) {
                if (out.text.front() == '-') {
                    std::int64_t number = 0;
                    const auto parsed = std::from_chars(first, last, number);
                    if (parsed.ec == std::errc::result_out_of_range) {
                        return fail("transform grammar: integer literal is "
                                    "outside the int64/uint64 domain",
                                    start);
                    }
                    if (parsed.ec != std::errc{} || parsed.ptr != last) {
                        return fail("transform grammar: malformed number '" +
                                        out.text + "'",
                                    start);
                    }
                    out.number = number;
                } else {
                    std::uint64_t number = 0;
                    const auto parsed = std::from_chars(first, last, number);
                    if (parsed.ec == std::errc::result_out_of_range) {
                        return fail("transform grammar: integer literal is "
                                    "outside the int64/uint64 domain",
                                    start);
                    }
                    if (parsed.ec != std::errc{} || parsed.ptr != last) {
                        return fail("transform grammar: malformed number '" +
                                        out.text + "'",
                                    start);
                    }
                    if (number <= static_cast<std::uint64_t>(
                                      std::numeric_limits<std::int64_t>::max())) {
                        out.number = static_cast<std::int64_t>(number);
                    } else {
                        out.number = number;
                    }
                }
            } else {
                double number = 0.0;
                const auto parsed = std::from_chars(
                    first, last, number, std::chars_format::general);
                if (parsed.ec == std::errc::result_out_of_range) {
                    return fail("transform grammar: number '" + out.text +
                                    "' is out of range",
                                start);
                }
                if (parsed.ec != std::errc{} || parsed.ptr != last ||
                    !std::isfinite(number)) {
                    return fail("transform grammar: malformed number '" +
                                    out.text + "'",
                                start);
                }
                out.number = number;
            }
            return true;
        }
        if (c == '\'' || c == '"') {
            const char quote = c;
            const std::size_t start = pos++;
            std::string text;
            while (pos < src.size() && src[pos] != quote) {
                if (src[pos] == '\\' && pos + 1 < src.size()) {
                    const char esc = src[pos + 1];
                    switch (esc) {
                    case 'n': text += '\n'; break;
                    case 't': text += '\t'; break;
                    case '\\': text += '\\'; break;
                    case '\'': text += '\''; break;
                    case '"': text += '"'; break;
                    default:
                        return fail(std::string("transform grammar: unknown "
                                                "escape '\\") +
                                        esc + "'",
                                    pos);
                    }
                    pos += 2;
                } else {
                    text += src[pos++];
                }
            }
            if (pos >= src.size()) {
                return fail("transform grammar: unterminated string", start);
            }
            ++pos; // closing quote
            out.kind = Token::Kind::String;
            out.text = std::move(text);
            return true;
        }
        if (ident_start(c)) {
            const std::size_t start = pos;
            while (pos < src.size() && ident_char(src[pos])) {
                ++pos;
            }
            out.kind = Token::Kind::Ident;
            out.text = std::string(src.substr(start, pos - start));
            return true;
        }
        ++pos;
        switch (c) {
        case '(': out.kind = Token::Kind::LParen; return true;
        case ')': out.kind = Token::Kind::RParen; return true;
        case ',': out.kind = Token::Kind::Comma; return true;
        case '.': out.kind = Token::Kind::Dot; return true;
        case '[': out.kind = Token::Kind::LBracket; return true;
        case ']': out.kind = Token::Kind::RBracket; return true;
        case '=':
            if (pos < src.size() && src[pos] == '=') {
                ++pos;
                out.kind = Token::Kind::Eq;
                return true;
            }
            return fail("transform grammar: '=' is not an operator (did you "
                        "mean '==')",
                        pos - 1);
        case '!':
            if (pos < src.size() && src[pos] == '=') {
                ++pos;
                out.kind = Token::Kind::Ne;
                return true;
            }
            return fail("transform grammar: '!' is not an operator (use "
                        "'not')",
                        pos - 1);
        case '<':
            if (pos < src.size() && src[pos] == '=') {
                ++pos;
                out.kind = Token::Kind::Le;
            } else {
                out.kind = Token::Kind::Lt;
            }
            return true;
        case '>':
            if (pos < src.size() && src[pos] == '=') {
                ++pos;
                out.kind = Token::Kind::Ge;
            } else {
                out.kind = Token::Kind::Gt;
            }
            return true;
        default:
            return fail(std::string("transform grammar: unexpected "
                                    "character '") +
                            c + "'",
                        pos - 1);
        }
    }
};

} // namespace

struct TransformParser {
    Lexer lexer;
    TransformGrammarLimits limits;
    Token cur;
    std::size_t nodes = 0;

    bool fail(std::string message, std::size_t at) {
        return lexer.fail(std::move(message), at);
    }

    bool advance() { return lexer.next(cur); }

    TransformExpression::NodePtr make_node(TransformExpression::Node::Kind k,
                                           bool& ok) {
        ++nodes;
        if (nodes > limits.max_nodes) {
            // Parse-time node ceiling (AVUI-DAT-036).
            fail("transform grammar: expression exceeds the node ceiling (" +
                     std::to_string(limits.max_nodes) + ")",
                 cur.pos);
            ok = false;
            return nullptr;
        }
        auto node = std::make_unique<TransformExpression::Node>();
        node->kind = k;
        ok = true;
        return node;
    }

    // expr := or_expr
    bool parse(TransformExpression& out) {
        if (!advance()) {
            return false;
        }
        bool ok = false;
        auto root = parse_or(ok);
        if (!ok) {
            return false;
        }
        if (cur.kind != Token::Kind::End) {
            return fail("transform grammar: trailing input after the "
                        "expression",
                        cur.pos);
        }
        out.root_ = std::move(root);
        out.node_count_ = nodes;
        return true;
    }

    TransformExpression::NodePtr parse_or(bool& ok) {
        auto lhs = parse_and(ok);
        if (!ok) {
            return nullptr;
        }
        while (cur.kind == Token::Kind::Ident && cur.text == "or") {
            if (!advance()) {
                ok = false;
                return nullptr;
            }
            auto node = make_node(TransformExpression::Node::Kind::Logical, ok);
            if (!ok) {
                return nullptr;
            }
            node->op = "or";
            node->lhs = std::move(lhs);
            node->rhs = parse_and(ok);
            if (!ok) {
                return nullptr;
            }
            lhs = std::move(node);
        }
        return lhs;
    }

    TransformExpression::NodePtr parse_and(bool& ok) {
        auto lhs = parse_not(ok);
        if (!ok) {
            return nullptr;
        }
        while (cur.kind == Token::Kind::Ident && cur.text == "and") {
            if (!advance()) {
                ok = false;
                return nullptr;
            }
            auto node = make_node(TransformExpression::Node::Kind::Logical, ok);
            if (!ok) {
                return nullptr;
            }
            node->op = "and";
            node->lhs = std::move(lhs);
            node->rhs = parse_not(ok);
            if (!ok) {
                return nullptr;
            }
            lhs = std::move(node);
        }
        return lhs;
    }

    TransformExpression::NodePtr parse_not(bool& ok) {
        if (cur.kind == Token::Kind::Ident && cur.text == "not") {
            const std::size_t at = cur.pos;
            if (!advance()) {
                ok = false;
                return nullptr;
            }
            auto node = make_node(TransformExpression::Node::Kind::Not, ok);
            if (!ok) {
                return nullptr;
            }
            node->lhs = parse_not(ok);
            if (!ok) {
                return nullptr;
            }
            (void)at;
            return node;
        }
        return parse_compare(ok);
    }

    TransformExpression::NodePtr parse_compare(bool& ok) {
        auto lhs = parse_primary(ok);
        if (!ok) {
            return nullptr;
        }
        // Non-associative comparisons: at most one operator per level.
        std::string op;
        switch (cur.kind) {
        case Token::Kind::Eq: op = "=="; break;
        case Token::Kind::Ne: op = "!="; break;
        case Token::Kind::Lt: op = "<"; break;
        case Token::Kind::Le: op = "<="; break;
        case Token::Kind::Gt: op = ">"; break;
        case Token::Kind::Ge: op = ">="; break;
        default: return lhs;
        }
        if (!advance()) {
            ok = false;
            return nullptr;
        }
        auto node = make_node(TransformExpression::Node::Kind::Compare, ok);
        if (!ok) {
            return nullptr;
        }
        node->op = std::move(op);
        node->lhs = std::move(lhs);
        node->rhs = parse_primary(ok);
        if (!ok) {
            return nullptr;
        }
        return node;
    }

    TransformExpression::NodePtr parse_primary(bool& ok) {
        switch (cur.kind) {
        case Token::Kind::Number: {
            auto node = make_node(TransformExpression::Node::Kind::Literal, ok);
            if (!ok) {
                return nullptr;
            }
            node->value = cur.number;
            ok = advance();
            return ok ? std::move(node) : nullptr;
        }
        case Token::Kind::String: {
            auto node = make_node(TransformExpression::Node::Kind::Literal, ok);
            if (!ok) {
                return nullptr;
            }
            node->value = std::move(cur.text);
            ok = advance();
            return ok ? std::move(node) : nullptr;
        }
        case Token::Kind::LParen: {
            if (!advance()) {
                ok = false;
                return nullptr;
            }
            auto inner = parse_or(ok);
            if (!ok) {
                return nullptr;
            }
            if (cur.kind != Token::Kind::RParen) {
                fail("transform grammar: expected ')'", cur.pos);
                ok = false;
                return nullptr;
            }
            ok = advance();
            return ok ? std::move(inner) : nullptr;
        }
        case Token::Kind::Ident:
            return parse_ident(ok);
        default:
            fail("transform grammar: expected a value, path, or function "
                 "call",
                 cur.pos);
            ok = false;
            return nullptr;
        }
    }

    TransformExpression::NodePtr parse_ident(bool& ok) {
        const std::string name = cur.text;
        const std::size_t at = cur.pos;
        // Dunder names are forbidden everywhere (AVUI-DAT-035).
        if (name.size() >= 2 && name[0] == '_' && name[1] == '_') {
            fail("transform grammar: dunder name '" + name + "' is forbidden",
                 at);
            ok = false;
            return nullptr;
        }
        if (name == "true" || name == "false") {
            auto node = make_node(TransformExpression::Node::Kind::Literal, ok);
            if (!ok) {
                return nullptr;
            }
            node->value = name == "true";
            ok = advance();
            return ok ? std::move(node) : nullptr;
        }
        if (name == "null") {
            auto node = make_node(TransformExpression::Node::Kind::Literal, ok);
            if (!ok) {
                return nullptr;
            }
            node->value = nullptr;
            ok = advance();
            return ok ? std::move(node) : nullptr;
        }
        if (name == "value") {
            // Path reference into the bound value: value[.field | [index]]*
            auto node = make_node(TransformExpression::Node::Kind::Path, ok);
            if (!ok) {
                return nullptr;
            }
            if (!advance()) {
                ok = false;
                return nullptr;
            }
            while (true) {
                if (cur.kind == Token::Kind::Dot) {
                    if (!advance()) {
                        ok = false;
                        return nullptr;
                    }
                    if (cur.kind != Token::Kind::Ident) {
                        fail("transform grammar: expected a field name after "
                             "'.'",
                             cur.pos);
                        ok = false;
                        return nullptr;
                    }
                    if (cur.text.size() >= 2 && cur.text[0] == '_' &&
                        cur.text[1] == '_') {
                        fail("transform grammar: dunder path segment '" +
                                 cur.text + "' is forbidden",
                             cur.pos);
                        ok = false;
                        return nullptr;
                    }
                    TransformExpression::PathStep step;
                    step.field = std::move(cur.text);
                    node->path.push_back(std::move(step));
                    if (!advance()) {
                        ok = false;
                        return nullptr;
                    }
                    continue;
                }
                if (cur.kind == Token::Kind::LBracket) {
                    if (!advance()) {
                        ok = false;
                        return nullptr;
                    }
                    if (cur.kind != Token::Kind::Number || !cur.integer ||
                        (!cur.number.is_number_unsigned() &&
                         cur.number.get<std::int64_t>() < 0)) {
                        fail("transform grammar: expected a non-negative "
                             "integer index",
                             cur.pos);
                        ok = false;
                        return nullptr;
                    }
                    TransformExpression::PathStep step;
                    const std::uint64_t index = cur.number.is_number_unsigned()
                                                    ? cur.number.get<std::uint64_t>()
                                                    : static_cast<std::uint64_t>(
                                                          cur.number.get<std::int64_t>());
                    if (index > std::numeric_limits<std::size_t>::max()) {
                        fail("transform grammar: array index exceeds the "
                             "platform size bound",
                             cur.pos);
                        ok = false;
                        return nullptr;
                    }
                    step.index = static_cast<std::size_t>(index);
                    if (!advance()) {
                        ok = false;
                        return nullptr;
                    }
                    if (cur.kind != Token::Kind::RBracket) {
                        fail("transform grammar: expected ']'", cur.pos);
                        ok = false;
                        return nullptr;
                    }
                    node->path.push_back(std::move(step));
                    if (!advance()) {
                        ok = false;
                        return nullptr;
                    }
                    continue;
                }
                break;
            }
            return node;
        }
        // Function call: the only other legal use of an identifier, and only
        // from the closed whitelist (AVUI-DAT-035: no name lookups outside
        // the whitelist).
        const auto& whitelist = transform_function_whitelist();
        if (std::find(whitelist.begin(), whitelist.end(), name) ==
            whitelist.end()) {
            fail("transform grammar: unknown name '" + name +
                     "' (only 'value', literals, and the whitelisted "
                     "functions are available)",
                 at);
            ok = false;
            return nullptr;
        }
        if (!advance()) {
            ok = false;
            return nullptr;
        }
        if (cur.kind != Token::Kind::LParen) {
            fail("transform grammar: whitelisted function '" + name +
                     "' must be called",
                 cur.pos);
            ok = false;
            return nullptr;
        }
        auto node = make_node(TransformExpression::Node::Kind::Call, ok);
        if (!ok) {
            return nullptr;
        }
        node->function = name;
        if (!advance()) {
            ok = false;
            return nullptr;
        }
        if (cur.kind != Token::Kind::RParen) {
            while (true) {
                auto arg = parse_or(ok);
                if (!ok) {
                    return nullptr;
                }
                node->args.push_back(std::move(arg));
                if (cur.kind == Token::Kind::Comma) {
                    if (!advance()) {
                        ok = false;
                        return nullptr;
                    }
                    continue;
                }
                break;
            }
        }
        if (cur.kind != Token::Kind::RParen) {
            fail("transform grammar: expected ')' after the arguments of '" +
                     name + "'",
                 cur.pos);
            ok = false;
            return nullptr;
        }
        ok = advance();
        return ok ? std::move(node) : nullptr;
    }
};

bool compile_transform(std::string_view source, TransformExpression& out,
                       TransformCompileError& error,
                       const TransformGrammarLimits& limits) {
    if (!text::is_valid_utf8(source)) {
        error.message = "transform grammar: source is not valid UTF-8";
        error.position = 0;
        return false;
    }
    if (source.empty()) {
        error.message = "transform grammar: empty expression";
        return false;
    }
    if (utf8_scalar_count(source) > limits.max_source_chars) {
        error.message = "transform grammar: expression exceeds the source "
                        "length bound (" +
                        std::to_string(limits.max_source_chars) + ")";
        return false;
    }
    TransformParser parser;
    parser.lexer.src = source;
    parser.limits = limits;
    if (!parser.parse(out)) {
        error = parser.lexer.error;
        if (error.message.empty()) {
            error.message = "transform grammar: parse failed";
        }
        return false;
    }
    return true;
}

// --- evaluation ---

namespace {

struct Evaluator {
    TransformGrammarLimits limits;
    std::uint64_t steps = 0;
    std::string error;

    bool budget() {
        ++steps;
        if (steps > limits.max_eval_steps) {
            error = "transform.budget: evaluation step budget (" +
                    std::to_string(limits.max_eval_steps) + ") exhausted";
            return false;
        }
        return true;
    }

    static bool truthy(const nlohmann::json& v) {
        if (v.is_boolean()) {
            return v.get<bool>();
        }
        return !v.is_null(); // null is falsy; everything else truthy
    }

    // Total comparison: numbers numerically, strings lexicographically,
    // bools/null by equality; ordering of mismatched or unordered types is
    // an error value (never a crash, AVUI-DAT-035).
    bool compare(const std::string& op, const nlohmann::json& a,
                 const nlohmann::json& b, nlohmann::json& out) {
        const bool ordered = op == "<" || op == "<=" || op == ">" || op == ">=";
        int cmp = 0; // -1, 0, +1
        if (a.is_number() && b.is_number()) {
            if (!a.is_number_float() && !b.is_number_float()) {
                if (a.is_number_unsigned() && b.is_number_unsigned()) {
                    const std::uint64_t left = a.get<std::uint64_t>();
                    const std::uint64_t right = b.get<std::uint64_t>();
                    cmp = left < right ? -1 : (left > right ? 1 : 0);
                } else if (!a.is_number_unsigned() &&
                           !b.is_number_unsigned()) {
                    const std::int64_t left = a.get<std::int64_t>();
                    const std::int64_t right = b.get<std::int64_t>();
                    cmp = left < right ? -1 : (left > right ? 1 : 0);
                } else if (a.is_number_unsigned()) {
                    const std::int64_t right = b.get<std::int64_t>();
                    if (right < 0) {
                        cmp = 1;
                    } else {
                        const std::uint64_t left = a.get<std::uint64_t>();
                        const std::uint64_t converted =
                            static_cast<std::uint64_t>(right);
                        cmp = left < converted ? -1
                                               : (left > converted ? 1 : 0);
                    }
                } else {
                    const std::int64_t left = a.get<std::int64_t>();
                    if (left < 0) {
                        cmp = -1;
                    } else {
                        const std::uint64_t converted =
                            static_cast<std::uint64_t>(left);
                        const std::uint64_t right = b.get<std::uint64_t>();
                        cmp = converted < right ? -1
                                                : (converted > right ? 1 : 0);
                    }
                }
            } else {
                const double da = as_double(a), db = as_double(b);
                cmp = da < db ? -1 : (da > db ? 1 : 0);
            }
        } else if (a.is_string() && b.is_string()) {
            const auto& sa = a.get_ref<const std::string&>();
            const auto& sb = b.get_ref<const std::string&>();
            cmp = sa < sb ? -1 : (sa > sb ? 1 : 0);
        } else if (a.is_boolean() && b.is_boolean()) {
            if (ordered) {
                error = "transform.type: cannot order booleans with '" + op +
                        "'";
                return false;
            }
            cmp = a.get<bool>() == b.get<bool>() ? 0 : 1;
        } else if (a.is_null() || b.is_null()) {
            if (ordered) {
                error = "transform.type: cannot order null with '" + op + "'";
                return false;
            }
            cmp = a.is_null() == b.is_null() ? 0 : 1;
        } else {
            if (ordered) {
                error = "transform.type: cannot order " +
                        json_type_name(a) + " with '" + op + "'";
                return false;
            }
            out = (op == "==") ? nlohmann::json(a == b)
                               : nlohmann::json(a != b);
            return true;
        }
        bool result = false;
        if (op == "==") {
            result = cmp == 0;
        } else if (op == "!=") {
            result = cmp != 0;
        } else if (op == "<") {
            result = cmp < 0;
        } else if (op == "<=") {
            result = cmp <= 0;
        } else if (op == ">") {
            result = cmp > 0;
        } else {
            result = cmp >= 0;
        }
        out = result;
        return true;
    }

    bool eval_node(const TransformExpression::Node& node,
                   const nlohmann::json& input, nlohmann::json& out) {
        if (!budget()) {
            return false;
        }
        using Kind = TransformExpression::Node::Kind;
        switch (node.kind) {
        case Kind::Literal:
            out = node.value;
            return true;
        case Kind::Path: {
            const nlohmann::json* cur = &input;
            for (const auto& step : node.path) {
                if (step.index.has_value()) {
                    if (!cur->is_array() || *step.index >= cur->size()) {
                        out = nullptr; // missing path → null (on_null policy)
                        return true;
                    }
                    cur = &(*cur)[*step.index];
                } else {
                    if (!cur->is_object() || !cur->contains(step.field)) {
                        out = nullptr;
                        return true;
                    }
                    cur = &(*cur)[step.field];
                }
            }
            out = *cur;
            return true;
        }
        case Kind::Compare: {
            nlohmann::json a, b;
            if (!eval_node(*node.lhs, input, a) ||
                !eval_node(*node.rhs, input, b)) {
                return false;
            }
            return compare(node.op, a, b, out);
        }
        case Kind::Logical: {
            nlohmann::json a;
            if (!eval_node(*node.lhs, input, a)) {
                return false;
            }
            if (node.op == "and") {
                if (!truthy(a)) {
                    out = false; // short-circuit
                    return true;
                }
                nlohmann::json b;
                if (!eval_node(*node.rhs, input, b)) {
                    return false;
                }
                out = truthy(b);
                return true;
            }
            if (truthy(a)) {
                out = true;
                return true;
            }
            nlohmann::json b;
            if (!eval_node(*node.rhs, input, b)) {
                return false;
            }
            out = truthy(b);
            return true;
        }
        case Kind::Not: {
            nlohmann::json a;
            if (!eval_node(*node.lhs, input, a)) {
                return false;
            }
            out = !truthy(a);
            return true;
        }
        case Kind::Call:
            return eval_call(node, input, out);
        }
        error = "transform.internal: unknown node kind";
        return false;
    }

    bool eval_args(const TransformExpression::Node& node,
                   const nlohmann::json& input,
                   std::vector<nlohmann::json>& values) {
        values.reserve(node.args.size());
        for (const auto& arg : node.args) {
            nlohmann::json v;
            if (!eval_node(*arg, input, v)) {
                return false;
            }
            values.push_back(std::move(v));
        }
        return true;
    }

    bool arity(const TransformExpression::Node& node, std::size_t min,
               std::size_t max) {
        if (node.args.size() < min || node.args.size() > max) {
            error = "transform.arity: " + node.function + " expects " +
                    std::to_string(min) +
                    (min == max ? "" : ".." + std::to_string(max)) +
                    " argument(s), got " + std::to_string(node.args.size());
            return false;
        }
        return true;
    }

    bool eval_call(const TransformExpression::Node& node,
                   const nlohmann::json& input, nlohmann::json& out) {
        std::vector<nlohmann::json> args;
        if (!eval_args(node, input, args)) {
            return false;
        }
        const std::string& fn = node.function;
        if (fn == "len") {
            if (!arity(node, 1, 1)) {
                return false;
            }
            const nlohmann::json& v = args[0];
            if (v.is_string()) {
                // Length in Unicode code points (not bytes).
                std::size_t count = 0;
                for (const unsigned char c : v.get_ref<const std::string&>()) {
                    if ((c & 0xC0) != 0x80) {
                        ++count;
                    }
                }
                out = static_cast<std::int64_t>(count);
                return true;
            }
            if (v.is_array() || v.is_object()) {
                out = static_cast<std::int64_t>(v.size());
                return true;
            }
            error = "transform.type: len expects a string, array, or object";
            return false;
        }
        if (fn == "abs") {
            if (!arity(node, 1, 1)) {
                return false;
            }
            if (!args[0].is_number()) {
                error = "transform.type: abs expects a number";
                return false;
            }
            out = std::fabs(as_double(args[0]));
            return true;
        }
        if (fn == "min" || fn == "max") {
            if (!arity(node, 1, node.args.size())) {
                return false;
            }
            double best = 0.0;
            for (std::size_t i = 0; i < args.size(); ++i) {
                if (!args[i].is_number()) {
                    error = "transform.type: " + fn + " expects numbers";
                    return false;
                }
                const double v = as_double(args[i]);
                if (i == 0) {
                    best = v;
                } else {
                    best = fn == "min" ? std::min(best, v) : std::max(best, v);
                }
            }
            out = best;
            return true;
        }
        if (fn == "round") {
            if (!arity(node, 1, 2)) {
                return false;
            }
            if (!args[0].is_number()) {
                error = "transform.type: round expects a number";
                return false;
            }
            double digits = 0.0;
            if (args.size() == 2) {
                if (!args[1].is_number()) {
                    error = "transform.type: round digits must be a number";
                    return false;
                }
                digits = as_double(args[1]);
            }
            const double scale = std::pow(10.0, digits);
            out = std::round(as_double(args[0]) * scale) / scale;
            return true;
        }
        if (fn == "startswith") {
            if (!arity(node, 2, 2)) {
                return false;
            }
            if (!args[0].is_string() || !args[1].is_string()) {
                error = "transform.type: startswith expects two strings";
                return false;
            }
            const auto& s = args[0].get_ref<const std::string&>();
            const auto& prefix = args[1].get_ref<const std::string&>();
            out = s.size() >= prefix.size() &&
                  s.compare(0, prefix.size(), prefix) == 0;
            return true;
        }
        if (fn == "match") {
            if (!arity(node, 2, 2)) {
                return false;
            }
            if (!args[0].is_string() || !args[1].is_string()) {
                error = "transform.type: match expects subject and pattern "
                        "strings";
                return false;
            }
            // Budget-bounded regex (AVUI-DAT-022/036): an over-budget or
            // uncompilable pattern is an error value, never a hang.
            BudgetRegex re;
            BudgetRegex::CompileError cerr;
            if (!BudgetRegex::compile(args[1].get<std::string>(), re, cerr)) {
                error = "transform.match: pattern does not compile: " +
                        cerr.message;
                return false;
            }
            const BudgetRegex::MatchResult m =
                re.search(args[0].get<std::string>(), limits.match_regex_budget);
            if (m.budget_exceeded) {
                error = "transform.budget: match pattern too slow";
                return false;
            }
            out = m.matched;
            return true;
        }
        error = "transform.internal: unimplemented whitelisted function '" +
                fn + "'";
        return false;
    }
};

} // namespace

TransformResult TransformExpression::eval(const nlohmann::json& input) const {
    return eval(input, TransformGrammarLimits{});
}

TransformResult
TransformExpression::eval(const nlohmann::json& input,
                          const TransformGrammarLimits& limits) const {
    if (root_ == nullptr) {
        return TransformResult::failure("transform.internal: empty expression");
    }
    try {
        std::string validation_error;
        if (!exact_transform_json(input, validation_error)) {
            return TransformResult::failure("transform.value: " +
                                            validation_error);
        }
        Evaluator ev;
        ev.limits = limits;
        nlohmann::json out;
        if (!ev.eval_node(*root_, input, out)) {
            return TransformResult::failure(std::move(ev.error));
        }
        if (!exact_transform_json(out, validation_error)) {
            return TransformResult::failure("transform.value: " +
                                            validation_error);
        }
        return TransformResult::success(std::move(out));
    } catch (const std::exception& error) {
        return TransformResult::failure(
            std::string("transform.internal: expression evaluation raised: ") +
            error.what());
    } catch (...) {
        return TransformResult::failure(
            "transform.internal: expression evaluation raised an unknown "
            "exception");
    }
}

TransformResult eval_transform(std::string_view source,
                               const nlohmann::json& input,
                               const TransformGrammarLimits& limits) {
    TransformExpression expr;
    TransformCompileError error;
    if (!compile_transform(source, expr, error, limits)) {
        return TransformResult::failure(error.message);
    }
    return expr.eval(input, limits);
}

} // namespace avui::data
