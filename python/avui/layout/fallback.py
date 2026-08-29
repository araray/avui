"""Application-level too-small fallback geometry (AVUI-LAY-007)."""

from avui.core import Point, Rect, Size

DEFAULT_MIN_SIZE = Size(20, 5)
TOO_SMALL_MESSAGE = "terminal too small"


def below_min_size(viewport: Size, minimum: Size = DEFAULT_MIN_SIZE) -> bool:
    if not isinstance(viewport, Size) or not isinstance(minimum, Size):
        raise TypeError("minimum-size comparison requires Size values")
    return viewport.width < minimum.width or viewport.height < minimum.height


def centered_message_rect(viewport: Size, message_width: int) -> Rect:
    if not isinstance(viewport, Size):
        raise TypeError("fallback viewport must be a Size")
    if type(message_width) is not int:
        raise TypeError("fallback message width must be an integer")
    if viewport.width < 1 or viewport.height < 1 or message_width < 1:
        return Rect()
    width = min(message_width, viewport.width)
    return Rect(
        Point((viewport.width - width) // 2, (viewport.height - 1) // 2),
        Size(width, 1),
    )
