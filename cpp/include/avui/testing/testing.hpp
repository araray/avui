// avui::testing — the public C++ testing surface (AVUI-TEST-041), the
// mirror of Python's 14-symbol avui.testing package:
//
//   Event, HeadlessBackend, HeadlessConfig, HeadlessHarness,
//   TestProvider, TestStep, TestStepKind, TrailingSpacePolicy,
//   VirtualClock, VtScreen, assert_display_list, assert_frame_sequence,
//   assert_plain_text.
//
// Import/link is side-effect-free: including this header and linking the
// testing component acquires no terminal and starts no provider
// (AVUI-TEST-041); the shared types are re-exports of their owning
// components, and only HeadlessHarness, VtScreen, and the golden
// assertions live here. All new avui::testing symbols enter the surface
// as PROVISIONAL per AVUI-API-006 (AVUI-TEST-058); promotion needs
// both-runtime evidence.
#pragma once

#include <avui/runtime/event.hpp>          // Event
#include <avui/runtime/scheduler.hpp>     // VirtualClock
#include <avui/backend/headless.hpp>       // HeadlessBackend
#include <avui/data/providers.hpp>         // TestProvider, TestStep

#include <avui/testing/golden.hpp>        // assert_*
#include <avui/testing/harness.hpp>        // HeadlessConfig, HeadlessHarness,
                                            // TrailingSpacePolicy
#include <avui/testing/vt_screen.hpp>      // VtScreen

namespace avui::testing {

// --- re-exports of the owning components (the Python __init__ mirror) ---
// Alias-declaration form (not `using ns::Name;` declarations): the
// surface generator recognizes only `using NAME = ...` at namespace scope,
// and for a non-template class the two spellings are semantically
// identical.

using Event = avui::Event;
using VirtualClock = avui::VirtualClock;
using HeadlessBackend = backend::HeadlessBackend;
using TestProvider = data::TestProvider;
using TestStep = data::TestStep;
// Python exposes TestStepKind as its own symbol; the C++ owner nests it
// as TestStep::Kind.
using TestStepKind = data::TestStep::Kind;

} // namespace avui::testing
