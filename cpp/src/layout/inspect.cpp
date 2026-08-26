// Layout inspection records (§5.4.6, AVUI-LAY-010) — deterministic JSON.
#include <avui/layout/inspect.hpp>

namespace avui::layout {

const char* to_string(InvalidationCause cause) {
    switch (cause) {
    case InvalidationCause::Initial:
        return "initial";
    case InvalidationCause::Mount:
        return "mount";
    case InvalidationCause::Unmount:
        return "unmount";
    case InvalidationCause::Resize:
        return "resize";
    case InvalidationCause::StyleChange:
        return "style-change";
    case InvalidationCause::ContentChange:
        return "content-change";
    case InvalidationCause::ThemeChange:
        return "theme-change";
    case InvalidationCause::Explicit:
        return "explicit";
    }
    return "initial";
}

namespace {

nlohmann::json size_json(Size s) {
    return nlohmann::json{{"width", s.width}, {"height", s.height}};
}

nlohmann::json point_json(Point p) {
    return nlohmann::json{{"x", p.x}, {"y", p.y}};
}

nlohmann::json rect_json(const Rect& r) {
    return nlohmann::json{{"origin", point_json(r.origin)},
                          {"size", size_json(r.size)}};
}

nlohmann::json edges_json(const EdgeSizes& e) {
    return nlohmann::json{{"top", e.top},
                          {"right", e.right},
                          {"bottom", e.bottom},
                          {"left", e.left}};
}

nlohmann::json overflow_json(const OverflowDecision& d) {
    return nlohmann::json{
        {"policy_x", to_string(d.policy_x)},
        {"policy_y", to_string(d.policy_y)},
        {"overflow_x", d.overflow_x},
        {"overflow_y", d.overflow_y},
        {"clipped_x", d.clipped_x},
        {"clipped_y", d.clipped_y},
        {"reflowed", d.reflowed},
        {"ellipsis", d.ellipsis_x},
        {"ellipsis_placement", to_string(d.ellipsis_placement)},
        {"scrolled", d.scrolled},
        {"marquee_static", d.marquee_static},
        {"error", d.error},
        {"detail", d.detail}};
}

} // namespace

nlohmann::json to_json(const LayoutRecord& r) {
    return nlohmann::json{
        {"node", r.node_id},
        {"arranged_by", r.arranged_by},
        {"requested_unit", r.requested_unit},
        {"constraint", size_json(r.constraint)},
        {"measured", size_json(r.measured)},
        {"arranged", rect_json(r.arranged)},
        {"content", rect_json(r.content)},
        {"box",
         {{"margin", edges_json(r.box.margin)},
          {"border", edges_json(r.box.border)},
          {"padding", edges_json(r.box.padding)}}},
        {"too_small", r.too_small},
        {"clipped", r.clipped},
        {"overflow", overflow_json(r.overflow)},
        {"cause", to_string(r.cause)},
        {"source_location",
         r.source_location.empty() ? nlohmann::json(nullptr)
                                   : nlohmann::json(r.source_location)},
        {"epoch", r.epoch},
        {"pass", r.pass}};
}

void LayoutRecorder::record(LayoutRecord r) { records_.push_back(std::move(r)); }

nlohmann::json LayoutRecorder::to_json(std::uint64_t epoch,
                                       std::uint32_t pass) const {
    nlohmann::json records = nlohmann::json::array();
    for (const LayoutRecord& r : records_) {
        records.push_back(layout::to_json(r));
    }
    return nlohmann::json{
        {"epoch", epoch}, {"pass", pass}, {"records", std::move(records)}};
}

} // namespace avui::layout
