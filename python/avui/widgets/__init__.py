"""Native Python realizations of the AVUI widget catalog."""

from .builtins import (
    BASELINE_WIDGET_NAMES,
    baseline_widget_registrations,
    register_baseline_widgets,
)
from .button import Button, ButtonVariant
from .containers import Dock, Overlay, ScrollView, Stack
from .label import Label, LabelAlign, MarqueeMode
from .progress_bar import ProgressBar, ProgressClampPolicy, ProgressOrientation
from .text import ELLIPSIS, cell_window, ellipsize, first_line, truncate_graphemes
from .text_buffer import (
    DEFAULT_TEXT_LINE_BYTES,
    TEXT_LINE_TRUNCATED,
    TextAlign,
    TextBuffer,
    TextBufferChange,
    TextBufferChangeKind,
    TextBufferConfig,
    TextBufferPoint,
    TextLine,
    TextWrap,
    TextWrapCache,
    TextWrapCacheStats,
    WrappedTextRow,
)
from .text_area import TextArea
from .text_input import TextInput, TextInputMode
from .text_view import (
    MAX_TEXT_HIGHLIGHT_RULES,
    MAX_TEXT_SEARCH_BYTES,
    MAX_TEXT_SEARCH_MATCHES,
    TextHighlightRule,
    TextLocation,
    TextSearchMatch,
    TextView,
)
from .virtualization import (
    MAX_ROW_COUNT,
    MAX_SELECTIONS,
    KeyedCursor,
    KeyedScrollAnchor,
    SelectionSet,
    VisibleRange,
    compute_visible_range,
    visible_rows,
)

__all__ = [
    "BASELINE_WIDGET_NAMES",
    "Button",
    "ButtonVariant",
    "DEFAULT_TEXT_LINE_BYTES",
    "ELLIPSIS",
    "Dock",
    "Label",
    "LabelAlign",
    "MAX_TEXT_HIGHLIGHT_RULES",
    "MAX_TEXT_SEARCH_BYTES",
    "MAX_TEXT_SEARCH_MATCHES",
    "MAX_ROW_COUNT",
    "MAX_SELECTIONS",
    "MarqueeMode",
    "Overlay",
    "ProgressBar",
    "ProgressClampPolicy",
    "ProgressOrientation",
    "ScrollView",
    "Stack",
    "TEXT_LINE_TRUNCATED",
    "TextAlign",
    "TextArea",
    "TextBuffer",
    "TextBufferChange",
    "TextBufferChangeKind",
    "TextBufferConfig",
    "TextBufferPoint",
    "TextHighlightRule",
    "TextInput",
    "TextInputMode",
    "TextLine",
    "TextLocation",
    "TextSearchMatch",
    "TextView",
    "TextWrap",
    "TextWrapCache",
    "TextWrapCacheStats",
    "WrappedTextRow",
    "KeyedCursor",
    "KeyedScrollAnchor",
    "SelectionSet",
    "VisibleRange",
    "baseline_widget_registrations",
    "cell_window",
    "compute_visible_range",
    "ellipsize",
    "first_line",
    "register_baseline_widgets",
    "truncate_graphemes",
    "visible_rows",
]
