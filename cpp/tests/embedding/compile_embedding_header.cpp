// Compile contract: the public embedding header is self-contained
// (AVUI-API-003) and its value types have the frozen semantics.
#include <avui/runtime/embedding.hpp>

#include <type_traits>

static_assert(std::is_copy_constructible<avui::WorkerHandle>::value,
              "WorkerHandle is a copyable observer handle");
static_assert(!std::is_copy_constructible<avui::Runtime>::value,
              "Runtime is not copyable");
static_assert(!std::is_copy_assignable<avui::Runtime>::value,
              "Runtime is not assignable");
static_assert(
    std::is_default_constructible<avui::RuntimeOptions>::value,
    "RuntimeOptions is default-constructible with inert defaults");

int main() { return 0; }
