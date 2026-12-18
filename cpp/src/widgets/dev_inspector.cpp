// Dev-inspector overlay widget implementation — see dev_inspector.hpp.

#include <avui/widgets/dev_inspector.hpp>

#include <avui/widget/widget_tree.hpp>

#include <avui/core/state.hpp>
#include <avui/render/canvas.hpp>
#include <avui/tags/predicate.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/width.hpp>

#include <algorithm>
#include <utility>

namespace avui::widgets {

namespace {

constexpr std::size_t kMaxPaintRows = 64;

const char *kViewChoices[] = {
    "tree",     "tags",   "styles",        "layout",    "focus", "providers",
    "bindings", "events", "invalidations", "oversight", "all"};

bool is_view_choice(std::string_view value) {
  for (const char *choice : kViewChoices) {
    if (value == choice) {
      return true;
    }
  }
  return false;
}

std::string check_view(const std::string &value) {
  if (!is_view_choice(value)) {
    throw PropertyError("dev-inspector.view: unknown view '" + value + "'");
  }
  return value;
}

std::string check_bounded(const std::string &value,
                          std::string_view parameter) {
  if (value.size() > 256 || value.find('\0') != std::string::npos) {
    throw PropertyError("dev-inspector." + std::string(parameter) +
                        ": value must be bounded text without NUL");
  }
  return value;
}

std::string check_query(const std::string &value) {
  check_bounded(value, "filter");
  const std::string text =
      !value.empty() && value.front() == '@' ? value.substr(1) : value;
  const tags::CompileResult compiled = tags::compile_query(text, nullptr);
  if (!compiled.ok()) {
    throw PropertyError(
        text::sanitize("dev-inspector.filter: invalid tag query: " +
                       (compiled.diagnostics.empty()
                            ? std::string("invalid query")
                            : compiled.diagnostics.front().message)));
  }
  return value;
}

std::vector<std::string> paint_rows(const control::InspectorSnapshot &snapshot,
                                    std::string_view view) {
  std::string header = "inspector view=";
  header += std::string(view);
  header += snapshot.truncated ? " TRUNCATED" : "";
  std::vector<std::string> rows{header};
  const std::size_t budget = kMaxPaintRows - rows.size();
  if (view == "oversight") {
    rows.push_back(
        "sessions=" + std::to_string(snapshot.oversight_sessions.size()) +
        " audit=" + std::to_string(snapshot.oversight_records.size()));
    for (const auto &entry : snapshot.oversight_sessions) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      rows.push_back(entry.identifier + " " + entry.state +
                     " grants=" + std::to_string(entry.grants.size()) +
                     " pending=" + std::to_string(entry.pending_approvals));
    }
    return rows;
  }
  if (view == "tree" || view == "all") {
    for (const auto &entry : snapshot.tree) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      rows.push_back(std::string(entry.depth * 2, ' ') + entry.identifier +
                     " " + entry.widget_type + " [" + entry.lifecycle + "]" +
                     (entry.focused ? " *" : ""));
    }
  } else if (view == "tags") {
    // The telemetry lane renders first so it stays visible under a full tag
    // view; the per-widget rows fill the remaining budget.
    rows.push_back(
        "telemetry labels=" + std::to_string(snapshot.telemetry_labels.size()) +
        " omitted=" + std::to_string(snapshot.telemetry_labels_omitted));
    for (const std::string &label : snapshot.telemetry_labels) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      rows.push_back(label);
    }
    for (const auto &entry : snapshot.tags) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      std::string tags;
      for (std::size_t index = 0; index < entry.tags.size(); ++index) {
        if (index > 0) {
          tags += ",";
        }
        tags += entry.tags[index].first;
      }
      rows.push_back(entry.identifier + ": " + (tags.empty() ? "-" : tags));
    }
  } else if (view == "styles") {
    for (const auto &entry : snapshot.styles) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      rows.push_back(entry.identifier + " <- " + entry.why.winner);
    }
  } else if (view == "layout") {
    for (const auto &entry : snapshot.layout) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      rows.push_back(
          entry.identifier + ": " +
          (entry.why.has_value() ? entry.why->explanation : "(no record)"));
    }
  } else if (view == "focus") {
    if (snapshot.focus.empty()) {
      rows.push_back("(no selected focusable node)");
    }
    for (const auto &entry : snapshot.focus) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      rows.push_back(entry.identifier +
                     " tab=" + std::to_string(entry.tab_index) +
                     (entry.focused ? " FOCUSED" : ""));
    }
  } else if (view == "providers") {
    if (snapshot.providers.empty()) {
      rows.push_back("(no providers attached)");
    }
    for (const auto &entry : snapshot.providers) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      rows.push_back(entry.identifier + " " + entry.status +
                     " samples=" + std::to_string(entry.samples) +
                     " failures=" + std::to_string(entry.failures));
    }
  } else if (view == "bindings") {
    if (snapshot.bindings.empty()) {
      rows.push_back("(no bindings attached)");
    }
    for (const auto &entry : snapshot.bindings) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      rows.push_back(entry.identifier + " " + (entry.enabled ? "on" : "off") +
                     " errors=" + std::to_string(entry.errors) +
                     (entry.sensitive ? " [REDACTED]" : ""));
    }
  } else if (view == "events") {
    if (snapshot.events.empty()) {
      rows.push_back("(no trace buffer wired)");
    }
    for (const auto &entry : snapshot.events) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      rows.push_back(std::to_string(entry.sequence) + " " + entry.stage + " " +
                     entry.trace_id);
    }
  } else if (view == "invalidations") {
    if (snapshot.invalidations.empty()) {
      rows.push_back("(no invalidations recorded)");
    }
    for (const auto &entry : snapshot.invalidations) {
      if (rows.size() >= kMaxPaintRows) {
        break;
      }
      rows.push_back(std::to_string(entry.sequence) + " " +
                     entry.invalidation_class + " " +
                     (entry.widget_id.empty() ? "-" : entry.widget_id));
    }
  }
  return rows;
}

} // namespace

DevInspectorWidget::DevInspectorWidget(WidgetConfig config,
                                       control::DevInspectorModel *model)
    : Widget(std::move(config)), model_(model),
      view_(&properties(), "view",
            [&] {
              PropertyDeclaration<std::string> declaration;
              declaration.initial = "all";
              declaration.normalize = check_view;
              declaration.invalidation = InvalidationClass::Paint;
              declaration.config_eligible = true;
              return declaration;
            }()),
      filter_(&properties(), "filter",
              [&] {
                PropertyDeclaration<std::string> declaration;
                declaration.initial = "";
                declaration.normalize = check_query;
                declaration.invalidation = InvalidationClass::Paint;
                declaration.config_eligible = true;
                return declaration;
              }()),
      selected_(&properties(), "selected", [&] {
        PropertyDeclaration<std::string> declaration;
        declaration.initial = "";
        declaration.normalize = [](const std::string &value) {
          return check_bounded(value, "selected");
        };
        declaration.invalidation = InvalidationClass::Paint;
        declaration.config_eligible = true;
        return declaration;
      }()) {
  const auto on_change = [this]() { refresh(); };
  observer_ids_.push_back(view_.add_erased_observer(on_change));
  observer_ids_.push_back(filter_.add_erased_observer(on_change));
  observer_ids_.push_back(selected_.add_erased_observer(on_change));
}

bool DevInspectorWidget::set_model(control::DevInspectorModel *model) {
  if (model == model_) {
    return false;
  }
  model_ = model;
  snapshot_.reset();
  if (model_ != nullptr) {
    refresh();
  }
  return true;
}

bool DevInspectorWidget::set_view(std::string_view value) {
  return view_.set(check_view(std::string(value)));
}

bool DevInspectorWidget::set_filter(std::string_view value) {
  return filter_.set(check_query(std::string(value)));
}

bool DevInspectorWidget::set_selected(std::string_view value) {
  return selected_.set(check_bounded(std::string(value), "selected"));
}

bool DevInspectorWidget::refresh() {
  if (model_ == nullptr) {
    return false;
  }
  if (view_.get() == "oversight") {
    snapshot_ = std::make_unique<const control::InspectorSnapshot>(
        model_->session_oversight());
  } else {
    std::string selected = selected_.get();
    if (selected.empty()) {
      const auto roots = tree()->base_roots();
      if (!roots.empty()) {
        selected = std::string(roots.front()->id());
      }
    }
    try {
      snapshot_ = std::make_unique<const control::InspectorSnapshot>(
          model_->node_views(selected, filter_.get()));
    } catch (const control::InspectorError &) {
      if (filter_.get().empty()) {
        throw;
      }
      snapshot_ = std::make_unique<const control::InspectorSnapshot>(
          model_->node_views(selected, ""));
    }
  }
  mark_invalidated(InvalidationClass::Paint);
  return true;
}

bool DevInspectorWidget::select_at(const Point &point) {
  if (model_ == nullptr) {
    return false;
  }
  const control::HitTestSelection selection = model_->hit_test(point);
  if (!selection.hit) {
    return false;
  }
  return set_selected(selection.widget_id);
}

void DevInspectorWidget::on_mount() { refresh(); }

void DevInspectorWidget::on_dispose() {
  snapshot_.reset();
  model_ = nullptr;
  Widget::on_dispose();
}

Size DevInspectorWidget::on_measure(layout::LayoutContext &ctx,
                                    Size available) {
  (void)ctx;
  const std::size_t rows =
      snapshot_ != nullptr ? paint_rows(*snapshot_, view_.get()).size() : 1;
  return Size{static_cast<int>(std::min<std::size_t>(
                  std::max<std::size_t>(available.width, 1), 80)),
              static_cast<int>(std::min<std::size_t>(
                  std::max<std::size_t>(rows + 1, 1),
                  std::max<std::size_t>(available.height, 1)))};
}

void DevInspectorWidget::on_paint(Painter &painter) const {
  const Rect content = content_rect();
  if (content.size.width <= 0 || content.size.height <= 0) {
    return;
  }
  const Style style = resolved_style();
  if (snapshot_ == nullptr) {
    painter.write_text(content.origin,
                       "dev-inspector: no snapshot (waiting for refresh)",
                       style);
    return;
  }
  const auto rows = paint_rows(*snapshot_, view_.get());
  int offset = 0;
  for (const std::string &row : rows) {
    if (offset >= content.size.height) {
      break;
    }
    painter.write_text(Point{content.origin.x, content.origin.y + offset}, row,
                       style);
    ++offset;
  }
}

nlohmann::json DevInspectorWidget::inspect() const {
  nlohmann::json output = Widget::inspect();
  output["accessible_name"] = "developer inspector";
  nlohmann::json inspector = {
      {"snapshotSchema", control::kInspectorSchema},
      {"view", view_.get()},
      {"filter", filter_.get()},
      {"selected", selected_.get().empty() ? nlohmann::json(nullptr)
                                           : nlohmann::json(selected_.get())}};
  inspector["snapshot"] =
      snapshot_ != nullptr ? snapshot_->to_json() : nlohmann::json(nullptr);
  output["inspector"] = std::move(inspector);
  return output;
}

} // namespace avui::widgets
