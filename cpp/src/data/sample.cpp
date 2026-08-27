// Sample envelope implementation — Schema 7.1 `avui.sample/v1`
// (AVUI-DAT-009).
#include <avui/data/sample.hpp>

#include <utility>

#include <avui/core/address.hpp>

namespace avui::data {

namespace {

[[noreturn]] void fail(const std::string& msg) {
    throw SampleError("avui.sample/v1: " + msg);
}

std::string require_string(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_string()) {
        fail(std::string("field '") + key + "' must be a string");
    }
    return v.get<std::string>();
}

} // namespace

const char* to_string(SampleQuality quality) noexcept {
    switch (quality) {
    case SampleQuality::Good:     return "good";
    case SampleQuality::Stale:    return "stale";
    case SampleQuality::Degraded: return "degraded";
    case SampleQuality::Error:    return "error";
    }
    return "?";
}

bool sample_quality_from_string(std::string_view s,
                                SampleQuality& out) noexcept {
    if (s == "good") {
        out = SampleQuality::Good;
    } else if (s == "stale") {
        out = SampleQuality::Stale;
    } else if (s == "degraded") {
        out = SampleQuality::Degraded;
    } else if (s == "error") {
        out = SampleQuality::Error;
    } else {
        return false;
    }
    return true;
}

void Sample::validate() const {
    if (timestamp_ms < 0) {
        fail("timestamp_ms must be non-negative monotonic milliseconds");
    }
    if (wall_timestamp_ms.has_value() && *wall_timestamp_ms < 0) {
        fail("wall_timestamp_ms must be non-negative");
    }
    // Provenance (Table 7.5): the source must be a provider address.
    if (!::avui::validate(source_id)) {
        fail("source_id '" + source_id + "' is not a valid avui:// address");
    }
    Address parsed = ::avui::parse(source_id); // validated above
    if (parsed.object_class() != "provider") {
        fail("source_id '" + source_id + "' is not a provider address");
    }
    if (!metadata.is_object()) {
        fail("metadata must be a JSON object");
    }
}

nlohmann::json Sample::to_json() const {
    return nlohmann::json{
        {"$schema", kSchema},
        {"value", value},
        {"timestamp_ms", timestamp_ms},
        {"wall_timestamp_ms",
         wall_timestamp_ms.has_value() ? nlohmann::json(*wall_timestamp_ms)
                                       : nlohmann::json(nullptr)},
        {"sequence", sequence},
        {"source_id", source_id},
        {"quality", to_string(quality)},
        {"metadata", metadata}};
}

Sample Sample::from_json(const nlohmann::json& j) try {
    if (!j.is_object()) {
        fail("sample must be an object");
    }
    if (require_string(j, "$schema") != kSchema) {
        fail("schema must be 'avui.sample/v1'");
    }
    Sample s;
    s.value = j.at("value");
    const auto& ts = j.at("timestamp_ms");
    if (!ts.is_number_integer()) {
        fail("field 'timestamp_ms' must be an integer");
    }
    s.timestamp_ms = ts.get<std::int64_t>();
    // Optional (Table 7.5): may be absent or null.
    const auto wall_it = j.find("wall_timestamp_ms");
    if (wall_it != j.end() && !wall_it->is_null()) {
        if (!wall_it->is_number_integer()) {
            fail("field 'wall_timestamp_ms' must be an integer or null");
        }
        s.wall_timestamp_ms = wall_it->get<std::int64_t>();
    }
    const auto& seq = j.at("sequence");
    if (!seq.is_number_unsigned()) {
        fail("field 'sequence' must be an unsigned integer");
    }
    s.sequence = seq.get<std::uint64_t>();
    s.source_id = require_string(j, "source_id");
    if (!sample_quality_from_string(require_string(j, "quality"), s.quality)) {
        fail("field 'quality' is not one of good|stale|degraded|error");
    }
    s.metadata = j.at("metadata");
    s.validate();
    return s;
} catch (const nlohmann::json::exception& e) {
    fail(e.what());
}

Sample Sample::deserialize(const std::string& bytes) {
    nlohmann::json j;
    try {
        j = nlohmann::json::parse(bytes);
    } catch (const nlohmann::json::exception& e) {
        fail(std::string("invalid JSON: ") + e.what());
    }
    return from_json(j);
}

} // namespace avui::data
