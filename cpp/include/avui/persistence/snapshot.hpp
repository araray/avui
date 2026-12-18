// Strict JSON-only `avui.snapshot/v1` envelope and integrity codec.
// AVUI-SER-001/005.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <map>
#include <stdexcept>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

namespace avui::persistence {

inline constexpr std::string_view kSnapshotSchema = "avui.snapshot/v1";
inline constexpr std::size_t kDefaultMaxSnapshotBytes =
    16u * 1024u * 1024u;

enum class SnapshotErrorCode : std::uint8_t {
    MalformedJson,
    Oversize,
    InvalidDocument,
    AppMismatch,
    IntegrityMismatch,
};

const char* to_string(SnapshotErrorCode code) noexcept;

class SnapshotError : public Error {
public:
    SnapshotError(SnapshotErrorCode code, std::string message);
    SnapshotErrorCode code() const noexcept { return code_; }

private:
    SnapshotErrorCode code_;
};

struct SnapshotSection {
    std::string schema;
    std::uint64_t version = 1;
    nlohmann::json fields = nlohmann::json::object();
};

struct SnapshotEnvelope {
    std::string snapshot_id;
    std::string app;
    std::uint64_t created_ms = 0;
    std::string app_version;
    std::map<std::string, SnapshotSection> sections;
};

// The digest commits to canonical compact JSON for every member except the
// top-level `integrity` object.
std::string sha256_digest(std::string_view bytes);
std::string snapshot_digest(const SnapshotEnvelope& snapshot);
nlohmann::json snapshot_to_json(const SnapshotEnvelope& snapshot);
SnapshotEnvelope snapshot_from_json(const nlohmann::json& document,
                                    std::string_view expected_app);

std::string encode_snapshot(
    const SnapshotEnvelope& snapshot,
    std::size_t max_bytes = kDefaultMaxSnapshotBytes);
SnapshotEnvelope decode_snapshot(
    std::string_view payload, std::string_view expected_app,
    std::size_t max_bytes = kDefaultMaxSnapshotBytes);

} // namespace avui::persistence
