// Local AVUI/C++ micro-benchmarks (AVUI-PERF-001…008, AVUI-TEST-039/040).
//
// Standalone driver: g++ -std=c++17 -O2 -I<repo>/cpp/include -o avui_bench
// avui_bench.cpp -L<build>/cpp -lavui_core -lavui_config -lavui_terminal
// (see build.sh). Prints one JSON line per case:
//   {"kind":"environment", ...}
//   {"kind":"bench-case","identifier":...,"samples":[...], ...}
// The Python harness (python -m avui.testing.bench --cpp-binary ...) ingests
// these lines into canonical avui.bench-result/v1 records. Every threshold
// declared here is provisional; no CI.

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <memory>
#include <string>
#include <string_view>
#include <vector>

#include <avui/c/error.h>
#include <avui/c/version.h>
#include <avui/config/source.hpp>
#include <avui/layout/containers.hpp>
#include <avui/layout/node.hpp>
#include <avui/render/canvas.hpp>
#include <avui/render/diff.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/predicate.hpp>

namespace {

// --- JSON emission ----------------------------------------------------------

std::string json_escape(std::string_view text) {
  std::string out;
  out.reserve(text.size() + 8);
  for (const char character : text) {
    switch (character) {
    case '"':
      out += "\\\"";
      break;
    case '\\':
      out += "\\\\";
      break;
    case '\n':
      out += "\\n";
      break;
    case '\t':
      out += "\\t";
      break;
    default:
      if (static_cast<unsigned char>(character) < 0x20) {
        char buffer[8];
        std::snprintf(buffer, sizeof(buffer), "\\u%04x", character);
        out += buffer;
      } else {
        out += character;
      }
    }
  }
  return out;
}

void json_string_array(std::string &out,
                       const std::vector<std::string> &items) {
  out += '[';
  for (std::size_t i = 0; i < items.size(); ++i) {
    if (i != 0) {
      out += ',';
    }
    out += '"';
    out += json_escape(items[i]);
    out += '"';
  }
  out += ']';
}

// --- timing -----------------------------------------------------------------

double seconds_since(const std::chrono::steady_clock::time_point &start) {
  return std::chrono::duration<double>(std::chrono::steady_clock::now() - start)
      .count();
}

// --- case model -------------------------------------------------------------

struct CaseSpec {
  std::string identifier;
  std::string title;
  std::vector<std::string> requirement_ids;
  std::string unit;
  std::uint64_t ops_per_sample;
  int warmup;
  int runs;
  double threshold_p95_s;
  std::string threshold_basis;
  std::string rationale;
  std::string dataset_json; // pre-rendered JSON object body
  std::string mode;
  std::function<double()> sample;
};

constexpr int kRuns = 30;
constexpr int kWarmup = 5;

// Provisional ceilings (Table 15.15 rows / legacy baselines; never gates).
constexpr double kFrameIncrementalP95 = 0.016;
constexpr double kFrameFullP95 = 0.050;
const char *kDerived =
    "provisional: local engineering budget derived from the Table 15.15 "
    "provisional ceilings; not a release gate (AVUI-PERF-006, TEST-040)";

// --- benchmark tree fixtures -------------------------------------------------

constexpr std::size_t kLayoutContainers = 10;
constexpr std::size_t kLayoutLeaves = 20;
constexpr std::size_t kTagNodes = 10'000;
constexpr std::size_t kTagFanout = 4;
constexpr std::size_t kParserDocumentBytes = 32 * 1024;
constexpr std::size_t kQueueMessages = 4096;
constexpr std::size_t kQueueBatch = 256;
constexpr std::size_t kQueueRounds = 16;
constexpr std::size_t kAbiOps = 4096;

class BenchLeaf final : public avui::layout::LayoutNode {
public:
  BenchLeaf(std::string id, avui::Size intrinsic)
      : id_(std::move(id)), intrinsic_(intrinsic) {}

  std::string_view id() const override { return id_; }
  avui::Visibility visibility() const override {
    return avui::Visibility::VISIBLE;
  }
  avui::Size measure(avui::layout::LayoutContext &,
                     avui::Size available) override {
    measured_ = avui::Size{std::min(intrinsic_.width, available.width),
                           std::min(intrinsic_.height, available.height)};
    return measured_;
  }
  void arrange(avui::layout::LayoutContext &, avui::Rect frame) override {
    arranged_ = frame;
  }
  avui::Size measured_size() const override { return measured_; }
  avui::Rect arranged_rect() const override { return arranged_; }
  std::size_t child_count() const override { return 0; }
  avui::layout::LayoutNode *child(std::size_t) override { return nullptr; }
  const avui::layout::BoxModel &box_model() const override { return box_; }
  avui::layout::OverflowPolicy
  overflow_policy(avui::layout::Axis) const override {
    return avui::layout::OverflowPolicy::Clip;
  }
  avui::layout::EllipsisPlacement ellipsis_placement() const override {
    return avui::layout::EllipsisPlacement::End;
  }
  bool collapsed() const override { return false; }
  std::string_view source_location() const override { return {}; }

private:
  std::string id_;
  avui::Size intrinsic_;
  avui::layout::BoxModel box_;
  avui::Size measured_{};
  avui::Rect arranged_{};
};

class BenchContainer final : public avui::layout::LayoutNode {
public:
  BenchContainer(std::string id, avui::layout::StackLayout policy)
      : id_(std::move(id)), policy_(std::move(policy)) {}

  BenchContainer &add(std::unique_ptr<avui::layout::LayoutNode> child) {
    children_.push_back(std::move(child));
    return *this;
  }

  std::string_view id() const override { return id_; }
  avui::Visibility visibility() const override {
    return avui::Visibility::VISIBLE;
  }
  avui::Size measure(avui::layout::LayoutContext &ctx,
                     avui::Size available) override {
    measured_ = policy_.measure(ctx, *this, available);
    return measured_;
  }
  void arrange(avui::layout::LayoutContext &ctx, avui::Rect frame) override {
    arranged_ = frame;
    policy_.arrange(ctx, *this, frame);
  }
  avui::Size measured_size() const override { return measured_; }
  avui::Rect arranged_rect() const override { return arranged_; }
  std::size_t child_count() const override { return children_.size(); }
  avui::layout::LayoutNode *child(std::size_t i) override {
    return children_[i].get();
  }
  const avui::layout::BoxModel &box_model() const override { return box_; }
  avui::layout::OverflowPolicy
  overflow_policy(avui::layout::Axis) const override {
    return avui::layout::OverflowPolicy::Clip;
  }
  avui::layout::EllipsisPlacement ellipsis_placement() const override {
    return avui::layout::EllipsisPlacement::End;
  }
  bool collapsed() const override { return false; }
  std::string_view source_location() const override { return {}; }

private:
  std::string id_;
  avui::layout::StackLayout policy_;
  std::vector<std::unique_ptr<avui::layout::LayoutNode>> children_;
  avui::layout::BoxModel box_;
  avui::Size measured_{};
  avui::Rect arranged_{};
};

class BenchTagNode final : public avui::tags::TaggableNode {
public:
  BenchTagNode(std::string id, std::string type_name)
      : id_(std::move(id)), type_name_(std::move(type_name)) {}

  BenchTagNode &add(std::unique_ptr<BenchTagNode> child) {
    child->parent_ = this;
    children_.push_back(std::move(child));
    return *children_.back();
  }
  BenchTagNode &assign(std::string raw) {
    assignments_.push_back(avui::tags::TagAssignment{
        avui::tags::Tag::parse(raw), avui::tags::Provenance::Config});
    return *this;
  }

  std::string_view id() const override { return id_; }
  std::string_view type_name() const override { return type_name_; }
  const std::vector<avui::tags::TagAssignment> &
  tag_assignments() const override {
    return assignments_;
  }
  bool pseudo_state(std::string_view name) const override {
    return name == "disabled";
  }
  const avui::tags::TaggableNode *parent() const override { return parent_; }
  std::size_t child_count() const override { return children_.size(); }
  const avui::tags::TaggableNode *child(std::size_t i) const override {
    return children_[i].get();
  }

private:
  std::string id_;
  std::string type_name_;
  std::vector<avui::tags::TagAssignment> assignments_;
  BenchTagNode *parent_ = nullptr;
  std::vector<std::unique_ptr<BenchTagNode>> children_;
};

std::unique_ptr<BenchContainer> build_layout_tree() {
  avui::layout::StackLayout root_policy;
  root_policy.axis = avui::layout::Axis::Vertical;
  root_policy.tracks = std::vector<avui::layout::Length>(
      kLayoutContainers, avui::layout::Length::fr(1));
  root_policy.gap = 0;
  auto root = std::make_unique<BenchContainer>("root", root_policy);
  for (std::size_t c = 0; c < kLayoutContainers; ++c) {
    avui::layout::StackLayout row_policy;
    row_policy.axis = avui::layout::Axis::Horizontal;
    row_policy.tracks = std::vector<avui::layout::Length>(
        kLayoutLeaves, avui::layout::Length::fr(1));
    row_policy.gap = 0;
    auto row =
        std::make_unique<BenchContainer>("row" + std::to_string(c), row_policy);
    for (std::size_t l = 0; l < kLayoutLeaves; ++l) {
      row->add(std::make_unique<BenchLeaf>(
          "n" + std::to_string(c) + "-" + std::to_string(l), avui::Size{4, 1}));
    }
    root->add(std::move(row));
  }
  return root;
}

std::unique_ptr<BenchTagNode> build_tag_tree() {
  auto root = std::make_unique<BenchTagNode>("root", "View");
  std::vector<BenchTagNode *> frontier{root.get()};
  std::size_t created = 1;
  while (created < kTagNodes) {
    BenchTagNode *parent = frontier.front();
    frontier.erase(frontier.begin());
    for (std::size_t i = 0; i < kTagFanout && created < kTagNodes; ++i) {
      auto child = std::make_unique<BenchTagNode>("n" + std::to_string(created),
                                                  "Label");
      if (created % 3 == 0) {
        child->assign("prod");
      }
      if (created % 7 == 0) {
        child->assign("deprecated");
      }
      frontier.push_back(&parent->add(std::move(child)));
      ++created;
    }
  }
  return root;
}

void mount_tag_index(avui::tags::TagIndex &index, const BenchTagNode &root) {
  for (const char *name : {"View", "Label", "Table", "Button", "Dialog"}) {
    if (!index.types().register_type(name)) {
      std::fprintf(stderr, "bench: tag type registration failed\n");
      std::exit(1);
    }
  }
  index.notify_mounted(root);
}

std::string build_parser_document(std::size_t total_bytes) {
  std::string document = "records:\n";
  std::size_t index = 0;
  while (document.size() < total_bytes) {
    char line[160];
    std::snprintf(line, sizeof(line),
                  "  - id: r%06zu\n    name: item-%06zu\n    value: %zu\n"
                  "    tags: [prod, wave%zu]\n",
                  index, index, (index * 7) % 100000, index % 8);
    document += line;
    ++index;
  }
  return document;
}

avui::Canvas build_canvas(avui::Size size, int seed) {
  avui::Canvas canvas(size);
  avui::Painter painter(canvas, avui::Rect{avui::Point{0, 0}, size});
  for (int row = 0; row < size.height; ++row) {
    char text[32];
    std::snprintf(text, sizeof(text), "row-%04d-%03d", row, seed);
    painter.write_text(avui::Point{0, row}, text, avui::Style{});
  }
  return canvas;
}

// --- cases -------------------------------------------------------------------

std::vector<CaseSpec> build_cases() {
  std::vector<CaseSpec> cases;

  // 1. Frame diff.
  {
    const avui::Size size{120, 40};
    static const avui::Canvas old_frame = build_canvas(size, 1);
    static const avui::Canvas new_frame = build_canvas(size, 2);
    CaseSpec spec;
    spec.identifier = "cpp.frame.diff.120x40";
    spec.title = "Frame diff, 120x40 canvases with per-row churn";
    spec.requirement_ids = {"AVUI-PERF-005", "AVUI-PERF-006"};
    spec.unit = "s/op";
    spec.ops_per_sample = 1;
    spec.warmup = kWarmup;
    spec.runs = kRuns;
    spec.threshold_p95_s = kFrameIncrementalP95 / 4;
    spec.threshold_basis = kDerived;
    spec.rationale =
        "diff_frames over two 120x40 canvases whose rows differ; parity "
        "arm of the Python py.frame.diff.120x40 case.";
    spec.dataset_json = "\"size\":\"120x40\",\"changed_rows\":\"all\"";
    spec.mode = "developer";
    spec.sample = [] {
      const auto start = std::chrono::steady_clock::now();
      const avui::DiffTransaction transaction =
          avui::diff_frames(old_frame, new_frame);
      const double elapsed = seconds_since(start);
      if (transaction.runs.empty()) {
        std::fprintf(stderr, "bench: diff produced no runs\n");
        std::exit(1);
      }
      return elapsed;
    };
    cases.push_back(std::move(spec));
  }

  // 2. Layout.
  {
    static std::unique_ptr<BenchContainer> tree = build_layout_tree();
    static avui::layout::LayoutContext context{1, 1};
    CaseSpec spec;
    spec.identifier = "cpp.layout.nested.10x20";
    spec.title = "Layout measure+arrange, 10 containers x 20 leaves";
    spec.requirement_ids = {"AVUI-PERF-005", "AVUI-PERF-006"};
    spec.unit = "s/op";
    spec.ops_per_sample = 1;
    spec.warmup = kWarmup;
    spec.runs = kRuns;
    spec.threshold_p95_s = kFrameIncrementalP95 / 4;
    spec.threshold_basis = kDerived;
    spec.rationale =
        "One full measure/arrange pass of a 210-node nested stack tree; "
        "parity arm of py.layout.nested.10x20.";
    spec.dataset_json = "\"containers\":10,\"leaves\":20";
    spec.mode = "developer";
    spec.sample = [] {
      const auto start = std::chrono::steady_clock::now();
      tree->measure(context, avui::Size{120, 40});
      tree->arrange(context,
                    avui::Rect{avui::Point{0, 0}, avui::Size{120, 40}});
      return seconds_since(start);
    };
    cases.push_back(std::move(spec));
  }

  // 3. Tag query.
  {
    static std::unique_ptr<BenchTagNode> tree = build_tag_tree();
    static avui::tags::TagIndex &index = [] -> avui::tags::TagIndex & {
      static avui::tags::TagIndex value;
      mount_tag_index(value, *tree);
      return value;
    }();
    static const avui::tags::CompileResult compiled =
        avui::tags::compile_query("prod,!deprecated", &index.types());
    CaseSpec spec;
    spec.identifier = "cpp.tags.query.10k";
    spec.title = "Selector query over a 10,000-node tagged tree";
    spec.requirement_ids = {"AVUI-PERF-003", "AVUI-PERF-006"};
    spec.unit = "s/op";
    spec.ops_per_sample = 1;
    spec.warmup = kWarmup;
    spec.runs = kRuns;
    spec.threshold_p95_s = kFrameFullP95 / 4;
    spec.threshold_basis = kDerived;
    spec.rationale =
        "compile-once/query-many selector evaluation over a fanout-4 "
        "10,000-node tree; parity arm of py.tags.query.10k.";
    spec.dataset_json =
        "\"nodes\":10000,\"fanout\":4,\"query\":\"prod,!deprecated\"";
    spec.mode = "developer";
    spec.sample = [] {
      const auto start = std::chrono::steady_clock::now();
      const avui::tags::QueryResult result = index.query(*compiled.matcher);
      const double elapsed = seconds_since(start);
      if (result.nodes.empty()) {
        std::fprintf(stderr, "bench: tag query matched nothing\n");
        std::exit(1);
      }
      return elapsed;
    };
    cases.push_back(std::move(spec));
  }

  // 4. Parser throughput.
  {
    static const std::string document =
        build_parser_document(kParserDocumentBytes);
    CaseSpec spec;
    spec.identifier = "cpp.parser.yaml.32k";
    spec.title = "Bounded YAML 1.2 source parse, ~32 KiB document";
    spec.requirement_ids = {"AVUI-PERF-006"};
    spec.unit = "s/op";
    spec.ops_per_sample = 1;
    spec.warmup = kWarmup;
    spec.runs = kRuns;
    spec.threshold_p95_s = kFrameFullP95 * 2;
    spec.threshold_basis = kDerived;
    spec.rationale = "parse_data_source over a fixed ~32 KiB generated records "
                     "document; parity arm of py.parser.yaml.32k.";
    spec.dataset_json = "\"document_bytes\":32768,\"shape\":\"records list\"";
    spec.mode = "developer";
    spec.sample = [] {
      const auto start = std::chrono::steady_clock::now();
      const avui::config::SourceResult result =
          avui::config::parse_data_source(document, "<bench>");
      const double elapsed = seconds_since(start);
      if (!result.ok()) {
        std::fprintf(stderr, "bench: parser document failed\n");
        std::exit(1);
      }
      return elapsed;
    };
    cases.push_back(std::move(spec));
  }

  // 5. Queue latency.
  {
    CaseSpec spec;
    spec.identifier = "cpp.queue.postdrain.4096";
    spec.title =
        "Runtime queue post+drain amortized latency, 4096 INPUT messages";
    spec.requirement_ids = {"AVUI-PERF-005", "AVUI-PERF-007"};
    spec.unit = "s/op";
    spec.ops_per_sample = kQueueMessages;
    spec.warmup = kWarmup;
    spec.runs = kRuns;
    spec.threshold_p95_s = kFrameIncrementalP95 / kQueueMessages;
    spec.threshold_basis = kDerived;
    spec.rationale =
        "Amortized post-plus-drain cost per message over 16 bounded INPUT "
        "rounds at the 256-message lane capacity and 64-message per-cycle "
        "batch cap; parity arm of py.queue.postdrain.4096.";
    spec.dataset_json =
        "\"messages\":4096,\"lane\":\"input\",\"lane_capacity\":256,"
        "\"rounds\":16,\"batch_cap_per_cycle\":64";
    spec.mode = "normative";
    spec.sample = [] {
      avui::Queue queue;
      std::uint64_t posted = 0;
      std::uint64_t drained = 0;
      const auto start = std::chrono::steady_clock::now();
      for (std::size_t round = 0; round < kQueueRounds; ++round) {
        for (std::size_t i = 0; i < kQueueBatch; ++i) {
          const avui::PostResult result =
              queue.post(avui::Message{nullptr, avui::Lane::Input});
          if (result != avui::PostResult::Accepted) {
            std::fprintf(stderr, "bench: queue post rejected\n");
            std::exit(1);
          }
          ++posted;
        }
        while (true) {
          const std::size_t executed = queue.drain(64);
          if (executed == 0) {
            break;
          }
          drained += executed;
        }
      }
      const double total = seconds_since(start);
      if (drained != posted) {
        std::fprintf(stderr, "bench: queue batch was not drained\n");
        std::exit(1);
      }
      return total;
    };
    cases.push_back(std::move(spec));
  }

  // 6. C ABI / host seam.
  {
    CaseSpec spec;
    spec.identifier = "cpp.abi.host.roundtrip";
    spec.title = "C ABI host seam: alloc/free and error projection round trip";
    spec.requirement_ids = {"AVUI-PERF-006"};
    spec.unit = "s/op";
    spec.ops_per_sample = kAbiOps;
    spec.warmup = kWarmup;
    spec.runs = kRuns;
    spec.threshold_p95_s = kFrameIncrementalP95 / kAbiOps;
    spec.threshold_basis = kDerived;
    spec.rationale =
        "Host-seam microbench: avui_alloc/avui_free of a 64-byte buffer "
        "plus an avui_error_copy/avui_error_free_contents cycle; the ABI "
        "boundary cost hosts pay per host-mode call.";
    spec.dataset_json = "\"alloc_bytes\":64,\"abi_version_reported\":true";
    spec.mode = "developer";
    spec.sample = [] {
      const std::uint32_t abi_version = avui_abi_version();
      const auto start = std::chrono::steady_clock::now();
      for (std::size_t i = 0; i < kAbiOps; ++i) {
        void *buffer = avui_alloc(64);
        if (buffer == nullptr) {
          std::fprintf(stderr, "bench: avui_alloc failed\n");
          std::exit(1);
        }
        avui_error_t projection{};
        projection.size = sizeof(avui_error_t);
        avui_error_copy(nullptr, &projection);
        avui_error_free_contents(&projection);
        avui_free(buffer);
      }
      const double total = seconds_since(start);
      if (abi_version == 0) {
        std::fprintf(stderr, "bench: abi version was zero\n");
        std::exit(1);
      }
      return total;
    };
    cases.push_back(std::move(spec));
  }

  return cases;
}

} // namespace

int main() {
  // Environment identity first (the Python harness consumes it).
  std::printf("{\"kind\":\"environment\",\"compiler\":\"g++\","
              "\"compiler_version\":\"%s\",\"flags\":\"-std=c++17 -O2\"}\n",
              json_escape(__VERSION__).c_str());

  for (CaseSpec &spec : build_cases()) {
    for (int i = 0; i < spec.warmup; ++i) {
      static_cast<void>(spec.sample());
    }
    std::vector<double> samples;
    samples.reserve(static_cast<std::size_t>(spec.runs));
    for (int i = 0; i < spec.runs; ++i) {
      samples.push_back(spec.sample());
    }
    std::string line = "{\"kind\":\"bench-case\",\"identifier\":\"";
    line += json_escape(spec.identifier);
    line += "\",\"title\":\"";
    line += json_escape(spec.title);
    line += "\",\"requirement_ids\":";
    json_string_array(line, spec.requirement_ids);
    line += ",\"unit\":\"";
    line += json_escape(spec.unit);
    line += "\",\"ops_per_sample\":";
    line += std::to_string(spec.ops_per_sample);
    line += ",\"warmup\":";
    line += std::to_string(spec.warmup);
    line += ",\"runs\":";
    line += std::to_string(spec.runs);
    line += ",\"samples\":[";
    for (std::size_t i = 0; i < samples.size(); ++i) {
      if (i != 0) {
        line += ',';
      }
      char number[32];
      std::snprintf(number, sizeof(number), "%.9f", samples[i]);
      line += number;
    }
    line += "],\"threshold_p95_s\":";
    char number[32];
    std::snprintf(number, sizeof(number), "%.9f", spec.threshold_p95_s);
    line += number;
    line += ",\"threshold_basis\":\"";
    line += json_escape(spec.threshold_basis);
    line += "\",\"rationale\":\"";
    line += json_escape(spec.rationale);
    line += "\",\"mode\":\"";
    line += json_escape(spec.mode);
    line += "\",\"dataset\":{";
    line += spec.dataset_json;
    line += "}}\n";
    std::fputs(line.c_str(), stdout);
  }
  return 0;
}
