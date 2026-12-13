// MarkdownView (`markdown-view`) — AVUI-WID-044/045, file 13 §13.3.
//
// The widget streams markdown text through a line-oriented block parser and
// projects the parsed blocks into its own TextBuffer as styled plain
// lines. Block rendering is delegated to a bounded name-addressed registry
// (WID-045): eight block kinds plus an `unknown` fallback kind, eight
// built-in renderers bound by default, and optional code-fence highlight
// adapters that are referenced by language name only. No
// external highlighter packages are bundled; a fenced block with a declared
// language and no registered adapter renders as plain text with an
// ``(unhighlighted)`` marker on the fence info line.
//
// Byte-parity twin of python/avui/widgets/markdown_view.py. The C++ side
// parses inline on the writer thread (no C++ widget-worker facility yet);
// renderer products are statically typed as markdown_renderer instead of
// being coerced dynamically.
//
// Overflow evicts the oldest blocks: the first eviction rebuilds the
// projection behind a head marker line, and every later eviction erases
// the evicted lines and rewrites the marker in place, so retained line
// identities stay stable. Buffer-level eviction remains a backstop that
// consumers tolerate by revalidating line identities.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/events/router.hpp>
#include <avui/widget/property.hpp>
#include <avui/widgets/text_buffer.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui::widgets {

// --- bounded resource constants (mirror the Python module) ---
inline constexpr std::size_t kDefaultMarkdownBlocks = 256;
inline constexpr std::size_t kMinMarkdownBlocks = 16;
inline constexpr std::size_t kMaxMarkdownBlocks = 4096;
inline constexpr std::size_t kDefaultMarkdownBlockBytes = 65536;
inline constexpr std::size_t kMinMarkdownBlockBytes = 256;
inline constexpr std::size_t kMaxMarkdownBlockBytes = 1048576;
inline constexpr std::size_t kMaxMarkdownTocEntries = 256;
inline constexpr std::size_t kMaxMarkdownLinks = 1024;
inline constexpr std::size_t kMaxMarkdownBlockLines = 1024;
inline constexpr std::size_t kMaxMarkdownPendingBytes = 1048576;
inline constexpr std::size_t kMaxMarkdownSlugBytes = 96;
inline constexpr std::size_t kMaxMarkdownHeadingLevel = 6;
inline constexpr std::size_t kMaxMarkdownListDepth = 8;
inline constexpr std::size_t kMaxMarkdownQuoteDepth = 8;
inline constexpr std::size_t kMaxMarkdownRenderers = 64;
inline constexpr std::size_t kMaxMarkdownHighlightAdapters = 64;
inline constexpr std::size_t kMaxMarkdownLanguageBytes = 64;
inline constexpr std::size_t kMaxMarkdownOccupiedSlugs = 4096;
inline constexpr std::size_t kMaxMarkdownInlineDepth = 8;
inline constexpr std::size_t kMaxMarkdownHighlightThemeBytes = 64;
inline constexpr std::size_t kMaxMarkdownDiagnostics = 64;

// Visible projection markers. The head-truncation marker carries a markup
// escape so it renders literally after parse_markup.
inline constexpr const char* kMarkdownHeadTruncatedMarker =
    "\xE2\x80\xA6 \\[block truncated]";
inline constexpr const char* kMarkdownUnknownPrefix = "(unknown) ";
inline constexpr const char* kMarkdownUnhighlightedSuffix =
    " (unhighlighted)";

// --- block kinds (WID-044 closed domain, including the fallback) ---
enum class markdown_block_kind : std::uint8_t {
    heading,
    paragraph,
    list,
    code_fence,
    block_quote,
    table,
    thematic_break,
    unknown,
};

// Value spelling ("code_fence"); the registry binds renderer names spelled
// with hyphens instead ("code-fence").
const char* to_string(markdown_block_kind kind) noexcept;
std::string markdown_renderer_name(markdown_block_kind kind);
bool markdown_block_kind_from_string(std::string_view value,
                                   markdown_block_kind& out) noexcept;

struct markdown_list_item {
    std::size_t depth = 1;
    std::string marker;
    std::string text;
};

// One parsed block with its significant lines and typed structure.
struct markdown_block {
    std::int64_t ordinal = 0;
    markdown_block_kind kind = markdown_block_kind::paragraph;
    std::vector<std::string> lines;
    std::size_t heading_level = 0;
    std::vector<markdown_list_item> list_items;
    std::string language;
    std::vector<std::vector<std::string>> table_rows;
    bool truncated = false;
    std::string slug;
    std::int64_t byte_length = 0;
    std::size_t quote_depth = 0;
};

// One retained table-of-contents heading projection.
struct markdown_toc_entry {
    std::int64_t ordinal = 0;
    std::size_t level = 1;
    std::string title;
    std::string slug;
};

// One inert link record with its stable ordinal and host line.
struct markdown_link {
    std::int64_t ordinal = 0;
    std::string label;
    std::string url;
    std::uint64_t line_id = 0;
};

// Outcome of one markdown registry registration attempt. Diagnostics are
// byte-identical to the Python twin's.
struct markdown_registry_result {
    bool ok = false;
    std::string diagnostic;
};

// One rendered line of markup plus the (label, url) pairs it introduced.
// C++ renderers are statically typed: they return a vector of these and
// are never coerced dynamically (documented deviation from the Python
// twin, whose renderers may return mixed products).
struct markdown_rendered_line {
    std::string markup;
    std::vector<std::pair<std::string, std::string>> links;
};

using markdown_renderer =
    std::function<std::vector<markdown_rendered_line>(const markdown_block&)>;

struct markdown_renderer_entry {
    markdown_renderer render; // never null once stored
    std::string origin;
};

struct markdown_binding_entry {
    std::string renderer;
    std::size_t max_bytes = kDefaultMarkdownBlockBytes;
};

// Bounded registry of named renderers, kind bindings, and highlight
// adapters (WID-045). Renderers take one markdown_block and produce
// rendered lines. Block kinds and fenced-code languages bind to renderer
// NAMES, resolved at registration, so an unresolved name is a typed
// argument failure and a missing adapter degrades to plain text, never a
// lost frame. Argument failures throw std::invalid_argument carrying the
// Python ArgumentError message text.
class markdown_block_registry {
  public:
    markdown_registry_result register_renderer(std::string name,
                                              markdown_renderer render,
                                              std::string origin,
                                              bool override_existing = false);
    markdown_registry_result
    register_block(markdown_block_kind kind, std::string renderer,
                    std::size_t max_bytes = kDefaultMarkdownBlockBytes,
                    bool override_existing = false);
    markdown_registry_result
    register_highlight_adapter(std::string language, std::string renderer,
                               bool override_existing = false);

    // nullptr when the name is not registered.
    const markdown_renderer_entry* renderer(const std::string& name) const;
    std::optional<markdown_binding_entry>
    binding(markdown_block_kind kind) const;
    // nullptr when the normalized language has no adapter. The lookup
    // normalizes (strip + ASCII lower) exactly as registration does.
    const markdown_renderer_entry* adapter(const std::string& language) const;
    std::size_t max_bytes(markdown_block_kind kind) const;

    std::size_t renderer_count() const { return renderers_.size(); }
    std::size_t adapter_count() const { return adapters_.size(); }

  private:
    std::map<std::string, markdown_renderer_entry> renderers_;
    std::map<markdown_block_kind, markdown_binding_entry> bindings_;
    std::map<std::string, std::string> adapters_;
};

// The shared default registry, seeded with the eight built-in renderers
// bound to their kinds (override_existing=true, mirroring the Python
// module seeding).
markdown_block_registry& default_markdown_registry();

// Module-level registration entry points over the default (or the given)
// registry, mirroring the Python module functions.
markdown_registry_result
register_markdown_renderer(std::string name, markdown_renderer render,
                          std::string origin, bool override_existing = false,
                          markdown_block_registry* registry = nullptr);
markdown_registry_result
register_markdown_block(markdown_block_kind kind, std::string renderer,
                         std::size_t max_bytes = kDefaultMarkdownBlockBytes,
                         bool override_existing = false,
                         markdown_block_registry* registry = nullptr);
markdown_registry_result
register_markdown_highlight_adapter(std::string language,
                                   std::string renderer,
                                   bool override_existing = false,
                                   markdown_block_registry* registry = nullptr);

// Streaming block parser: feed text, finish, drain emitted blocks.
//
// At most one construct is open at a time. feed may split a line across
// calls; the partial tail is retained and prepended to the next feed.
// drain hands emitted blocks to the caller and forgets them, so the
// caller's memory stays bounded. The C++ twin parses inline; there is no
// state round-trip or worker plumbing here (documented deviation).
class markdown_parser {
  public:
    markdown_parser() = default;

    void feed(std::string_view text);
    std::vector<markdown_block> finish();
    std::vector<markdown_block> drain();
    std::size_t pending_bytes() const { return pending_bytes_; }

  private:
    struct fence_state {
        char fence_char = '`';
        std::size_t length = 3;
        std::string language;
        std::vector<std::string> lines;
        std::string open_text;
    };
    struct table_state {
        std::vector<std::string> header;
        std::vector<std::string> delimiter;
        std::vector<std::vector<std::string>> rows;
        bool truncated = false;
        std::vector<std::string> raw;
    };
    struct quote_state {
        std::size_t depth = 1;
        std::vector<std::string> lines;
    };
    struct list_state {
        std::vector<markdown_list_item> items;
        std::vector<std::string> raw;
    };
    struct block_fields {
        std::size_t heading_level = 0;
        std::vector<markdown_list_item> list_items;
        std::string language;
        std::vector<std::vector<std::string>> table_rows;
        std::size_t quote_depth = 0;
        std::string slug;
    };

    void feed_line(const std::string& line);
    bool accept_line(std::vector<std::string>& store,
                    const std::string& line);
    void close_at_boundary();
    void flood_check();
    void emit(markdown_block_kind kind, std::vector<std::string> lines,
              block_fields fields);
    // GCC 13 rejects a nested aggregate with default member initializers
    // as an in-class default argument, so the 2-arg form is an overload.
    void emit(markdown_block_kind kind, std::vector<std::string> lines) {
        emit(kind, std::move(lines), block_fields{});
    }
    void emit_paragraph();
    void emit_fence();
    void emit_unterminated_fence();
    void emit_table();
    void emit_unterminated_table();
    void emit_quote();
    void emit_list();

    std::int64_t ordinal_ = 0;
    std::map<std::string, std::int64_t> occupied_;
    std::vector<std::string> paragraph_;
    std::optional<fence_state> fence_;
    std::optional<table_state> table_;
    std::optional<quote_state> quote_;
    std::optional<list_state> list_;
    std::size_t pending_bytes_ = 0;
    bool overflow_ = false;
    std::string tail_;
    std::deque<markdown_block> emitted_;
};

// MarkdownView (AVUI-WID-044): bounded block-projected read-only markdown.
//
// The view owns its buffer and projects parsed blocks into it as plain
// text plus style decorations; it never re-parses the document on
// append. Links are inert text: activation emits a
// ``markdown.link_activated`` intent only, and no URL is ever opened by
// the view itself.
class markdown_view final : public TextView {
  public:
    explicit markdown_view(WidgetConfig config);

    Property<std::int64_t>& max_blocks_property() { return max_blocks_; }
    Property<bool>& toc_property() { return toc_; }
    Property<bool>& anchors_property() { return anchors_; }
    Property<std::string>& highlight_theme_property() {
        return highlight_theme_;
    }

    std::int64_t max_blocks() const { return max_blocks_.get(); }
    bool set_max_blocks(std::int64_t value);
    bool toc() const { return toc_.get(); }
    bool set_toc(bool value);
    bool anchors() const { return anchors_.get(); }
    bool set_anchors(bool value);
    const std::string& highlight_theme() const {
        return highlight_theme_.get();
    }
    bool set_highlight_theme(std::string value);

    // Append one streamed markdown chunk without re-parsing the past.
    void append_markdown(std::string_view text);
    // Close the stream: flush the retained tail into blocks.
    void finish_markdown();
    // Replace the whole document from one text.
    void set_markdown(std::string_view text);
    // Scroll to the first retained heading carrying this slug.
    bool goto_anchor(std::string slug);
    // Emit one ``markdown.link_activated`` intent; never open URLs.
    bool activate_link(std::optional<std::int64_t> ordinal = std::nullopt);

    std::vector<markdown_link> links() const { return links_; }
    std::vector<markdown_toc_entry> toc_entries() const;
    std::size_t toc_truncated() const;
    std::int64_t truncated_blocks() const { return truncated_blocks_; }

    std::vector<std::string> style_parts() const override;
    nlohmann::json inspect() const override;
    void on_mount() override;
    void on_unmount() override;

  private:
    struct link_draft {
        std::int64_t ordinal = 0;
        std::string label;
        std::string url;
    };
    struct projected_line {
        std::string text;
        std::vector<TextDecorationSpan> spans;
        std::vector<link_draft> link_drafts;
    };
    struct projected_block {
        markdown_block block;
        std::vector<projected_line> lines;
        std::vector<std::uint64_t> line_ids;
    };

    static WidgetConfig markdown_config(WidgetConfig config);

    void max_blocks_changed(const std::int64_t& value);
    void note_markup_diagnostic(const std::string& code,
                               const std::string& message);
    void refresh_truncation_marker(
        const std::vector<std::uint64_t>& evicted_line_ids);
    std::vector<markdown_rendered_line>
    render_block_lines(const markdown_block& block);
    projected_block project_block(const markdown_block& block);
    void apply_blocks(const std::vector<markdown_block>& blocks);
    void append_projection(projected_block& projected);
    void rebuild_projection();
    void register_markdown_commands();
    void register_markdown_input();
    void detach_markdown_commands();
    void diagnose(std::string message) const;

    Property<std::int64_t> max_blocks_;
    Property<bool> toc_;
    Property<bool> anchors_;
    Property<std::string> highlight_theme_;

    markdown_block_registry* registry_ = nullptr;
    markdown_parser parser_;
    std::deque<projected_block> blocks_;
    std::optional<std::uint64_t> marker_line_id_;
    std::int64_t truncated_blocks_ = 0;
    std::vector<markdown_link> links_;
    std::int64_t link_ordinal_ = 0;
    std::vector<std::string> markup_diagnostics_;
    std::int64_t render_failures_ = 0;

    commands::CommandRegistry* markdown_commands_ = nullptr;
    events::Router* markdown_router_ = nullptr;
    std::vector<std::uint64_t> markdown_command_handlers_;
    std::vector<std::uint64_t> markdown_router_handlers_;
    std::shared_ptr<int> markdown_alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
