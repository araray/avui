// Button (`button`) — file 05 §6.2.2 (AVUI-WID-013/014).
//
// Activation always converges through the registered `widget.activate`
// command. A Button then dispatches its declarative command reference and
// typed JSON arguments, tracks asynchronous completion by correlation ID,
// and projects BUSY onto enablement. Confirmation is a runtime modal service;
// no serialized callable is part of the widget/config surface.
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/events/router.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget.hpp>

namespace avui::widgets {

inline constexpr std::int64_t kButtonConfirmationDeliveryPollMs = 50;

enum class ButtonVariant : std::uint8_t { Default, Primary, Danger };

struct ConfirmationRequest {
    std::string owner_id;
    std::string prompt;
    std::string command;
    nlohmann::json args = nlohmann::json::object();
};

// Application/view service implemented by the modal Dialog layer. `request`
// returns false when it cannot present the request. The resolution callback
// may arrive from any thread; Button posts it onto its runtime Queue. `cancel`
// removes an unresolved request during widget teardown.
class ModalConfirmationService {
  public:
    using Resolution = std::function<void(bool confirmed)>;
    virtual ~ModalConfirmationService() = default;
    virtual bool request(ConfirmationRequest request,
                         Resolution resolution) = 0;
    virtual bool cancel(std::string_view owner_id) = 0;
};

class Button final : public Widget {
  public:
    explicit Button(WidgetConfig config);
    ~Button() override;

    Property<std::string>& text_property() { return text_; }
    const std::string& text() const { return text_.get(); }
    void set_text(std::string text) { text_.set(std::move(text)); }

    Property<std::string>& command_property() { return command_; }
    const std::string& command() const { return command_.get(); }
    const nlohmann::json& command_args() const { return command_args_.get(); }
    void set_command(std::string command,
                     nlohmann::json args = nlohmann::json::object());

    ButtonVariant variant() const { return variant_value_; }
    void set_variant(ButtonVariant variant);

    const std::string& confirm() const { return confirm_.get(); }
    void set_confirm(std::string prompt) { confirm_.set(std::move(prompt)); }
    void clear_confirm() { confirm_.set(""); }

    bool disabled() const { return disabled_.get(); }
    void set_disabled(bool disabled) { disabled_.set(disabled); }
    bool busy() const { return busy_.get(); }
    void set_busy(bool busy);

    std::string display_text() const;
    std::string accessible_name() const;
    std::vector<std::string> style_parts() const override {
        return {"label", "mnemonic"};
    }
    nlohmann::json inspect() const override;

    // Programmatic activation uses the same generic command path as input.
    commands::CommandResult activate(std::string trace_id = {});

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_paint(Painter& painter) const override;
    void on_mount() override;
    void on_unmount() override;

  private:
    struct MnemonicText {
        std::string text;
        std::optional<std::size_t> byte_offset;
    };
    struct DeferredActivation {
        std::string command;
        nlohmann::json args = nlohmann::json::object();
        std::string view_id;
        std::string scope_id;
        std::string trace_id;
    };

    static WidgetConfig button_config(WidgetConfig config);
    static MnemonicText derive_mnemonic(std::string_view text);
    void sync_variant_tag(ButtonVariant old_variant, ButtonVariant next);
    void sync_busy_state();
    bool activation_eligible(std::string& reason) const;
    commands::CommandResult handle_activation(
        const commands::CommandContext& context);
    commands::CommandResult dispatch_bound(
        const DeferredActivation& activation);
    void consume_confirmation_resolution(
        std::uint64_t generation,
        const std::shared_ptr<std::atomic<int>>& mailbox,
        bool recovered);
    void arm_confirmation_watchdog(
        std::uint64_t generation,
        const std::shared_ptr<std::atomic<int>>& mailbox);
    void cancel_confirmation_watchdog();
    void resolve_confirmation(bool confirmed);
    void observe_command_event(const Event& event);
    void arm_busy_warning();
    void cancel_busy_warning();
    void detach_runtime_services();

    Property<std::string> text_;
    Property<std::string> command_;
    Property<nlohmann::json> command_args_;
    Property<std::string> variant_;
    Property<std::string> confirm_;
    Property<bool> disabled_;
    Property<bool> busy_;

    ButtonVariant variant_value_ = ButtonVariant::Default;
    bool requested_busy_ = false;
    bool runtime_busy_ = false;
    bool confirmation_pending_ = false;
    std::uint64_t confirmation_generation_ = 0;
    std::shared_ptr<std::atomic<int>> confirmation_resolution_;
    std::optional<DeferredActivation> deferred_activation_;
    std::string active_command_;
    std::string active_correlation_;

    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    ModalConfirmationService* confirmations_ = nullptr;
    Queue* runtime_queue_ = nullptr;
    Scheduler* runtime_scheduler_ = nullptr;
    Scheduler::TimerId confirmation_watchdog_ = 0;
    std::shared_ptr<std::atomic<std::uint64_t>>
        confirmation_resolution_rejected_ =
            std::make_shared<std::atomic<std::uint64_t>>(0);
    std::uint64_t confirmation_resolution_recovered_ = 0;
    Scheduler* warning_scheduler_ = nullptr;
    Scheduler::TimerId warning_timer_ = 0;
    std::uint64_t command_handler_ = 0;
    std::uint64_t command_observer_ = 0;
    std::vector<std::uint64_t> router_handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
