// Language-neutral persistence declaration value types — file 13 Table 14.1.
#pragma once

#include <cstdint>
#include <string>

#include <nlohmann/json.hpp>

namespace avui {

// Exact four-class persistence sensitivity lattice (AVUI-SER-004).
enum class Sensitivity : std::uint8_t {
    Public,
    Internal,
    Sensitive,
    Secret,
};
const char* to_string(Sensitivity sensitivity) noexcept;

// One declared persistable field (AVUI-WID-006): stable key, type, default,
// sensitivity, and migration note. The snapshot layer serializes only these
// declarations and rejects non-JSON values before write.
struct PersistenceField {
    std::string key;
    std::string type;
    nlohmann::json default_value;
    Sensitivity sensitivity = Sensitivity::Public;
    std::string migration;
};

} // namespace avui
