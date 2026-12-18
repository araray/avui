#include <avui/persistence/snapshot.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <iomanip>
#include <limits>
#include <set>
#include <sstream>
#include <utility>
#include <vector>

namespace avui::persistence {
namespace {

constexpr std::size_t kMaxJsonDepth = 64;
constexpr std::size_t kMaxJsonNodes = 100'000;
constexpr std::size_t kMaxSections = 1024;
constexpr std::uint64_t kMaxInt64 =
    static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max());

[[noreturn]] void fail(SnapshotErrorCode code, std::string message) {
    throw SnapshotError(code, std::move(message));
}

void require_bounded_text(std::string_view value, std::string_view field,
                          std::size_t max_bytes) {
    if (value.empty() || value.size() > max_bytes ||
        value.find('\0') != std::string_view::npos) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot " + std::string(field) +
                 " must be non-empty bounded text");
    }
}

void validate_json(const nlohmann::json& value, std::size_t depth,
                   std::size_t& nodes) {
    ++nodes;
    if (depth > kMaxJsonDepth || nodes > kMaxJsonNodes) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot JSON exceeds structural bounds");
    }
    if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
        value.is_number_unsigned() || value.is_string()) {
        return;
    }
    if (value.is_number_float()) {
        if (!std::isfinite(value.get<double>())) {
            fail(SnapshotErrorCode::InvalidDocument,
                 "snapshot JSON number must be finite");
        }
        return;
    }
    if (value.is_array()) {
        for (const auto& child : value) {
            validate_json(child, depth + 1, nodes);
        }
        return;
    }
    if (value.is_object()) {
        for (const auto& [key, child] : value.items()) {
            (void)key;
            validate_json(child, depth + 1, nodes);
        }
        return;
    }
    fail(SnapshotErrorCode::InvalidDocument,
         "snapshot contains a value outside the exact JSON domain");
}

std::string canonical_bytes(const nlohmann::json& value) {
    std::size_t nodes = 0;
    validate_json(value, 0, nodes);
    try {
        return value.dump(-1, ' ', false,
                          nlohmann::json::error_handler_t::strict);
    } catch (const std::exception&) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot cannot be serialized as canonical JSON");
    }
}

void require_exact_keys(const nlohmann::json& value,
                        const std::set<std::string>& expected,
                        std::string_view field) {
    if (!value.is_object() || value.size() != expected.size()) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot " + std::string(field) +
                 " has an invalid object shape");
    }
    for (const auto& [key, child] : value.items()) {
        (void)child;
        if (expected.count(key) == 0) {
            fail(SnapshotErrorCode::InvalidDocument,
                 "snapshot " + std::string(field) +
                     " has an invalid object shape");
        }
    }
}

std::uint64_t require_nonnegative_int64(const nlohmann::json& value,
                                        std::string_view field,
                                        bool positive) {
    std::uint64_t selected = 0;
    if (value.is_number_unsigned()) {
        selected = value.get<std::uint64_t>();
    } else if (value.is_number_integer()) {
        const std::int64_t signed_value = value.get<std::int64_t>();
        if (signed_value < 0) {
            fail(SnapshotErrorCode::InvalidDocument,
                 "snapshot " + std::string(field) +
                     " must be a non-negative int64");
        }
        selected = static_cast<std::uint64_t>(signed_value);
    } else {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot " + std::string(field) + " must be an int64");
    }
    if (selected > kMaxInt64 || (positive && selected == 0)) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot " + std::string(field) +
                 (positive ? " must be a positive int64"
                           : " must be a non-negative int64"));
    }
    return selected;
}

constexpr std::uint32_t rotate_right(std::uint32_t value,
                                     std::uint32_t count) noexcept {
    return (value >> count) | (value << (32u - count));
}

class Sha256 final {
public:
    void update(std::string_view input) {
        for (const unsigned char byte : input) {
            block_[block_size_++] = byte;
            bit_count_ += 8;
            if (block_size_ == block_.size()) {
                transform();
                block_size_ = 0;
            }
        }
    }

    std::array<std::uint8_t, 32> finish() {
        block_[block_size_++] = 0x80u;
        if (block_size_ > 56) {
            while (block_size_ < block_.size()) {
                block_[block_size_++] = 0;
            }
            transform();
            block_size_ = 0;
        }
        while (block_size_ < 56) {
            block_[block_size_++] = 0;
        }
        for (std::size_t index = 0; index < 8; ++index) {
            block_[63 - index] = static_cast<std::uint8_t>(
                bit_count_ >> static_cast<unsigned>(index * 8));
        }
        transform();

        std::array<std::uint8_t, 32> digest{};
        for (std::size_t index = 0; index < state_.size(); ++index) {
            for (std::size_t byte = 0; byte < 4; ++byte) {
                digest[index * 4 + byte] = static_cast<std::uint8_t>(
                    state_[index] >>
                    static_cast<unsigned>(24 - static_cast<int>(byte * 8)));
            }
        }
        return digest;
    }

private:
    void transform() {
        static constexpr std::array<std::uint32_t, 64> constants = {
            0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u,
            0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
            0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u,
            0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
            0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu,
            0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
            0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u,
            0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
            0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u,
            0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
            0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u,
            0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
            0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u,
            0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
            0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u,
            0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u,
        };
        std::array<std::uint32_t, 64> words{};
        for (std::size_t index = 0; index < 16; ++index) {
            const std::size_t offset = index * 4;
            words[index] =
                (static_cast<std::uint32_t>(block_[offset]) << 24u) |
                (static_cast<std::uint32_t>(block_[offset + 1]) << 16u) |
                (static_cast<std::uint32_t>(block_[offset + 2]) << 8u) |
                static_cast<std::uint32_t>(block_[offset + 3]);
        }
        for (std::size_t index = 16; index < words.size(); ++index) {
            const std::uint32_t s0 =
                rotate_right(words[index - 15], 7) ^
                rotate_right(words[index - 15], 18) ^
                (words[index - 15] >> 3u);
            const std::uint32_t s1 =
                rotate_right(words[index - 2], 17) ^
                rotate_right(words[index - 2], 19) ^
                (words[index - 2] >> 10u);
            words[index] = words[index - 16] + s0 + words[index - 7] + s1;
        }

        std::uint32_t a = state_[0];
        std::uint32_t b = state_[1];
        std::uint32_t c = state_[2];
        std::uint32_t d = state_[3];
        std::uint32_t e = state_[4];
        std::uint32_t f = state_[5];
        std::uint32_t g = state_[6];
        std::uint32_t h = state_[7];
        for (std::size_t index = 0; index < words.size(); ++index) {
            const std::uint32_t sum1 = rotate_right(e, 6) ^
                                       rotate_right(e, 11) ^
                                       rotate_right(e, 25);
            const std::uint32_t choose = (e & f) ^ (~e & g);
            const std::uint32_t temp1 =
                h + sum1 + choose + constants[index] + words[index];
            const std::uint32_t sum0 = rotate_right(a, 2) ^
                                       rotate_right(a, 13) ^
                                       rotate_right(a, 22);
            const std::uint32_t majority = (a & b) ^ (a & c) ^ (b & c);
            const std::uint32_t temp2 = sum0 + majority;
            h = g;
            g = f;
            f = e;
            e = d + temp1;
            d = c;
            c = b;
            b = a;
            a = temp1 + temp2;
        }
        state_[0] += a;
        state_[1] += b;
        state_[2] += c;
        state_[3] += d;
        state_[4] += e;
        state_[5] += f;
        state_[6] += g;
        state_[7] += h;
    }

    std::array<std::uint32_t, 8> state_ = {
        0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au,
        0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u,
    };
    std::array<std::uint8_t, 64> block_{};
    std::uint64_t bit_count_ = 0;
    std::size_t block_size_ = 0;
};

std::string sha256(std::string_view input) {
    Sha256 hash;
    hash.update(input);
    const auto digest = hash.finish();
    std::ostringstream output;
    output << "sha256:" << std::hex << std::setfill('0');
    for (const std::uint8_t byte : digest) {
        output << std::setw(2) << static_cast<unsigned>(byte);
    }
    return output.str();
}

bool secure_equal(std::string_view left, std::string_view right) noexcept {
    std::size_t difference = left.size() ^ right.size();
    const std::size_t count = std::min(left.size(), right.size());
    for (std::size_t index = 0; index < count; ++index) {
        difference |= static_cast<unsigned char>(left[index]) ^
                      static_cast<unsigned char>(right[index]);
    }
    return difference == 0;
}

bool valid_digest(std::string_view value) noexcept {
    if (value.size() != 71 || value.substr(0, 7) != "sha256:") {
        return false;
    }
    for (const char character : value.substr(7)) {
        if (!((character >= '0' && character <= '9') ||
              (character >= 'a' && character <= 'f'))) {
            return false;
        }
    }
    return true;
}

class DuplicateKeySax final : public nlohmann::json_sax<nlohmann::json> {
public:
    bool null() override { return node(); }
    bool boolean(bool) override { return node(); }
    bool number_integer(number_integer_t) override { return node(); }
    bool number_unsigned(number_unsigned_t) override { return node(); }
    bool number_float(number_float_t value, const string_t&) override {
        return std::isfinite(value) && node();
    }
    bool string(string_t&) override { return node(); }
    bool binary(binary_t&) override { return false; }
    bool start_object(std::size_t) override {
        if (!node()) {
            return false;
        }
        keys_.emplace_back();
        ++depth_;
        return true;
    }
    bool key(string_t& value) override {
        if (keys_.empty() || !keys_.back().insert(value).second) {
            duplicate_ = true;
            return false;
        }
        return true;
    }
    bool end_object() override {
        if (keys_.empty()) {
            return false;
        }
        --depth_;
        keys_.pop_back();
        return true;
    }
    bool start_array(std::size_t) override {
        if (!node()) {
            return false;
        }
        ++depth_;
        return true;
    }
    bool end_array() override {
        --depth_;
        return true;
    }
    bool parse_error(std::size_t, const std::string&,
                     const nlohmann::detail::exception&) override {
        parse_error_ = true;
        return false;
    }

    bool duplicate() const noexcept { return duplicate_; }
    bool parse_error_seen() const noexcept { return parse_error_; }
    bool bounded() const noexcept { return bounded_; }

private:
    bool node() {
        ++nodes_;
        if (depth_ > kMaxJsonDepth || nodes_ > kMaxJsonNodes) {
            bounded_ = true;
            return false;
        }
        return true;
    }

    std::vector<std::set<std::string>> keys_;
    std::size_t depth_ = 0;
    std::size_t nodes_ = 0;
    bool duplicate_ = false;
    bool parse_error_ = false;
    bool bounded_ = false;
};

nlohmann::json parse_json(std::string_view payload) {
    DuplicateKeySax checker;
    const bool checked = nlohmann::json::sax_parse(
        payload.begin(), payload.end(), &checker,
        nlohmann::json::input_format_t::json, true, false);
    if (checker.bounded()) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot JSON exceeds structural bounds");
    }
    if (!checked || checker.duplicate() || checker.parse_error_seen()) {
        fail(SnapshotErrorCode::MalformedJson,
             checker.duplicate()
                 ? "snapshot JSON contains a duplicate object key"
                 : "snapshot is not valid UTF-8 JSON");
    }
    try {
        return nlohmann::json::parse(payload.begin(), payload.end());
    } catch (const std::exception&) {
        fail(SnapshotErrorCode::MalformedJson,
             "snapshot is not valid UTF-8 JSON");
    }
}

nlohmann::json unsigned_json(const SnapshotEnvelope& snapshot) {
    require_bounded_text(snapshot.snapshot_id, "snapshot_id", 256);
    require_bounded_text(snapshot.app, "app", 256);
    require_bounded_text(snapshot.app_version, "app_version", 128);
    if (snapshot.created_ms > kMaxInt64) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot created_ms must be a non-negative int64");
    }
    if (snapshot.sections.size() > kMaxSections) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot sections must be a bounded object");
    }
    nlohmann::json sections = nlohmann::json::object();
    for (const auto& [name, section] : snapshot.sections) {
        require_bounded_text(name, "section name", 256);
        require_bounded_text(section.schema, "section schema", 256);
        if (section.version == 0 || section.version > kMaxInt64 ||
            !section.fields.is_object()) {
            fail(SnapshotErrorCode::InvalidDocument,
                 "snapshot section has an invalid version or fields object");
        }
        std::size_t nodes = 0;
        validate_json(section.fields, 0, nodes);
        sections[name] = {{"schema", section.schema},
                          {"version", section.version},
                          {"fields", section.fields}};
    }
    return {{"$schema", kSnapshotSchema},
            {"snapshot_id", snapshot.snapshot_id},
            {"app", snapshot.app},
            {"created_ms", snapshot.created_ms},
            {"app_version", snapshot.app_version},
            {"sections", std::move(sections)}};
}

} // namespace

const char* to_string(SnapshotErrorCode code) noexcept {
    switch (code) {
    case SnapshotErrorCode::MalformedJson:
        return "malformed-json";
    case SnapshotErrorCode::Oversize:
        return "oversize";
    case SnapshotErrorCode::InvalidDocument:
        return "invalid-document";
    case SnapshotErrorCode::AppMismatch:
        return "app-mismatch";
    case SnapshotErrorCode::IntegrityMismatch:
        return "integrity-mismatch";
    }
    return "invalid-document";
}

SnapshotError::SnapshotError(SnapshotErrorCode code, std::string message)
    : Error(std::move(message), [&] {
        Error::Options options;
        options.code = "io.persistence_error";
        options.category = ErrorCategory::Io;
        options.scope = ErrorScope::Provider;
        options.remediation = "Correct the snapshot or storage operation and retry safely.";
        return options;
    }()), code_(code) {}

std::string sha256_digest(std::string_view bytes) { return sha256(bytes); }

std::string snapshot_digest(const SnapshotEnvelope& snapshot) {
    return sha256_digest(canonical_bytes(unsigned_json(snapshot)));
}

nlohmann::json snapshot_to_json(const SnapshotEnvelope& snapshot) {
    nlohmann::json document = unsigned_json(snapshot);
    document["integrity"] =
        {{"algorithm", "sha256"}, {"digest", snapshot_digest(snapshot)}};
    return document;
}

SnapshotEnvelope snapshot_from_json(const nlohmann::json& document,
                                    std::string_view expected_app) {
    require_bounded_text(expected_app, "expected app", 256);
    require_exact_keys(document,
                       {"$schema", "snapshot_id", "app", "created_ms",
                        "app_version", "sections", "integrity"},
                       "envelope");
    std::size_t nodes = 0;
    validate_json(document, 0, nodes);
    if (!document["$schema"].is_string() ||
        document["$schema"].get<std::string_view>() != kSnapshotSchema) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot uses an unknown envelope schema");
    }
    if (!document["app"].is_string()) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot app must be text");
    }
    const std::string app = document["app"].get<std::string>();
    require_bounded_text(app, "app", 256);
    if (app != expected_app) {
        fail(SnapshotErrorCode::AppMismatch,
             "snapshot belongs to a different application");
    }

    const nlohmann::json& integrity = document["integrity"];
    require_exact_keys(integrity, {"algorithm", "digest"}, "integrity");
    if (!integrity["algorithm"].is_string() ||
        integrity["algorithm"].get<std::string_view>() != "sha256" ||
        !integrity["digest"].is_string()) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot integrity must use sha256");
    }
    const std::string digest = integrity["digest"].get<std::string>();
    if (!valid_digest(digest)) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot integrity digest has an invalid shape");
    }
    nlohmann::json unsigned_document = document;
    unsigned_document.erase("integrity");
    const std::string expected_digest = sha256(canonical_bytes(unsigned_document));
    if (!secure_equal(digest, expected_digest)) {
        fail(SnapshotErrorCode::IntegrityMismatch,
             "snapshot integrity digest does not match its content");
    }

    if (!document["snapshot_id"].is_string() ||
        !document["app_version"].is_string() ||
        !document["sections"].is_object() ||
        document["sections"].size() > kMaxSections) {
        fail(SnapshotErrorCode::InvalidDocument,
             "snapshot envelope fields have invalid types or bounds");
    }
    SnapshotEnvelope snapshot;
    snapshot.snapshot_id = document["snapshot_id"].get<std::string>();
    snapshot.app = app;
    snapshot.created_ms =
        require_nonnegative_int64(document["created_ms"], "created_ms", false);
    snapshot.app_version = document["app_version"].get<std::string>();
    require_bounded_text(snapshot.snapshot_id, "snapshot_id", 256);
    require_bounded_text(snapshot.app_version, "app_version", 128);

    for (const auto& [name, value] : document["sections"].items()) {
        require_bounded_text(name, "section name", 256);
        require_exact_keys(value, {"schema", "version", "fields"},
                           "section");
        if (!value["schema"].is_string() || !value["fields"].is_object()) {
            fail(SnapshotErrorCode::InvalidDocument,
                 "snapshot section has invalid schema or fields");
        }
        SnapshotSection section;
        section.schema = value["schema"].get<std::string>();
        require_bounded_text(section.schema, "section schema", 256);
        section.version =
            require_nonnegative_int64(value["version"], "section version", true);
        section.fields = value["fields"];
        snapshot.sections.emplace(name, std::move(section));
    }
    return snapshot;
}

std::string encode_snapshot(const SnapshotEnvelope& snapshot,
                            std::size_t max_bytes) {
    if (max_bytes == 0) {
        fail(SnapshotErrorCode::Oversize,
             "snapshot size ceiling must be positive");
    }
    const std::string encoded = canonical_bytes(snapshot_to_json(snapshot));
    if (encoded.size() > max_bytes) {
        fail(SnapshotErrorCode::Oversize,
             "snapshot exceeds its configured size ceiling");
    }
    return encoded;
}

SnapshotEnvelope decode_snapshot(std::string_view payload,
                                 std::string_view expected_app,
                                 std::size_t max_bytes) {
    if (max_bytes == 0 || payload.size() > max_bytes) {
        fail(SnapshotErrorCode::Oversize,
             "snapshot exceeds its configured size ceiling");
    }
    return snapshot_from_json(parse_json(payload), expected_app);
}

} // namespace avui::persistence
