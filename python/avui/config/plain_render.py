"""Provider-inert one-frame rendering for the standalone Python CLI."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.errors import RenderError
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import FramePipeline, PipelineConfig
from avui.runtime import Application, VirtualClock
from avui.style import (
    GlyphSet,
    GlyphSetKind,
    StyleEngine,
    Theme,
    builtin_theme_names,
    compile_theme,
    load_builtin_theme,
)
from avui.tags import TagIndex
from avui.widget import WidgetTree, WidgetTreeConfig

from .binding_runtime import instantiate_binding_graph
from .construction import ConstructionPlan
from .model_runtime import instantiate_model_graph
from .provider_runtime import instantiate_provider_graph
from .source import SourceDocument
from .theme_runtime import (
    ThemeLoadOptions,
    format_theme_diagnostic,
    load_theme_file,
)
from .widget_runtime import instantiate_widget_forest


class PlainRenderError(RenderError):
    """A one-frame application cannot be constructed or painted."""

    def __init__(self, detail: str, *, environment_error: bool = False) -> None:
        super().__init__(detail)
        self.environment_error = environment_error


def _selected_theme_document(
    document: SourceDocument,
    config: Path,
    selection: str,
) -> dict[str, Any]:
    themes = document.value.get("themes") if isinstance(document.value, dict) else None
    if isinstance(themes, list):
        for index, candidate in enumerate(themes):
            if not isinstance(candidate, dict) or candidate.get("name") != selection:
                continue
            styles = candidate.get("styles", {})
            if not isinstance(styles, dict):
                raise PlainRenderError(
                    "AVC-THEME-STRUCTURE: inline theme styles must be an object"
                )
            result = deepcopy(styles)
            result["schema"] = Theme.SCHEMA
            result["name"] = selection
            result["version"] = candidate.get("version", "1.0.0")
            if "tokens" in candidate:
                result["tokens"] = deepcopy(candidate["tokens"])
            return result
    raise PlainRenderError(f"AVC-THEME-STRUCTURE: unknown inline theme {selection!r}")


def selected_theme_path(
    document: SourceDocument,
    config: Path,
    selection: str | None,
) -> Path | None:
    """Resolve an external theme selection, or return None for inline/default."""

    if not isinstance(document, SourceDocument):
        raise TypeError("theme path resolution requires a SourceDocument")
    if not isinstance(config, Path):
        raise TypeError("theme path resolution requires a config Path")
    if selection is None:
        return None
    if not isinstance(selection, str):
        raise TypeError("theme selection must be a string or None")
    themes = document.value.get("themes") if isinstance(document.value, dict) else None
    if isinstance(themes, list):
        for index, candidate in enumerate(themes):
            if not isinstance(candidate, dict) or candidate.get("name") != selection:
                continue
            path_value = candidate.get("path")
            if not isinstance(path_value, str):
                return None
            selected = Path(path_value)
            if not selected.is_absolute():
                source = document.location_for(f"/themes/{index}/path").file
                base = (
                    Path(source).parent
                    if source and not source.startswith("<")
                    else config.parent
                )
                selected = base / selected
            return selected.resolve(strict=False)
    selected = Path(selection)
    if not selected.is_absolute():
        selected = config.parent / selected
    return selected.resolve(strict=False)


def _inline_theme_names(document: SourceDocument) -> set[str]:
    themes = document.value.get("themes") if isinstance(document.value, dict) else None
    if not isinstance(themes, list):
        return set()
    names: set[str] = set()
    for candidate in themes:
        if isinstance(candidate, dict):
            name = candidate.get("name")
            if isinstance(name, str):
                names.add(name)
    return names


def compile_initial_theme(
    document: SourceDocument,
    config: Path,
    selection: str | None,
    force_ascii: bool,
    tags: TagIndex,
) -> Any:
    # An explicit inline default is opt-in. Never select a path implicitly.
    if selection is None and isinstance(document.value, dict):
        themes = document.value.get("themes", [])
        if isinstance(themes, list) and any(
            isinstance(candidate, dict)
            and candidate.get("name") == "default"
            and "styles" in candidate
            and "path" not in candidate
            for candidate in themes
        ):
            selection = "default"
    # Bundled catalog tier (AVUI-STY-010): a declared inline `themes:` entry
    # keeps priority over the catalog; a bare catalog name resolves with no
    # authored file before the path fallback interprets it as a file.
    if (
        isinstance(selection, str)
        and selection not in _inline_theme_names(document)
        and selection in builtin_theme_names()
    ):
        return load_builtin_theme(selection, force_ascii=force_ascii)
    external_path = selected_theme_path(document, config, selection)
    if external_path is not None:
        loaded = load_theme_file(
            external_path,
            tags.types,
            ThemeLoadOptions(force_ascii=force_ascii),
        )
        if not loaded.ok or loaded.theme is None:
            detail = next(
                (
                    format_theme_diagnostic(item)
                    for item in loaded.diagnostics
                    if item.severity.value == "error"
                ),
                "theme did not compile",
            )
            raise PlainRenderError(
                detail,
                environment_error=loaded.environment_error,
            )
        return loaded.theme
    try:
        if selection is None:
            theme = Theme(name="avui-default", version="1.0.0")
            theme.glyph_sets.append(GlyphSet.light())
            theme.requested_glyph_set = GlyphSetKind.LIGHT
        else:
            theme = Theme.from_json(
                _selected_theme_document(document, config, selection)
            )
        if force_ascii:
            theme.requested_glyph_set = GlyphSetKind.ASCII
        compiled = compile_theme(theme, tags.types)
    except PlainRenderError:
        raise
    except (TypeError, ValueError) as error:
        raise PlainRenderError(f"AVC-THEME-STRUCTURE: {error}") from error
    if compiled.theme is None:
        detail = next(
            (
                f"{item.code}: {item.message}"
                for item in compiled.diagnostics
                if item.severity.value == "error"
            ),
            "theme did not compile",
        )
        raise PlainRenderError(f"AVC-THEME-STRUCTURE: {detail}")
    return compiled.theme


def render_plain_frame(
    plan: ConstructionPlan,
    document: SourceDocument,
    config: Path,
    *,
    force_ascii: bool = False,
    theme: str | None = None,
    target_fps: int | None = None,
    viewport: Size = Size(80, 24),
) -> str:
    """Build, mount, lay out, and paint exactly one provider-inert frame."""

    if not isinstance(plan, ConstructionPlan):
        raise TypeError("plain rendering requires a ConstructionPlan")
    if not isinstance(document, SourceDocument):
        raise TypeError("plain rendering requires a SourceDocument")
    if not isinstance(config, Path):
        raise TypeError("plain rendering config must be a Path")
    if type(force_ascii) is not bool:
        raise TypeError("plain rendering force_ascii must be a boolean")
    if theme is not None and not isinstance(theme, str):
        raise TypeError("plain rendering theme must be a string or None")
    effective_fps = 30 if target_fps is None else target_fps
    if type(effective_fps) is not int or not 1 <= effective_fps <= 120:
        raise PlainRenderError("target FPS must be in [1, 120]")
    application_value = plan.value.get("application")
    if not isinstance(application_value, dict) or not isinstance(
        application_value.get("id"), str
    ):
        raise PlainRenderError("construction plan has no application id")
    application = Application(application_value["id"])
    graph = instantiate_model_graph(plan, application)
    forest = instantiate_widget_forest(plan, models=graph.registry)
    providers = instantiate_provider_graph(plan, application)
    bindings = instantiate_binding_graph(
        plan,
        application,
        graph.registry,
        forest,
        providers.manager,
    )
    if not forest.views or not forest.views[0].roots:
        raise PlainRenderError("selected view has no renderable root")

    backend = HeadlessBackend(HeadlessConfig(viewport))
    tree: WidgetTree | None = None
    try:
        capabilities = backend.initialize()
        tags = TagIndex()
        for identifier in forest.widget_ids:
            widget = forest.find(identifier)
            if widget is None or not tags.types.register_type(widget.type_name):
                raise PlainRenderError(
                    f"widget type for {identifier!r} cannot enter the style registry"
                )
        compiled_theme = compile_initial_theme(
            document, config, theme, force_ascii, tags
        )
        pipeline = FramePipeline(
            backend,
            VirtualClock(),
            PipelineConfig(target_fps=effective_fps),
        )
        tree = WidgetTree(
            WidgetTreeConfig(
                application.queue,
                tag_index=tags,
                style_engine=StyleEngine(compiled_theme, capabilities),
                pipeline=pipeline,
                layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
                scheduler=application.scheduler,
            )
        )
        for root in forest.views[0].roots:
            tree.mount_root(root)
        application.queue.drain()
        metrics = pipeline.render_frame_now()
        if metrics is None or not metrics.commit_succeeded:
            raise PlainRenderError("headless frame did not commit")
        return backend.plain_text()
    except PlainRenderError:
        raise
    except (TypeError, ValueError, RuntimeError) as error:
        raise PlainRenderError(str(error)) from error
    finally:
        bindings.close()
        providers.close()
        if tree is not None:
            tree.shutdown_unmount_all()
            tree.close()
        forest.close()
        graph.close()
        backend.shutdown()


__all__ = [
    "PlainRenderError",
    "compile_initial_theme",
    "render_plain_frame",
    "selected_theme_path",
]
