// AVUI layout inspection records (§5.4.6, AVUI-LAY-010): every arranged
// widget records its layout derivation — requested constraints, measured
// result, arranged rect, applied clipping, the overflow decision, the
// invalidation cause that triggered the pass, and the configuration source
// location where applicable — sufficient to render the `explain-layout`
// output of [file 07] without re-running layout [SRC-C N-28].
//
// LayoutRecorder collects records during a settle pass; to_json/serialize
// are deterministic (nlohmann objects serialize with lexicographic key
// order; integers only), matching the M1a DisplayList JSON conventions.
#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/layout/node.hpp>
#include <avui/layout/units.hpp>

namespace avui::layout {

// One widget's constraint -> measurement -> arrangement chain (AVUI-LAY-010).
struct LayoutRecord {
    std::string node_id;
    // Arranging container/policy spelling, e.g. "stack:vertical", "dock",
    // "overlay", "scroll", "root" for the engine-driven top level.
    std::string arranged_by;
    // Requested track unit for this child within its container (null when
    // the container did not negotiate one — overlay children, roots).
    nlohmann::json requested_unit = nullptr; // canonical spelling or null
    Size constraint{};     // the measure constraint (AVUI-LAY-005)
    Size measured{};       // intrinsic measurement result
    Rect arranged{};       // assigned frame rect
    Rect content{};        // content rect after the box model (§5.4.4)
    BoxModel box{};
    bool too_small = false; // content collapsed below one cell (AVUI-LAY-006)
    bool clipped = false;   // any hard clip applied (either axis)
    OverflowDecision overflow{};
    InvalidationCause cause = InvalidationCause::Initial;
    std::string source_location; // empty when not from a declarative file
    std::uint64_t epoch = 0;
    std::uint32_t pass = 0;
};

nlohmann::json to_json(const LayoutRecord& r);

class LayoutRecorder {
public:
    void record(LayoutRecord r);
    const std::vector<LayoutRecord>& records() const { return records_; }
    void clear() { records_.clear(); }
    std::size_t size() const { return records_.size(); }

    // Deterministic JSON: {"epoch":e, "pass":p, "records":[...]} in
    // arrangement (document) order.
    nlohmann::json to_json(std::uint64_t epoch, std::uint32_t pass) const;
    std::string serialize(std::uint64_t epoch, std::uint32_t pass) const {
        return to_json(epoch, pass).dump();
    }

private:
    std::vector<LayoutRecord> records_;
};

} // namespace avui::layout
