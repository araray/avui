// Unicode implementation capability declaration: ICU selection
// (AVUI_UNICODE=icu). Active only when AVUI_UNICODE_ICU is defined; without
// the define this translation unit is empty and a bundled build references
// no ICU symbol.
//
// "Missing/mismatched ICU fails explicitly" (AVUI-CPP-015, task B05-U1):
// absence of ICU is a configure-time failure (find_package REQUIRED —
// documented for the build integrator); a runtime/compile-time version
// mismatch or unloadable ICU data is an initialization-time failure raised
// by verify_unicode_runtime() as a structured avui::Error.
#include <avui/text/unicode_impl.hpp>

#ifdef AVUI_UNICODE_ICU

#include <unicode/uchar.h>
#include <unicode/uversion.h>
#include <unicode/uvernum.h>

#include <cstdio>

#include <avui/core/error.hpp>

#include "ucd.hpp"

namespace avui::text {

namespace {

std::string_view format_version(const UVersionInfo v) {
    // Function-local static buffer; populated exactly once by the caller's
    // magic-static initialization.
    static char text[24];
    std::snprintf(text, sizeof(text), "%u.%u", v[0], v[1]);
    return text;
}

} // namespace

const UnicodeImplementationInfo& unicode_implementation_info() {
    static const UnicodeImplementationInfo info{
        UnicodeImplementation::Icu,
        "icu",
        ucd::unicode_version(),
        [] {
            UVersionInfo runtime;
            u_getVersion(runtime);
            return format_version(runtime);
        }(),
        "System ICU common library (icu-uc) property data from the installed "
        "ICU data files; no runtime data download (AVUI-CPP-015). Grapheme "
        "segmentation, width rules, and sanitization remain AVUI's own "
        "documented code."};
    return info;
}

void verify_unicode_runtime() {
    UVersionInfo runtime;
    u_getVersion(runtime);
    if (runtime[0] != U_ICU_VERSION_MAJOR_NUM ||
        runtime[1] != U_ICU_VERSION_MINOR_NUM) {
        Error::Options options;
        options.code = "runtime.unicode_runtime_mismatch";
        options.category = ErrorCategory::Runtime;
        options.scope = ErrorScope::Application;
        options.retry_safe = false;
        options.context = {
            {"compile_time_icu", U_ICU_VERSION},
            {"runtime_icu_major", runtime[0]},
            {"runtime_icu_minor", runtime[1]},
            {"reference_unicode_version", kPinnedUnicodeVersion},
        };
        options.remediation =
            "Rebuild AVUI against the installed ICU, or install the ICU "
            "version AVUI was compiled with; else select "
            "AVUI_UNICODE=bundled.";
        throw Error(
            "ICU runtime version does not match the compile-time ICU "
            "version " U_ICU_VERSION,
            options);
    }
    UVersionInfo ucd;
    u_getUnicodeVersion(ucd);
    if (ucd[0] == 0) {
        Error::Options options;
        options.code = "runtime.unicode_runtime_mismatch";
        options.category = ErrorCategory::Runtime;
        options.scope = ErrorScope::Application;
        options.retry_safe = false;
        options.context = {{"compile_time_icu", U_ICU_VERSION},
                           {"reference_unicode_version",
                            kPinnedUnicodeVersion}};
        options.remediation =
            "Repair the ICU data installation, or select "
            "AVUI_UNICODE=bundled.";
        throw Error("ICU Unicode character data is not loadable", options);
    }
}

} // namespace avui::text

#endif // AVUI_UNICODE_ICU
