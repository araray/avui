"""Orthogonal AVUI state dimensions (Table 3.7, AVUI-STA-001)."""

from enum import Enum


class Lifecycle(str, Enum):
    UNMOUNTED = "UNMOUNTED"
    MOUNTED = "MOUNTED"
    DISPOSING = "DISPOSING"
    DISPOSED = "DISPOSED"


class Visibility(str, Enum):
    VISIBLE = "VISIBLE"
    HIDDEN = "HIDDEN"
    COLLAPSED = "COLLAPSED"


class Enablement(str, Enum):
    ENABLED = "ENABLED"
    DISABLED = "DISABLED"


class Availability(str, Enum):
    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"
    LOADING = "LOADING"
    ERROR = "ERROR"


class Focus(str, Enum):
    UNFOCUSED = "UNFOCUSED"
    FOCUSED = "FOCUSED"
    FOCUS_WITHIN = "FOCUS_WITHIN"
