// AVUI layout engine driver (§5.4.6, AVUI-LAY-009): measure/arrange iterates
// a bounded number of settle passes per frame (default 4) until a fixed
// point is reached. If layout does not converge, the engine keeps the last
// stable geometry, flags the result, and produces a `layout.oscillation`
// diagnostic naming the participating widgets and their measured/arranged
// values per pass (Table 5.9 diagnostics row). Oscillation is a diagnosed
// defect — never an infinite loop, never a silently flickering UI.
//
// The engine also drives the application-level too-small gate of §5.4.4
// (AVUI-LAY-007) and collects per-epoch `widget.collapsed` notifications
// (AVUI-LAY-006) through the CollapseTracker.
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/layout/fallback.hpp>
#include <avui/layout/inspect.hpp>
#include <avui/layout/node.hpp>

namespace avui::layout {

// One widget's measured/arranged pair in one settle pass.
struct PassSample {
    std::uint32_t pass = 0;
    Size measured{};
    Rect arranged{};
};

bool operator==(const PassSample& a, const PassSample& b);

struct OscillationParticipant {
    std::string node_id;
    std::vector<PassSample> samples; // one per settle pass attempted
};

// The `layout.oscillation` diagnostic payload (Table 5.9: participants,
// per-pass values, geometry epoch).
struct OscillationDiagnostic {
    std::uint64_t epoch = 0;
    std::uint32_t passes = 0; // settle passes attempted (the bound)
    std::vector<OscillationParticipant> participants;

    nlohmann::json to_json() const;
};

struct LayoutResult {
    bool too_small = false;   // viewport below layout.min_size (AVUI-LAY-007)
    std::uint32_t passes = 0; // settle passes actually run
    bool settled = false;     // fixed point reached within the bound
    bool oscillated = false;  // non-settlement: fallback applied (AVUI-LAY-009)
    std::uint64_t epoch = 0;
    // The geometry to present: the settled geometry, or — on oscillation —
    // the deterministic fallback (the last stable geometry when one exists,
    // else the first pass's result). Node id -> arranged frame rect.
    std::map<std::string, Rect> geometry;
    std::vector<std::string> collapsed_nodes; // too-small flag set (§5.4.4)
};

// The per-frame layout driver. Reusable across frames: the last stable
// geometry snapshot is retained between run() calls.
class LayoutEngine {
public:
    struct Config {
        // Settle-pass bound per frame (AVUI-LAY-009: default 4).
        std::uint32_t max_passes = 4;
        // Application-level minimum size (AVUI-LAY-007); std::nullopt
        // disables the gate.
        std::optional<Size> min_size = kDefaultMinSize;
    };

    LayoutEngine() = default;
    explicit LayoutEngine(Config config) : config_(config) {}

    // Diagnostic sink for `layout.oscillation` (AVUI-LAY-009). Wire an
    // EventEmitter here to emit the Table 5.9 event (delivery: direct).
    void set_oscillation_sink(std::function<void(const OscillationDiagnostic&)> sink) {
        sink_ = std::move(sink);
    }
    // `widget.collapsed` sink (AVUI-LAY-006): invoked once per collapsed
    // widget per geometry epoch, never per frame.
    void set_collapse_sink(
        std::function<void(const std::string& node_id,
                           std::uint64_t geometry_epoch)> sink) {
        collapse_sink_ = std::move(sink);
    }

    // Run one layout frame over `root` for `viewport`. When the viewport is
    // below min_size the result is too_small and no passes run (the runtime
    // paints the §5.4.4 fallback instead). Otherwise measure/arrange iterate
    // until the geometry snapshot stabilizes or the pass bound is hit.
    LayoutResult run(LayoutContext& ctx, LayoutNode& root, Size viewport);

    const std::map<std::string, Rect>& last_stable() const {
        return last_stable_;
    }

private:
    Config config_;
    std::function<void(const OscillationDiagnostic&)> sink_;
    std::function<void(const std::string&, std::uint64_t)> collapse_sink_;
    std::map<std::string, Rect> last_stable_;
    CollapseTracker collapse_tracker_;
};

} // namespace avui::layout
