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

// Two-phase startup restore slot of a registration-declared persisted field
// (file 05 §6.5.1 item 7; AVUI-SER-007).
enum class WidgetStatePhase : std::uint8_t {
    Builder,
    Mounted,
};
const char* to_string(WidgetStatePhase phase) noexcept;

// One registration-declared persisted field (ADR-0004 §3): widget-local key,
// PersistenceField value domain spelling, default, Table 14.1 class, and the
// two-phase restore slot.
struct WidgetPersistedField {
    std::string key;
    std::string type;
    nlohmann::json default_value;
    Sensitivity sensitivity = Sensitivity::Public;
    WidgetStatePhase phase = WidgetStatePhase::Mounted;
};

} // namespace avui
