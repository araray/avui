"""Shared easing corpus (AVUI-RUN-045).

The 33 curves mirror the textual easing set, which itself derives from the
easings.net canonical formulas. Both runtimes evaluate the same
double-precision formulas, so the shared byte-stable corpus replays
exactly across the Python and C++ realizations.
"""

from __future__ import annotations

from enum import Enum
import math

from avui.errors import ArgumentError


class Easing(str, Enum):
    """Named easing curves, in textual source order."""

    NONE = "none"
    ROUND = "round"
    LINEAR = "linear"
    IN_SINE = "in_sine"
    IN_OUT_SINE = "in_out_sine"
    OUT_SINE = "out_sine"
    IN_QUAD = "in_quad"
    IN_OUT_QUAD = "in_out_quad"
    OUT_QUAD = "out_quad"
    IN_CUBIC = "in_cubic"
    IN_OUT_CUBIC = "in_out_cubic"
    OUT_CUBIC = "out_cubic"
    IN_QUART = "in_quart"
    IN_OUT_QUART = "in_out_quart"
    OUT_QUART = "out_quart"
    IN_QUINT = "in_quint"
    IN_OUT_QUINT = "in_out_quint"
    OUT_QUINT = "out_quint"
    IN_EXPO = "in_expo"
    IN_OUT_EXPO = "in_out_expo"
    OUT_EXPO = "out_expo"
    IN_CIRC = "in_circ"
    IN_OUT_CIRC = "in_out_circ"
    OUT_CIRC = "out_circ"
    IN_BACK = "in_back"
    IN_OUT_BACK = "in_out_back"
    OUT_BACK = "out_back"
    IN_ELASTIC = "in_elastic"
    IN_OUT_ELASTIC = "in_out_elastic"
    OUT_ELASTIC = "out_elastic"
    IN_BOUNCE = "in_bounce"
    IN_OUT_BOUNCE = "in_out_bounce"
    OUT_BOUNCE = "out_bounce"


DEFAULT_EASING = Easing.IN_OUT_CUBIC

_EASING_COUNT = 33


def _out_bounce(t: float) -> float:
    n1 = 7.5625
    d1 = 2.75
    if t < 1.0 / d1:
        return n1 * t * t
    if t < 2.0 / d1:
        return n1 * (t - 1.5 / d1) * (t - 1.5 / d1) + 0.75
    if t < 2.5 / d1:
        return n1 * (t - 2.25 / d1) * (t - 2.25 / d1) + 0.9375
    return n1 * (t - 2.625 / d1) * (t - 2.625 / d1) + 0.984375


def _in_bounce(t: float) -> float:
    return 1.0 - _out_bounce(1.0 - t)


def _evaluate(easing: Easing, t: float) -> float:
    if easing is Easing.NONE:
        return 1.0
    if easing is Easing.ROUND:
        return 0.0 if t < 0.5 else 1.0
    if easing is Easing.LINEAR:
        return t
    if easing is Easing.IN_SINE:
        return 1.0 - math.cos((t * math.pi) / 2.0)
    if easing is Easing.IN_OUT_SINE:
        return -(math.cos(math.pi * t) - 1.0) / 2.0
    if easing is Easing.OUT_SINE:
        return math.sin((t * math.pi) / 2.0)
    if easing is Easing.IN_QUAD:
        return t * t
    if easing is Easing.IN_OUT_QUAD:
        return 2.0 * t * t if t < 0.5 else 1.0 - (-2.0 * t + 2.0) ** 2 / 2.0
    if easing is Easing.OUT_QUAD:
        return 1.0 - (1.0 - t) * (1.0 - t)
    if easing is Easing.IN_CUBIC:
        return t * t * t
    if easing is Easing.IN_OUT_CUBIC:
        return 4.0 * t * t * t if t < 0.5 else 1.0 - (-2.0 * t + 2.0) ** 3 / 2.0
    if easing is Easing.OUT_CUBIC:
        return 1.0 - (1.0 - t) ** 3
    if easing is Easing.IN_QUART:
        return t ** 4
    if easing is Easing.IN_OUT_QUART:
        return 8.0 * t ** 4 if t < 0.5 else 1.0 - (-2.0 * t + 2.0) ** 4 / 2.0
    if easing is Easing.OUT_QUART:
        return 1.0 - (1.0 - t) ** 4
    if easing is Easing.IN_QUINT:
        return t ** 5
    if easing is Easing.IN_OUT_QUINT:
        return 16.0 * t ** 5 if t < 0.5 else 1.0 - (-2.0 * t + 2.0) ** 5 / 2.0
    if easing is Easing.OUT_QUINT:
        return 1.0 - (1.0 - t) ** 5
    if easing is Easing.IN_EXPO:
        return 0.0 if t == 0.0 else math.pow(2.0, 10.0 * t - 10.0)
    if easing is Easing.IN_OUT_EXPO:
        if t == 0.0:
            return 0.0
        if t == 1.0:
            return 1.0
        return (
            math.pow(2.0, 20.0 * t - 10.0) / 2.0
            if t < 0.5
            else (2.0 - math.pow(2.0, -20.0 * t + 10.0)) / 2.0
        )
    if easing is Easing.OUT_EXPO:
        return 1.0 if t == 1.0 else 1.0 - math.pow(2.0, -10.0 * t)
    if easing is Easing.IN_CIRC:
        return 1.0 - math.sqrt(1.0 - t ** 2)
    if easing is Easing.IN_OUT_CIRC:
        return (
            (1.0 - math.sqrt(1.0 - (2.0 * t) ** 2)) / 2.0
            if t < 0.5
            else (math.sqrt(1.0 - (-2.0 * t + 2.0) ** 2) + 1.0) / 2.0
        )
    if easing is Easing.OUT_CIRC:
        return math.sqrt(1.0 - (t - 1.0) ** 2)
    if easing is Easing.IN_BACK:
        c1 = 1.70158
        c3 = c1 + 1.0
        return c3 * t * t * t - c1 * t * t
    if easing is Easing.IN_OUT_BACK:
        c1 = 1.70158
        c2 = c1 * 1.525
        return (
            ((2.0 * t) ** 2 * ((c2 + 1.0) * 2.0 * t - c2)) / 2.0
            if t < 0.5
            else ((2.0 * t - 2.0) ** 2 * ((c2 + 1.0) * (2.0 * t - 2.0) + c2) + 2.0)
            / 2.0
        )
    if easing is Easing.OUT_BACK:
        c1 = 1.70158
        c3 = c1 + 1.0
        return 1.0 + c3 * (t - 1.0) ** 3 + c1 * (t - 1.0) ** 2
    if easing is Easing.IN_ELASTIC:
        c4 = (2.0 * math.pi) / 3.0
        if t == 0.0:
            return 0.0
        if t == 1.0:
            return 1.0
        return -(math.pow(2.0, 10.0 * t - 10.0)) * math.sin((t * 10.0 - 10.75) * c4)
    if easing is Easing.IN_OUT_ELASTIC:
        c5 = (2.0 * math.pi) * 4.5
        if t == 0.0:
            return 0.0
        if t == 0.5:
            return 0.5
        if t == 1.0:
            return 1.0
        return (
            -(math.pow(2.0, 20.0 * t - 10.0) * math.sin((20.0 * t - 11.125) * c5)) / 2.0
            if t < 0.5
            else (math.pow(2.0, -20.0 * t + 10.0) * math.sin((20.0 * t - 11.125) * c5)) / 2.0
            + 1.0
        )
    if easing is Easing.OUT_ELASTIC:
        c4 = (2.0 * math.pi) / 3.0
        if t == 0.0:
            return 0.0
        if t == 1.0:
            return 1.0
        return math.pow(2.0, -10.0 * t) * math.sin((t * 10.0 - 0.75) * c4) + 1.0
    if easing is Easing.IN_BOUNCE:
        return _in_bounce(t)
    if easing is Easing.IN_OUT_BOUNCE:
        return _in_bounce(2.0 * t) / 2.0 if t < 0.5 else _out_bounce(2.0 * t - 1.0) / 2.0 + 0.5
    return _out_bounce(t)


def apply_easing(easing: Easing, progress: float) -> float:
    """Evaluate an easing curve at ``progress`` clamped to [0, 1]."""

    if not isinstance(easing, Easing):
        raise ArgumentError(
            "easing must be an Easing",
            parameter="easing",
            source="avui.runtime.easing.apply_easing",
        )
    if isinstance(progress, bool) or not isinstance(progress, (int, float)):
        raise ArgumentError(
            "easing progress must be a real number",
            parameter="progress",
            source="avui.runtime.easing.apply_easing",
        )
    t = float(progress)
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return _evaluate(easing, t)
