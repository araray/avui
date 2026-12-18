// AVUI golden assertions — the C++ mirror of Python's
// avui.testing.golden (AVUI-TEST-041: assert_display_list,
// assert_frame_sequence, assert_plain_text).
//
// Dependency-free comparisons against the canonical DisplayList JSON and
// the headless plain-text projection, reporting failures as readable
// unified diffs (expected-*/actual-* headers, the Python difflib
// shape). Golden mismatch is an authoring-time failure, so it raises
// GoldenDiffError (the AssertionError analogue) rather than a structured
// avui::Error; the harness's own failure modes are the Error-derived
// records in harness.hpp.
//
// Not part of avui_core: the testing component owns these.
#pragma once

#include <string>
#include <string_view>
#include <stdexcept>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/render/display_list.hpp>

namespace avui::testing {

// Raised on the first golden difference; `what()` carries the unified
// diff with the expected/actual labels (mirrors Python's AssertionError
// payloads from avui.testing.golden).
class GoldenDiffError : public std::runtime_error {
  public:
    using std::runtime_error::runtime_error;
};

// Python avui.testing re-exports TrailingSpacePolicy from the backend;
// the golden assertions name it directly. Identical re-export in
// harness.hpp when both headers land in one TU is legal.
using TrailingSpacePolicy = backend::HeadlessBackend::TrailingSpacePolicy;

// Asserts a headless canvas projection. `actual` may be the backend
// itself (its committed frame is projected) or an already-rendered
// plain-text string; `expected` is text.
void assert_plain_text(const backend::HeadlessBackend& actual,
                       std::string_view expected,
                       TrailingSpacePolicy trailing =
                           TrailingSpacePolicy::Trim);
void assert_plain_text(std::string_view actual, std::string_view expected,
                       TrailingSpacePolicy trailing =
                           TrailingSpacePolicy::Trim);

// Asserts one canonical display list. `expected` may be a DisplayList or
// its canonical serialized JSON; with ignore_sequence both sides' frame
// identity (seq) is zeroed before comparison.
void assert_display_list(const DisplayList& actual, const DisplayList& expected,
                         bool ignore_sequence = false);
void assert_display_list(const DisplayList& actual,
                         const std::string& serialized_expected,
                         bool ignore_sequence = false);

// Asserts a complete ordered headless frame history (frame count first,
// then per-frame display-list equality; the first difference names its
// frame index). `expected` may be DisplayLists or serialized JSON lines.
void assert_frame_sequence(const std::vector<DisplayList>& actual,
                          const std::vector<DisplayList>& expected,
                          bool ignore_sequence = false);
void assert_frame_sequence(const std::vector<DisplayList>& actual,
                          const std::vector<std::string>& serialized_expected,
                          bool ignore_sequence = false);

} // namespace avui::testing
