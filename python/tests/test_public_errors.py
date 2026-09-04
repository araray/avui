"""Structured public error hierarchy and migrated boundary failures."""

from __future__ import annotations

import ast
from concurrent.futures import Future
import importlib
import inspect
import json
from pathlib import Path
import textwrap
from types import MappingProxyType

import pytest

from avui import (
    Application,
    ArgumentError,
    AvuiError,
    BackendError,
    BindingError,
    CapabilityError,
    CommandError,
    ConfigurationError,
    DuplicateIdError,
    ErrorCategory,
    LayoutError,
    LifecycleError,
    PersistenceError,
    PluginError,
    ProviderError,
    RenderError,
    ValidationError,
    WidgetError,
    WidgetNotFoundError,
    command,
    reactive,
)
from avui.backend import BackendError as RuntimeBackendError
from avui.backend import BackendErrorKind
from avui.commands import CommandError as RuntimeCommandError
from avui.data import BindingError as RuntimeBindingError
from avui.data import (
    BindingDeclaration,
    CallableCancellation,
    CallableExecutor,
    CallableProvider,
    CallableProviderCounters,
    CallableTask,
    ColumnMeta,
    CommandExecutor,
    CommandProvider,
    CommandRunResult,
    CommandSpec,
    CommandStreamExecutor,
    CommandStreamProvider,
    CommandStreamRunResult,
    ExecOutcome,
    ExecResult,
    ExecSpec,
    EventStreamAdapter,
    ExplicitValueStreamRedactor,
    FileExecutor,
    FileMode,
    FileProvider,
    FileSpec,
    LineStreamAdapter,
    ModelRegistry,
    ObjectModel,
    PollResult,
    ProcessCancellation,
    ProcessExecutor,
    ProcessTask,
    Provider,
    ProviderConfig,
    ProviderContext,
    ProviderCounters,
    ProviderFactoryServices,
    ProviderRefreshResult,
    ProviderRegistration,
    ProviderRegistrationResult,
    ProviderRegistry,
    ProviderMode,
    ProviderState,
    ProviderStateChange,
    RecordBuffer,
    SandboxHookRegistry,
    StaticProvider,
    RetryConfig,
    SourceLocation,
    StreamBatch,
    StreamBatchCounters,
    StreamSequencer,
    StreamSequencerConfig,
    TestProvider,
    TestStep as ProviderTestStep,
    TestStepKind as ProviderTestStepKind,
    TimerProvider,
    TokenStreamAdapter,
    WidgetBindingRegistry,
    json_type_matches,
    make_gap_marker,
    parse_binding_ref,
    resolve_command,
    run_command,
    run_command_stream,
    run_file_read,
    run_process,
    shlex_split,
    streaming_buffer,
)
from avui.data import ProviderError as RuntimeProviderError
from avui.layout import (
    MAX_FR_WEIGHT,
    FlexItem,
    GridPlacement,
    OverlayPlacement,
    ScrollLayout,
    SplitPaneLayout,
    StackLayout,
    UnitError,
)
from avui.render import PaintError
from avui.runtime import AppState
from avui.runtime import LifecycleError as RuntimeLifecycleError
from avui.style import (
    ColorRef,
    Diagnostic,
    DiagnosticSeverity,
    GlyphSet,
    StylePatch,
    Theme,
    TokenTable,
    compile_theme,
    normalize_token_name,
    resolve_patch,
)
from avui.widget import DuplicateIdError as RuntimeDuplicateIdError
from avui.widget import WidgetConfig
from avui.widget import WidgetError as RuntimeWidgetError
from avui.tags import Provenance
from avui.widgets import (
    AgentCompletionRequest,
    AgentComposer,
    AgentComposerConfig,
    AgentTranscript,
    AgentTranscriptConfig,
    AgentTranscriptModel,
    CallbackComposerExternalEditor,
    CommandPalette,
    Grid,
    Menu,
    OperationsPaletteOptions,
    ReplAdapterDiscoveryOptions,
    ReplAdapterOrigin,
    ReplAdapterRegistry,
    Select,
    Stack,
    Table,
    TableColumnSpec,
    TextLocation,
    TextView,
)
from avui.dom import Container, View, Widget


PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "avui"
STRUCTURED_ARGUMENT_BOUNDARY_PATHS = (
    PACKAGE_ROOT / "_application.py",
    PACKAGE_ROOT / "_command.py",
    PACKAGE_ROOT / "data" / "command.py",
    PACKAGE_ROOT / "data" / "command_provider.py",
    PACKAGE_ROOT / "data" / "command_stream.py",
    PACKAGE_ROOT / "data" / "binding.py",
    PACKAGE_ROOT / "data" / "execution.py",
    PACKAGE_ROOT / "data" / "file.py",
    PACKAGE_ROOT / "data" / "manager.py",
    PACKAGE_ROOT / "data" / "models.py",
    PACKAGE_ROOT / "data" / "provider.py",
    PACKAGE_ROOT / "data" / "provider_registry.py",
    PACKAGE_ROOT / "data" / "system.py",
    PACKAGE_ROOT / "data" / "providers.py",
    PACKAGE_ROOT / "data" / "streaming.py",
    PACKAGE_ROOT / "dom" / "container.py",
    PACKAGE_ROOT / "dom" / "reactive.py",
    PACKAGE_ROOT / "dom" / "view.py",
    PACKAGE_ROOT / "layout" / "containers.py",
    PACKAGE_ROOT / "style" / "theme.py",
    PACKAGE_ROOT / "style" / "tokens.py",
    PACKAGE_ROOT / "widget" / "widget.py",
    PACKAGE_ROOT / "widgets" / "agent_adapters.py",
    PACKAGE_ROOT / "widgets" / "agent_composer.py",
    PACKAGE_ROOT / "widgets" / "agent_graph.py",
    PACKAGE_ROOT / "widgets" / "agent_transcript.py",
    PACKAGE_ROOT / "widgets" / "canvas_widget.py",
    PACKAGE_ROOT / "widgets" / "choice_surfaces.py",
    PACKAGE_ROOT / "widgets" / "containers.py",
    PACKAGE_ROOT / "widgets" / "list_view.py",
    PACKAGE_ROOT / "widgets" / "operations_palette.py",
    PACKAGE_ROOT / "widgets" / "table.py",
    PACKAGE_ROOT / "widgets" / "text_area.py",
    PACKAGE_ROOT / "widgets" / "text_buffer.py",
    PACKAGE_ROOT / "widgets" / "text_view.py",
    # B00 P1–P8 structured-error boundary packets (AVUI-PY-007 ratchet)
    PACKAGE_ROOT / "data" / "binding_engine.py",
    PACKAGE_ROOT / "data" / "binding_resolution.py",
    PACKAGE_ROOT / "data" / "binding_runtime.py",
    PACKAGE_ROOT / "data" / "freshness.py",
    PACKAGE_ROOT / "data" / "sample.py",
    PACKAGE_ROOT / "data" / "redaction.py",
    PACKAGE_ROOT / "data" / "parsers.py",
    PACKAGE_ROOT / "data" / "transforms.py",
    PACKAGE_ROOT / "data" / "transform_expression.py",
    PACKAGE_ROOT / "data" / "transform_executor.py",
    PACKAGE_ROOT / "data" / "regex_lite.py",
    PACKAGE_ROOT / "data" / "backpressure.py",
    PACKAGE_ROOT / "data" / "buffers.py",
    PACKAGE_ROOT / "data" / "combined.py",
    PACKAGE_ROOT / "data" / "channel.py",
    PACKAGE_ROOT / "layout" / "engine.py",
    PACKAGE_ROOT / "layout" / "units.py",
    PACKAGE_ROOT / "layout" / "inspect.py",
    PACKAGE_ROOT / "layout" / "node.py",
    PACKAGE_ROOT / "layout" / "box.py",
    PACKAGE_ROOT / "layout" / "overflow.py",
    PACKAGE_ROOT / "layout" / "distribute.py",
    PACKAGE_ROOT / "layout" / "fallback.py",
    PACKAGE_ROOT / "style" / "engine.py",
    PACKAGE_ROOT / "style" / "resolve.py",
    PACKAGE_ROOT / "style" / "selector.py",
    PACKAGE_ROOT / "testing" / "harness.py",
    PACKAGE_ROOT / "testing" / "golden.py",
    PACKAGE_ROOT / "backend" / "headless.py",
    PACKAGE_ROOT / "runtime" / "clock.py",
    PACKAGE_ROOT / "widgets" / "status_surfaces.py",
    PACKAGE_ROOT / "widgets" / "dialog.py",
    PACKAGE_ROOT / "widgets" / "text.py",
    PACKAGE_ROOT / "widgets" / "label.py",
    PACKAGE_ROOT / "widgets" / "button.py",
    PACKAGE_ROOT / "widgets" / "form_controls.py",
    PACKAGE_ROOT / "widgets" / "progress_bar.py",
    PACKAGE_ROOT / "widgets" / "virtualization.py",
    PACKAGE_ROOT / "widgets" / "tree_view.py",
    PACKAGE_ROOT / "widgets" / "agent_diff_view.py",
    PACKAGE_ROOT / "widgets" / "text_input.py",
    PACKAGE_ROOT / "widgets" / "agent_tool_inspector.py",
    PACKAGE_ROOT / "widgets" / "agent_approval.py",
    # Integrator regroup: manifest-reachable tag predicate boundaries
    PACKAGE_ROOT / "tags" / "predicate.py",
)


def test_public_hierarchy_is_complete_and_machine_readable() -> None:
    for error_type in (
        ConfigurationError,
        ValidationError,
        LifecycleError,
        WidgetError,
        WidgetNotFoundError,
        DuplicateIdError,
        LayoutError,
        RenderError,
        BackendError,
        ProviderError,
        BindingError,
        CommandError,
        PersistenceError,
        PluginError,
        CapabilityError,
        ArgumentError,
    ):
        assert issubclass(error_type, AvuiError)

    error = CapabilityError(
        "adapter is unavailable",
        code="capability.missing_extra",
        retry_safe=True,
        context={"extra": "mcp", "attempt": 1},
        source="demo.yaml:4:2",
        remediation="Install avui[mcp], declare it, and retry.",
    )
    assert error.category is ErrorCategory.CAPABILITY
    assert error.retry_safe is True
    assert error.retryable is True
    assert isinstance(error.context, MappingProxyType)
    assert error.to_record() == {
        "code": "capability.missing_extra",
        "category": "capability",
        "retryable": True,
        "message": "adapter is unavailable",
        "context": {"attempt": 1, "extra": "mcp", "source": "demo.yaml:4:2"},
        "remediation": "Install avui[mcp], declare it, and retry.",
    }
    with pytest.raises(TypeError):
        error.context["extra"] = "ahp"  # type: ignore[index]


def test_argument_error_is_structured_and_preserves_python_catch_boundaries() -> None:
    error = ArgumentError(
        "exit code is outside the supported range",
        parameter="exit_code",
        context={"minimum": 0, "maximum": 255},
        address="avui://app/demo",
        source="avui.Application.stop",
    )
    assert isinstance(error, ValidationError)
    assert isinstance(error, TypeError)
    assert isinstance(error, ValueError)
    assert error.code == "validation.failed"
    assert error.retry_safe
    assert error.context == {
        "address": "avui://app/demo",
        "maximum": 255,
        "minimum": 0,
        "parameter": "exit_code",
        "source": "avui.Application.stop",
    }


def test_code_first_public_arguments_raise_structured_failures_with_context() -> None:
    with pytest.raises(ArgumentError) as constructor:
        Application(id="errors", title=object())  # type: ignore[arg-type]
    assert constructor.value.context == {
        "parameter": "title",
        "source": "avui.Application",
    }

    app = Application(id="errors")
    with pytest.raises(ArgumentError) as method:
        app.stop(256)
    assert method.value.context == {
        "address": "avui://app/errors",
        "parameter": "exit_code",
        "source": "avui.Application.stop",
    }

    with pytest.raises(ArgumentError, match="lowercase dotted"):
        command("Not.Valid")
    with pytest.raises(ArgumentError, match="concrete type"):
        reactive(None)
    with pytest.raises(ArgumentError, match="root must be a Widget"):
        View(object())  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="children must be Widget"):
        Container(object())  # type: ignore[arg-type]

    widget = Widget(id="status")
    with pytest.raises(ArgumentError) as widget_failure:
        widget.set_tab_index(2**31)
    assert widget_failure.value.context == {
        "address": "avui://app/avui/view/main/widget/status",
        "parameter": "tab_index",
        "source": "avui.widget.widget.Widget.set_tab_index",
    }

    with pytest.raises(ArgumentError) as table_declaration:
        TableColumnSpec("")
    assert table_declaration.value.context == {
        "parameter": "key",
        "source": "avui.widgets.TableColumnSpec",
    }

    with pytest.raises(ArgumentError) as command_provider_declaration:
        CommandProvider(object(), CommandSpec(("echo",)))  # type: ignore[arg-type]
    assert command_provider_declaration.value.context == {
        "parameter": "config",
        "source": "avui.data.CommandProvider",
    }

    table = Table(id="records")
    with pytest.raises(ArgumentError) as table_method:
        table.move_cursor("right", 0)  # type: ignore[arg-type]
    assert table_method.value.context == {
        "address": "avui://app/avui/view/main/widget/records",
        "parameter": "dx/dy",
        "source": "avui.widgets.table.Table.move_cursor",
    }

    with pytest.raises(ArgumentError) as transcript_declaration:
        AgentTranscriptConfig(capacity=0)
    assert transcript_declaration.value.context == {
        "maximum": 100_000,
        "minimum": 1,
        "parameter": "capacity",
        "source": "avui.widgets.AgentTranscriptConfig",
    }

    transcript_model = AgentTranscriptModel()
    with pytest.raises(ArgumentError) as transcript_model_method:
        transcript_model.append_chunk(1, object())  # type: ignore[arg-type]
    assert transcript_model_method.value.context == {
        "parameter": "chunk",
        "source": "avui.widgets.AgentTranscriptModel.append_chunk",
    }

    transcript = AgentTranscript(WidgetConfig("transcript-errors"))
    with pytest.raises(ArgumentError) as transcript_method:
        transcript.set_timestamp_mode("relative")  # type: ignore[arg-type]
    assert transcript_method.value.context == {
        "address": "avui://app/avui/view/main/widget/transcript-errors",
        "parameter": "mode",
        "source": "avui.widgets.agent_transcript.AgentTranscript.set_timestamp_mode",
    }

    with pytest.raises(ArgumentError) as composer_declaration:
        AgentComposerConfig(history_capacity=0)
    assert composer_declaration.value.context == {
        "maximum": 10_000,
        "minimum": 1,
        "parameter": "history_capacity",
        "source": "avui.widgets.AgentComposerConfig",
    }

    with pytest.raises(ArgumentError) as completion_request:
        AgentCompletionRequest(1, "draft", object())  # type: ignore[arg-type]
    assert completion_request.value.context == {
        "parameter": "cursor",
        "source": "avui.widgets.AgentCompletionRequest",
    }

    composer = AgentComposer(WidgetConfig("composer-errors"))
    with pytest.raises(ArgumentError) as composer_method:
        composer.paste("draft", bracketed=1)  # type: ignore[arg-type]
    assert composer_method.value.context == {
        "address": "avui://app/avui/view/main/widget/composer-errors",
        "parameter": "bracketed",
        "source": "avui.widgets.agent_composer.AgentComposer.paste",
    }

    with pytest.raises(ArgumentError) as choice_declaration:
        Select(object())  # type: ignore[arg-type]
    assert choice_declaration.value.context == {
        "parameter": "config",
        "source": "avui.widgets.Select",
    }

    select = Select(WidgetConfig("choice-errors"))
    with pytest.raises(ArgumentError) as choice_method:
        select.set_filter(object())  # type: ignore[arg-type]
    assert choice_method.value.context == {
        "address": "avui://app/avui/view/main/widget/choice-errors",
        "parameter": "value",
        "source": "avui.widgets.choice_surfaces.Select.set_filter",
    }

    menu = Menu(WidgetConfig("menu-errors"))
    with pytest.raises(ArgumentError) as menu_method:
        menu.set_separators("divider")  # type: ignore[arg-type]
    assert menu_method.value.context == {
        "address": "avui://app/avui/view/main/widget/menu-errors",
        "parameter": "keys",
        "source": "avui.widgets.choice_surfaces.Menu.set_separators",
    }

    palette = CommandPalette(WidgetConfig("palette-errors"))
    with pytest.raises(ArgumentError) as palette_method:
        palette.set_model_pre_filtered(1)  # type: ignore[arg-type]
    assert palette_method.value.context == {
        "address": "avui://app/avui/view/main/widget/palette-errors",
        "parameter": "value",
        "source": "avui.widgets.choice_surfaces.CommandPalette.set_model_pre_filtered",
    }

    with pytest.raises(ArgumentError) as operations_declaration:
        OperationsPaletteOptions(recent_capacity=-1)
    assert operations_declaration.value.context == {
        "maximum": 256,
        "minimum": 0,
        "parameter": "recent_capacity",
        "source": "avui.widgets.OperationsPaletteOptions",
    }

    with pytest.raises(ArgumentError) as provider_service:
        ProviderFactoryServices(channel_hub=object())  # type: ignore[arg-type]
    assert provider_service.value.context == {
        "parameter": "channel_hub",
        "source": "avui.data.ProviderFactoryServices",
    }

    with pytest.raises(ArgumentError) as provider_registration:
        ProviderRegistration("not--stable", ProviderMode.PULL, "replace")
    assert provider_registration.value.context == {
        "maximum_utf8_bytes": 256,
        "parameter": "name",
        "source": "avui.data.ProviderRegistration",
    }

    with pytest.raises(ArgumentError) as provider_result:
        ProviderRegistrationResult(1)  # type: ignore[arg-type]
    assert provider_result.value.context == {
        "parameter": "ok",
        "source": "avui.data.ProviderRegistrationResult",
    }

    provider_registry = ProviderRegistry()
    with pytest.raises(ArgumentError) as provider_lookup:
        provider_registry.lookup(7)  # type: ignore[arg-type]
    assert provider_lookup.value.context == {
        "parameter": "name",
        "source": "avui.data.ProviderRegistry.lookup",
    }

    with pytest.raises(ArgumentError) as command_declaration:
        CommandSpec(("echo",), max_parallel=0)
    assert command_declaration.value.context == {
        "maximum": 2**32 - 1,
        "minimum": 1,
        "parameter": "max_parallel",
        "source": "avui.data.CommandSpec",
    }

    with pytest.raises(ArgumentError) as command_resolution:
        resolve_command(object())  # type: ignore[arg-type]
    assert command_resolution.value.context == {
        "parameter": "spec",
        "source": "avui.data.resolve_command",
    }

    with pytest.raises(ArgumentError) as command_result:
        CommandRunResult(object())  # type: ignore[arg-type]
    assert command_result.value.context == {
        "parameter": "poll",
        "source": "avui.data.CommandRunResult",
    }

    with pytest.raises(ArgumentError) as command_run:
        run_command(CommandSpec(("echo",)), execute=object())  # type: ignore[arg-type]
    assert command_run.value.context == {
        "parameter": "execute",
        "source": "avui.data.run_command",
    }

    command_executor = CommandExecutor(1, 1)
    try:
        with pytest.raises(ArgumentError) as command_submit:
            command_executor.submit(object())  # type: ignore[arg-type]
        assert command_submit.value.context == {
            "parameter": "spec",
            "source": "avui.data.CommandExecutor.submit",
        }
    finally:
        command_executor.shutdown()

    with pytest.raises(ArgumentError) as text_location:
        TextLocation(0, -1)
    assert text_location.value.context == {
        "maximum": 2**63 - 1,
        "minimum": 0,
        "parameter": "grapheme",
        "source": "avui.widgets.TextLocation",
    }

    text_view = TextView(WidgetConfig("text-view-errors"))
    with pytest.raises(ArgumentError) as text_scroll:
        text_view.scroll_rows(1, user=1)  # type: ignore[arg-type]
    assert text_scroll.value.context == {
        "address": "avui://app/avui/view/main/widget/text-view-errors",
        "parameter": "user",
        "source": "avui.widgets.text_view.TextView.scroll_rows",
    }

    with pytest.raises(ArgumentError) as container_declaration:
        Stack(axis="vertical")  # type: ignore[arg-type]
    assert container_declaration.value.context == {
        "parameter": "axis",
        "source": "avui.widgets.Stack",
    }

    stack = Stack(id="layout-errors")
    with pytest.raises(ArgumentError) as container_method:
        stack.set_gap(-1)
    assert container_method.value.context == {
        "address": "avui://app/avui/view/main/widget/layout-errors",
        "parameter": "gap",
        "source": "avui.widgets.containers.Stack.set_gap",
    }

    grid = Grid(WidgetConfig("grid-errors"))
    with pytest.raises(ArgumentError) as container_helper:
        grid.set_rows("auto")  # type: ignore[arg-type]
    assert container_helper.value.context == {
        "address": "avui://app/avui/view/main/widget/grid-errors",
        "parameter": "rows",
        "source": "avui.widgets.containers.Grid.set_rows",
    }

    with pytest.raises(ArgumentError) as layout_declaration:
        StackLayout(axis="vertical")  # type: ignore[arg-type]
    assert layout_declaration.value.context == {
        "parameter": "axis",
        "source": "avui.layout.StackLayout",
    }

    with pytest.raises(ArgumentError) as layout_lookup:
        StackLayout().track_for(-1)
    assert layout_lookup.value.context == {
        "maximum": 4095,
        "minimum": 0,
        "parameter": "child_index",
        "source": "avui.layout.StackLayout.track_for",
    }

    with pytest.raises(ArgumentError) as overlay_placement:
        OverlayPlacement(origin=object())  # type: ignore[arg-type]
    assert overlay_placement.value.context == {
        "parameter": "origin",
        "source": "avui.layout.OverlayPlacement",
    }

    with pytest.raises(ArgumentError) as flex_item:
        FlexItem(grow=MAX_FR_WEIGHT + 1)
    assert flex_item.value.context == {
        "maximum": MAX_FR_WEIGHT,
        "minimum": 0,
        "parameter": "grow",
        "source": "avui.layout.FlexItem",
    }

    with pytest.raises(ArgumentError) as grid_placement:
        GridPlacement(row_span=0)
    assert grid_placement.value.context == {
        "maximum": 4096,
        "minimum": 1,
        "parameter": "row_span",
        "source": "avui.layout.GridPlacement",
    }

    with pytest.raises(ArgumentError) as scroll_declaration:
        ScrollLayout(scroll_x=1)  # type: ignore[arg-type]
    assert scroll_declaration.value.context == {
        "parameter": "scroll_x",
        "source": "avui.layout.ScrollLayout",
    }

    with pytest.raises(ArgumentError) as split_declaration:
        SplitPaneLayout(weights=[1, 0])
    assert split_declaration.value.context == {
        "maximum": 1_000_000,
        "minimum": 1,
        "parameter": "weights[1]",
        "source": "avui.layout.SplitPaneLayout",
    }

    with pytest.raises(ArgumentError) as glyph_set_declaration:
        GlyphSet.of_kind("light")  # type: ignore[arg-type]
    assert glyph_set_declaration.value.context == {
        "parameter": "kind",
        "source": "avui.style.GlyphSet.of_kind",
    }

    with pytest.raises(ArgumentError) as theme_declaration:
        Theme(name=object())  # type: ignore[arg-type]
    assert theme_declaration.value.context == {
        "parameter": "name",
        "source": "avui.style.Theme",
    }

    with pytest.raises(ArgumentError) as theme_function:
        compile_theme(object())  # type: ignore[arg-type]
    assert theme_function.value.context == {
        "parameter": "theme",
        "source": "avui.style.compile_theme",
    }

    with pytest.raises(ArgumentError) as token_function:
        normalize_token_name(object())  # type: ignore[arg-type]
    assert token_function.value.context == {
        "parameter": "name",
        "source": "avui.style.normalize_token_name",
    }

    with pytest.raises(ArgumentError) as token_declaration:
        ColorRef(token="bad token")
    assert token_declaration.value.context == {
        "maximum_bytes": 64,
        "maximum_segment_bytes": 32,
        "parameter": "token",
        "source": "avui.style.ColorRef",
    }

    with pytest.raises(ArgumentError) as patch_declaration:
        StylePatch(attrs=object())  # type: ignore[arg-type]
    assert patch_declaration.value.context == {
        "parameter": "attrs",
        "source": "avui.style.StylePatch",
    }

    with pytest.raises(ArgumentError) as diagnostic_declaration:
        Diagnostic(
            DiagnosticSeverity.ERROR,
            "not stable",
            "test",
            "failure",
            "fix it",
        )
    assert diagnostic_declaration.value.context == {
        "parameter": "code",
        "source": "avui.style.Diagnostic",
    }

    token_table = TokenTable()
    with pytest.raises(ArgumentError) as token_method:
        token_table.define("text.primary", object())  # type: ignore[arg-type]
    assert token_method.value.context == {
        "parameter": "value",
        "source": "avui.style.TokenTable.define",
    }

    with pytest.raises(ArgumentError) as token_resolution:
        resolve_patch(object(), token_table)  # type: ignore[arg-type]
    assert token_resolution.value.context == {
        "parameter": "patch",
        "source": "avui.style.resolve_patch",
    }

    with pytest.raises(ArgumentError) as adapter_declaration:
        ReplAdapterOrigin("", "publisher", "memory://adapter")
    assert adapter_declaration.value.context == {
        "maximum_characters": 512,
        "parameter": "package",
        "source": "avui.widgets.ReplAdapterOrigin",
    }

    with pytest.raises(ArgumentError) as adapter_nested_validation:
        ReplAdapterDiscoveryOptions(
            (),
            frozenset(),
            frozenset(),
            frozenset(),
            framework_version="not-semver",
        )
    assert adapter_nested_validation.value.context == {
        "parameter": "framework_version",
        "source": "avui.widgets.ReplAdapterDiscoveryOptions",
    }

    adapter_registry = ReplAdapterRegistry()
    with pytest.raises(ArgumentError) as adapter_method:
        adapter_registry.lookup(7)  # type: ignore[arg-type]
    assert adapter_method.value.context == {
        "parameter": "name",
        "source": "avui.widgets.ReplAdapterRegistry.lookup",
    }

    with pytest.raises(ArgumentError) as missing_adapter:
        adapter_registry.create("missing", {})
    assert missing_adapter.value.context == {
        "adapter": "missing",
        "parameter": "name",
        "source": "avui.widgets.ReplAdapterRegistry.create",
    }

    with pytest.raises(ArgumentError) as model_function:
        json_type_matches(1, object())  # type: ignore[arg-type]
    assert model_function.value.context == {
        "parameter": "type_name",
        "source": "avui.data.json_type_matches",
    }

    with pytest.raises(ArgumentError) as binding_location:
        SourceLocation(line=-1)
    assert binding_location.value.context == {
        "maximum": 2**32 - 1,
        "minimum": 0,
        "parameter": "line",
        "source": "avui.data.SourceLocation",
    }

    with pytest.raises(ArgumentError) as binding_declaration:
        BindingDeclaration(
            "binding-errors",
            "model:source",
            "widget:target.value",
            direction="one-way",  # type: ignore[arg-type]
        )
    assert binding_declaration.value.context == {
        "parameter": "direction",
        "source": "avui.data.BindingDeclaration",
    }

    with pytest.raises(ArgumentError) as binding_reference:
        parse_binding_ref(object())  # type: ignore[arg-type]
    assert binding_reference.value.context == {
        "parameter": "text",
        "source": "avui.data.parse_binding_ref",
    }

    binding_registry = WidgetBindingRegistry()
    with pytest.raises(ArgumentError) as binding_lookup:
        binding_registry.property([], "text")  # type: ignore[arg-type]
    assert binding_lookup.value.context == {
        "parameter": "identifier",
        "source": "avui.data.WidgetBindingRegistry.property",
    }

    with pytest.raises(ArgumentError) as model_declaration:
        ColumnMeta(7)  # type: ignore[arg-type]
    assert model_declaration.value.context == {
        "parameter": "name",
        "source": "avui.data.ColumnMeta",
    }

    model_registry = ModelRegistry("errors")
    object_model = model_registry.add(ObjectModel("settings"))
    with pytest.raises(ArgumentError) as model_method:
        object_model.field(7)  # type: ignore[arg-type]
    assert model_method.value.context == {
        "address": "avui://app/errors/model/settings",
        "model_id": "settings",
        "parameter": "name",
        "source": "avui.data.models.ObjectModel.field",
    }

    with pytest.raises(ArgumentError) as model_registry_method:
        model_registry.lookup(7)  # type: ignore[arg-type]
    assert model_registry_method.value.context == {
        "address": "avui://app/errors",
        "parameter": "identifier",
        "source": "avui.data.ModelRegistry.lookup",
    }

    with pytest.raises(ArgumentError) as file_declaration:
        FileSpec("")
    assert file_declaration.value.context == {
        "parameter": "path",
        "source": "avui.data.FileSpec",
    }

    with pytest.raises(ArgumentError) as file_implicit_validation:
        FileSpec("input.log", errors=[])  # type: ignore[arg-type]
    assert file_implicit_validation.value.context == {
        "parameter": "errors",
        "source": "avui.data.FileSpec",
    }

    with pytest.raises(ArgumentError) as file_function:
        run_file_read(FileSpec("input.log", FileMode.TAIL))
    assert file_function.value.context == {
        "parameter": "spec",
        "source": "avui.data.run_file_read",
    }

    with pytest.raises(ArgumentError) as file_executor:
        FileExecutor(max_workers="two")  # type: ignore[arg-type]
    assert file_executor.value.context == {
        "minimum": 1,
        "parameter": "max_workers",
        "source": "avui.data.FileExecutor",
    }

    with pytest.raises(ArgumentError) as file_provider:
        FileProvider(object(), FileSpec("input.log"))  # type: ignore[arg-type]
    assert file_provider.value.context == {
        "parameter": "config",
        "source": "avui.data.FileProvider",
    }

    with pytest.raises(ArgumentError) as tokenize_function:
        shlex_split(object())  # type: ignore[arg-type]
    assert tokenize_function.value.context == {
        "parameter": "command",
        "source": "avui.data.shlex_split",
    }

    with pytest.raises(ArgumentError) as execution_declaration:
        ExecSpec(("echo",), ok_exit_codes=3)  # type: ignore[arg-type]
    assert execution_declaration.value.context == {
        "parameter": "ok_exit_codes",
        "source": "avui.data.ExecSpec",
    }

    execution_result = ExecResult(ExecOutcome.EXITED, exit_code=0)
    with pytest.raises(ArgumentError) as result_method:
        execution_result.ok(object())  # type: ignore[arg-type]
    assert result_method.value.context == {
        "parameter": "spec",
        "source": "avui.data.ExecResult.ok",
    }

    with pytest.raises(ArgumentError) as process_function:
        run_process(object())  # type: ignore[arg-type]
    assert process_function.value.context == {
        "parameter": "spec",
        "source": "avui.data.run_process",
    }

    sandbox_hooks = SandboxHookRegistry()
    with pytest.raises(ArgumentError) as sandbox_lookup:
        sandbox_hooks.has([])  # type: ignore[arg-type]
    assert sandbox_lookup.value.context == {
        "parameter": "name",
        "source": "avui.data.SandboxHookRegistry.has",
    }

    with pytest.raises(ArgumentError) as sandbox_application:
        sandbox_hooks.apply("missing", object())  # type: ignore[arg-type]
    assert sandbox_application.value.context == {
        "hook": "missing",
        "parameter": "spec",
        "source": "avui.data.SandboxHookRegistry.apply",
    }

    with pytest.raises(ArgumentError) as process_task:
        ProcessTask(object(), ProcessCancellation())  # type: ignore[arg-type]
    assert process_task.value.context == {
        "parameter": "future",
        "source": "avui.data.ProcessTask",
    }
    typed_future: Future[ExecResult] = Future()
    typed_cancellation = ProcessCancellation()
    ProcessTask(typed_future, typed_cancellation).cancel()
    assert typed_cancellation.requested

    with pytest.raises(ArgumentError) as process_executor:
        ProcessExecutor(max_workers="two")  # type: ignore[arg-type]
    assert process_executor.value.context == {
        "minimum": 1,
        "parameter": "max_workers",
        "source": "avui.data.ProcessExecutor",
    }

    with pytest.raises(ArgumentError) as stream_batch:
        StreamBatch([])  # type: ignore[arg-type]
    assert stream_batch.value.context == {
        "parameter": "records",
        "source": "avui.data.StreamBatch",
    }

    with pytest.raises(ArgumentError) as stream_counters:
        StreamBatchCounters(records=-1)
    assert stream_counters.value.context == {
        "minimum": 0,
        "parameter": "records",
        "source": "avui.data.StreamBatchCounters",
    }

    with pytest.raises(ArgumentError) as stream_result:
        CommandStreamRunResult(poll=object())  # type: ignore[arg-type]
    assert stream_result.value.context == {
        "parameter": "poll",
        "source": "avui.data.CommandStreamRunResult",
    }

    with pytest.raises(ArgumentError) as stream_function:
        run_command_stream(object(), lambda _batch: None)  # type: ignore[arg-type]
    assert stream_function.value.context == {
        "parameter": "spec",
        "source": "avui.data.run_command_stream",
    }

    with pytest.raises(ArgumentError) as stream_executor:
        CommandStreamExecutor(max_workers="two")  # type: ignore[arg-type]
    assert stream_executor.value.context == {
        "minimum": 1,
        "parameter": "max_workers",
        "source": "avui.data.CommandStreamExecutor",
    }

    with pytest.raises(ArgumentError) as stream_provider_declaration:
        CommandStreamProvider(
            ProviderConfig("stream-errors"),
            CommandSpec(("echo",)),
            buffer_capacity=0,
        )
    assert stream_provider_declaration.value.context == {
        "maximum": 1_000_000,
        "minimum": 1,
        "parameter": "buffer_capacity",
        "source": "avui.data.CommandStreamProvider",
    }

    stream_provider = CommandStreamProvider(
        ProviderConfig("stream-errors"), CommandSpec(("echo",))
    )
    stream_provider._set_address("avui://app/errors/provider/stream-errors")
    with pytest.raises(ArgumentError) as stream_provider_method:
        stream_provider.set_param("", "value")
    assert stream_provider_method.value.context == {
        "address": "avui://app/errors/provider/stream-errors",
        "parameter": "name",
        "source": "avui.data.CommandStreamProvider.set_param",
    }

    with pytest.raises(ArgumentError) as retry_declaration:
        RetryConfig(max_failures=0)
    assert retry_declaration.value.context == {
        "minimum": 1,
        "parameter": "max_failures",
        "source": "avui.data.RetryConfig",
    }

    with pytest.raises(ArgumentError) as provider_declaration:
        ProviderConfig("metrics", default_merge=[])  # type: ignore[arg-type]
    assert provider_declaration.value.context == {
        "parameter": "default_merge",
        "source": "avui.data.ProviderConfig",
    }

    with pytest.raises(ArgumentError) as poll_declaration:
        PollResult(value=object())
    assert poll_declaration.value.context == {
        "parameter": "value",
        "source": "avui.data.PollResult",
    }

    with pytest.raises(ArgumentError) as provider_counters:
        ProviderCounters(samples=-1)
    assert provider_counters.value.context == {
        "minimum": 0,
        "parameter": "samples",
        "source": "avui.data.ProviderCounters",
    }

    with pytest.raises(ArgumentError) as provider_state_change:
        ProviderStateChange(object(), ProviderState.READY, "ready")  # type: ignore[arg-type]
    assert provider_state_change.value.context == {
        "parameter": "from_state",
        "source": "avui.data.ProviderStateChange",
    }

    with pytest.raises(ArgumentError) as provider_context:
        ProviderContext(  # type: ignore[arg-type]
            object(),
            object(),
            object(),
            lambda: 0.5,
            lambda _provider, _change: None,
            lambda _provider, _result: None,
        )
    assert provider_context.value.context == {
        "parameter": "scheduler",
        "source": "avui.data.ProviderContext",
    }

    with pytest.raises(ArgumentError) as refresh_result:
        ProviderRefreshResult(object(), "invalid")  # type: ignore[arg-type]
    assert refresh_result.value.context == {
        "parameter": "status",
        "source": "avui.data.ProviderRefreshResult",
    }

    provider = Provider(ProviderConfig("runtime"))
    provider._set_address("avui://app/errors/provider/runtime")
    with pytest.raises(ArgumentError) as provider_method:
        provider.start(object())  # type: ignore[arg-type]
    assert provider_method.value.context == {
        "address": "avui://app/errors/provider/runtime",
        "parameter": "context",
        "provider_id": "runtime",
        "source": "avui.data.Provider.start",
    }

    with pytest.raises(ArgumentError) as static_declaration:
        StaticProvider(object(), 1)  # type: ignore[arg-type]
    assert static_declaration.value.context == {
        "parameter": "config",
        "source": "avui.data.StaticProvider",
    }

    with pytest.raises(ArgumentError) as callable_task:
        CallableTask(object(), CallableCancellation())  # type: ignore[arg-type]
    assert callable_task.value.context == {
        "parameter": "future",
        "source": "avui.data.CallableTask",
    }

    with pytest.raises(ArgumentError) as callable_executor:
        CallableExecutor(max_workers=257)
    assert callable_executor.value.context == {
        "maximum": 256,
        "minimum": 1,
        "parameter": "max_workers",
        "source": "avui.data.CallableExecutor",
    }

    with pytest.raises(ArgumentError) as callable_counters:
        CallableProviderCounters(completed=-1)
    assert callable_counters.value.context == {
        "minimum": 0,
        "parameter": "completed",
        "source": "avui.data.CallableProviderCounters",
    }

    with pytest.raises(ArgumentError) as callable_declaration:
        CallableProvider(lambda _first, _second: None)
    assert callable_declaration.value.context == {
        "parameter": "callback",
        "source": "avui.data.CallableProvider",
    }

    with pytest.raises(ArgumentError) as timer_declaration:
        TimerProvider(object())  # type: ignore[arg-type]
    assert timer_declaration.value.context == {
        "parameter": "config",
        "source": "avui.data.TimerProvider",
    }

    with pytest.raises(ArgumentError) as test_step:
        ProviderTestStep(kind=ProviderTestStepKind.FLOOD, count=65_537)
    assert test_step.value.context == {
        "maximum": 65_536,
        "minimum": 0,
        "parameter": "count",
        "source": "avui.data.TestStep",
    }

    with pytest.raises(ArgumentError) as test_declaration:
        TestProvider(ProviderConfig("script"), object())  # type: ignore[arg-type]
    assert test_declaration.value.context == {
        "parameter": "steps",
        "source": "avui.data.TestProvider",
    }

    with pytest.raises(ArgumentError) as gap_marker:
        make_gap_marker(-1, 0)
    assert gap_marker.value.context == {
        "maximum": 2**64 - 1,
        "minimum": 0,
        "parameter": "from_sequence",
        "source": "avui.data.make_gap_marker",
    }

    with pytest.raises(ArgumentError) as sequencer_config:
        StreamSequencerConfig(reorder_window=0)
    assert sequencer_config.value.context == {
        "maximum": 4096,
        "minimum": 1,
        "parameter": "reorder_window",
        "source": "avui.data.StreamSequencerConfig",
    }

    with pytest.raises(ArgumentError) as sequencer:
        StreamSequencer(object())  # type: ignore[arg-type]
    assert sequencer.value.context == {
        "parameter": "config",
        "source": "avui.data.StreamSequencer",
    }

    with pytest.raises(ArgumentError) as line_adapter:
        LineStreamAdapter(object())  # type: ignore[arg-type]
    assert line_adapter.value.context == {
        "parameter": "buffer",
        "source": "avui.data.LineStreamAdapter",
    }

    with pytest.raises(ArgumentError) as token_adapter:
        TokenStreamAdapter(RecordBuffer(1), frame_ms=0)
    assert token_adapter.value.context == {
        "maximum": 60_000,
        "minimum": 1,
        "parameter": "frame_ms",
        "source": "avui.data.TokenStreamAdapter",
    }

    with pytest.raises(ArgumentError) as event_adapter:
        EventStreamAdapter(RecordBuffer(1), sequence_field=object())  # type: ignore[arg-type]
    assert event_adapter.value.context == {
        "parameter": "sequence_field",
        "source": "avui.data.EventStreamAdapter",
    }

    with pytest.raises(ArgumentError) as stream_buffer:
        streaming_buffer(0)
    assert stream_buffer.value.context == {
        "maximum": 1_000_000,
        "minimum": 1,
        "parameter": "capacity",
        "source": "avui.data.streaming_buffer",
    }

    with pytest.raises(ProviderError) as provider_lifecycle:
        provider.mark_ready()
    assert provider_lifecycle.value.context == {
        "address": "avui://app/errors/provider/runtime",
        "current_state": ProviderState.CREATED.value,
        "operation": "transition to READY (reason: ready)",
        "provider_id": "runtime",
        "source": "avui.data.Provider._transition",
    }


def test_context_and_identity_are_bounded_exact_json() -> None:
    with pytest.raises(ValueError, match="stable dotted or catalog identifier"):
        AvuiError("broken", code="NOT STABLE")
    with pytest.raises(ValueError, match="exact JSON"):
        AvuiError("broken", context={"bad": float("nan")})
    with pytest.raises(ValueError, match="exceeds"):
        AvuiError("broken", context={"large": "x" * (16 * 1024)})


def test_widget_lookup_carries_expected_and_actual_type_context() -> None:
    error = WidgetNotFoundError(
        "status",
        expected_type="Label",
        actual_type="Table",
        address="avui://app/demo/widget/status",
    )
    assert error.code == "runtime.widget_not_found"
    assert error.context == {
        "identifier": "status",
        "expected_type": "Label",
        "actual_type": "Table",
        "address": "avui://app/demo/widget/status",
    }
    assert "app.get()" in error.remediation


def test_existing_public_boundaries_raise_structured_subclasses() -> None:
    lifecycle = RuntimeLifecycleError(AppState.RUNNING, "start", "demo")
    assert isinstance(lifecycle, LifecycleError)
    assert lifecycle.code == "runtime.invalid_lifecycle_operation"
    assert lifecycle.context["current_state"] == "RUNNING"

    recoverable = RuntimeBackendError(
        BackendErrorKind.RECOVERABLE,
        "commit",
        "temporary output failure",
    )
    assert isinstance(recoverable, BackendError)
    assert recoverable.retry_safe is True
    assert recoverable.category is ErrorCategory.IO

    provider = RuntimeProviderError("READY", "start", "metrics")
    assert isinstance(provider, ProviderError)
    assert provider.code == "io.provider_invalid_state"
    assert provider.context["provider_id"] == "metrics"

    duplicate = RuntimeDuplicateIdError(
        "status",
        Provenance.CODE,
        Provenance.CONFIG,
    )
    assert isinstance(duplicate, DuplicateIdError)
    assert duplicate.context["duplicate_id"] == "status"

    assert RuntimeWidgetError is WidgetError
    assert RuntimeBindingError is BindingError
    assert RuntimeCommandError is CommandError
    assert issubclass(PaintError, RenderError)
    assert issubclass(UnitError, LayoutError)
    assert issubclass(RuntimeCommandError, ValueError)
    assert issubclass(RuntimeBindingError, ValueError)


def test_named_production_exceptions_do_not_bypass_the_structured_root() -> None:
    direct_builtins: set[tuple[str, str]] = set()
    for path in PACKAGE_ROOT.rglob("*.py"):
        if path.name == "errors.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or node.name.startswith("_"):
                continue
            bases = {base.id for base in node.bases if isinstance(base, ast.Name)}
            if bases and bases <= {"RuntimeError", "ValueError"}:
                direct_builtins.add(
                    (path.relative_to(PACKAGE_ROOT).as_posix(), node.name)
                )
    assert direct_builtins == {("backend/windows_terminal.py", "WindowsApiError")}


def test_curated_public_implementations_never_raise_bare_runtime_error() -> None:
    manifest = json.loads((PACKAGE_ROOT / "api_surface.json").read_text())
    inspected: set[tuple[str, int]] = set()
    leaks: set[tuple[str, int, str]] = set()
    for symbol in manifest["symbols"]:
        module_name, export_name = symbol["name"].rsplit(".", 1)
        exported = getattr(importlib.import_module(module_name), export_name)
        if not (inspect.isclass(exported) or inspect.isfunction(exported)):
            continue
        try:
            source_path = inspect.getsourcefile(exported)
            lines, start = inspect.getsourcelines(exported)
        except (OSError, TypeError):
            continue
        assert source_path is not None
        identity = (source_path, start)
        if identity in inspected:
            continue
        inspected.add(identity)
        tree = ast.parse(textwrap.dedent("".join(lines)), filename=source_path)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Raise)
                and isinstance(node.exc, ast.Call)
                and isinstance(node.exc.func, ast.Name)
                and node.exc.func.id == "RuntimeError"
            ):
                leaks.add(
                    (
                        Path(source_path).relative_to(PACKAGE_ROOT).as_posix(),
                        start + node.lineno - 1,
                        exported.__name__,
                    )
                )
    assert not leaks


def test_converted_public_boundaries_have_no_explicit_bare_builtin_failures() -> None:
    leaks: set[tuple[str, int, str]] = set()
    for path in STRUCTURED_ARGUMENT_BOUNDARY_PATHS:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
                continue
            constructor = node.exc.func
            if isinstance(constructor, ast.Name) and constructor.id in {
                "RuntimeError",
                "TypeError",
                "ValueError",
            }:
                leaks.add(
                    (
                        path.relative_to(PACKAGE_ROOT).as_posix(),
                        node.lineno,
                        constructor.id,
                    )
                )
    assert not leaks


def test_curated_closed_service_failures_carry_code_context_and_remediation() -> None:
    redactor = ExplicitValueStreamRedactor()
    redactor.finish()
    with pytest.raises(LifecycleError) as redaction_failure:
        redactor.push(b"later")
    assert redaction_failure.value.code == "runtime.redaction_stream_closed"
    assert redaction_failure.value.context == {"operation": "push"}
    assert "new stream redactor" in redaction_failure.value.remediation

    editor = CallbackComposerExternalEditor(lambda draft: draft)
    editor.close()
    with pytest.raises(WidgetError) as editor_failure:
        editor.edit("draft")
    assert editor_failure.value.code == "runtime.external_editor_closed"
    assert editor_failure.value.context == {
        "operation": "edit",
        "service": "callback",
    }
    assert "live external-editor service" in editor_failure.value.remediation
