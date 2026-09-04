#include <avui/core/persistence.hpp>

namespace avui {

const char* to_string(Sensitivity sensitivity) noexcept {
    switch (sensitivity) {
    case Sensitivity::Public:
        return "public";
    case Sensitivity::Internal:
        return "internal";
    case Sensitivity::Sensitive:
        return "sensitive";
    case Sensitivity::Secret:
        return "secret";
    }
    return "public";
}

} // namespace avui

namespace avui {

const char* to_string(WidgetStatePhase phase) noexcept {
    switch (phase) {
    case WidgetStatePhase::Builder:
        return "builder";
    case WidgetStatePhase::Mounted:
        return "mounted";
    }
    return "mounted";
}

} // namespace avui
