// Model layer implementation — Table 7.18 (AVUI-DAT-030/031) and the
// Table 7.13 merge policies (AVUI-DAT-024).
#include <avui/data/models.hpp>

#include <algorithm>
#include <cctype>
#include <cmath>
#include <iterator>
#include <limits>
#include <set>

#include <avui/core/address.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/queue.hpp>

namespace avui::data {

namespace {
// Equality-comparable scalar key values only (Table 7.13).
bool usable_record_key(const nlohmann::json& key) noexcept {
    return key.is_string() || key.is_boolean() || key.is_number_integer() ||
           key.is_number_unsigned() ||
           (key.is_number_float() &&
            std::isfinite(key.get<nlohmann::json::number_float_t>()));
}

std::optional<std::size_t>
pointer_array_index(std::string_view token) noexcept {
    if (token.empty() || (token.size() > 1 && token.front() == '0')) {
        return std::nullopt;
    }
    std::size_t value = 0;
    for (const char character : token) {
        if (character < '0' || character > '9') {
            return std::nullopt;
        }
        const std::size_t digit = static_cast<std::size_t>(character - '0');
        if (value > (std::numeric_limits<std::size_t>::max() - digit) / 10) {
            return std::nullopt;
        }
        value = value * 10 + digit;
    }
    return value;
}
} // namespace

nlohmann::json ModelNotificationCounters::to_json() const {
    return {{"queue_rejected", queue_rejected}, {"recovered", recovered}};
}

const char* to_string(ModelKind kind) noexcept {
    switch (kind) {
    case ModelKind::Scalar:
        return "scalar";
    case ModelKind::Object:
        return "object";
    case ModelKind::KeyedList:
        return "keyed-list";
    case ModelKind::Selection:
        return "selection";
    case ModelKind::Tree:
        return "tree";
    case ModelKind::Table:
        return "table";
    case ModelKind::Validation:
        return "validation";
    case ModelKind::Stream:
        return "stream";
    }
    return "?";
}

bool merge_policy_from_string(std::string_view s, MergePolicy& out) noexcept {
    if (s == "replace") {
        out = MergePolicy::Replace;
        return true;
    }
    if (s == "append") {
        out = MergePolicy::Append;
        return true;
    }
    if (s == "upsert") {
        out = MergePolicy::Upsert;
        return true;
    }
    return false;
}

const char* to_string(MergePolicy p) noexcept {
    switch (p) {
    case MergePolicy::Replace:
        return "replace";
    case MergePolicy::Append:
        return "append";
    case MergePolicy::Upsert:
        return "upsert";
    }
    return "?";
}

// --- shared value helpers ---

bool json_type_matches(const nlohmann::json& value,
                       std::string_view type) noexcept {
    if (type.empty() || type == "any") {
        return true;
    }
    if (type == "string") {
        return value.is_string();
    }
    if (type == "int") {
        return value.is_number_integer() || value.is_number_unsigned();
    }
    // Schema 7.2's `float` covers any JSON number (the §7.6.6 example
    // declares cpu_pct float; JSON has no int/float distinction on the wire).
    if (type == "float" || type == "number") {
        return value.is_number();
    }
    if (type == "bool" || type == "boolean") {
        return value.is_boolean();
    }
    if (type == "object") {
        return value.is_object();
    }
    if (type == "array") {
        return value.is_array();
    }
    if (type == "null") {
        return value.is_null();
    }
    return false; // unknown type spelling: nothing matches (validation fails)
}

std::string json_type_name(const nlohmann::json& value) {
    if (value.is_null()) {
        return "null";
    }
    if (value.is_boolean()) {
        return "bool";
    }
    if (value.is_number_integer() || value.is_number_unsigned()) {
        return "int";
    }
    if (value.is_number()) {
        return "float";
    }
    if (value.is_string()) {
        return "string";
    }
    if (value.is_array()) {
        return "array";
    }
    return "object";
}

std::vector<PathSegment> split_path(std::string_view path) {
    std::vector<PathSegment> out;
    if (!path.empty() && path.front() == '/') {
        std::size_t start = 1;
        while (true) {
            const std::size_t end = path.find('/', start);
            const std::string_view raw = path.substr(start, end - start);
            std::string decoded;
            decoded.reserve(raw.size());
            for (std::size_t index = 0; index < raw.size(); ++index) {
                if (raw[index] != '~') {
                    decoded.push_back(raw[index]);
                    continue;
                }
                if (index + 1 >= raw.size() ||
                    (raw[index + 1] != '0' && raw[index + 1] != '1')) {
                    throw ModelError("JSON Pointer path: invalid escape in '" +
                                     std::string(path) + "'");
                }
                decoded.push_back(raw[++index] == '0' ? '~' : '/');
            }
            PathSegment segment;
            segment.field = std::move(decoded);
            segment.pointer_token = true;
            out.push_back(std::move(segment));
            if (end == std::string_view::npos) {
                break;
            }
            start = end + 1;
        }
        return out;
    }
    std::size_t i = 0;
    const std::size_t n = path.size();
    while (i < n) {
        PathSegment seg;
        // Field characters: up to the next '.' or '['.
        std::size_t start = i;
        while (i < n && path[i] != '.' && path[i] != '[') {
            ++i;
        }
        seg.field = std::string(path.substr(start, i - start));
        if (seg.field.empty() && (i >= n || path[i] != '[')) {
            throw ModelError("model path: empty segment in '" +
                             std::string(path) + "'");
        }
        if (!seg.field.empty()) {
            out.push_back(std::move(seg));
            if (i < n && path[i] == '.') {
                ++i;
            }
            continue;
        }
        // Bracket index segment.
        if (i < n && path[i] == '[') {
            ++i;
            start = i;
            while (i < n && path[i] != ']') {
                if (!std::isdigit(static_cast<unsigned char>(path[i]))) {
                    throw ModelError("model path: non-numeric index in '" +
                                     std::string(path) + "'");
                }
                ++i;
            }
            if (i >= n || i == start) {
                throw ModelError("model path: unterminated/empty index in '" +
                                 std::string(path) + "'");
            }
            PathSegment idx;
            idx.index = static_cast<std::size_t>(
                std::stoull(std::string(path.substr(start, i - start))));
            ++i; // ']'
            out.push_back(std::move(idx));
            if (i < n) {
                if (path[i] != '.' && path[i] != '[') {
                    throw ModelError(
                        "model path: expected '.' after index in '" +
                        std::string(path) + "'");
                }
                if (path[i] == '.') {
                    ++i;
                }
            }
        }
    }
    return out;
}

const nlohmann::json* json_path_get(const nlohmann::json& root,
                                    const std::vector<PathSegment>& path) {
    const nlohmann::json* cur = &root;
    for (const PathSegment& seg : path) {
        if (seg.pointer_token) {
            if (cur->is_object()) {
                const auto found = cur->find(seg.field);
                if (found == cur->end()) {
                    return nullptr;
                }
                cur = &*found;
                continue;
            }
            if (cur->is_array()) {
                const auto index = pointer_array_index(seg.field);
                if (!index.has_value() || *index >= cur->size()) {
                    return nullptr;
                }
                cur = &(*cur)[*index];
                continue;
            }
            return nullptr;
        }
        if (seg.index.has_value()) {
            if (!cur->is_array() || *seg.index >= cur->size()) {
                return nullptr;
            }
            cur = &(*cur)[*seg.index];
        } else {
            if (!cur->is_object() || !cur->contains(seg.field)) {
                return nullptr;
            }
            cur = &(*cur)[seg.field];
        }
    }
    return cur;
}

bool json_path_set(nlohmann::json& root, const std::vector<PathSegment>& path,
                   const nlohmann::json& value) {
    if (path.empty()) {
        root = value;
        return true;
    }
    nlohmann::json* cur = &root;
    for (std::size_t i = 0; i + 1 < path.size(); ++i) {
        const PathSegment& seg = path[i];
        if (seg.pointer_token) {
            if (cur->is_object()) {
                const auto found = cur->find(seg.field);
                if (found == cur->end()) {
                    return false;
                }
                cur = &*found;
                continue;
            }
            if (cur->is_array()) {
                const auto index = pointer_array_index(seg.field);
                if (!index.has_value() || *index >= cur->size()) {
                    return false;
                }
                cur = &(*cur)[*index];
                continue;
            }
            return false;
        }
        if (seg.index.has_value()) {
            if (!cur->is_array() || *seg.index >= cur->size()) {
                return false; // never grow arrays implicitly
            }
            cur = &(*cur)[*seg.index];
        } else {
            if (!cur->is_object()) {
                return false;
            }
            nlohmann::json& next = (*cur)[seg.field];
            if (next.is_null()) {
                next = path[i + 1].index.has_value() ? nlohmann::json::array()
                                                     : nlohmann::json::object();
            }
            cur = &next;
        }
    }
    const PathSegment& last = path.back();
    if (last.pointer_token) {
        if (cur->is_object()) {
            (*cur)[last.field] = value;
            return true;
        }
        if (cur->is_array()) {
            const auto index = pointer_array_index(last.field);
            if (!index.has_value() || *index >= cur->size()) {
                return false;
            }
            (*cur)[*index] = value;
            return true;
        }
        return false;
    }
    if (last.index.has_value()) {
        if (!cur->is_array() || *last.index >= cur->size()) {
            return false;
        }
        (*cur)[*last.index] = value;
        return true;
    }
    if (!cur->is_object()) {
        return false;
    }
    (*cur)[last.field] = value;
    return true;
}

// --- Model base ---

Model::Model(ModelKind kind, std::string id)
    : kind_(kind),
      id_(std::move(id)) {
    if (id_.empty()) {
        throw ModelError("model: empty id");
    }
}

Model::~Model() {
    *alive_ = false;
    if (notification_timer_ != 0 && scheduler_ != nullptr) {
        scheduler_->cancel(notification_timer_);
        notification_timer_ = 0;
    }
}

std::uint64_t Model::subscribe(ChangeCallback callback) {
    subscribers_.emplace_back(next_sub_id_, std::move(callback));
    return next_sub_id_++;
}

bool Model::unsubscribe(std::uint64_t id) {
    const auto it = std::find_if(subscribers_.begin(), subscribers_.end(),
                                 [id](const auto& e) { return e.first == id; });
    if (it == subscribers_.end()) {
        return false;
    }
    subscribers_.erase(it);
    return true;
}

nlohmann::json Model::value_at(std::string_view path) const {
    const nlohmann::json projection = to_json();
    const nlohmann::json* hit = json_path_get(projection, split_path(path));
    return hit != nullptr ? *hit : nlohmann::json();
}

bool Model::set_value_at(std::string_view, const nlohmann::json&,
                         std::string& error) {
    error = "model '" + id_ + "' is read-only to bindings";
    return false;
}

void Model::attach(std::string address, Queue* queue, Scheduler* scheduler) {
    address_ = std::move(address);
    queue_ = queue;
    scheduler_ = scheduler;
}

void Model::notify_change() {
    ++version_;
    if (subscribers_.empty()) {
        return;
    }
    if (queue_ == nullptr) {
        deliver_change(); // standalone: synchronous delivery
        return;
    }
    notification_pending_ = true;
    post_notification();
    arm_notification_recovery();
}

void Model::post_notification() {
    if (notification_posted_) {
        return; // coalesced: observers re-read the model (latest-value)
    }
    notification_posted_ = true;
    std::weak_ptr<bool> alive(alive_);
    Message msg;
    msg.lane = Lane::Provider; // lane 2: provider/data (Table 4.7)
    msg.coalesce_key = "model-change:" + id_;
    msg.fn = [this, alive] {
        if (auto keep = alive.lock(); keep && *keep) {
            deliver_notification(false);
        }
    };
    if (queue_->post(std::move(msg)) == PostResult::Rejected) {
        notification_posted_ = false;
        ++notification_counters_.queue_rejected;
    }
}

void Model::deliver_notification(bool recovered) {
    notification_posted_ = false;
    if (!notification_pending_) {
        maybe_cancel_notification_recovery();
        return;
    }
    notification_pending_ = false;
    if (recovered) {
        ++notification_counters_.recovered;
    }
    maybe_cancel_notification_recovery();
    deliver_change();
}

void Model::arm_notification_recovery() {
    if (scheduler_ == nullptr || notification_timer_ != 0 ||
        !notification_pending_) {
        return;
    }
    std::weak_ptr<bool> alive(alive_);
    notification_timer_ =
        scheduler_->call_later(kModelNotificationRecoveryMs, [this, alive] {
            if (auto keep = alive.lock(); keep && *keep) {
                recover_notification();
            }
        });
}

void Model::maybe_cancel_notification_recovery() {
    if (scheduler_ == nullptr || notification_timer_ == 0 ||
        notification_pending_) {
        return;
    }
    // A due timer already posted to lane 3 is no longer cancellable. Retain
    // its id until that harmless callback runs so a second timer cannot be
    // armed and then cleared by the first callback.
    if (scheduler_->cancel(notification_timer_)) {
        notification_timer_ = 0;
    }
}

void Model::recover_notification() {
    notification_timer_ = 0;
    if (notification_pending_) {
        deliver_notification(true);
    }
}

void Model::deliver_change() {
    const auto snapshot = subscribers_; // re-entrancy safe
    for (const auto& entry : snapshot) {
        entry.second(*this);
    }
}

// --- ScalarModel ---

ScalarModel::ScalarModel(std::string id, std::string type,
                         nlohmann::json initial, Validator validator)
    : Model(ModelKind::Scalar, std::move(id)),
      type_(std::move(type)),
      value_(std::move(initial)),
      validator_(std::move(validator)) {
    if (!json_type_matches(value_, type_)) {
        throw ModelError("scalar model '" + Model::id() +
                         "': initial value type " + json_type_name(value_) +
                         " does not match declared '" + type_ + "'");
    }
}

bool ScalarModel::set(nlohmann::json value, std::string& error) {
    if (!json_type_matches(value, type_)) {
        error = "scalar model '" + id() + "': type mismatch (expected '" +
                type_ + "', got " + json_type_name(value) + ")";
        return false;
    }
    if (validator_) {
        if (auto err = validator_(value); err.has_value()) {
            error = *err;
            return false;
        }
    }
    if (value_ == value) {
        return true; // equal assignment: no notification (AVUI-STA-006)
    }
    value_ = std::move(value);
    notify_change();
    return true;
}

nlohmann::json ScalarModel::to_json() const { return value_; }

nlohmann::json ScalarModel::value_at(std::string_view path) const {
    if (path.empty()) {
        return value_;
    }
    const nlohmann::json* hit = json_path_get(value_, split_path(path));
    return hit != nullptr ? *hit : nlohmann::json();
}

bool ScalarModel::set_value_at(std::string_view path,
                               const nlohmann::json& value,
                               std::string& error) {
    if (path.empty()) {
        return set(value, error);
    }
    nlohmann::json next = value_;
    if (!json_path_set(next, split_path(path), value)) {
        error = "scalar model '" + id() + "': cannot set path '" +
                std::string(path) + "'";
        return false;
    }
    return set(std::move(next), error);
}

// --- ObjectModel ---

ObjectModel::ObjectModel(std::string id, nlohmann::json initial)
    : Model(ModelKind::Object, std::move(id)),
      object_(std::move(initial)) {
    if (!object_.is_object()) {
        throw ModelError("object model '" + Model::id() +
                         "': initial value must be "
                         "an object");
    }
}

const nlohmann::json* ObjectModel::field(std::string_view name) const {
    const auto it = object_.find(std::string(name));
    return it != object_.end() ? &*it : nullptr;
}

bool ObjectModel::set_field(const std::string& name, nlohmann::json value) {
    const auto it = object_.find(name);
    if (it != object_.end() && *it == value) {
        return false;
    }
    object_[name] = std::move(value);
    notify_change();
    return true;
}

bool ObjectModel::remove_field(const std::string& name) {
    if (object_.erase(name) == 0) {
        return false;
    }
    notify_change();
    return true;
}

std::vector<std::string> ObjectModel::field_names() const {
    std::vector<std::string> names;
    names.reserve(object_.size());
    for (const auto& item : object_.items()) {
        names.push_back(item.key());
    }
    std::sort(names.begin(), names.end());
    return names;
}

nlohmann::json ObjectModel::value_at(std::string_view path) const {
    const nlohmann::json* hit = json_path_get(object_, split_path(path));
    return hit != nullptr ? *hit : nlohmann::json();
}

bool ObjectModel::set_value_at(std::string_view path,
                               const nlohmann::json& value,
                               std::string& error) {
    const auto segments = split_path(path);
    if (segments.empty()) {
        if (!value.is_object()) {
            error = "object model '" + id() +
                    "': whole-object assignment "
                    "must be an object";
            return false;
        }
        object_ = value;
        notify_change();
        return true;
    }
    if (!json_path_set(object_, segments, value)) {
        error = "object model '" + id() + "': cannot set path '" +
                std::string(path) + "'";
        return false;
    }
    notify_change();
    return true;
}

// --- KeyedListModel ---

KeyedListModel::KeyedListModel(std::string id, std::string key_field,
                               std::size_t buffer_capacity,
                               EvictionPolicy eviction)
    : RecordModel(ModelKind::KeyedList, std::move(id)),
      key_field_(std::move(key_field)), buffer_(buffer_capacity, eviction) {
    if (key_field_.empty()) {
        throw ModelError("keyed list '" + Model::id() +
                         "': a declared key field is "
                         "required (Table 7.18)");
    }
    if (eviction == EvictionPolicy::Summarize &&
        (key_field_ == "_summary" || key_field_ == "count" ||
         key_field_ == "text")) {
        throw ModelError("keyed list '" + Model::id() +
                         "': summarize eviction reserves _summary, count, "
                         "and text marker fields");
    }
}

bool KeyedListModel::key_usable(const nlohmann::json& key) noexcept {
    return usable_record_key(key);
}

void KeyedListModel::normalize_summary_marker() {
    if (buffer_.policy() != EvictionPolicy::Summarize || buffer_.empty() ||
        !buffer_.front().synthetic_summary) {
        return;
    }
    nlohmann::json marker = buffer_.front().record;
    std::string key = "avui.summary." + std::to_string(buffer_.front().seq);
    const auto collides = [this](const std::string& candidate) {
        for (std::size_t index = 1; index < buffer_.size(); ++index) {
            const auto found = buffer_.at(index).record.find(key_field_);
            if (found != buffer_.at(index).record.end() && *found == candidate) {
                return true;
            }
        }
        return false;
    };
    while (collides(key)) {
        key.push_back('_');
    }
    marker[key_field_] = std::move(key);
    buffer_.replace_at(0, std::move(marker));
}

void KeyedListModel::rebuild_index() {
    index_.clear();
    for (std::size_t offset = 0; offset < buffer_.size(); ++offset) {
        const nlohmann::json& record = buffer_.at(offset).record;
        if (!record.is_object() || !record.contains(key_field_) ||
            !key_usable(record[key_field_])) {
            throw ModelError("keyed list '" + id() +
                             "': retained record lost its stable key");
        }
        index_.emplace(record[key_field_], offset);
    }
}

bool KeyedListModel::upsert(nlohmann::json record) {
    if (!record.is_object() || !record.contains(key_field_) ||
        !key_usable(record[key_field_])) {
        ++malformed_; // missing/null key: counted malformed (Table 7.13)
        notify_change();
        return false;
    }
    const nlohmann::json key = record[key_field_];
    if (const auto at = find(key); at.has_value()) {
        buffer_.replace_at(*at, std::move(record)); // order + seq survive
        notify_change();
        return true;
    }
    const IngestResult result = buffer_.ingest(std::move(record));
    if (result == IngestResult::Appended ||
        result == IngestResult::AppendedWithEviction) {
        normalize_summary_marker();
        rebuild_index();
    } else {
        // Drop-newest changes visible accounting; block changes the attempted
        // ingest count. Notify so inspector/metrics consumers can re-read it.
    }
    notify_change();
    return result == IngestResult::Appended ||
           result == IngestResult::AppendedWithEviction;
}

bool KeyedListModel::remove(const nlohmann::json& key) {
    const auto at = find(key);
    if (!at.has_value()) {
        return false;
    }
    (void)buffer_.erase_at(*at);
    rebuild_index();
    notify_change();
    return true;
}

void KeyedListModel::replace_all(const std::vector<nlohmann::json>& records) {
    if (records.size() > RecordBuffer::kMaxCapacity) {
        throw ModelError("keyed list '" + id() +
                         "': replacement batch exceeds 1000000 records");
    }
    std::vector<nlohmann::json> next;
    next.reserve(records.size());
    std::map<nlohmann::json, std::size_t> next_index;
    for (const nlohmann::json& r : records) {
        if (!r.is_object() || !r.contains(key_field_) ||
            !key_usable(r[key_field_])) {
            ++malformed_;
            continue;
        }
        // A keyed list is unique by declaration (Table 7.18). Preserve the
        // first appearance's position while making the final arrival win,
        // exactly like an atomic replace merge (Table 7.13).
        const nlohmann::json& key = r[key_field_];
        const auto [position, inserted] = next_index.emplace(key, next.size());
        if (!inserted) {
            next[position->second] = r;
            ++key_collisions_;
        } else {
            next.push_back(r);
        }
    }
    if (buffer_.policy() == EvictionPolicy::Block &&
        next.size() > buffer_.capacity()) {
        throw ModelError("keyed list '" + id() +
                         "': replacement exceeds blocking buffer capacity");
    }
    buffer_.clear();
    for (auto& record : next) {
        (void)buffer_.ingest(std::move(record));
        normalize_summary_marker();
    }
    rebuild_index();
    notify_change();
}

void KeyedListModel::clear() {
    if (buffer_.empty()) {
        return;
    }
    buffer_.clear();
    index_.clear();
    notify_change();
}

const nlohmann::json* KeyedListModel::get(const nlohmann::json& key) const {
    const auto at = find(key);
    return at.has_value() ? &buffer_.at(*at).record : nullptr;
}

std::optional<std::size_t>
KeyedListModel::find(const nlohmann::json& key) const {
    if (!key_usable(key)) {
        return std::nullopt;
    }
    const auto found = index_.find(key);
    return found == index_.end() ? std::nullopt
                                 : std::optional<std::size_t>(found->second);
}

std::vector<nlohmann::json> KeyedListModel::keys() const {
    std::vector<nlohmann::json> out;
    out.reserve(buffer_.size());
    for (std::size_t index = 0; index < buffer_.size(); ++index) {
        const auto& r = buffer_.at(index).record;
        out.push_back(r.value(key_field_, nlohmann::json()));
    }
    return out;
}

void KeyedListModel::sort_by(
    const std::function<bool(const nlohmann::json&, const nlohmann::json&)>&
        less) {
    buffer_.stable_sort(less);
    rebuild_index();
    notify_change();
}

MergeOutcome KeyedListModel::apply_merge(const nlohmann::json& batch,
                                         MergePolicy policy) {
    MergeOutcome outcome;
    if (!batch.is_array()) {
        outcome.error = "keyed list '" + id() +
                        "': merge batch is not an "
                        "array";
        return outcome;
    }
    if (batch.size() > RecordBuffer::kMaxCapacity) {
        outcome.error = "keyed list '" + id() +
                        "': merge batch exceeds 1000000 records";
        return outcome;
    }
    if (policy == MergePolicy::Append) {
        // Unique-key invariant: blind append is meaningless here; the
        // binding engine rejects append onto keyed lists at config time.
        outcome.error = "keyed list '" + id() +
                        "': append merge is "
                        "inapplicable (unique keys, Table 7.18)";
        return outcome;
    }
    // Collapse duplicate keys within the batch: the last record in arrival
    // order wins, each collapse counted (Table 7.13 / AVUI-DAT-024).
    std::vector<nlohmann::json> collapsed;
    std::map<nlohmann::json, std::size_t> collapsed_index;
    for (const nlohmann::json& record : batch) {
        if (!record.is_object() || !record.contains(key_field_) ||
            !key_usable(record[key_field_])) {
            ++outcome.malformed;
            continue;
        }
        const nlohmann::json key = record[key_field_];
        const auto [position, inserted] =
            collapsed_index.emplace(key, collapsed.size());
        if (inserted) {
            collapsed.push_back(record);
        } else {
            collapsed[position->second] = record;
            ++outcome.key_collisions;
        }
    }
    if (policy == MergePolicy::Replace) {
        if (buffer_.policy() == EvictionPolicy::Block &&
            collapsed.size() > buffer_.capacity()) {
            outcome.error = "keyed list '" + id() +
                            "': replacement exceeds blocking buffer capacity";
            return outcome;
        }
        buffer_.clear();
        for (auto& record : collapsed) {
            const IngestResult result = buffer_.ingest(std::move(record));
            if (result == IngestResult::Appended ||
                result == IngestResult::AppendedWithEviction) {
                ++outcome.applied;
                normalize_summary_marker();
            }
        }
        rebuild_index();
    } else { // Upsert: replace in place preserving order; new keys append.
        for (nlohmann::json& record : collapsed) {
            const nlohmann::json& key = record[key_field_];
            if (const auto at = find(key); at.has_value()) {
                buffer_.replace_at(*at, std::move(record));
                ++outcome.applied;
            } else {
                const IngestResult result = buffer_.ingest(std::move(record));
                if (result == IngestResult::Appended ||
                    result == IngestResult::AppendedWithEviction) {
                    ++outcome.applied;
                    normalize_summary_marker();
                    rebuild_index();
                }
            }
        }
        rebuild_index();
    }
    malformed_ += outcome.malformed;
    key_collisions_ += outcome.key_collisions;
    notify_change(); // one atomic transaction (§7.4.2)
    return outcome;
}

nlohmann::json KeyedListModel::to_json() const {
    nlohmann::json rows = nlohmann::json::array();
    nlohmann::json buffered = nlohmann::json::array();
    for (std::size_t index = 0; index < buffer_.size(); ++index) {
        const BufferedRecord& item = buffer_.at(index);
        rows.push_back(item.record);
        buffered.push_back({{"seq", item.seq}, {"record", item.record}});
    }
    return {{"rows", std::move(rows)},
            {"buffer_records", std::move(buffered)},
            {"key", key_field_},
            {"capacity", buffer_.capacity()},
            {"eviction", to_string(buffer_.policy())},
            {"dropped", buffer_.dropped()},
            {"ingested", buffer_.ingested()},
            {"summarized", buffer_.summarized()},
            {"malformed", malformed_},
            {"key_collisions", key_collisions_}};
}

nlohmann::json KeyedListModel::value_at(std::string_view path) const {
    if (path == "rows") {
        nlohmann::json rows = nlohmann::json::array();
        for (std::size_t index = 0; index < buffer_.size(); ++index) {
            rows.push_back(buffer_.at(index).record);
        }
        return rows;
    }
    return Model::value_at(path);
}

// --- SelectionModel ---

SelectionModel::SelectionModel(std::string id, Model& host,
                               const KeySource& keys)
    : Model(ModelKind::Selection, std::move(id)),
      host_(host),
      keys_(keys) {
    std::weak_ptr<bool> alive(alive_);
    host_sub_ = host_.subscribe([this, alive](Model&) {
        if (auto keep = alive.lock(); keep && *keep) {
            prune();
        }
    });
}

SelectionModel::~SelectionModel() { *alive_ = false; }

bool SelectionModel::set_cursor(nlohmann::json key) {
    if (!keys_.contains_key(key)) {
        return false;
    }
    if (cursor_.has_value() && *cursor_ == key) {
        return false;
    }
    cursor_ = std::move(key);
    notify_change();
    return true;
}

void SelectionModel::clear_cursor() {
    if (!cursor_.has_value()) {
        return;
    }
    cursor_.reset();
    notify_change();
}

bool SelectionModel::select(nlohmann::json key) {
    if (!keys_.contains_key(key) || is_selected(key) ||
        selected_.size() >= kMaxSelections) {
        return false;
    }
    selected_.push_back(std::move(key));
    notify_change();
    return true;
}

bool SelectionModel::deselect(const nlohmann::json& key) {
    const auto it = std::find(selected_.begin(), selected_.end(), key);
    if (it == selected_.end()) {
        return false;
    }
    selected_.erase(it);
    notify_change();
    return true;
}

bool SelectionModel::toggle(nlohmann::json key) {
    if (is_selected(key)) {
        return deselect(key);
    }
    return select(std::move(key));
}

void SelectionModel::clear() {
    if (selected_.empty()) {
        return;
    }
    selected_.clear();
    notify_change();
}

bool SelectionModel::is_selected(const nlohmann::json& key) const {
    return std::find(selected_.begin(), selected_.end(), key) !=
           selected_.end();
}

void SelectionModel::prune() {
    bool changed = false;
    if (cursor_.has_value() && !keys_.contains_key(*cursor_)) {
        cursor_.reset();
        changed = true;
    }
    const auto before = selected_.size();
    selected_.erase(std::remove_if(selected_.begin(), selected_.end(),
                                   [this](const nlohmann::json& key) {
                                       return !keys_.contains_key(key);
                                   }),
                    selected_.end());
    changed = changed || selected_.size() != before;
    if (changed) {
        notify_change();
    }
}

nlohmann::json SelectionModel::to_json() const {
    return {{"cursor", cursor_.value_or(nlohmann::json())},
            {"selected", selected_}};
}

// --- TreeModel ---

TreeModel::TreeModel(std::string id, std::string node_key_field)
    : Model(ModelKind::Tree, std::move(id)),
      node_key_field_(std::move(node_key_field)) {
    if (node_key_field_.empty()) {
        throw ModelError("tree '" + Model::id() +
                         "': a declared node key field is "
                         "required (Table 7.18)");
    }
}

TreeModel::Node* TreeModel::find_node(const nlohmann::json& key) {
    const auto found = index_.find(key);
    return found == index_.end() ? nullptr : &*found->second;
}

const TreeModel::Node* TreeModel::find_node(const nlohmann::json& key) const {
    const auto found = index_.find(key);
    return found == index_.end() ? nullptr : &*found->second;
}

bool TreeModel::in_subtree(const nlohmann::json& root,
                           const nlohmann::json& key) const {
    std::vector<nlohmann::json> stack{root};
    while (!stack.empty()) {
        nlohmann::json current = std::move(stack.back());
        stack.pop_back();
        const Node* node = find_node(current);
        if (node == nullptr) {
            continue;
        }
        if (node->key == key) {
            return true;
        }
        stack.insert(stack.end(), node->children.begin(), node->children.end());
    }
    return false;
}

bool TreeModel::add_node(nlohmann::json value, const nlohmann::json& parent,
                         std::string& error) {
    if (!value.is_object() || !value.contains(node_key_field_) ||
        !usable_record_key(value[node_key_field_])) {
        error = "tree '" + id() + "': node value lacks a usable '" +
                node_key_field_ + "' key";
        return false;
    }
    const nlohmann::json key = value[node_key_field_];
    if (find_node(key) != nullptr) {
        error = "tree '" + id() + "': duplicate node key";
        return false;
    }
    if (nodes_.size() >= kMaxNodes) {
        error = "tree '" + id() + "': node bound reached";
        return false;
    }
    Node* parent_node = nullptr;
    if (!parent.is_null()) {
        parent_node = find_node(parent);
        if (parent_node == nullptr) {
            error = "tree '" + id() + "': parent key not found";
            return false;
        }
    }
    nodes_.push_back(Node{key, parent, std::move(value), {}});
    index_.emplace(key, std::prev(nodes_.end()));
    if (parent_node != nullptr) {
        parent_node->children.push_back(key);
    } else {
        roots_.push_back(key);
    }
    notify_change();
    return true;
}

bool TreeModel::add_children(const nlohmann::json& parent,
                             std::vector<nlohmann::json> values,
                             std::string& error) {
    Node* parent_node = find_node(parent);
    if (parent_node == nullptr) {
        error = "tree '" + id() + "': parent key not found";
        return false;
    }
    if (values.size() > kMaxNodes - nodes_.size()) {
        error = "tree '" + id() + "': node bound reached";
        return false;
    }
    std::set<nlohmann::json> batch_keys;
    for (const nlohmann::json& value : values) {
        if (!value.is_object() || !value.contains(node_key_field_) ||
            !usable_record_key(value[node_key_field_])) {
            error = "tree '" + id() + "': child value lacks a usable '" +
                    node_key_field_ + "' key";
            return false;
        }
        const nlohmann::json& key = value[node_key_field_];
        if (find_node(key) != nullptr || !batch_keys.insert(key).second) {
            error = "tree '" + id() + "': duplicate child node key";
            return false;
        }
    }
    if (values.empty()) {
        return true;
    }
    std::vector<nlohmann::json> keys;
    keys.reserve(values.size());
    for (nlohmann::json& value : values) {
        nlohmann::json key = value[node_key_field_];
        nodes_.push_back(Node{key, parent, std::move(value), {}});
        index_.emplace(key, std::prev(nodes_.end()));
        keys.push_back(std::move(key));
    }
    parent_node->children.insert(parent_node->children.end(), keys.begin(),
                                 keys.end());
    notify_change();
    return true;
}

bool TreeModel::update_node(const nlohmann::json& key, nlohmann::json value,
                            std::string& error) {
    Node* node = find_node(key);
    if (node == nullptr) {
        error = "tree '" + id() + "': node key not found";
        return false;
    }
    if (!value.is_object() || !value.contains(node_key_field_) ||
        !usable_record_key(value[node_key_field_]) ||
        value[node_key_field_] != key) {
        error = "tree '" + id() + "': replacement value must preserve the '" +
                node_key_field_ + "' key";
        return false;
    }
    if (node->value == value) {
        return true;
    }
    node->value = std::move(value);
    notify_change();
    return true;
}

std::size_t TreeModel::remove_node(const nlohmann::json& key) {
    Node* node = find_node(key);
    if (node == nullptr) {
        return 0;
    }
    // Collect the subtree keys first (nodes_ order-independent).
    std::vector<nlohmann::json> doomed;
    std::vector<nlohmann::json> stack{key};
    while (!stack.empty()) {
        const nlohmann::json k = stack.back();
        stack.pop_back();
        doomed.push_back(k);
        const Node* n = find_node(k);
        for (const nlohmann::json& c : n->children) {
            stack.push_back(c);
        }
    }
    const nlohmann::json parent = node->parent;
    auto detach = [&key](std::vector<nlohmann::json>& list) {
        list.erase(std::remove(list.begin(), list.end(), key), list.end());
    };
    if (parent.is_null()) {
        detach(roots_);
    } else if (Node* p = find_node(parent)) {
        detach(p->children);
    }
    for (const nlohmann::json& doomed_key : doomed) {
        const auto found = index_.find(doomed_key);
        if (found != index_.end()) {
            nodes_.erase(found->second);
            index_.erase(found);
        }
    }
    notify_change();
    return doomed.size();
}

bool TreeModel::move_node(const nlohmann::json& key,
                          const nlohmann::json& new_parent,
                          std::string& error) {
    Node* node = find_node(key);
    if (node == nullptr) {
        error = "tree '" + id() + "': node key not found";
        return false;
    }
    if (!new_parent.is_null()) {
        if (find_node(new_parent) == nullptr) {
            error = "tree '" + id() + "': new parent key not found";
            return false;
        }
        // Cycle guard: the new parent must not live inside the moved subtree.
        if (in_subtree(key, new_parent)) {
            error = "tree '" + id() + "': move would create a cycle";
            return false;
        }
    }
    auto detach = [&key](std::vector<nlohmann::json>& list) {
        list.erase(std::remove(list.begin(), list.end(), key), list.end());
    };
    if (node->parent.is_null()) {
        detach(roots_);
    } else if (Node* p = find_node(node->parent)) {
        detach(p->children);
    }
    node = find_node(key); // re-find after container edits
    node->parent = new_parent;
    if (new_parent.is_null()) {
        roots_.push_back(key);
    } else {
        find_node(new_parent)->children.push_back(key);
    }
    notify_change();
    return true;
}

bool TreeModel::contains(const nlohmann::json& key) const {
    return find_node(key) != nullptr;
}

const nlohmann::json* TreeModel::get(const nlohmann::json& key) const {
    const Node* n = find_node(key);
    return n != nullptr ? &n->value : nullptr;
}

const nlohmann::json* TreeModel::parent_of(const nlohmann::json& key) const {
    const Node* n = find_node(key);
    return n != nullptr ? &n->parent : nullptr;
}

std::vector<nlohmann::json>
TreeModel::children_of(const nlohmann::json& key) const {
    const Node* n = find_node(key);
    return n != nullptr ? n->children : std::vector<nlohmann::json>{};
}

std::vector<nlohmann::json> TreeModel::roots() const { return roots_; }

nlohmann::json TreeModel::to_json() const {
    nlohmann::json nodes = nlohmann::json::array();
    for (const Node& n : nodes_) {
        nodes.push_back({{"key", n.key},
                         {"parent", n.parent},
                         {"value", n.value},
                         {"children", n.children}});
    }
    return {{"key", node_key_field_}, {"nodes", nodes}, {"roots", roots_}};
}

// --- TableModel ---

nlohmann::json ColumnMeta::to_json() const {
    nlohmann::json value = {{"name", name},
                            {"type", type},
                            {"width_policy", width_policy},
                            {"sortable", sortable},
                            {"filterable", filterable}};
    if (!header.empty()) {
        value["header"] = header;
    }
    if (hidden) {
        value["hidden"] = true;
    }
    return value;
}

ColumnMeta ColumnMeta::from_json(const nlohmann::json& j) {
    if (!j.is_object() || !j.contains("name") || !j["name"].is_string()) {
        throw ModelError("column metadata: 'name' (string) is required");
    }
    ColumnMeta meta;
    meta.name = j["name"].get<std::string>();
    meta.type = j.value("type", "any");
    meta.width_policy = j.value("width_policy", "");
    meta.sortable = j.value("sortable", true);
    meta.filterable = j.value("filterable", true);
    meta.header = j.value("header", "");
    meta.hidden = j.value("hidden", false);
    return meta;
}

TableModel::TableModel(std::string id, std::string row_key,
                       std::vector<ColumnMeta> columns,
                       std::size_t buffer_capacity, EvictionPolicy eviction)
    : RecordModel(ModelKind::Table, std::move(id)),
      row_key_(std::move(row_key)),
      columns_(std::move(columns)),
      buffer_(buffer_capacity, eviction) {
    if (row_key_.empty()) {
        throw ModelError("table '" + Model::id() +
                         "': a declared row key is required "
                         "(Table 7.18)");
    }
    if (column(row_key_) == nullptr) {
        throw ModelError("table '" + Model::id() + "': row key '" + row_key_ +
                         "' has no matching column declaration");
    }
}

const ColumnMeta* TableModel::column(std::string_view name) const {
    for (const ColumnMeta& c : columns_) {
        if (c.name == name) {
            return &c;
        }
    }
    return nullptr;
}

std::vector<BufferedRecord> TableModel::rows() const {
    std::vector<BufferedRecord> out;
    out.reserve(buffer_.size());
    for (std::size_t i = 0; i < buffer_.size(); ++i) {
        out.push_back(buffer_.at(i));
    }
    return out;
}

const BufferedRecord* TableModel::find_by_key(const nlohmann::json& key) const {
    for (std::size_t i = 0; i < buffer_.size(); ++i) {
        const BufferedRecord& r = buffer_.at(i);
        if (r.record.is_object() && r.record.contains(row_key_) &&
            r.record[row_key_] == key) {
            return &r;
        }
    }
    return nullptr;
}

MergeOutcome TableModel::apply_merge(const nlohmann::json& batch,
                                     MergePolicy policy) {
    MergeOutcome outcome;
    if (!batch.is_array()) {
        outcome.error = "table '" + id() + "': merge batch is not an array";
        return outcome;
    }
    if (policy == MergePolicy::Upsert && row_key_.empty()) {
        outcome.error = "table '" + id() +
                        "': upsert requires a declared key "
                        "(Table 7.13)";
        return outcome;
    }
    if (policy == MergePolicy::Replace) {
        buffer_.clear();
        for (const nlohmann::json& record : batch) {
            if (buffer_.ingest(record) != IngestResult::WouldBlock) {
                ++outcome.applied;
            }
        }
        notify_change();
        return outcome;
    }
    if (policy == MergePolicy::Append) {
        for (const nlohmann::json& record : batch) {
            if (buffer_.ingest(record) != IngestResult::WouldBlock) {
                ++outcome.applied;
            }
        }
        notify_change();
        return outcome;
    }
    // Upsert: collapse in-batch duplicates (last arrival wins, collapses
    // counted), then replace in place preserving buffer order or append
    // (Table 7.13, AVUI-DAT-024).
    std::vector<nlohmann::json> collapsed;
    for (const nlohmann::json& record : batch) {
        if (!record.is_object() || !record.contains(row_key_) ||
            record[row_key_].is_null()) {
            ++outcome.malformed; // missing/null key: counted + skipped
            continue;
        }
        const nlohmann::json key = record[row_key_];
        bool dup = false;
        for (auto& kept : collapsed) {
            if (kept[row_key_] == key) {
                kept = record;
                ++outcome.key_collisions;
                dup = true;
                break;
            }
        }
        if (!dup) {
            collapsed.push_back(record);
        }
    }
    for (const nlohmann::json& record : collapsed) {
        const nlohmann::json& key = record[row_key_];
        bool replaced = false;
        for (std::size_t i = 0; i < buffer_.size(); ++i) {
            const BufferedRecord& existing = buffer_.at(i);
            if (existing.record.is_object() &&
                existing.record.contains(row_key_) &&
                existing.record[row_key_] == key) {
                buffer_.replace_at(i, record); // seq + position preserved
                replaced = true;
                break;
            }
        }
        if (!replaced && buffer_.ingest(record) == IngestResult::WouldBlock) {
            continue; // block policy: source must pause (counted by buffer)
        }
        ++outcome.applied;
    }
    malformed_ += outcome.malformed;
    key_collisions_ += outcome.key_collisions;
    notify_change(); // one atomic transaction (§7.4.2)
    return outcome;
}

nlohmann::json TableModel::to_json() const {
    nlohmann::json rows = nlohmann::json::array();
    for (std::size_t i = 0; i < buffer_.size(); ++i) {
        rows.push_back(
            {{"seq", buffer_.at(i).seq}, {"record", buffer_.at(i).record}});
    }
    nlohmann::json cols = nlohmann::json::array();
    for (const ColumnMeta& c : columns_) {
        cols.push_back(c.to_json());
    }
    return {{"key", row_key_},
            {"columns", cols},
            {"rows", rows},
            {"dropped", buffer_.dropped()},
            {"malformed", malformed_},
            {"key_collisions", key_collisions_}};
}

nlohmann::json TableModel::value_at(std::string_view path) const {
    if (path == "rows") {
        nlohmann::json rows = nlohmann::json::array();
        for (std::size_t i = 0; i < buffer_.size(); ++i) {
            rows.push_back(buffer_.at(i).record);
        }
        return rows;
    }
    return Model::value_at(path);
}

// --- ValidationModel ---

ValidationModel::ValidationModel(std::string id, ObjectModel& host)
    : Model(ModelKind::Validation, std::move(id)),
      host_(host) {
    std::weak_ptr<bool> alive(alive_);
    host_sub_ = host_.subscribe([this, alive](Model&) {
        if (auto keep = alive.lock(); keep && *keep) {
            revalidate();
        }
    });
    revalidate();
}

ValidationModel::~ValidationModel() { *alive_ = false; }

void ValidationModel::add_validator(std::string field, Validator validator) {
    validators_.emplace_back(std::move(field), std::move(validator));
    revalidate();
    notify_change();
}

bool ValidationModel::set_field(const std::string& name, nlohmann::json value,
                                std::string& error) {
    const bool changed = host_.set_field(name, std::move(value));
    (void)error;
    // The host change notification revalidates (synchronously when the host
    // is standalone, on the next drain when queue-mediated).
    return changed;
}

const std::string* ValidationModel::field_error(std::string_view field) const {
    const auto it = errors_.find(std::string(field));
    return it != errors_.end() ? &it->second : nullptr;
}

void ValidationModel::revalidate() {
    std::map<std::string, std::string> next;
    for (const auto& [field, validator] : validators_) {
        const nlohmann::json* value = host_.field(field);
        if (auto err = validator(value != nullptr ? *value : nlohmann::json());
            err.has_value()) {
            next[field] = *err;
        }
    }
    if (next != errors_) {
        errors_ = std::move(next);
        notify_change();
    }
}

nlohmann::json ValidationModel::to_json() const {
    return {{"values", host_.object()},
            {"errors", errors_},
            {"valid", errors_.empty()}};
}

// --- StreamModel ---

StreamModel::StreamModel(std::string id, std::string key_field,
                         std::size_t capacity, EvictionPolicy eviction)
    : RecordModel(ModelKind::Stream, std::move(id)),
      key_field_(std::move(key_field)),
      buffer_(capacity, eviction) {}

IngestResult StreamModel::append(nlohmann::json record) {
    const IngestResult result = buffer_.ingest(std::move(record));
    if (result != IngestResult::WouldBlock) {
        notify_change();
    }
    return result;
}

MergeOutcome StreamModel::apply_merge(const nlohmann::json& batch,
                                      MergePolicy policy) {
    MergeOutcome outcome;
    if (!batch.is_array()) {
        outcome.error = "stream '" + id() + "': merge batch is not an array";
        return outcome;
    }
    if (policy == MergePolicy::Upsert && key_field_.empty()) {
        outcome.error = "stream '" + id() +
                        "': upsert requires a declared key "
                        "(Table 7.13)";
        return outcome;
    }
    if (policy == MergePolicy::Replace) {
        buffer_.clear();
    }
    for (const nlohmann::json& record : batch) {
        if (policy == MergePolicy::Upsert) {
            if (!record.is_object() || !record.contains(key_field_) ||
                record[key_field_].is_null()) {
                ++outcome.malformed;
                continue;
            }
            const nlohmann::json& key = record[key_field_];
            bool replaced = false;
            for (std::size_t i = 0; i < buffer_.size(); ++i) {
                const BufferedRecord& existing = buffer_.at(i);
                if (existing.record.is_object() &&
                    existing.record.contains(key_field_) &&
                    existing.record[key_field_] == key) {
                    buffer_.replace_at(i, record);
                    replaced = true;
                    break;
                }
            }
            if (replaced) {
                ++outcome.applied;
                continue;
            }
        }
        if (buffer_.ingest(record) != IngestResult::WouldBlock) {
            ++outcome.applied;
        }
    }
    malformed_ += outcome.malformed;
    key_collisions_ += outcome.key_collisions;
    notify_change();
    return outcome;
}

nlohmann::json StreamModel::to_json() const {
    nlohmann::json records = nlohmann::json::array();
    for (std::size_t i = 0; i < buffer_.size(); ++i) {
        records.push_back(
            {{"seq", buffer_.at(i).seq}, {"record", buffer_.at(i).record}});
    }
    return {{"key", key_field_},
            {"records", records},
            {"dropped", buffer_.dropped()},
            {"malformed", malformed_}};
}

nlohmann::json StreamModel::value_at(std::string_view path) const {
    if (path == "records" || path == "rows") {
        nlohmann::json records = nlohmann::json::array();
        for (std::size_t i = 0; i < buffer_.size(); ++i) {
            records.push_back(buffer_.at(i).record);
        }
        return records;
    }
    return Model::value_at(path);
}

// --- ModelRegistry ---

ModelRegistry::ModelRegistry(Application& app)
    : app_id_(app.app_id()),
      queue_(&app.queue()),
      scheduler_(&app.scheduler()) {}

ModelRegistry::ModelRegistry(std::string app_id)
    : app_id_(std::move(app_id)) {}

Model& ModelRegistry::add(std::unique_ptr<Model> model) {
    if (model == nullptr) {
        throw ModelError("model registry: null model");
    }
    const std::string id = model->id();
    if (models_.count(id) != 0) {
        throw ModelError("model registry: duplicate id '" + id + "'");
    }
    // Address assignment (file 02 §3.5): build the canonical address and
    // round-trip it through the codec so unusable ids fail at registration.
    const std::string address =
        "avui://app/" + app_id_ + "/model/" + encode_segment(id);
    try {
        (void)parse(address);
    } catch (const AddressError& e) {
        throw ModelError("model registry: id '" + id +
                         "' cannot form an address: " + e.what());
    }
    Model& ref = *model;
    model->attach(address, queue_, scheduler_);
    models_.emplace(id, std::move(model));
    return ref;
}

Model* ModelRegistry::lookup(std::string_view id) const {
    const auto it = models_.find(std::string(id));
    return it != models_.end() ? it->second.get() : nullptr;
}

std::string ModelRegistry::address_of(std::string_view id) const {
    const Model* model = lookup(id);
    if (model == nullptr) {
        throw ModelError("model registry: unknown model '" + std::string(id) +
                         "'");
    }
    return model->address();
}

std::vector<std::string> ModelRegistry::model_ids() const {
    std::vector<std::string> ids;
    ids.reserve(models_.size());
    for (const auto& entry : models_) {
        ids.push_back(entry.first);
    }
    return ids; // map order: sorted, deterministic
}

} // namespace avui::data
