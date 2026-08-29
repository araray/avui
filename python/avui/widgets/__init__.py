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
from .text_input import TextInput, TextInputMode

__all__ = [
    "BASELINE_WIDGET_NAMES",
    "Button",
    "ButtonVariant",
    "DEFAULT_TEXT_LINE_BYTES",
    "ELLIPSIS",
    "Dock",
    "Label",
    "LabelAlign",
    "MarqueeMode",
    "Overlay",
    "ProgressBar",
    "ProgressClampPolicy",
    "ProgressOrientation",
    "ScrollView",
    "Stack",
    "TEXT_LINE_TRUNCATED",
    "TextAlign",
    "TextBuffer",
    "TextBufferChange",
    "TextBufferChangeKind",
    "TextBufferConfig",
    "TextBufferPoint",
    "TextInput",
    "TextInputMode",
    "TextLine",
    "TextWrap",
    "TextWrapCache",
    "TextWrapCacheStats",
    "WrappedTextRow",
    "baseline_widget_registrations",
    "cell_window",
    "ellipsize",
    "first_line",
    "register_baseline_widgets",
    "truncate_graphemes",
]
