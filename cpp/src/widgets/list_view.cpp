// ListView implementation — file 05 §6.2.6 (AVUI-WID-017).
#include <avui/widgets/list_view.hpp>

#include <algorithm>
#include <cctype>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <utility>
#include <variant>

#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

constexpr std::int64_t kTypeaheadResetMs = 1000;

struct SafeLine {
    std::string text;
    bool truncated = false;
};

void saturating_increment(std::uint64_t& value) noexcept {
    if (value != std::numeric_limits<std::uint64_t>::max()) {
        ++value;
    }
}

std::int64_t saturating_row_delta(RowIndex row, std::int64_t delta) noexcept {
    const std::int64_t base = static_cast<std::int64_t>(row);
    if (delta > 0 && delta > std::numeric_limits<std::int64_t>::max() - base) {
        return std::numeric_limits<std::int64_t>::max();
    }
    if (delta < 0 && delta < std::numeric_limits<std::int64_t>::min() + base) {
        return std::numeric_limits<std::int64_t>::min();
    }
    return base + delta;
}

std::int64_t wheel_rows(std::int64_t delta) noexcept {
    constexpr std::int64_t kRows = 3;
    if (delta > std::numeric_limits<std::int64_t>::max() / kRows) {
        return std::numeric_limits<std::int64_t>::min();
    }
    if (delta < std::numeric_limits<std::int64_t>::min() / kRows) {
        return std::numeric_limits<std::int64_t>::max();
    }
    return -(delta * kRows);
}

SafeLine safe_line(std::string_view value, std::size_t max_bytes) {
    std::size_t input_end = 0;
    while (input_end < value.size() && input_end < max_bytes) {
        const text::DecodeResult decoded = text::decode_one(value, input_end);
        const std::size_t length = decoded.length == 0 ? 1 : decoded.length;
        if (length > max_bytes - input_end) {
            break;
        }
        input_end += length;
    }
    std::string out = text::sanitize(value.substr(0, input_end));
    std::replace(out.begin(), out.end(), '\n', ' ');
    std::replace(out.begin(), out.end(), '\r', ' ');
    if (out.size() <= max_bytes) {
        return {std::move(out), input_end < value.size()};
    }
    std::size_t end = 0;
    for (const auto& cluster : text::grapheme_clusters(out)) {
        const std::size_t next = cluster.byte_offset + cluster.byte_length;
        if (next > max_bytes) {
            break;
        }
        end = next;
    }
    out.resize(end);
    return {std::move(out), true};
}

std::string ascii_fold(std::string_view value) {
    std::string out(value);
    for (char& c : out) {
        const auto byte = static_cast<unsigned char>(c);
        if (byte < 0x80) {
            c = static_cast<char>(std::tolower(byte));
        }
    }
    return out;
}

std::string ascii_fold_regex(std::string_view value) {
    std::string out;
    out.reserve(value.size());
    bool escaped = false;
    for (const char c : value) {
        if (escaped) {
            out.push_back(c);
            escaped = false;
        } else if (c == '\\') {
            out.push_back(c);
            escaped = true;
        } else {
            const auto byte = static_cast<unsigned char>(c);
            out.push_back(byte < 0x80 ? static_cast<char>(std::tolower(byte))
                                      : c);
        }
    }
    return out;
}

bool has_ascii_upper(std::string_view value) {
    return std::any_of(value.begin(), value.end(),
                       [](char c) { return c >= 'A' && c <= 'Z'; });
}

std::vector<char32_t> code_points(std::string_view value) {
    std::vector<char32_t> out;
    std::size_t offset = 0;
    while (offset < value.size()) {
        const text::DecodeResult decoded = text::decode_one(value, offset);
        if (decoded.status != text::DecodeStatus::Ok) {
            out.push_back(text::kReplacementChar);
            offset += decoded.length == 0 ? 1 : decoded.length;
        } else {
            out.push_back(decoded.code_point);
            offset += decoded.length;
        }
    }
    return out;
}

bool natural_less(std::string_view left_value, std::string_view right_value) {
    const auto left = code_points(left_value);
    const auto right = code_points(right_value);
    std::size_t a = 0;
    std::size_t b = 0;
    while (a < left.size() && b < right.size()) {
        const bool left_digit = left[a] >= U'0' && left[a] <= U'9';
        const bool right_digit = right[b] >= U'0' && right[b] <= U'9';
        if (left_digit && right_digit) {
            std::size_t a_end = a;
            std::size_t b_end = b;
            while (a_end < left.size() && left[a_end] >= U'0' &&
                   left[a_end] <= U'9') {
                ++a_end;
            }
            while (b_end < right.size() && right[b_end] >= U'0' &&
                   right[b_end] <= U'9') {
                ++b_end;
            }
            std::size_t a_sig = a;
            std::size_t b_sig = b;
            while (a_sig + 1 < a_end && left[a_sig] == U'0') {
                ++a_sig;
            }
            while (b_sig + 1 < b_end && right[b_sig] == U'0') {
                ++b_sig;
            }
            if (a_end - a_sig != b_end - b_sig) {
                return a_end - a_sig < b_end - b_sig;
            }
            for (std::size_t i = 0; i < a_end - a_sig; ++i) {
                if (left[a_sig + i] != right[b_sig + i]) {
                    return left[a_sig + i] < right[b_sig + i];
                }
            }
            if (a_end - a != b_end - b) {
                return a_end - a < b_end - b;
            }
            a = a_end;
            b = b_end;
            continue;
        }
        if (left[a] != right[b]) {
            return left[a] < right[b];
        }
        ++a;
        ++b;
    }
    return left.size() < right.size();
}

bool fuzzy_match(std::string_view text_value, std::string_view query_value,
                 bool sensitive) {
    const std::string text =
        sensitive ? std::string(text_value) : ascii_fold(text_value);
    const std::string query =
        sensitive ? std::string(query_value) : ascii_fold(query_value);
    std::size_t query_at = 0;
    for (std::size_t index = 0; index < text.size() && query_at < query.size();
         ++index) {
        if (text[index] == query[query_at]) {
            ++query_at;
        }
    }
    return query_at == query.size();
}

std::string command_error(std::string_view action, std::string_view detail) {
    return "list-view." + std::string(action) + ": " + std::string(detail);
}

} // namespace

bool ItemRendererRegistry::add(std::string name, Renderer renderer,
                               bool overwrite) {
    if (name.size() > kMaxItemRendererNameBytes ||
        !commands::valid_command_id(name) || !renderer) {
        saturating_increment(rejected_);
        return false;
    }
    const auto found = renderers_.find(name);
    if (found != renderers_.end() && !overwrite) {
        saturating_increment(rejected_);
        return false;
    }
    if (found == renderers_.end() && renderers_.size() >= kMaxItemRenderers) {
        saturating_increment(rejected_);
        return false;
    }
    renderers_[std::move(name)] = std::move(renderer);
    return true;
}

const ItemRendererRegistry::Renderer*
ItemRendererRegistry::lookup(std::string_view name) const {
    if (name.size() > kMaxItemRendererNameBytes) {
        return nullptr;
    }
    const auto found = renderers_.find(std::string(name));
    return found == renderers_.end() ? nullptr : &found->second;
}

std::vector<std::string> ItemRendererRegistry::names() const {
    std::vector<std::string> out;
    out.reserve(renderers_.size());
    for (const auto& [name, renderer] : renderers_) {
        (void)renderer;
        out.push_back(name);
    }
    return out;
}

WidgetConfig ListView::list_config(WidgetConfig config) {
    if (config.type_name == "Widget") {
        config.type_name = "ListView";
    }
    if (config.style_role.empty()) {
        config.style_role = "listbox";
    }
    config.focusable = true;
    return config;
}

ListView::ListView(WidgetConfig config)
    : ListView(config,
               std::make_shared<data::KeyedListModel>(
                   (config.id.empty() ? "list-view" : config.id) + ".model",
                   "id")) {}

ListView::ListView(WidgetConfig config,
                   std::shared_ptr<data::KeyedListModel> owned_model)
    : ListView(std::move(config), *owned_model) {
    owned_model_ = std::move(owned_model);
}

ListView::ListView(WidgetConfig config, data::KeyedListModel& model)
    : DataWidget(list_config(std::move(config))), owned_model_(), model_(model),
      selection_mode_(
          &properties(), "selection",
          [] {
              PropertyDeclaration<std::string> declaration;
              declaration.initial = "single";
              declaration.invalidation = InvalidationClass::Semantics;
              declaration.normalize = [](const std::string& value) {
                  if (value != "none" && value != "single" &&
                      value != "multi") {
                      throw PropertyError("list-view.selection: expected none, "
                                          "single, or multi");
                  }
                  return value;
              };
              declaration.config_eligible = true;
              return declaration;
          }()),
      sort_(&properties(), "sort",
            [] {
                PropertyDeclaration<std::string> declaration;
                declaration.initial = "none";
                declaration.invalidation = InvalidationClass::Measure;
                declaration.normalize = [](const std::string& value) {
                    if (value != "none" && value != "asc" && value != "desc" &&
                        value != "natural") {
                        throw PropertyError("list-view.sort: expected none, "
                                            "asc, desc, or natural");
                    }
                    return value;
                };
                declaration.config_eligible = true;
                return declaration;
            }()),
      filter_(&properties(), "filter",
              [this] {
                  PropertyDeclaration<std::string> declaration;
                  declaration.invalidation = InvalidationClass::Measure;
                  declaration.normalize = [this](const std::string& value) {
                      SafeLine selected =
                          safe_line(value, kMaxListFilterBytes);
                      if (selected.truncated) {
                          saturating_increment(truncated_filter_inputs_);
                      }
                      return std::move(selected.text);
                  };
                  declaration.config_eligible = true;
                  return declaration;
              }()),
      filter_mode_(&properties(), "filter_mode",
                   [] {
                       PropertyDeclaration<std::string> declaration;
                       declaration.initial = "substring";
                       declaration.invalidation = InvalidationClass::Measure;
                       declaration.normalize = [](const std::string& value) {
                           if (value != "regex" && value != "substring" &&
                               value != "fuzzy") {
                               throw PropertyError(
                                   "list-view.filter_mode: expected regex, "
                                   "substring, or fuzzy");
                           }
                           return value;
                       };
                       declaration.config_eligible = true;
                       return declaration;
                   }()),
      filter_case_(&properties(), "filter_case",
                   [] {
                       PropertyDeclaration<std::string> declaration;
                       declaration.initial = "smart";
                       declaration.invalidation = InvalidationClass::Measure;
                       declaration.normalize = [](const std::string& value) {
                           if (value != "smart" && value != "sensitive" &&
                               value != "insensitive") {
                               throw PropertyError(
                                   "list-view.filter_case: expected smart, "
                                   "sensitive, or insensitive");
                           }
                           return value;
                       };
                       declaration.config_eligible = true;
                       return declaration;
                   }()),
      show_count_(&properties(), "show_count",
                  [] {
                      PropertyDeclaration<bool> declaration;
                      declaration.invalidation = InvalidationClass::Measure;
                      declaration.config_eligible = true;
                      return declaration;
                  }()),
      empty_text_(&properties(), "empty_text",
                  [this] {
                      PropertyDeclaration<std::string> declaration;
                      declaration.initial = kEmptyPlaceholder;
                      declaration.invalidation = InvalidationClass::Paint;
                      declaration.normalize = [this](const std::string& value) {
                          SafeLine selected = safe_line(value, 256);
                          if (selected.truncated) {
                              saturating_increment(
                                  truncated_empty_text_inputs_);
                          }
                          return std::move(selected.text);
                      };
                      declaration.config_eligible = true;
                      return declaration;
                  }()),
      item_renderer_(&properties(), "item_renderer", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [](const std::string& value) {
              if (value.size() > kMaxItemRendererNameBytes ||
                  (!value.empty() && !commands::valid_command_id(value))) {
                  throw PropertyError("list-view.item_renderer: expected a "
                                      "registered namespaced renderer");
              }
              return value;
          };
          declaration.config_eligible = true;
          return declaration;
      }()) {
    declare_interaction_dimension("cursor", {"none", "present"}, "none");
    declare_interaction_dimension("selected", {"none", "some"}, "none");
    declare_persistence_field(PersistenceField{
        "cursor_key", "object", nullptr, Sensitivity::Public, {}});
    declare_persistence_field(PersistenceField{"selection_keys",
                                               "array",
                                               nlohmann::json::array(),
                                               Sensitivity::Public,
                                               {}});

    selection_mode_.add_observer([this](const std::string&,
                                        const std::string& value) {
        selection_mode_value_ = value == "none"    ? ListSelectionMode::None
                                : value == "multi" ? ListSelectionMode::Multi
                                                   : ListSelectionMode::Single;
        if (selection_mode_value_ == ListSelectionMode::None) {
            clear_selection();
        } else if (selection_mode_value_ == ListSelectionMode::Single &&
                   selection_.size() > 1) {
            const auto keys = selection_.keys();
            selection_.clear();
            selection_.select(keys.front());
            announce_selection();
        }
    });
    sort_.add_observer([this](const std::string&, const std::string& value) {
        sort_value_ = value == "asc"       ? ListSortMode::Asc
                      : value == "desc"    ? ListSortMode::Desc
                      : value == "natural" ? ListSortMode::Natural
                                           : ListSortMode::None;
        rebuild_index();
    });
    filter_.add_observer([this](const std::string&, const std::string&) {
        rebuild_index(true);
    });
    filter_mode_.add_observer(
        [this](const std::string&, const std::string& value) {
            filter_mode_value_ = value == "regex"   ? ListFilterMode::Regex
                                 : value == "fuzzy" ? ListFilterMode::Fuzzy
                                                    : ListFilterMode::Substring;
            rebuild_index(true);
        });
    filter_case_.add_observer([this](const std::string&,
                                     const std::string& value) {
        filter_case_value_ = value == "sensitive" ? ListFilterCase::Sensitive
                             : value == "insensitive"
                                 ? ListFilterCase::Insensitive
                                 : ListFilterCase::Smart;
        rebuild_index(true);
    });
    empty_text_.add_observer(
        [this](const std::string&, const std::string& value) {
            DataWidget::set_empty_text(value);
        });
    item_renderer_.add_observer(
        [this](const std::string&, const std::string&) { rebuild_index(); });
    show_count_.add_observer(
        [this](const bool&, const bool&) { keep_cursor_visible(); });
    model_subscription_ = model_.subscribe(
        [this](data::Model& changed) { note_model_change(changed); });
    seen_dropped_ = model_.buffer().dropped();
    DataWidget::set_empty_text(empty_text_.get());
    rebuild_index();
}

ListView::~ListView() {
    detach_runtime_services();
    if (model_subscription_ != 0) {
        model_.unsubscribe(model_subscription_);
    }
}

std::string ListView::mode_name(ListSelectionMode mode) {
    switch (mode) {
    case ListSelectionMode::None:
        return "none";
    case ListSelectionMode::Single:
        return "single";
    case ListSelectionMode::Multi:
        return "multi";
    }
    throw std::invalid_argument("list selection mode is invalid");
}

std::string ListView::mode_name(ListSortMode mode) {
    switch (mode) {
    case ListSortMode::None:
        return "none";
    case ListSortMode::Asc:
        return "asc";
    case ListSortMode::Desc:
        return "desc";
    case ListSortMode::Natural:
        return "natural";
    }
    throw std::invalid_argument("list sort mode is invalid");
}

std::string ListView::mode_name(ListFilterMode mode) {
    switch (mode) {
    case ListFilterMode::Regex:
        return "regex";
    case ListFilterMode::Substring:
        return "substring";
    case ListFilterMode::Fuzzy:
        return "fuzzy";
    }
    throw std::invalid_argument("list filter mode is invalid");
}

std::string ListView::mode_name(ListFilterCase mode) {
    switch (mode) {
    case ListFilterCase::Smart:
        return "smart";
    case ListFilterCase::Sensitive:
        return "sensitive";
    case ListFilterCase::Insensitive:
        return "insensitive";
    }
    throw std::invalid_argument("list filter case is invalid");
}

void ListView::set_selection_mode(ListSelectionMode mode) {
    selection_mode_.set(mode_name(mode));
}

void ListView::set_sort_mode(ListSortMode mode) { sort_.set(mode_name(mode)); }

void ListView::set_filter_mode(ListFilterMode mode) {
    filter_mode_.set(mode_name(mode));
}

void ListView::set_filter_case(ListFilterCase mode) {
    filter_case_.set(mode_name(mode));
}

nlohmann::json ListView::key_at(RowIndex row) const {
    return model_.at(indices_.at(row)).at(model_.declared_key());
}

std::optional<RowIndex>
ListView::find_visible_key(const nlohmann::json& key) const {
    for (std::size_t row = 0; row < indices_.size(); ++row) {
        if (model_.at(indices_[row]).at(model_.declared_key()) == key) {
            return static_cast<RowIndex>(row);
        }
    }
    return std::nullopt;
}

const nlohmann::json& ListView::record_at(RowIndex row) const {
    return model_.at(indices_.at(row));
}

std::string ListView::default_record_text(const nlohmann::json& record) const {
    if (record.is_object()) {
        for (const char* field : {"label", "value", "name", "text"}) {
            const auto found = record.find(field);
            if (found != record.end()) {
                return found->is_string() ? found->get<std::string>()
                                          : found->dump();
            }
        }
    }
    return record.is_string() ? record.get<std::string>() : record.dump();
}

std::string ListView::render_record(const nlohmann::json& record,
                                    std::string* error) const {
    std::string rendered;
    if (item_renderer_.get().empty()) {
        rendered = default_record_text(record);
    } else {
        const ItemRendererRegistry::Renderer* renderer =
            renderers_ != nullptr ? renderers_->lookup(item_renderer_.get())
                                  : nullptr;
        if (renderer == nullptr) {
            saturating_increment(renderer_failures_);
            if (error != nullptr) {
                *error =
                    "renderer '" + item_renderer_.get() + "' is not registered";
            }
            return "(renderer error)";
        }
        const ItemRendererRegistry::Renderer selected = *renderer;
        try {
            rendered = selected(record);
        } catch (const std::exception&) {
            saturating_increment(renderer_failures_);
            if (error != nullptr) {
                *error = "renderer '" + item_renderer_.get() + "' failed";
            }
            return "(renderer error)";
        } catch (...) {
            saturating_increment(renderer_failures_);
            if (error != nullptr) {
                *error = "renderer '" + item_renderer_.get() + "' failed";
            }
            return "(renderer error)";
        }
    }
    SafeLine selected = safe_line(rendered, kMaxListRenderedItemBytes);
    if (selected.truncated) {
        saturating_increment(truncated_rendered_items_);
    }
    return std::move(selected.text);
}

bool ListView::case_sensitive() const {
    return filter_case_value_ == ListFilterCase::Sensitive ||
           (filter_case_value_ == ListFilterCase::Smart &&
            has_ascii_upper(filter_.get()));
}

bool ListView::record_matches(std::string_view value,
                              const data::BudgetRegex* regex,
                              std::string* error) const {
    if (filter_.get().empty()) {
        return true;
    }
    if (filter_mode_value_ == ListFilterMode::Regex) {
        const std::string folded =
            case_sensitive() ? std::string(value) : ascii_fold(value);
        const data::BudgetRegex::MatchResult result = regex->search(folded);
        if (result.budget_exceeded) {
            if (error != nullptr) {
                *error = "filter pattern exceeded the per-item budget";
            }
            return false;
        }
        return result.matched;
    }
    if (filter_mode_value_ == ListFilterMode::Fuzzy) {
        return fuzzy_match(value, filter_.get(), case_sensitive());
    }
    if (case_sensitive()) {
        return value.find(filter_.get()) != std::string_view::npos;
    }
    return ascii_fold(value).find(ascii_fold(filter_.get())) !=
           std::string::npos;
}

void ListView::reconcile_identity() {
    const std::optional<nlohmann::json> previous_anchor = scroll_.key();
    const std::uint64_t seen_dropped = seen_dropped_;
    seen_dropped_ = model_.buffer().dropped();
    selection_.prune(
        [this](const nlohmann::json& key) { return model_.contains_key(key); });
    const auto key_at_row = [this](RowIndex row) { return key_at(row); };
    const auto find_key = [this](const nlohmann::json& key) {
        return find_visible_key(key);
    };
    std::optional<nlohmann::json> desired_cursor =
        hidden_cursor_key_.has_value() ? hidden_cursor_key_ : cursor_.key();
    if (desired_cursor.has_value() && !model_.contains_key(*desired_cursor)) {
        desired_cursor.reset();
        hidden_cursor_key_.reset();
    }
    const std::optional<RowIndex> desired_row =
        desired_cursor.has_value() ? find_visible_key(*desired_cursor)
                                   : std::nullopt;
    if (desired_row.has_value()) {
        cursor_.scroll_to(*desired_row, indices_.size(), key_at_row);
        hidden_cursor_key_.reset();
    } else {
        if (desired_cursor.has_value()) {
            hidden_cursor_key_ = std::move(desired_cursor);
        }
        cursor_.reanchor(indices_.size(), key_at_row, find_key);
    }
    scroll_.reanchor(indices_.size(), key_at_row, find_key);
    if (!indices_.empty() && !cursor_.key().has_value()) {
        cursor_.scroll_to(0, indices_.size(), key_at_row);
    }
    if (!indices_.empty() && !scroll_.key().has_value()) {
        scroll_.scroll_to(0, indices_.size(), key_at_row);
    }
    nlohmann::json evicted_anchor = nlohmann::json();
    if (previous_anchor.has_value() && !indices_.empty() &&
        !model_.contains_key(*previous_anchor) &&
        seen_dropped_ > seen_dropped) {
        evicted_anchor = *previous_anchor;
    }
    if (eviction_marker_.active() && !eviction_marker_.anchor_key().is_null() &&
        model_.contains_key(eviction_marker_.anchor_key())) {
        eviction_marker_.clear();
    }
    eviction_marker_.observe_update(
        evicted_anchor, seen_dropped_ - seen_dropped,
        pre_update_at_tail_ || at_tail(), indices_.empty());
    set_interaction("cursor", cursor_.key().has_value() ? "present" : "none");
    set_interaction("selected", selection_.empty() ? "none" : "some");
    keep_cursor_visible();
}

bool ListView::at_tail() const {
    if (indices_.empty()) {
        return true;
    }
    const std::int64_t viewport =
        std::max<std::int64_t>(
            1, static_cast<std::int64_t>(content_rect().size.height) -
                   (show_count_.get() ? 1 : 0));
    return static_cast<std::int64_t>(scroll_.row()) + viewport >=
           static_cast<std::int64_t>(indices_.size());
}

void ListView::note_scrolled() {
    eviction_marker_.observe_scroll(at_tail());
}

void ListView::rebuild_index(bool announce_filter_change) {
    std::vector<std::size_t> next_indices;
    filter_error_.clear();
    renderer_failed_ = false;
    const auto set_error = [this](std::string message) {
        SafeLine selected = safe_line(message, kMaxListDiagnosticBytes);
        filter_error_ = std::move(selected.text);
        if (selected.truncated) {
            saturating_increment(truncated_diagnostics_);
        }
    };
    data::BudgetRegex regex;
    const data::BudgetRegex* compiled_regex = nullptr;
    if (model_.size() > kMaxListIndexRows) {
        saturating_increment(index_rejections_);
        set_error("list-view index row ceiling exceeded (" +
                  std::to_string(model_.size()) + "/" +
                  std::to_string(kMaxListIndexRows) + ")");
    } else if (!filter_.get().empty() &&
               filter_mode_value_ == ListFilterMode::Regex) {
        data::BudgetRegex::CompileError error;
        const std::string pattern =
            case_sensitive() ? filter_.get() : ascii_fold_regex(filter_.get());
        if (!data::BudgetRegex::compile(pattern, regex, error)) {
            set_error("invalid filter at " + std::to_string(error.position) +
                      ": " + error.message);
        } else {
            compiled_regex = &regex;
        }
    }
    if (filter_error_.empty() && !item_renderer_.get().empty() && mounted() &&
        (renderers_ == nullptr ||
         renderers_->lookup(item_renderer_.get()) == nullptr)) {
        set_error("renderer '" + item_renderer_.get() +
                  "' is not registered");
        renderer_failed_ = true;
        saturating_increment(renderer_failures_);
    }
    const bool needs_rendered_index =
        !filter_.get().empty() || sort_value_ != ListSortMode::None;
    if (filter_error_.empty() && !needs_rendered_index) {
        next_indices.resize(model_.size());
        std::iota(next_indices.begin(), next_indices.end(), 0);
    } else if (filter_error_.empty()) {
        std::vector<std::pair<std::size_t, std::string>> projected;
        std::size_t projected_bytes = 0;
        for (std::size_t index = 0; index < model_.size(); ++index) {
            std::string error;
            std::string rendered = render_record(model_.at(index), &error);
            if (!error.empty()) {
                renderer_failed_ = true;
                set_error(std::move(error));
                break;
            }
            std::string match_error;
            if (!record_matches(rendered, compiled_regex, &match_error)) {
                if (!match_error.empty()) {
                    set_error(std::move(match_error));
                    break;
                }
                continue;
            }
            if (sort_value_ == ListSortMode::None) {
                next_indices.push_back(index);
                continue;
            }
            if (rendered.size() >
                kMaxListIndexTextBytes - projected_bytes) {
                saturating_increment(index_rejections_);
                set_error("list-view sort projection exceeds its " +
                          std::to_string(kMaxListIndexTextBytes) +
                          "-byte ceiling");
                break;
            }
            projected_bytes += rendered.size();
            projected.emplace_back(index, std::move(rendered));
        }
        if (filter_error_.empty() && sort_value_ != ListSortMode::None) {
            std::stable_sort(
                projected.begin(), projected.end(),
                [this](const auto& left, const auto& right) {
                if (sort_value_ == ListSortMode::Natural) {
                    return natural_less(left.second, right.second);
                }
                if (sort_value_ == ListSortMode::Desc) {
                    return right.second < left.second;
                }
                return left.second < right.second;
                });
            next_indices.reserve(projected.size());
            for (const auto& [index, text_value] : projected) {
                (void)text_value;
                next_indices.push_back(index);
            }
        }
    }
    indices_ = filter_error_.empty() ? std::move(next_indices)
                                     : std::vector<std::size_t>{};
    reconcile_identity();
    if (!filter_error_.empty()) {
        set_presentation_state(PresentationState::Error, {filter_error_});
    } else if (indices_.empty()) {
        set_presentation_state(PresentationState::Empty);
    } else {
        set_presentation_state(PresentationState::Normal);
    }
    if (announce_filter_change) {
        announce_filter();
    }
    mark_invalidated(InvalidationClass::Measure);
}

VisibleRange ListView::visible_range() const {
    const std::int64_t rows =
        std::max<std::int64_t>(0, content_rect().size.height -
                                      (show_count_.get() ? 1 : 0) -
                                      (eviction_marker_.active() ? 1 : 0));
    return compute_visible_range(indices_.size(), scroll_.row(), rows);
}

nlohmann::json ListView::capture_persistence_field(std::string_view key) const {
    if (key == "cursor_key") {
        const auto& cursor = cursor_identity();
        return cursor.has_value() ? nlohmann::json{{"key", *cursor}}
                                  : nlohmann::json(nullptr);
    }
    if (key == "selection_keys") {
        return selection_.keys();
    }
    return DataWidget::capture_persistence_field(key);
}

void ListView::restore_persistence_field(std::string_view key,
                                         const nlohmann::json& value) {
    if (key == "cursor_key") {
        if (value.is_null()) {
            return;
        }
        if (!value.is_object() || !value.contains("key")) {
            throw WidgetError(
                "list-view.persistence: cursor key must be {key: ...} or null");
        }
        const auto& restored = value["key"];
        if (model_.contains_key(restored)) {
            hidden_cursor_key_ = restored;
            reconcile_identity();
        }
        return;
    }
    if (key == "selection_keys") {
        if (!value.is_array()) {
            throw WidgetError(
                "list-view.persistence: selection keys must be an array");
        }
        if (value.size() > SelectionSet::kMaxSelections) {
            throw WidgetError(
                "list-view.persistence: selection key bound exceeded");
        }
        selection_.clear();
        for (const auto& restored : value) {
            if (model_.contains_key(restored)) {
                selection_.select(restored);
            }
        }
        set_interaction("selected", selection_.empty() ? "none" : "some");
        mark_invalidated(InvalidationClass::Paint);
        return;
    }
    DataWidget::restore_persistence_field(key, value);
}

void ListView::keep_cursor_visible() {
    if (indices_.empty() || !cursor_.key().has_value()) {
        return;
    }
    const std::int64_t viewport =
        std::max<std::int64_t>(1, content_rect().size.height -
                                      (show_count_.get() ? 1 : 0) -
                                      (eviction_marker_.active() ? 1 : 0));
    const RowIndex before = scroll_.row();
    const RowIndex cursor_row = cursor_.row();
    if (cursor_row < before) {
        scroll_.scroll_to(cursor_row, indices_.size(),
                          [this](RowIndex row) { return key_at(row); });
    } else if (cursor_row >= before + viewport) {
        scroll_.scroll_to(static_cast<std::int64_t>(cursor_row) - viewport + 1,
                          indices_.size(),
                          [this](RowIndex row) { return key_at(row); });
    }
    if (scroll_.row() != before) {
        note_scrolled();
    }
}

bool ListView::move_cursor(std::int64_t delta) {
    if (indices_.empty() || delta == 0) {
        return false;
    }
    const RowIndex before = cursor_.row();
    cursor_.scroll_to(saturating_row_delta(cursor_.row(), delta),
                      indices_.size(),
                      [this](RowIndex row) { return key_at(row); });
    hidden_cursor_key_.reset();
    keep_cursor_visible();
    set_interaction("cursor", "present");
    mark_invalidated(InvalidationClass::Paint);
    return cursor_.row() != before;
}

bool ListView::move_cursor_edge(bool end) {
    if (indices_.empty()) {
        return false;
    }
    const RowIndex before = cursor_.row();
    cursor_.scroll_to(end ? static_cast<std::int64_t>(indices_.size() - 1) : 0,
                      indices_.size(),
                      [this](RowIndex row) { return key_at(row); });
    hidden_cursor_key_.reset();
    keep_cursor_visible();
    mark_invalidated(InvalidationClass::Paint);
    return cursor_.row() != before;
}

bool ListView::move_cursor_page(std::int64_t pages) {
    const std::int64_t page = std::max<std::int64_t>(
        1, content_rect().size.height - (show_count_.get() ? 2 : 1));
    if ((pages > 0 &&
         pages > std::numeric_limits<std::int64_t>::max() / page) ||
        (pages < 0 &&
         pages < std::numeric_limits<std::int64_t>::min() / page)) {
        return move_cursor_edge(pages > 0);
    }
    return move_cursor(pages * page);
}

void ListView::announce_selection() {
    set_interaction("selected", selection_.empty() ? "none" : "some");
    if (mounted()) {
        emit_event("list.selection_changed", {{"keys", selection_.keys()},
                                              {"count", selection_.size()},
                                              {"mode", selection_mode_.get()}});
    }
    mark_invalidated(InvalidationClass::Semantics);
}

bool ListView::toggle_selection() {
    if (selection_mode_value_ == ListSelectionMode::None ||
        !cursor_.key().has_value()) {
        return false;
    }
    if (selection_mode_value_ == ListSelectionMode::Single) {
        const bool unchanged =
            selection_.size() == 1 && selection_.contains(*cursor_.key());
        selection_.clear();
        selection_.select(*cursor_.key());
        if (unchanged) {
            return false;
        }
    } else {
        bool selected = false;
        if (!selection_.toggle(*cursor_.key(), selected)) {
            diagnose(command_error("select", "selection bound reached"));
            return false;
        }
    }
    announce_selection();
    return true;
}

bool ListView::select_all() {
    if (selection_mode_value_ == ListSelectionMode::None || indices_.empty()) {
        return false;
    }
    selection_.clear();
    if (selection_mode_value_ == ListSelectionMode::Single) {
        selection_.select(*cursor_.key());
    } else {
        for (std::size_t row = 0; row < indices_.size(); ++row) {
            if (!selection_.select(key_at(static_cast<RowIndex>(row)))) {
                break;
            }
        }
    }
    announce_selection();
    return true;
}

bool ListView::clear_selection() {
    if (selection_.empty()) {
        return false;
    }
    selection_.clear();
    announce_selection();
    return true;
}

bool ListView::replace_selection(std::vector<nlohmann::json> keys) {
    if (keys.size() > SelectionSet::kMaxSelections) {
        throw WidgetError("list-view.selection: selection bound exceeded");
    }
    if (selection_mode_value_ == ListSelectionMode::None && !keys.empty()) {
        throw WidgetError("list-view.selection: selection is disabled");
    }
    if (selection_mode_value_ == ListSelectionMode::Single && keys.size() > 1) {
        throw WidgetError("list-view.selection: single mode accepts one key");
    }
    std::set<nlohmann::json> validated;
    for (const auto& key : keys) {
        if (!model_.contains_key(key)) {
            throw WidgetError("list-view.selection: key is unavailable");
        }
        if (!validated.insert(key).second) {
            throw WidgetError("list-view.selection: duplicate key");
        }
    }
    const std::vector<nlohmann::json> next(validated.begin(), validated.end());
    if (selection_.keys() == next) {
        return false;
    }
    selection_.clear();
    for (const auto& key : next) {
        selection_.select(key);
    }
    announce_selection();
    return true;
}

bool ListView::activate_cursor() {
    if (!cursor_.key().has_value() || !mounted()) {
        return false;
    }
    return emit_event("list.item_activated",
                      {{"key", *cursor_.key()},
                       {"record", record_at(cursor_.row())},
                       {"position", cursor_.row() + 1},
                       {"set_size", indices_.size()}});
}

bool ListView::click_row(RowIndex row) {
    if (row >= indices_.size()) {
        return false;
    }
    cursor_.scroll_to(row, indices_.size(),
                      [this](RowIndex at) { return key_at(at); });
    hidden_cursor_key_.reset();
    keep_cursor_visible();
    if (selection_mode_value_ != ListSelectionMode::None) {
        toggle_selection();
    }
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

void ListView::scroll_to(RowIndex row) {
    scroll_.scroll_to(row, indices_.size(),
                      [this](RowIndex at) { return key_at(at); });
    note_scrolled();
    mark_invalidated(InvalidationClass::Paint);
}

bool ListView::scroll_to_anchor(const nlohmann::json& key) {
    const auto row = find_visible_key(key);
    if (!row.has_value()) {
        return false;
    }
    scroll_to(*row);
    return true;
}

bool ListView::scroll_rows(std::int64_t delta) {
    if (indices_.empty() || delta == 0) {
        return false;
    }
    const RowIndex before = scroll_.row();
    scroll_.scroll_to(saturating_row_delta(scroll_.row(), delta),
                      indices_.size(),
                      [this](RowIndex row) { return key_at(row); });
    note_scrolled();
    mark_invalidated(InvalidationClass::Paint);
    return before != scroll_.row();
}

void ListView::reset_typeahead() {
    typeahead_.clear();
    typeahead_timer_.reset();
}

bool ListView::type_ahead(std::string inserted) {
    SafeLine selected = safe_line(inserted, kMaxListTypeaheadBytes);
    if (selected.truncated) {
        saturating_increment(truncated_typeahead_inputs_);
    }
    inserted = std::move(selected.text);
    if (inserted.empty() || indices_.empty()) {
        return false;
    }
    if (typeahead_.size() + inserted.size() > kMaxListTypeaheadBytes) {
        typeahead_.clear();
        saturating_increment(typeahead_resets_);
    }
    typeahead_ += inserted;
    if (scheduler_ != nullptr) {
        if (typeahead_timer_.has_value()) {
            scheduler_->cancel(*typeahead_timer_);
        }
        std::weak_ptr<int> guard = alive_;
        typeahead_timer_ = scheduler_->call_later(
            kTypeaheadResetMs,
            [this, guard] {
                if (!guard.expired()) {
                    reset_typeahead();
                }
            },
            widget_scope());
    }
    const std::string query = ascii_fold(typeahead_);
    for (std::size_t step = 1; step <= indices_.size(); ++step) {
        const RowIndex row = static_cast<RowIndex>(
            (static_cast<std::size_t>(cursor_.row()) + step) % indices_.size());
        const std::string text_value =
            ascii_fold(render_record(record_at(row)));
        if (text_value.compare(0, query.size(), query) == 0) {
            cursor_.scroll_to(row, indices_.size(),
                              [this](RowIndex at) { return key_at(at); });
            hidden_cursor_key_.reset();
            keep_cursor_visible();
            mark_invalidated(InvalidationClass::Paint);
            return true;
        }
    }
    return false;
}

void ListView::announce_filter() {
    if (mounted()) {
        emit_event(
            "list.filter_changed",
            {{"filter", filter_.get()},
             {"mode", filter_mode_.get()},
             {"case", filter_case_.get()},
             {"matched", indices_.size()},
             {"total", model_.size()},
             {"error", filter_error_.empty() ? nlohmann::json(nullptr)
                                             : nlohmann::json(filter_error_)}});
    }
}

void ListView::note_model_change(data::Model&) {
    // Tail-pinning is judged against the pre-update view (a viewport at the
    // newest record stays pinned across the eviction), with the post-update
    // view as the fallback.
    pre_update_at_tail_ = at_tail();
    rebuild_index();
}

void ListView::paint_content(Painter& painter) const {
    const Rect content = content_rect();
    if (content.empty()) {
        return;
    }
    painter.fill(content, resolved_style());
    const VisibleRange range = visible_range();
    const std::int32_t marker_offset = eviction_marker_.active() ? 1 : 0;
    if (marker_offset != 0) {
        Style marker_style = resolved_part_style("eviction");
        marker_style.attrs = marker_style.attrs.with(Attr::Dim);
        painter.write_text(
            Point{content.origin.x, content.origin.y},
            ellipsize(kEvictionMarkerText, content.size.width,
                      layout::EllipsisPlacement::End),
            marker_style);
    }
    for (RowIndex row = range.first; row < range.end(); ++row) {
        const std::int32_t y = content.origin.y + marker_offset +
                               static_cast<std::int32_t>(row - range.first);
        std::string error;
        const std::string full = render_record(record_at(row), &error);
        const std::string visible =
            ellipsize(full, content.size.width, layout::EllipsisPlacement::End);
        Style style = resolved_style();
        if (selection_.contains(key_at(row))) {
            Style selected = resolved_part_style("selected");
            selected.attrs = selected.attrs.with(Attr::Reverse);
            style = style.merge(selected);
        }
        if (cursor_.key().has_value() && row == cursor_.row()) {
            Style cursor_style = resolved_part_style("cursor");
            cursor_style.attrs = cursor_style.attrs.with(Attr::Underline);
            style = style.merge(cursor_style);
        }
        painter.write_text(Point{content.origin.x, y}, visible, style);

        if (!filter_.get().empty() &&
            filter_mode_value_ == ListFilterMode::Substring) {
            const std::string haystack =
                case_sensitive() ? full : ascii_fold(full);
            const std::string needle =
                case_sensitive() ? filter_.get() : ascii_fold(filter_.get());
            const std::size_t found = haystack.find(needle);
            if (found != std::string::npos) {
                const std::uint32_t cell =
                    text::text_width(std::string_view(full).substr(0, found));
                const std::string match = std::string(full.substr(
                    found, std::min(needle.size(), full.size() - found)));
                if (cell < static_cast<std::uint32_t>(content.size.width) &&
                    cell + text::text_width(match) <=
                        static_cast<std::uint32_t>(content.size.width)) {
                    Style match_style = resolved_part_style("match");
                    match_style.attrs = match_style.attrs.with(Attr::Underline);
                    painter.write_text(
                        Point{content.origin.x +
                                  static_cast<std::int32_t>(cell),
                              y},
                        match, style.merge(match_style));
                }
            }
        } else if (!filter_.get().empty()) {
            Style match_style = resolved_part_style("match");
            match_style.attrs = match_style.attrs.with(Attr::Underline);
            painter.write_text(Point{content.origin.x, y}, visible,
                               style.merge(match_style));
        }
    }
    if (show_count_.get() && content.size.height > 0) {
        std::string count = std::to_string(indices_.size()) + "/" +
                            std::to_string(model_.size());
        if (model_.buffer().dropped() != 0) {
            count += " · " + std::to_string(model_.buffer().dropped()) +
                     " dropped";
        }
        if (model_.malformed_count() != 0) {
            count += " · " + std::to_string(model_.malformed_count()) +
                     " malformed";
        }
        Style count_style = resolved_part_style("count");
        count_style.attrs = count_style.attrs.with(Attr::Dim);
        painter.write_text(Point{content.origin.x, content.bottom() - 1},
                           ellipsize(count, content.size.width,
                                     layout::EllipsisPlacement::End),
                           count_style);
    }
}

void ListView::on_enter_presentation_state(PresentationState state) {
    if (state == PresentationState::Empty) {
        cursor_.scroll_to(0, 0, {});
        scroll_.scroll_to(0, 0, {});
        set_interaction("cursor", "none");
        if (model_.size() == 0) {
            hidden_cursor_key_.reset();
            selection_.clear();
            set_interaction("selected", "none");
        }
    }
}

Size ListView::on_measure(layout::LayoutContext&, Size available) {
    return available;
}

void ListView::on_arrange(layout::LayoutContext&, Rect) {
    keep_cursor_visible();
}

void ListView::diagnose(std::string message) const {
    if (tree() != nullptr) {
        tree()->diagnose(std::move(message));
    }
}

void ListView::register_commands() {
    if (commands_ == nullptr) {
        return;
    }
    const auto ensure = [this](std::string id, std::string title,
                               std::vector<commands::ArgField> schema = {}) {
        if (!commands_->is_registered(id)) {
            commands_->register_command(std::move(id), std::move(title),
                                        std::move(schema));
        }
    };
    ensure("list.cursor_move", "Move list cursor",
           {{"delta", commands::ArgKind::Integer, true}});
    ensure("list.cursor_next", "Move list cursor forward",
           {{"count", commands::ArgKind::Integer, false}});
    ensure("list.cursor_prev", "Move list cursor backward",
           {{"count", commands::ArgKind::Integer, false}});
    ensure("list.cursor_home", "Move list cursor to first item",
           {{"count", commands::ArgKind::Integer, false}});
    ensure("list.cursor_end", "Move list cursor to last item",
           {{"count", commands::ArgKind::Integer, false}});
    ensure("list.cursor_page", "Move list cursor by pages",
           {{"delta", commands::ArgKind::Integer, true}});
    ensure("list.cursor_edge", "Move list cursor to edge",
           {{"edge", commands::ArgKind::String, true}});
    ensure("list.select_toggle", "Toggle list selection");
    ensure("list.select_all", "Select all list items");
    ensure("list.select_clear", "Clear list selection");
    ensure("list.filter", "Filter list",
           {{"query", commands::ArgKind::String, true}});
    ensure("list.filter_clear", "Clear list filter");
    ensure("list.sort_cycle", "Cycle list sorting");
    ensure("model.export", "Export model content", model_export_command_schema());

    std::weak_ptr<int> guard = alive_;
    const auto add = [this,
                      guard](std::string id, commands::CommandHandler handler,
                             commands::EnabledPredicate enabled = nullptr) {
        commands::EnabledPredicate guarded_enabled;
        if (enabled) {
            guarded_enabled = [guard, enabled = std::move(enabled)](
                                  const commands::CommandContext& context) {
                return !guard.expired() && enabled(context);
            };
        }
        command_handlers_.push_back(commands_->add_handler(
            std::move(id), commands::HandlerTier::WidgetLocal,
            std::string(this->id()), std::move(guarded_enabled),
            [guard, handler = std::move(handler)](
                const commands::CommandContext& context) {
                if (guard.expired()) {
                    return commands::CommandResult::failed(
                        "list view was destroyed");
                }
                return handler(context);
            }));
    };
    const auto has_items = [this](const commands::CommandContext&) {
        return !indices_.empty();
    };
    add(
        "list.cursor_move",
        [this](const commands::CommandContext& context) {
            move_cursor(context.args.value<std::int64_t>("delta", 0));
            return commands::CommandResult::completed();
        },
        has_items);
    const auto count = [](const commands::CommandContext& context,
                          std::string_view command)
        -> std::variant<std::int64_t, commands::CommandResult> {
        const std::int64_t value =
            context.args.value<std::int64_t>("count", 1);
        if (value < 0) {
            return commands::CommandResult::failed(
                "list-view." + std::string(command) +
                ": count must be an unsigned integer");
        }
        return value;
    };
    add(
        "list.cursor_next",
        [this, count](const commands::CommandContext& context) {
            const auto selected = count(context, "cursor_next");
            if (std::holds_alternative<commands::CommandResult>(selected)) {
                return std::get<commands::CommandResult>(selected);
            }
            move_cursor(std::get<std::int64_t>(selected));
            return commands::CommandResult::completed();
        },
        has_items);
    add(
        "list.cursor_prev",
        [this, count](const commands::CommandContext& context) {
            const auto selected = count(context, "cursor_prev");
            if (std::holds_alternative<commands::CommandResult>(selected)) {
                return std::get<commands::CommandResult>(selected);
            }
            move_cursor(-std::get<std::int64_t>(selected));
            return commands::CommandResult::completed();
        },
        has_items);
    add(
        "list.cursor_home",
        [this, count](const commands::CommandContext& context) {
            const auto selected = count(context, "cursor_home");
            if (std::holds_alternative<commands::CommandResult>(selected)) {
                return std::get<commands::CommandResult>(selected);
            }
            move_cursor_edge(false);
            return commands::CommandResult::completed();
        },
        has_items);
    add(
        "list.cursor_end",
        [this, count](const commands::CommandContext& context) {
            const auto selected = count(context, "cursor_end");
            if (std::holds_alternative<commands::CommandResult>(selected)) {
                return std::get<commands::CommandResult>(selected);
            }
            move_cursor_edge(true);
            return commands::CommandResult::completed();
        },
        has_items);
    add(
        "list.cursor_page",
        [this](const commands::CommandContext& context) {
            move_cursor_page(context.args.value<std::int64_t>("delta", 0));
            return commands::CommandResult::completed();
        },
        has_items);
    add(
        "list.cursor_edge",
        [this](const commands::CommandContext& context) {
            const std::string edge = context.args.value("edge", "");
            if (edge != "start" && edge != "end") {
                return commands::CommandResult::failed(
                    command_error("cursor_edge", "edge must be start or end"));
            }
            move_cursor_edge(edge == "end");
            return commands::CommandResult::completed();
        },
        has_items);
    add(
        "list.select_toggle",
        [this](const commands::CommandContext&) {
            return toggle_selection()
                       ? commands::CommandResult::completed()
                       : commands::CommandResult::failed(
                             command_error("select", "selection unchanged"));
        },
        [this](const commands::CommandContext&) {
            return selection_mode_value_ != ListSelectionMode::None &&
                   cursor_.key().has_value();
        });
    add(
        "list.select_all",
        [this](const commands::CommandContext&) {
            return select_all() ? commands::CommandResult::completed()
                                : commands::CommandResult::failed(command_error(
                                      "select_all", "selection disabled"));
        },
        [this](const commands::CommandContext&) {
            return selection_mode_value_ != ListSelectionMode::None &&
                   !indices_.empty();
        });
    add("list.select_clear", [this](const commands::CommandContext&) {
        clear_selection();
        return commands::CommandResult::completed();
    });
    add("list.filter", [this](const commands::CommandContext& context) {
        set_filter(context.args.value("query", ""));
        return filter_error_.empty()
                   ? commands::CommandResult::completed(
                         {{"matched", indices_.size()}})
                   : commands::CommandResult::failed(filter_error_);
    });
    add("list.filter_clear", [this](const commands::CommandContext&) {
        clear_filter();
        return commands::CommandResult::completed(
            {{"matched", indices_.size()}});
    });
    add("list.sort_cycle", [this](const commands::CommandContext&) {
        const ListSortMode next =
            sort_value_ == ListSortMode::None   ? ListSortMode::Asc
            : sort_value_ == ListSortMode::Asc  ? ListSortMode::Desc
            : sort_value_ == ListSortMode::Desc ? ListSortMode::Natural
                                                : ListSortMode::None;
        set_sort_mode(next);
        return commands::CommandResult::completed({{"sort", mode_name(next)}});
    });
    add(
        "model.export",
        [this](const commands::CommandContext& context) {
            return export_controller_.start(
                context, address(), [this](persistence::ExportScope scope) {
                    persistence::ExportDataset dataset;
                    if (scope == persistence::ExportScope::WhatISee) {
                        for (const std::size_t index : indices_) {
                            dataset.records.push_back(model_.at(index));
                        }
                    } else {
                        for (std::size_t index = 0; index < model_.size();
                             ++index) {
                            dataset.records.push_back(model_.at(index));
                        }
                    }
                    dataset.validate();
                    return dataset;
                });
        },
        [this](const commands::CommandContext&) {
            return export_controller_.available();
        });
}

void ListView::register_input_handlers() {
    if (router_ == nullptr) {
        return;
    }
    std::weak_ptr<int> guard = alive_;
    router_handlers_.push_back(router_->add_handler(
        *this, "input.key.pressed",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::string key = context.event().payload.value("key", "");
            bool handled = true;
            if (key == "Up") {
                context.dispatch_command("list.cursor_move", {{"delta", -1}});
            } else if (key == "Down") {
                context.dispatch_command("list.cursor_move", {{"delta", 1}});
            } else if (key == "PageUp") {
                context.dispatch_command("list.cursor_page", {{"delta", -1}});
            } else if (key == "PageDown") {
                context.dispatch_command("list.cursor_page", {{"delta", 1}});
            } else if (key == "Home") {
                context.dispatch_command("list.cursor_edge",
                                         {{"edge", "start"}});
            } else if (key == "End") {
                context.dispatch_command("list.cursor_edge", {{"edge", "end"}});
            } else if (key == "Space") {
                context.dispatch_command("list.select_toggle");
            } else if (key == "Enter") {
                activate_cursor();
            } else if (key == "Ctrl+A") {
                context.dispatch_command("list.select_all");
            } else {
                handled = false;
            }
            if (handled) {
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.text", [this, guard](events::EventContext& context) {
            if (!guard.expired() &&
                type_ahead(context.event().payload.value("text", ""))) {
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.wheel",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::int64_t delta =
                context.event().payload.value<std::int64_t>("delta_y", 0);
            if (delta != 0) {
                scroll_rows(wheel_rows(delta));
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.pressed",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::int32_t y =
                context.event().payload.value("y", content_rect().origin.y) -
                content_rect().origin.y;
            const std::int64_t viewport_rows =
                content_rect().size.height - (show_count_.get() ? 1 : 0);
            if (y >= 0 && y < viewport_rows &&
                scroll_.row() + static_cast<RowIndex>(y) < indices_.size()) {
                click_row(scroll_.row() + static_cast<RowIndex>(y));
                context.mark_handled();
            }
        }));
}

void ListView::on_mount() {
    scheduler_ = tree() != nullptr ? tree()->scheduler() : nullptr;
    renderers_ = tree() != nullptr ? tree()->item_renderer_registry() : nullptr;
    commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
    router_ = tree() != nullptr ? tree()->router() : nullptr;
    if (tree() != nullptr && commands_ != nullptr &&
        tree()->export_service() != nullptr &&
        tree()->operator_audit_log() != nullptr) {
        export_controller_.attach(
            tree()->queue(), *commands_, *tree()->export_service(),
            *tree()->operator_audit_log(), tree()->scheduler(), widget_scope(),
            "list-view");
    }
    register_commands();
    register_input_handlers();
    rebuild_index();
}

void ListView::on_unmount() { detach_runtime_services(); }

void ListView::detach_runtime_services() {
    export_controller_.detach("list view was unmounted");
    if (scheduler_ != nullptr && typeahead_timer_.has_value()) {
        scheduler_->cancel(*typeahead_timer_);
    }
    if (commands_ != nullptr) {
        for (const std::uint64_t id : command_handlers_) {
            commands_->remove_handler(id);
        }
    }
    if (router_ != nullptr) {
        for (const std::uint64_t id : router_handlers_) {
            router_->remove_handler(id);
        }
    }
    reset_typeahead();
    command_handlers_.clear();
    router_handlers_.clear();
    scheduler_ = nullptr;
    renderers_ = nullptr;
    commands_ = nullptr;
    router_ = nullptr;
}

nlohmann::json ListView::inspect() const {
    nlohmann::json out = DataWidget::inspect();
    nlohmann::json options = nlohmann::json::array();
    const VisibleRange range = visible_range();
    for (RowIndex row = range.first; row < range.end(); ++row) {
        options.push_back({
            {"key", key_at(row)},
            {"label", render_record(record_at(row))},
            {"position_in_set", row + 1},
            {"set_size", indices_.size()},
            {"selected", selection_.contains(key_at(row))},
            {"cursor", cursor_.key().has_value() && row == cursor_.row()},
        });
    }
    out["accessibility"] = {
        {"role", "listbox"},
        {"set_size", indices_.size()},
        {"options", std::move(options)},
        {"description",
         filter_.get().empty()
             ? nlohmann::json(nullptr)
             : nlohmann::json(std::to_string(indices_.size()) + " of " +
                              std::to_string(model_.size()) + " items")},
    };
    out["list_view"] = {
        {"model", model_.id()},
        {"row_key", model_.declared_key()},
        {"model_size", model_.size()},
        {"visible_size", indices_.size()},
        {"model_counters",
         {{"capacity", model_.buffer().capacity()},
          {"eviction", data::to_string(model_.buffer().policy())},
          {"dropped", model_.buffer().dropped()},
          {"ingested", model_.buffer().ingested()},
          {"summarized", model_.buffer().summarized()},
          {"malformed", model_.malformed_count()},
          {"key_collisions", model_.key_collisions()}}},
        {"selection_mode", selection_mode_.get()},
        {"sort", sort_.get()},
        {"filter", filter_.get()},
        {"filter_mode", filter_mode_.get()},
        {"filter_case", filter_case_.get()},
        {"filter_error", filter_error_.empty() ? nlohmann::json(nullptr)
                                               : nlohmann::json(filter_error_)},
        {"show_count", show_count_.get()},
        {"empty_text", empty_text_.get()},
        {"item_renderer", item_renderer_.get()},
        {"renderer_failed", renderer_failed_},
        {"cursor_key", cursor_identity().has_value() ? *cursor_identity()
                                                     : nlohmann::json(nullptr)},
        {"cursor_visible_key",
         cursor_.key().has_value() ? *cursor_.key() : nlohmann::json(nullptr)},
        {"cursor_row", cursor_.row()},
        {"selection_keys", selection_.keys()},
        {"scroll_key",
         scroll_.key().has_value() ? *scroll_.key() : nlohmann::json(nullptr)},
        {"scroll_row", scroll_.row()},
        {"eviction_marker",
         {{"active", eviction_marker_.active()},
          {"text", kEvictionMarkerText},
          {"anchor_key",
           eviction_marker_.anchor_key().is_null()
               ? nlohmann::json(nullptr)
               : eviction_marker_.anchor_key()},
          {"events", eviction_marker_.events()},
          {"under_scroll", eviction_marker_.under_scroll()}}},
        {"visible_range",
         {{"first", range.first},
          {"count", range.count},
          {"overscan_first", range.overscan_first},
          {"overscan_count", range.overscan_count}}},
        {"typeahead", typeahead_},
        {"resource_counters",
         {{"truncated_filter_inputs", truncated_filter_inputs_},
          {"truncated_empty_text_inputs", truncated_empty_text_inputs_},
          {"truncated_typeahead_inputs", truncated_typeahead_inputs_},
          {"truncated_rendered_items", truncated_rendered_items_},
          {"typeahead_resets", typeahead_resets_},
          {"renderer_failures", renderer_failures_},
          {"index_rejections", index_rejections_},
          {"truncated_diagnostics", truncated_diagnostics_},
          {"renderer_registry_rejected",
           renderers_ == nullptr ? 0 : renderers_->rejected()}}},
        {"bounds",
         {{"max_filter_bytes", kMaxListFilterBytes},
          {"max_typeahead_bytes", kMaxListTypeaheadBytes},
          {"max_rendered_item_bytes", kMaxListRenderedItemBytes},
          {"max_index_rows", kMaxListIndexRows},
          {"max_index_text_bytes", kMaxListIndexTextBytes},
          {"max_diagnostic_bytes", kMaxListDiagnosticBytes},
          {"max_selection_keys", SelectionSet::kMaxSelections},
          {"max_item_renderer_name_bytes", kMaxItemRendererNameBytes},
          {"max_item_renderers", kMaxItemRenderers}}},
    };
    return out;
}

} // namespace avui::widgets
