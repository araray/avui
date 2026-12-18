// Semantic tree projection contract (AVUI-A11Y-003/005).
// Modal overlay state is projected onto the tree (AVUI-A11Y-005).
#include <gtest/gtest.h>

#include <memory>
#include <string>

#include <avui/runtime/queue.hpp>
#include <avui/widget/semantic_tree.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/label.hpp>

namespace avui::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

class SemanticProbe final : public Widget {
  public:
    SemanticProbe(std::string id, nlohmann::json accessibility,
                  nlohmann::json extras = nlohmann::json::object())
        : Widget([&id] {
              WidgetConfig value = config(std::move(id));
              value.style_role = "probe";
              return value;
          }()),
          accessibility_(std::move(accessibility)),
          extras_(std::move(extras)) {}

    nlohmann::json inspect() const override {
        nlohmann::json output = Widget::inspect();
        output["accessibility"] = accessibility_;
        for (const auto& [key, value] : extras_.items()) {
            output[key] = value;
        }
        return output;
    }

  private:
    nlohmann::json accessibility_;
    nlohmann::json extras_;
};

TEST(SemanticTree, NormalizesWidgetsVirtualContentAndModalRoots) {
    Queue queue;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    WidgetTree tree(std::move(tree_config));

    auto root = std::make_unique<SemanticProbe>(
        "grid",
        nlohmann::json{
            {"role", "grid"},
            {"name", "Jobs"},
            {"description", "Active jobs"},
            {"row_count", 1},
            {"column_count", 1},
            {"labelled_by",
             nlohmann::json::array(
                 {"avui://app/avui/view/main/widget/title"})},
            {"headers",
             nlohmann::json::array({{{"role", "column-header"},
                                     {"label", "State"},
                                     {"column_index", 1}}})},
            {"rows",
             nlohmann::json::array(
                 {{{"role", "row"},
                   {"label", "Job one"},
                   {"row_index", 1},
                   {"selected", true},
                   {"cells",
                    nlohmann::json::array(
                        {{{"role", "cell"},
                          {"label", "running"},
                          {"row_index", 1},
                          {"column_index", 1},
                          {"cursor", true}}})}}})},
        });
    auto title = std::make_unique<widgets::Label>(config("title"));
    title->set_text("R\xC3\xA9sum\xC3\xA9");
    root->add_child(std::move(title));
    auto action = std::make_unique<widgets::Button>(config("stop"));
    action->set_text("Stop");
    action->set_enablement(Enablement::DISABLED);
    root->add_child(std::move(action));
    tree.mount_root(std::move(root));

    tree.mount_overlay_root(std::make_unique<SemanticProbe>(
        "confirm", nlohmann::json{{"role", "dialog"},
                                   {"name", "Confirm stop"},
                                   {"modal", true}}));

    SemanticTree semantic(tree);
    const nlohmann::json snapshot = semantic.snapshot();
    EXPECT_EQ(snapshot["$schema"], nlohmann::json(kSemanticTreeSchema));
    EXPECT_EQ(snapshot["address"], nlohmann::json("avui://app/avui/semantree/main"));
    EXPECT_EQ(snapshot["viewAddress"], nlohmann::json("avui://app/avui/view/main"));
    EXPECT_EQ(snapshot["nodeCount"], nlohmann::json(7));

    const auto& grid = snapshot["roots"][0];
    EXPECT_EQ(grid["role"], nlohmann::json("grid"));
    EXPECT_EQ(grid["relationships"],
              (nlohmann::json{{"labelledBy",
                               nlohmann::json::array({
                                   "avui://app/avui/view/main/widget/title"})},
                              {"describedBy", nlohmann::json::array()}}));
    EXPECT_EQ(grid["table"],
              (nlohmann::json{{"rowIndex", nullptr},
                              {"columnIndex", nullptr},
                              {"rowCount", 1},
                              {"columnCount", 1}}));

    const auto& children = grid["children"];
    ASSERT_EQ(children.size(), 4u);
    EXPECT_EQ(children[0]["role"], nlohmann::json("column-header"));
    EXPECT_EQ(children[0]["table"]["columnIndex"], nlohmann::json(1));
    EXPECT_EQ(children[1]["states"]["selected"], nlohmann::json(true));
    EXPECT_EQ(children[1]["children"][0]["states"]["focused"], nlohmann::json(true));
    EXPECT_EQ(children[2]["role"], nlohmann::json("label"));
    EXPECT_EQ(children[2]["name"], nlohmann::json("R\xC3\xA9sum\xC3\xA9"));
    EXPECT_EQ(children[3]["role"], nlohmann::json("button"));
    EXPECT_EQ(children[3]["states"]["enabled"], nlohmann::json(false));

    const auto& dialog = snapshot["roots"][1];
    EXPECT_EQ(dialog["widgetAddress"],
              "avui://app/avui/overlay/confirm/widget/confirm");
    EXPECT_EQ(dialog["states"]["modal"], nlohmann::json(true));
    EXPECT_EQ(nlohmann::json::parse(semantic.serialize()), snapshot);
}

TEST(SemanticTree, ProjectsProgressValueRangeAndBusyState) {
    Queue queue;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    WidgetTree tree(std::move(tree_config));
    auto progress = std::make_unique<SemanticProbe>(
        "work",
        nlohmann::json{{"role", "progressbar"},
                       {"value_text", "40 percent"}},
        nlohmann::json{{"progress_bar",
                        {{"min", 0}, {"max", 10}, {"value", 4}}}});
    progress->set_availability(Availability::LOADING);
    tree.mount_root(std::move(progress));

    const nlohmann::json snapshot = SemanticTree(tree).snapshot();
    const auto& root = snapshot["roots"][0];
    EXPECT_EQ(root["value"], nlohmann::json(4));
    EXPECT_EQ(root["valueRange"],
              (nlohmann::json{{"min", 0}, {"max", 10}, {"current", 4}}));
    EXPECT_EQ(root["states"]["busy"], nlohmann::json(true));
}

} // namespace
} // namespace avui::test
