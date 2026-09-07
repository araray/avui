// Semantic-version and framework-range evaluation for registry admission
// (Table 14.9 `version`/`framework`; AVUI-PLG-012: range checked at load,
// before terminal mode; spec file 00 §1.3.2 SemVer).
//
// The range grammar is the frozen grammar of `avui.registry-entry/v1`:
// whitespace-separated comparators with optional operators (`^`, `~`, `>=`,
// `<=`, `>`, `<`, `=`), partial versions with `*`/`x`/`X` wildcards, and
// `||` alternatives. Semantics follow node-semver conventions for the
// subset the grammar admits, with one documented simplification: a version
// with a prerelease never satisfies a comparator that carries no prerelease
// (plain comparison otherwise). Pure functions: no allocation-dependent
// failure modes beyond std::bad_alloc, no exceptions on hostile input.
#pragma once

#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

namespace avui::plugins {

struct Semver {
  std::uint64_t major = 0;
  std::uint64_t minor = 0;
  std::uint64_t patch = 0;
  std::vector<std::string> prerelease; // dot-separated identifiers
};

// Strict SemVer (no leading zeros; optional prerelease/build). False on any
// malformed input.
bool try_parse_semver(std::string_view value, Semver &out);

// Total order per SemVer 2.0.0 (prerelease identifiers compared numerically
// when numeric, lexically otherwise; shorter prerelease loses).
int compare_semver(const Semver &left, const Semver &right);

// Grammar check only (no version argument). False on any malformed range.
bool framework_range_valid(std::string_view range);

// Whether `version` satisfies `range`. A malformed range or version is a
// false answer; admission callers validate both first so a refusal names the
// grammar problem rather than a silent mismatch (AVUI-PLG-012).
bool framework_version_satisfies(std::string_view version,
                                 std::string_view range);

} // namespace avui::plugins
