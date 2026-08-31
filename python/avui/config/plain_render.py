"""Provider-inert one-frame rendering for the standalone Python CLI."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import FramePipeline, PipelineConfig
from avui.runtime import Application, VirtualClock
from avui.style import (
    GlyphSet,
    GlyphSetKind,
    StyleEngine,
    Theme,
    compile_theme,
)
from avui.tags import TagIndex
from avui.widget import WidgetTree, WidgetTreeConfig

from .construction import ConstructionPlan
from .model_runtime import instantiate_model_graph
from .source import SourceDocument
from .widget_runtime import instantiate_widget_forest


class PlainRenderError(RuntimeError):
    """A one-frame application cannot be constructed or painted."""

    def __init__(self, detail: str, *, environment_error: bool = False) -> None:
        super().__init__(detail)
        self.environment_error = environment_error


def _theme_file(path: Path) -> dict[str, Any]:
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as error:
        raise PlainRenderError(
            f"AVC-IO-READ: cannot read theme {str(path)!r}: {error}",
            environment_error=True,
        ) from error
    try:
        value = yaml.safe_load(source)
    except yaml.YAMLError as error:
        raise PlainRenderError(f"AVC-THEME-PARSE: invalid theme: {error}") from error
    if not isinstance(value, dict):
        raise PlainRenderError("AVC-THEME-STRUCTURE: theme root must be an object")
    return value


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
            path_value = candidate.get("path")
            if isinstance(path_value, str):
                selected = Path(path_value)
                if not selected.is_absolute():
                    source = document.location_for(f"/themes/{index}/path").file
                    base = (
                        Path(source).parent
                        if source and not source.startswith("<")
                        else config.parent
                    )
                    selected = base / selected
                return _theme_file(selected.resolve(strict=False))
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
    selected = Path(selection)
    if not selected.is_absolute():
        selected = config.parent / selected
    return _theme_file(selected.resolve(strict=False))


def compile_initial_theme(
    document: SourceDocument,
    config: Path,
    selection: str | None,
    force_ascii: bool,
    tags: TagIndex,
) -> Any:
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
        if tree is not None:
            tree.close()
        backend.shutdown()


__all__ = ["PlainRenderError", "compile_initial_theme", "render_plain_frame"]
