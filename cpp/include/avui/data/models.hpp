// Model layer — file 06 §7.6.1 Table 7.18 (AVUI-DAT-030/031).
//
// Models hold application/domain state independently of any provider: every
// model is observable (change notifications ride the runtime queue,
// single-writer delivery), addressable as avui://app/{app}/model/{id}
// (file 02 §3.5), and registered per-Application so the inspector and the
// file-10 control plane can enumerate it (AVUI-DAT-030). Models carry no
// widget coupling — bindings (binding.hpp) map model values onto widget
// properties.
//
// The Table 7.18 model set:
//   ScalarModel      — one typed value with validation + change notification
//   ObjectModel      — a mapping of named typed properties
//   KeyedListModel   — ordered records with a declared unique key field
//   SelectionModel   — cursor + selected-key sets over a keyed collection
//   TreeModel        — parent/child nodes with stable node keys
//   TableModel       — rows plus column metadata over a §7.5.1 RecordBuffer
//   ValidationModel  — per-field errors + form validity over an object model
//   StreamModel      — append-only record sequence in a bounded buffer
//
// Collection models preserve stable keys so selection, cursor, and scroll
// anchors survive replacement, upsert merge, and sorting (AVUI-DAT-031);
// record-bearing models implement the Table 7.13 merge policies as single
// atomic transactions (AVUI-DAT-024).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <list>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/buffers.hpp>

namespace avui {

class Queue;
class Application;
class Scheduler;

namespace data {

inline constexpr std::int64_t kModelNotificationRecoveryMs = 50;

struct ModelNotificationCounters {
    std::uint64_t queue_rejected = 0;
    std::uint64_t recovered = 0;

    nlohmann::json to_json() const;
};

// --- model kinds (Table 7.18) ---
enum class ModelKind : std::uint8_t {
    Scalar,
    Object,
    KeyedList,
    Selection,
    Tree,
    Table,
    Validation,
    Stream,
};

const char* to_string(ModelKind kind) noexcept;

// Merge policies of Table 7.13 (AVUI-DAT-024); the binding schema
// (Schema 7.2) spells them "replace" | "append" | "upsert".
enum class MergePolicy : std::uint8_t { Replace, Append, Upsert };

bool merge_policy_from_string(std::string_view s, MergePolicy& out) noexcept;
const char* to_string(MergePolicy p) noexcept;

class ModelError : public Error {
public:
  explicit ModelError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "config.validation_failed";
            options.category = ErrorCategory::Config;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the configuration and retry construction.";
            return options;
        }()) {}
};

// --- shared value helpers (model + binding layers) ---

// The Schema 7.2 `type` spellings: string, int, float, number, bool,
// object, array, null, any. `number` accepts int or float; `float` accepts
// any JSON number (the spec's worked example declares float for integral
// JSON values too); `int` requires an integral value.
bool json_type_matches(const nlohmann::json& value,
                       std::string_view type) noexcept;
// The json-type spelling used in binding diagnostics (AVUI-DAT-037
// received/expected types).
std::string json_type_name(const nlohmann::json& value);

// One path segment of either a dotted/bracket path (`.field`, `[index]`) or
// an RFC 6901 JSON Pointer. Pointer tokens are resolved against the current
// JSON container, so a numeric token can name an object field or an array
// index without losing JSON Pointer semantics.
struct PathSegment {
    std::string field; // dotted field or decoded pointer token
    std::optional<std::size_t> index;
    bool pointer_token = false;
};

// Parses `a.b[0].c` or RFC 6901 `/a/b/0/c` spellings.
// Throws ModelError on malformed paths.
std::vector<PathSegment> split_path(std::string_view path);

// Path lookup; returns nullptr when any segment misses (missing field,
// index out of range, or a non-container mid-path).
const nlohmann::json* json_path_get(const nlohmann::json& root,
                                    const std::vector<PathSegment>& path);
// Path assignment; creates intermediate objects for field segments. Fails
// (false) through arrays past the end or non-container mid-paths.
bool json_path_set(nlohmann::json& root, const std::vector<PathSegment>& path,
                   const nlohmann::json& value);

// --- the observable model base ---

// Change notification (file 02 §3.4 reactivity): every committed mutation
// bumps a monotonic version and fans out to subscribers. With a runtime
// queue wired (ModelRegistry does this), delivery is posted to lane 2
// (provider/data, Table 4.7) coalesced per model — observers re-read the
// model, so collapsed notifications never resurrect stale state; without a
// queue (standalone unit tests) delivery is synchronous.
class Model {
  public:
    Model(ModelKind kind, std::string id);
    virtual ~Model();

    Model(const Model&) = delete;
    Model& operator=(const Model&) = delete;

    ModelKind kind() const noexcept { return kind_; }
    const std::string& id() const noexcept { return id_; }
    // avui://app/{app}/model/{id}, assigned by the ModelRegistry.
    const std::string& address() const noexcept { return address_; }
    // Monotonic change counter (one bump per committed mutation).
    std::uint64_t version() const noexcept { return version_; }
    const ModelNotificationCounters& notification_counters() const noexcept {
        return notification_counters_;
    }

    using ChangeCallback = std::function<void(Model&)>;
    std::uint64_t subscribe(ChangeCallback callback);
    bool unsubscribe(std::uint64_t id);

    // Inspector projection (file-13 seam).
    virtual nlohmann::json to_json() const = 0;

    // Binding seam (Schema 7.2 source/target paths): dotted-path access over
    // the model's value projection. Default: over to_json(); set_value_at
    // default rejects (the model is read-only to bindings).
    virtual nlohmann::json value_at(std::string_view path) const;
    virtual bool set_value_at(std::string_view path,
                              const nlohmann::json& value, std::string& error);

  protected:
    // Commit one mutation: bump the version and notify subscribers.
    void notify_change();

  private:
    friend class ModelRegistry;
    // Registry wiring: address + queue-mediated notification.
    void attach(std::string address, Queue* queue, Scheduler* scheduler);
    void post_notification();
    void deliver_notification(bool recovered);
    void arm_notification_recovery();
    void maybe_cancel_notification_recovery();
    void recover_notification();
    void deliver_change();

    ModelKind kind_;
    std::string id_;
    std::string address_;
    Queue* queue_ = nullptr;
    Scheduler* scheduler_ = nullptr;
    std::uint64_t version_ = 0;
    std::vector<std::pair<std::uint64_t, ChangeCallback>> subscribers_;
    std::uint64_t next_sub_id_ = 1;
    bool notification_pending_ = false;
    bool notification_posted_ = false;
    std::uint64_t notification_timer_ = 0;
    ModelNotificationCounters notification_counters_;
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
};

// --- record-batch merge target (Table 7.13, AVUI-DAT-024) ---

struct MergeOutcome {
    std::uint64_t applied = 0;        // records merged
    std::uint64_t malformed = 0;      // missing/null key under upsert, etc.
    std::uint64_t key_collisions = 0; // duplicate keys collapsed in batch
    std::string error;                // batch-level rejection (non-empty)
    bool ok() const { return error.empty(); }
};

// The record-bearing models (keyed list, table, stream/log) accept
// record-batch merges. Upsert requires a declared key field whose values
// are unique and equality-comparable — validated at config time by the
// binding engine and guarded again here (Table 7.13).
class RecordModel : public Model {
  public:
    using Model::Model;
    // The declared stable key field; empty when the model has none.
    virtual const std::string& declared_key() const = 0;
    // Apply one batch (a JSON array of records) atomically: observers see
    // one notification for the whole merge (§7.4.2).
    virtual MergeOutcome apply_merge(const nlohmann::json& batch,
                                     MergePolicy policy) = 0;
    // Cumulative across merges (surfaced with the §7.5 counters).
    virtual std::uint64_t malformed_count() const = 0;
    virtual std::uint64_t key_collisions() const = 0;
};

// Key-source interface for selection models: stable-key membership.
class KeySource {
  public:
    virtual ~KeySource() = default;
    virtual bool contains_key(const nlohmann::json& key) const = 0;
};

// --- 1. observable scalar ---
class ScalarModel final : public Model {
  public:
    using Validator =
        std::function<std::optional<std::string>(const nlohmann::json& value)>;

    ScalarModel(std::string id, std::string type,
                nlohmann::json initial = nlohmann::json(),
                Validator validator = {});

    const std::string& type() const noexcept { return type_; }
    const nlohmann::json& value() const noexcept { return value_; }
    // Type-check + validate + assign; on rejection the previous value is
    // retained and `error` explains why.
    bool set(nlohmann::json value, std::string& error);

    nlohmann::json to_json() const override;
    nlohmann::json value_at(std::string_view path) const override;
    bool set_value_at(std::string_view path, const nlohmann::json& value,
                      std::string& error) override;

  private:
    std::string type_;
    nlohmann::json value_;
    Validator validator_;
};

// --- 2. observable object ---
class ObjectModel final : public Model {
  public:
    explicit ObjectModel(std::string id,
                         nlohmann::json initial = nlohmann::json::object());

    const nlohmann::json& object() const noexcept { return object_; }
    const nlohmann::json* field(std::string_view name) const;
    bool set_field(const std::string& name, nlohmann::json value);
    bool remove_field(const std::string& name);
    std::vector<std::string> field_names() const; // sorted

    nlohmann::json to_json() const override { return object_; }
    nlohmann::json value_at(std::string_view path) const override;
    bool set_value_at(std::string_view path, const nlohmann::json& value,
                      std::string& error) override;

  private:
    nlohmann::json object_;
};

// --- 3. keyed list ---
class KeyedListModel final : public RecordModel, public KeySource {
  public:
    // `key_field` is the declared stable key (Table 7.18); records without a
    // present, non-null, equality-comparable (string/number/bool) key value
    // are counted malformed and skipped.
    KeyedListModel(
        std::string id, std::string key_field,
        std::size_t buffer_capacity = RecordBuffer::kDefaultCapacity,
        EvictionPolicy eviction = EvictionPolicy::DropOldest);

    const std::string& declared_key() const override { return key_field_; }

    // Insert or replace-in-place by key (buffer order preserved on replace,
    // AVUI-DAT-031); new keys append. Returns false for a malformed record.
    bool upsert(nlohmann::json record);
    bool remove(const nlohmann::json& key);
    // Atomic full replacement (one notification); malformed records in the
    // batch are counted and skipped.
    void replace_all(const std::vector<nlohmann::json>& records);
    void clear();

    const RecordBuffer& buffer() const { return buffer_; }
    std::size_t size() const { return buffer_.size(); }
    const nlohmann::json& at(std::size_t index) const {
        return buffer_.at(index).record;
    }
    const nlohmann::json* get(const nlohmann::json& key) const;
    std::optional<std::size_t> find(const nlohmann::json& key) const;
    bool contains_key(const nlohmann::json& key) const override {
        return find(key).has_value();
    }
    std::vector<nlohmann::json> keys() const;

    // In-place reorder (keys — and therefore selection/scroll anchors — are
    // untouched, AVUI-DAT-031).
    void sort_by(const std::function<bool(const nlohmann::json&,
                                          const nlohmann::json&)>& less);

    MergeOutcome apply_merge(const nlohmann::json& batch,
                             MergePolicy policy) override;
    std::uint64_t malformed_count() const override { return malformed_; }
    std::uint64_t key_collisions() const override { return key_collisions_; }

    nlohmann::json to_json() const override;
    nlohmann::json value_at(std::string_view path) const override;

  private:
    static bool key_usable(const nlohmann::json& key) noexcept;
    void normalize_summary_marker();
    void rebuild_index();

    std::string key_field_;
    RecordBuffer buffer_;
    std::map<nlohmann::json, std::size_t> index_;
    std::uint64_t malformed_ = 0;
    std::uint64_t key_collisions_ = 0;
};

// --- 4. selection ---
// Cursor + selected-key set over a host keyed collection (Table 7.18).
// References host keys only: when the host drops a key (removal, eviction)
// the selection prunes it on the next host change notification, so a stale
// anchor never dangles (AVUI-DAT-031).
class SelectionModel final : public Model {
  public:
    static constexpr std::size_t kMaxSelections = 4096; // P-7 bound

    SelectionModel(std::string id, Model& host, const KeySource& keys);
    ~SelectionModel() override;

    const Model& host() const { return host_; }

    bool set_cursor(nlohmann::json key); // must exist in the host
    void clear_cursor();
    const std::optional<nlohmann::json>& cursor() const { return cursor_; }

    bool select(nlohmann::json key); // must exist; bounded
    bool deselect(const nlohmann::json& key);
    bool toggle(nlohmann::json key);
    void clear();
    bool is_selected(const nlohmann::json& key) const;
    const std::vector<nlohmann::json>& selected() const { return selected_; }

    nlohmann::json to_json() const override;

  private:
    void prune();

    Model& host_;
    const KeySource& keys_;
    std::uint64_t host_sub_ = 0;
    std::optional<nlohmann::json> cursor_;
    std::vector<nlohmann::json> selected_; // insertion order
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
};

// --- 5. tree ---
class TreeModel final : public Model, public KeySource {
  public:
    static constexpr std::size_t kMaxNodes = 1'000'000;

    // Node keys are extracted from the declared key field of each node
    // value (an object) — the same stable-key rule as the keyed list.
    TreeModel(std::string id, std::string node_key_field);

    const std::string& node_key_field() const { return node_key_field_; }

    // Adds a node under `parent` (null key = root). Fails when the key is
    // missing/duplicate or the parent does not exist.
    bool add_node(nlohmann::json value, const nlohmann::json& parent,
                  std::string& error);
    // Atomically appends a whole sibling batch beneath one parent. The
    // parent must already exist, every child must have a distinct usable
    // key, and the model bound must remain satisfied. A rejected batch does
    // not mutate the tree; a successful batch emits one change notification.
    bool add_children(const nlohmann::json& parent,
                      std::vector<nlohmann::json> values, std::string& error);
    // Replaces one node's value without changing its stable key, parent,
    // children, insertion order, or any cursor/selection anchors referring
    // to it. The declared key field must still equal `key`.
    bool update_node(const nlohmann::json& key, nlohmann::json value,
                     std::string& error);
    // Removes the node and its whole subtree; returns the removed count.
    std::size_t remove_node(const nlohmann::json& key);
    // Reparents a subtree; rejected (false) when it would create a cycle.
    bool move_node(const nlohmann::json& key, const nlohmann::json& new_parent,
                   std::string& error);

    bool contains(const nlohmann::json& key) const;
    bool contains_key(const nlohmann::json& key) const override {
        return contains(key);
    }
    const nlohmann::json* get(const nlohmann::json& key) const;
    const nlohmann::json* parent_of(const nlohmann::json& key) const;
    // Children in insertion order (stable across non-structural changes).
    std::vector<nlohmann::json> children_of(const nlohmann::json& key) const;
    std::vector<nlohmann::json> roots() const;
    std::size_t size() const { return nodes_.size(); }

    nlohmann::json to_json() const override;

  private:
    struct Node {
        nlohmann::json key;
        nlohmann::json parent; // null for roots
        nlohmann::json value;
        std::vector<nlohmann::json> children; // insertion order
    };
    Node* find_node(const nlohmann::json& key);
    const Node* find_node(const nlohmann::json& key) const;
    bool in_subtree(const nlohmann::json& root,
                    const nlohmann::json& key) const;

    std::string node_key_field_;
    using NodeList = std::list<Node>;
    using NodeIndex = std::map<nlohmann::json, NodeList::iterator>;

    NodeList nodes_;  // stable storage; insertion order is inspection order
    NodeIndex index_; // stable key -> node; logarithmic lookup
    std::vector<nlohmann::json> roots_;
};

// --- 6. table ---

// Column metadata (Table 7.18, file 05 §6.2.7): name, declared type, width
// policy, and sort/filter participation.
struct ColumnMeta {
    ColumnMeta() = default;
    ColumnMeta(std::string stable_name, std::string value_type,
               std::string width, bool can_sort, bool can_filter,
               std::string display_header = {}, bool initially_hidden = false)
        : name(std::move(stable_name)),
          type(std::move(value_type)),
          width_policy(std::move(width)),
          sortable(can_sort),
          filterable(can_filter),
          header(std::move(display_header)),
          hidden(initially_hidden) {}

    std::string name;
    std::string type = "any"; // the json_type_matches spellings
    std::string width_policy; // e.g. "auto", "fixed(12)"; free-form
    bool sortable = true;
    bool filterable = true;
    // Optional declarative presentation metadata. `name` remains the stable
    // data key; header defaults to it. Hidden columns stay in the model and
    // are omitted only by table presentation.
    std::string header;
    bool hidden = false;

    nlohmann::json to_json() const;
    static ColumnMeta from_json(const nlohmann::json& j); // throws ModelError
};

class TableModel final : public RecordModel, public KeySource {
  public:
    TableModel(std::string id, std::string row_key,
               std::vector<ColumnMeta> columns,
               std::size_t buffer_capacity = RecordBuffer::kDefaultCapacity,
               EvictionPolicy eviction = EvictionPolicy::DropOldest);

    const std::string& declared_key() const override { return row_key_; }
    const std::vector<ColumnMeta>& columns() const { return columns_; }
    const ColumnMeta* column(std::string_view name) const;

    const RecordBuffer& buffer() const { return buffer_; }
    std::size_t row_count() const { return buffer_.size(); }
    // Rows in buffer order with their record identity (§7.5.1).
    std::vector<BufferedRecord> rows() const;
    const BufferedRecord* find_by_key(const nlohmann::json& key) const;
    bool contains_key(const nlohmann::json& key) const override {
        return find_by_key(key) != nullptr;
    }

    MergeOutcome apply_merge(const nlohmann::json& batch,
                             MergePolicy policy) override;
    std::uint64_t malformed_count() const override { return malformed_; }
    std::uint64_t key_collisions() const override { return key_collisions_; }

    nlohmann::json to_json() const override;
    nlohmann::json value_at(std::string_view path) const override;

  private:
    std::string row_key_;
    std::vector<ColumnMeta> columns_;
    RecordBuffer buffer_;
    std::uint64_t malformed_ = 0;
    std::uint64_t key_collisions_ = 0;
};

// --- 7. validation ---
// Per-field validators over an object model: revalidated on every host
// change; exposes per-field errors and form-level validity (Table 7.18).
class ValidationModel final : public Model {
  public:
    using Validator = std::function<std::optional<std::string>(
        const nlohmann::json& field_value)>; // nullopt = valid

    // The host object model must outlive the validation model.
    ValidationModel(std::string id, ObjectModel& host);
    ~ValidationModel() override;

    void add_validator(std::string field, Validator validator);

    // Field value passthrough (validation models bind as forms: the host
    // object carries the values).
    bool set_field(const std::string& name, nlohmann::json value,
                   std::string& error);

    bool valid() const { return errors_.empty(); }
    const std::map<std::string, std::string>& errors() const { return errors_; }
    const std::string* field_error(std::string_view field) const;

    nlohmann::json to_json() const override;

  private:
    void revalidate();

    ObjectModel& host_;
    std::uint64_t host_sub_ = 0;
    std::vector<std::pair<std::string, Validator>> validators_;
    std::map<std::string, std::string> errors_; // sorted = deterministic
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
};

// --- 8. bounded append-only stream/log ---
class StreamModel final : public RecordModel {
  public:
    // `key_field` may be empty (record.seq is the identity, Table 7.18).
    StreamModel(std::string id, std::string key_field = "",
                std::size_t capacity = RecordBuffer::kDefaultCapacity,
                EvictionPolicy eviction = EvictionPolicy::DropOldest);

    const std::string& declared_key() const override { return key_field_; }

    // Append one record; eviction per the §7.5.1 policy (block reports
    // WouldBlock — the source must pause).
    IngestResult append(nlohmann::json record);

    const RecordBuffer& buffer() const { return buffer_; }
    std::size_t size() const { return buffer_.size(); }

    MergeOutcome apply_merge(const nlohmann::json& batch,
                             MergePolicy policy) override;
    std::uint64_t malformed_count() const override { return malformed_; }
    std::uint64_t key_collisions() const override { return key_collisions_; }

    nlohmann::json to_json() const override;
    nlohmann::json value_at(std::string_view path) const override;

  private:
    std::string key_field_;
    RecordBuffer buffer_;
    std::uint64_t malformed_ = 0;
    std::uint64_t key_collisions_ = 0;
};

// --- the per-Application registry (AVUI-DAT-030) ---

// Owns the application's models, assigns their avui:// addresses, and wires
// queue-mediated change notification. Application-owned models exist
// independently of any provider.
class ModelRegistry {
  public:
    explicit ModelRegistry(Application& app);
    // Standalone (no runtime queue → synchronous notification); tests only.
    explicit ModelRegistry(std::string app_id);

    ModelRegistry(const ModelRegistry&) = delete;
    ModelRegistry& operator=(const ModelRegistry&) = delete;

    // Throws ModelError on a duplicate id or an id that cannot round-trip
    // an address segment.
    Model& add(std::unique_ptr<Model> model);
    Model* lookup(std::string_view id) const;
    std::string address_of(std::string_view id) const;
    // Deterministic enumeration (sorted ids) for the inspector/control plane.
    std::vector<std::string> model_ids() const;
    std::size_t size() const { return models_.size(); }

  private:
    std::string app_id_;
    Queue* queue_ = nullptr;
    Scheduler* scheduler_ = nullptr;
    std::map<std::string, std::unique_ptr<Model>> models_; // sorted
};

} // namespace data
} // namespace avui
