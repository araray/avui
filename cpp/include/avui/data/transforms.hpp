// Safe transforms — file 06 §7.6.3 (AVUI-DAT-035/036, D-15).
//
// Declarative transforms come from exactly two sources:
//   1. Registered names — the TransformRegistry maps stable names to
//      trusted, total implementations (built-ins cover numeric conversion,
//      rounding, scaling, clamping, formatting/units/percentages, safe path
//      selection, default/coalesce, list map/filter over registered
//      predicates, table row projection, timestamp formatting, and boolean
//      composition).
//   2. The restricted value-transform grammar — a small closed expression
//      language owned by file 06: literals, path references into the bound
//      value, comparisons, boolean operators, and the whitelisted pure
//      functions len/abs/min/max/round/startswith/match. It forbids
//      attribute access, name lookups outside the whitelist, imports,
//      comprehensions, and dunder names — parsing rejects anything else at
//      validation time.
//
// This grammar is NOT the shared selector predicate core of file 08
// (tags/predicate.hpp): selectors match and select objects; value
// transforms compute new values. The two grammars are specified
// independently and neither imports the other's surface (D-15).
//
// Safety bounds (AVUI-DAT-036): no eval/exec anywhere; a parse-time
// node-count ceiling and a per-invocation evaluation budget with overruns
// reported as error VALUES (routed by the binding engine to the binding
// error policy, §7.6.4); no ambient access — a transform sees only its
// input value and declared constants. All transforms are total functions:
// errors are values/diagnostics, never exceptions or crashes.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui::data {

class TransformError : public Error {
public:
  explicit TransformError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "config.validation_failed";
            options.category = ErrorCategory::Config;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the configuration and retry construction.";
            return options;
        }()) {}
};

// The total-function result: either a computed value or an error
// diagnostic; never an exception (AVUI-DAT-035).
struct TransformResult {
    bool ok = false;
    nlohmann::json value;
    std::string error;

    static TransformResult success(nlohmann::json value) {
        TransformResult r;
        r.ok = true;
        r.value = std::move(value);
        return r;
    }
    static TransformResult failure(std::string error) {
        TransformResult r;
        r.error = std::move(error);
        return r;
    }
};

// A registered transform: input value + declared constant args (never the
// application, widget tree, filesystem, or environment — no ambient
// access, §7.6.3).
using TransformFn = std::function<TransformResult(const nlohmann::json& input,
                                                  const nlohmann::json& args)>;

// Trusted registrations declare whether they are cheap enough for the
// single-writer context or must be moved to the binding engine's bounded
// managed worker pool (AVUI-DAT-036). Declarative documents still name only
// the transform; they cannot weaken this trusted placement decision.
enum class TransformPlacement : std::uint8_t {
    Inline,
    ManagedWorker,
};

// The typed transform registry (file 13 registry pattern; §7.6.3 source 1).
// Non-copyable and shared_ptr-managed: the higher-order built-ins
// (map/filter) resolve their nested transform names through a weak
// self-reference, which copying would break.
class TransformRegistry : public std::enable_shared_from_this<TransformRegistry> {
  public:
    TransformRegistry() = default;
    TransformRegistry(const TransformRegistry&) = delete;
    TransformRegistry& operator=(const TransformRegistry&) = delete;

    // Throws TransformError on a duplicate name unless `overwrite`.
    void add(std::string name, TransformFn fn, std::string description = "",
             bool overwrite = false,
             TransformPlacement placement = TransformPlacement::Inline);
    const TransformFn* lookup(std::string_view name) const;
    // A copyable invocation closure that preserves the registry's exact,
    // bounded, total application boundary. Long-lived consumers should cache
    // this instead of copying the raw function returned by lookup().
    std::optional<TransformFn>
    checked_function(std::string_view name) const;
    std::optional<TransformPlacement>
    placement(std::string_view name) const;
    bool contains(std::string_view name) const { return lookup(name) != nullptr; }
    // Unknown names yield an error value, never a throw (total function).
    TransformResult apply(std::string_view name, const nlohmann::json& input,
                          const nlohmann::json& args =
                              nlohmann::json::object()) const;
    // Deterministic enumeration (sorted).
    std::vector<std::string> names() const;
    std::size_t size() const { return transforms_.size(); }

    // A registry pre-populated with the §7.6.3 built-in set.
    static std::shared_ptr<TransformRegistry> with_builtins();

  private:
    struct Entry {
        TransformFn fn;
        std::string description;
        TransformPlacement placement = TransformPlacement::Inline;
    };
    std::map<std::string, Entry> transforms_; // sorted
};

// --- the restricted value-transform grammar (§7.6.3 source 2) ---

// Bounds (AVUI-DAT-036): source length, parse-time node ceiling, and the
// per-invocation evaluation budget (node visits; `match` additionally runs
// on the BudgetRegex step budget, AVUI-DAT-022).
struct TransformGrammarLimits {
    std::size_t max_source_chars = 512;
    std::size_t max_nodes = 64;            // parse-time ceiling
    std::uint64_t max_eval_steps = 256;    // run-time budget per invocation
    std::uint64_t match_regex_budget = 10000; // BudgetRegex steps for match()
};

// A compiled expression: immutable, re-evaluable per input value.
class TransformExpression {
  public:
    // One path step into the input value: a field name or an array index.
    struct PathStep {
        std::string field;
        std::optional<std::size_t> index; // set = array-index step
    };

    struct Node;
    using NodePtr = std::unique_ptr<Node>;

    struct Node {
        enum class Kind : std::uint8_t {
            Literal,    // value
            Path,       // steps into the input value
            Compare,    // op over lhs/rhs
            Logical,    // and/or over lhs/rhs
            Not,        // operand in lhs
            Call,       // whitelisted function over args
        };
        Kind kind;
        nlohmann::json value;                     // Literal
        std::vector<PathStep> path;               // Path (empty = `value`)
        std::string op;                           // Compare/Logical operator
        std::string function;                     // Call name
        NodePtr lhs;                              // Compare/Logical/Not
        NodePtr rhs;                              // Compare/Logical
        std::vector<NodePtr> args;                // Call
    };

    // Evaluates against the input value under the run-time budget. Total:
    // budget overruns and type errors come back as error values
    // (AVUI-DAT-036); evaluation NEVER throws.
    TransformResult eval(const nlohmann::json& input) const;
    TransformResult eval(const nlohmann::json& input,
                         const TransformGrammarLimits& limits) const;

  private:
    friend struct TransformParser;
    NodePtr root_;
    std::size_t node_count_ = 0;
};

struct TransformCompileError {
    std::string message;
    std::size_t position = 0; // byte offset into the source
};

// Parses the restricted grammar (AVUI-DAT-035). Returns false with `error`
// filled on any construct outside the closed surface — attribute access,
// non-whitelist names, imports, comprehensions, dunder names, and anything
// else the grammar does not spell out.
bool compile_transform(std::string_view source, TransformExpression& out,
                       TransformCompileError& error,
                       const TransformGrammarLimits& limits = {});

// Convenience one-shot: compile + eval.
TransformResult eval_transform(std::string_view source,
                               const nlohmann::json& input,
                               const TransformGrammarLimits& limits = {});

// The whitelisted function set (§7.6.3) — exposed for diagnostics.
const std::vector<std::string>& transform_function_whitelist();

} // namespace avui::data
