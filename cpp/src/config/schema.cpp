// Generated JSON-Schema structural validator (Table 8.8 stage 5).
#include <avui/config/schema.hpp>

#include <algorithm>
#include <limits>
#include <regex>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/config/config_artifacts.generated.hpp>
#include <avui/text/utf8.hpp>

namespace avui::config {
namespace {

constexpr std::string_view kTypeCode = "AVC-STRUCTURE-TYPE";
constexpr std::string_view kRequiredCode = "AVC-STRUCTURE-REQUIRED";
constexpr std::string_view kEnumCode = "AVC-STRUCTURE-ENUM";
constexpr std::string_view kPatternCode = "AVC-STRUCTURE-PATTERN";
constexpr std::string_view kRangeCode = "AVC-STRUCTURE-RANGE";
constexpr std::string_view kUnknownCode = "AVC-STRUCTURE-UNKNOWN";
constexpr std::string_view kUniqueCode = "AVC-STRUCTURE-UNIQUE";
constexpr std::string_view kSchemaCode = "AVC-STRUCTURE-SCHEMA";
constexpr std::string_view kDiagnosticLimitCode = "AVC-DIAGNOSTIC-LIMIT";

std::string pointer_escape(std::string_view key) {
    std::string out;
    out.reserve(key.size());
    for (const char value : key) {
        if (value == '~') {
            out += "~0";
        } else if (value == '/') {
            out += "~1";
        } else {
            out.push_back(value);
        }
    }
    return out;
}

std::string child_path(std::string_view parent, std::string_view key) {
    return std::string(parent) + "/" + pointer_escape(key);
}

std::string index_path(std::string_view parent, std::size_t index) {
    return std::string(parent) + "/" + std::to_string(index);
}

std::string value_type(const nlohmann::json& value) {
    if (value.is_object()) {
        return "object";
    }
    if (value.is_array()) {
        return "array";
    }
    if (value.is_string()) {
        return "string";
    }
    if (value.is_boolean()) {
        return "boolean";
    }
    if (value.is_number_integer() || value.is_number_unsigned()) {
        return "integer";
    }
    if (value.is_number_float()) {
        return "number";
    }
    if (value.is_null()) {
        return "null";
    }
    return "unknown";
}

std::optional<std::size_t> size_constraint(const nlohmann::json& rule,
                                           std::string_view name) {
    const auto value = rule.find(std::string(name));
    if (value == rule.end()) {
        return std::nullopt;
    }
    if (value->is_number_unsigned()) {
        const std::uint64_t number = value->get<std::uint64_t>();
        if (number <= std::numeric_limits<std::size_t>::max()) {
            return static_cast<std::size_t>(number);
        }
        return std::nullopt;
    }
    if (value->is_number_integer()) {
        const std::int64_t number = value->get<std::int64_t>();
        if (number >= 0 &&
            static_cast<std::uint64_t>(number) <=
                std::numeric_limits<std::size_t>::max()) {
            return static_cast<std::size_t>(number);
        }
    }
    return std::nullopt;
}

std::size_t unicode_length(std::string_view value) {
    std::size_t count = 0;
    for (std::size_t offset = 0; offset < value.size(); ++count) {
        const text::DecodeResult decoded = text::decode_one(value, offset);
        offset += std::max<std::size_t>(decoded.length, 1);
    }
    return count;
}

bool matches_type(const nlohmann::json& value, std::string_view type) {
    if (type == "object") {
        return value.is_object();
    }
    if (type == "array") {
        return value.is_array();
    }
    if (type == "string") {
        return value.is_string();
    }
    if (type == "boolean") {
        return value.is_boolean();
    }
    if (type == "integer") {
        return value.is_number_integer() || value.is_number_unsigned();
    }
    if (type == "number") {
        return value.is_number();
    }
    if (type == "null") {
        return value.is_null();
    }
    return false;
}

std::size_t edit_distance(std::string_view left, std::string_view right) {
    std::vector<std::size_t> previous(right.size() + 1);
    std::vector<std::size_t> current(right.size() + 1);
    for (std::size_t index = 0; index <= right.size(); ++index) {
        previous[index] = index;
    }
    for (std::size_t row = 1; row <= left.size(); ++row) {
        current[0] = row;
        for (std::size_t column = 1; column <= right.size(); ++column) {
            const std::size_t replace =
                previous[column - 1] +
                (left[row - 1] == right[column - 1] ? 0u : 1u);
            current[column] = std::min(
                {previous[column] + 1, current[column - 1] + 1, replace});
        }
        previous.swap(current);
    }
    return previous.back();
}

std::optional<std::string> closest_property(std::string_view key,
                                            const nlohmann::json& properties) {
    if (!properties.is_object() || properties.empty()) {
        return std::nullopt;
    }
    std::size_t best_distance = std::numeric_limits<std::size_t>::max();
    std::string best;
    for (auto property = properties.begin(); property != properties.end();
         ++property) {
        const std::size_t distance = edit_distance(key, property.key());
        if (distance < best_distance) {
            best_distance = distance;
            best = property.key();
        }
    }
    const std::size_t threshold = std::max<std::size_t>(2, key.size() / 3);
    return best_distance <= threshold ? std::optional<std::string>{best}
                                      : std::nullopt;
}

class StructuralValidator {
  public:
    StructuralValidator(const SourceDocument& document,
                        const nlohmann::json& value,
                        const nlohmann::json& schema, std::string object_path,
                        StructuralValidationOptions options)
        : document_(document), value_(value), schema_(schema),
          object_path_(std::move(object_path)), options_(options) {
        const auto settings = document_.value.find("settings");
        if (!options_.strict_unknown_keys &&
            settings != document_.value.end() && settings->is_object()) {
            const auto policy = settings->find("unknown_keys");
            unknown_keys_warn_ = policy != settings->end() &&
                                 policy->is_string() &&
                                 policy->get<std::string>() == "warn";
        }
    }

    std::vector<Diagnostic> run() {
        validate(value_, schema_, object_path_);
        return std::move(diagnostics_);
    }

  private:
    void add(std::string code, std::string message, const std::string& path,
             std::optional<std::string> suggestion = std::nullopt,
             DiagnosticSeverity severity = DiagnosticSeverity::Error) {
        if (diagnostics_.size() < options_.max_diagnostics) {
            diagnostics_.push_back(Diagnostic{
                std::move(code), severity, std::move(message),
                document_.location_for(path), path, std::move(suggestion),
                document_.import_chain_for(path)});
            return;
        }
        if (!limit_reported_) {
            diagnostics_.push_back(Diagnostic{
                std::string(kDiagnosticLimitCode), DiagnosticSeverity::Error,
                "structural diagnostics exceed the configured ceiling of " +
                    std::to_string(options_.max_diagnostics),
                document_.location_for(""), "", std::nullopt,
                document_.import_chain_for("")});
            limit_reported_ = true;
        }
    }

    const nlohmann::json* resolve_reference(const std::string& reference) {
        constexpr std::string_view prefix = "#/";
        if (reference.rfind(prefix, 0) != 0) {
            return nullptr;
        }
        try {
            nlohmann::json::json_pointer pointer(reference.substr(1));
            return &schema_.at(pointer);
        } catch (const nlohmann::json::exception&) {
            return nullptr;
        }
    }

    bool type_matches(const nlohmann::json& value, const nlohmann::json& type) {
        if (type.is_string()) {
            return matches_type(value, type.get<std::string>());
        }
        if (type.is_array()) {
            return std::any_of(
                type.begin(), type.end(), [&value](const auto& item) {
                    return item.is_string() &&
                           matches_type(value,
                                        item.template get<std::string>());
                });
        }
        return false;
    }

    void validate(const nlohmann::json& value, const nlohmann::json& rule,
                  const std::string& path) {
        if (limit_reported_) {
            return;
        }
        if (rule.is_boolean()) {
            if (!rule.get<bool>()) {
                add(std::string(kSchemaCode),
                    "value is forbidden by the generated schema", path);
            }
            return;
        }
        if (!rule.is_object()) {
            add(std::string(kSchemaCode),
                "generated schema contains a non-object rule", path);
            return;
        }
        if (const auto reference = rule.find("$ref"); reference != rule.end()) {
            const nlohmann::json* target =
                reference->is_string()
                    ? resolve_reference(reference->get<std::string>())
                    : nullptr;
            if (target == nullptr) {
                add(std::string(kSchemaCode),
                    "generated schema contains an unresolved $ref", path);
                return;
            }
            validate(value, *target, path);
            return;
        }
        if (const auto type = rule.find("type");
            type != rule.end() && !type_matches(value, *type)) {
            add(std::string(kTypeCode),
                "expected type " + type->dump() + ", received " +
                    value_type(value),
                path);
            return;
        }
        if (const auto constant = rule.find("const");
            constant != rule.end() && value != *constant) {
            add(std::string(kEnumCode), "value must equal " + constant->dump(),
                path);
        }
        if (const auto choices = rule.find("enum");
            choices != rule.end() && choices->is_array() &&
            std::find(choices->begin(), choices->end(), value) ==
                choices->end()) {
            add(std::string(kEnumCode),
                "value is not one of the generated schema choices " +
                    choices->dump(),
                path);
        }
        if (value.is_object()) {
            validate_object(value, rule, path);
        } else if (value.is_array()) {
            validate_array(value, rule, path);
        } else if (value.is_string()) {
            validate_string(value.get_ref<const std::string&>(), rule, path);
        } else if (value.is_number()) {
            validate_number(value, rule, path);
        }
    }

    void validate_object(const nlohmann::json& value,
                         const nlohmann::json& rule, const std::string& path) {
        if (const auto minimum = size_constraint(rule, "minProperties");
            minimum.has_value() && value.size() < *minimum) {
            add(std::string(kRangeCode), "object has too few properties",
                path);
        }
        if (const auto maximum = size_constraint(rule, "maxProperties");
            maximum.has_value() && value.size() > *maximum) {
            add(std::string(kRangeCode), "object has too many properties",
                path);
        }
        const auto properties = rule.find("properties");
        const auto required = rule.find("required");
        if (required != rule.end() && required->is_array()) {
            for (const auto& name : *required) {
                if (name.is_string() &&
                    !value.contains(name.get<std::string>())) {
                    add(std::string(kRequiredCode),
                        "required key '" + name.get<std::string>() +
                            "' is missing",
                        path, "add '" + name.get<std::string>() + "'");
                }
            }
        }
        const auto patterns = rule.find("patternProperties");
        const auto additional = rule.find("additionalProperties");
        const auto property_names = rule.find("propertyNames");
        for (auto member = value.begin(); member != value.end(); ++member) {
            const std::string member_path = child_path(path, member.key());
            if (property_names != rule.end()) {
                validate(nlohmann::json(member.key()), *property_names,
                         member_path);
            }
            if (properties != rule.end() && properties->is_object()) {
                const auto property = properties->find(member.key());
                if (property != properties->end()) {
                    validate(member.value(), *property, member_path);
                    continue;
                }
            }
            bool matched_pattern = false;
            if (patterns != rule.end() && patterns->is_object()) {
                for (auto pattern = patterns->begin();
                     pattern != patterns->end(); ++pattern) {
                    try {
                        if (std::regex_match(member.key(),
                                             std::regex(pattern.key()))) {
                            matched_pattern = true;
                            validate(member.value(), pattern.value(),
                                     member_path);
                        }
                    } catch (const std::regex_error&) {
                        add(std::string(kSchemaCode),
                            "generated schema contains an invalid property "
                            "pattern",
                            member_path);
                    }
                }
            }
            if (matched_pattern || additional == rule.end() ||
                (additional->is_boolean() && additional->get<bool>())) {
                continue;
            }
            if (additional->is_object()) {
                validate(member.value(), *additional, member_path);
                continue;
            }
            std::optional<std::string> suggestion;
            if (properties != rule.end()) {
                const auto closest =
                    closest_property(member.key(), *properties);
                if (closest.has_value()) {
                    suggestion = "did you mean '" + *closest + "'?";
                }
            }
            add(std::string(kUnknownCode), "unknown key '" + member.key() + "'",
                member_path, std::move(suggestion),
                unknown_keys_warn_ ? DiagnosticSeverity::Warning
                                   : DiagnosticSeverity::Error);
        }
    }

    void validate_array(const nlohmann::json& value, const nlohmann::json& rule,
                        const std::string& path) {
        if (const auto items = rule.find("items"); items != rule.end()) {
            for (std::size_t index = 0; index < value.size(); ++index) {
                validate(value[index], *items, index_path(path, index));
            }
        }
        if (const auto minimum = size_constraint(rule, "minItems");
            minimum.has_value() && value.size() < *minimum) {
            add(std::string(kRangeCode), "array has too few items", path);
        }
        if (const auto maximum = size_constraint(rule, "maxItems");
            maximum.has_value() && value.size() > *maximum) {
            add(std::string(kRangeCode), "array has too many items", path);
        }
        if (const auto unique = rule.find("uniqueItems");
            unique != rule.end() && unique->is_boolean() &&
            unique->get<bool>()) {
            std::set<nlohmann::json> seen;
            for (std::size_t index = 0; index < value.size(); ++index) {
                if (!seen.insert(value[index]).second) {
                    add(std::string(kUniqueCode), "array items must be unique",
                        index_path(path, index));
                }
            }
        }
    }

    void validate_string(const std::string& value, const nlohmann::json& rule,
                         const std::string& path) {
        const std::size_t length = unicode_length(value);
        if (const auto minimum = size_constraint(rule, "minLength");
            minimum.has_value() && length < *minimum) {
            add(std::string(kRangeCode), "string is shorter than allowed",
                path);
        }
        if (const auto maximum = size_constraint(rule, "maxLength");
            maximum.has_value() && length > *maximum) {
            add(std::string(kRangeCode), "string is longer than allowed",
                path);
        }
        if (const auto pattern = rule.find("pattern");
            pattern != rule.end() && pattern->is_string()) {
            try {
                if (!std::regex_search(
                        value, std::regex(pattern->get<std::string>()))) {
                    add(std::string(kPatternCode),
                        "string does not match the generated schema pattern",
                        path);
                }
            } catch (const std::regex_error&) {
                add(std::string(kSchemaCode),
                    "generated schema contains an invalid string pattern",
                    path);
            }
        }
    }

    void validate_number(const nlohmann::json& value,
                         const nlohmann::json& rule, const std::string& path) {
        const long double number = value.get<long double>();
        if (const auto minimum = rule.find("minimum");
            minimum != rule.end() && minimum->is_number() &&
            number < minimum->get<long double>()) {
            add(std::string(kRangeCode),
                "number is below the generated schema minimum", path);
        }
        if (const auto maximum = rule.find("maximum");
            maximum != rule.end() && maximum->is_number() &&
            number > maximum->get<long double>()) {
            add(std::string(kRangeCode),
                "number exceeds the generated schema maximum", path);
        }
        if (const auto minimum = rule.find("exclusiveMinimum");
            minimum != rule.end() && minimum->is_number() &&
            number <= minimum->get<long double>()) {
            add(std::string(kRangeCode),
                "number does not exceed the generated schema exclusive "
                "minimum",
                path);
        }
        if (const auto maximum = rule.find("exclusiveMaximum");
            maximum != rule.end() && maximum->is_number() &&
            number >= maximum->get<long double>()) {
            add(std::string(kRangeCode),
                "number is not below the generated schema exclusive maximum",
                path);
        }
    }

    const SourceDocument& document_;
    const nlohmann::json& value_;
    const nlohmann::json& schema_;
    std::string object_path_;
    StructuralValidationOptions options_;
    std::vector<Diagnostic> diagnostics_;
    bool unknown_keys_warn_ = false;
    bool limit_reported_ = false;
};

} // namespace

std::string_view app_schema_json() noexcept {
    return generated::kAppSchemaJson;
}

const nlohmann::json& app_schema_document() {
    static const nlohmann::json schema =
        nlohmann::json::parse(generated::kAppSchemaJson);
    return schema;
}

std::string_view profile_matrix_json() noexcept {
    return generated::kProfileMatrixJson;
}

const nlohmann::json& profile_matrix_document() {
    static const nlohmann::json profiles =
        nlohmann::json::parse(generated::kProfileMatrixJson);
    return profiles;
}

std::string_view lint_catalog_json() noexcept {
    return generated::kLintCatalogJson;
}

const nlohmann::json& lint_catalog_document() {
    static const nlohmann::json lints =
        nlohmann::json::parse(generated::kLintCatalogJson);
    return lints;
}

SourceResult validate_app_structure(SourceDocument document,
                                    StructuralValidationOptions options) {
    SourceResult result;
    StructuralValidator validator(document, document.value,
                                  app_schema_document(), "", options);
    result.diagnostics = validator.run();
    result.document = std::move(document);
    return result;
}

std::vector<Diagnostic> validate_schema_fragment(
    const SourceDocument& document, const nlohmann::json& value,
    const nlohmann::json& schema, std::string object_path,
    StructuralValidationOptions options) {
    StructuralValidator validator(document, value, schema,
                                  std::move(object_path), options);
    return validator.run();
}

SourceResult load_structurally_validated_app(
    const std::filesystem::path& root_path,
    CompositionOptions composition_options,
    StructuralValidationOptions validation_options) {
    SourceResult result =
        load_composed_app(root_path, std::move(composition_options));
    if (!result.document.has_value()) {
        return result;
    }
    SourceResult structural = validate_app_structure(
        std::move(*result.document), std::move(validation_options));
    result.document = std::move(structural.document);
    result.diagnostics.insert(
        result.diagnostics.end(),
        std::make_move_iterator(structural.diagnostics.begin()),
        std::make_move_iterator(structural.diagnostics.end()));
    return result;
}

} // namespace avui::config
