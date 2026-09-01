"""Live runtime object resolution for control-plane inspection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Protocol, runtime_checkable

from avui.core import canonicalize_address, encode_segment, parse_address
from avui.runtime import Application
from avui.widget import Widget, WidgetTree

_OBJECT_CLASSES: Final = frozenset(
    {
        "app",
        "session",
        "view",
        "overlay",
        "widget",
        "provider",
        "model",
        "binding",
        "command",
        "selection",
        "tag",
        "snapshot",
        "approval",
        "diagnostic",
        "semantree",
    }
)


class ControlObjectResolverError(ValueError):
    """A live resolver or inspection report violates its bounded contract."""


@dataclass(frozen=True, slots=True)
class InspectionReport:
    object_class: str
    identifier: str
    summary: str
    child_addresses: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.object_class not in _OBJECT_CLASSES:
            raise ControlObjectResolverError("inspection class is unknown")
        if (
            not isinstance(self.identifier, str)
            or not self.identifier
            or "\x00" in self.identifier
            or len(self.identifier) > 256
        ):
            raise ControlObjectResolverError("inspection id must be bounded text")
        if (
            not isinstance(self.summary, str)
            or not self.summary
            or "\x00" in self.summary
            or len(self.summary) > 1024
        ):
            raise ControlObjectResolverError("inspection summary must be bounded text")
        if not isinstance(self.child_addresses, tuple):
            raise TypeError("inspection child addresses must be a tuple")
        if len(self.child_addresses) > 10_000 or len(set(self.child_addresses)) != len(
            self.child_addresses
        ):
            raise ControlObjectResolverError(
                "inspection child addresses must be bounded and unique"
            )
        for address in self.child_addresses:
            if (
                not isinstance(address, str)
                or len(address) > 4096
                or canonicalize_address(address) != address
            ):
                raise ControlObjectResolverError(
                    "inspection child address must be canonical"
                )

    def to_json(self) -> dict[str, object]:
        return {
            "class": self.object_class,
            "id": self.identifier,
            "summary": self.summary,
            "childAddresses": list(self.child_addresses),
        }


@runtime_checkable
class ControlObjectResolver(Protocol):
    """Resolve one writer-owned runtime snapshot; methods run on the UI queue."""

    def inspect(self, canonical_target: str) -> InspectionReport | None: ...

    def list(self, canonical_scope: str) -> tuple[str, ...] | None: ...


class RuntimeControlObjectResolver:
    """Expose the live application, its views, and the selected widget tree."""

    def __init__(
        self,
        application: Application,
        tree: WidgetTree,
        selected_view_id: str,
    ) -> None:
        if not isinstance(application, Application):
            raise TypeError("runtime control resolver requires an Application")
        if not isinstance(tree, WidgetTree):
            raise TypeError("runtime control resolver requires a WidgetTree")
        if "\x00" in application.app_id or len(application.app_id) > 256:
            raise ControlObjectResolverError("application id must be bounded text")
        if not isinstance(selected_view_id, str) or not selected_view_id:
            raise ValueError("selected view id must be non-empty text")
        if "\x00" in selected_view_id or len(selected_view_id) > 256:
            raise ControlObjectResolverError("selected view id must be bounded text")
        if not application.views.contains(selected_view_id):
            raise ControlObjectResolverError("selected view is not registered")
        app_address = f"avui://app/{encode_segment(application.app_id)}"
        view_address = f"{app_address}/view/{encode_segment(selected_view_id)}"
        if tree.address_prefix != f"{view_address}/widget/":
            raise ControlObjectResolverError(
                "widget tree address scope does not match the selected view"
            )
        self._application = application
        self._tree = tree
        self._selected_view_id = selected_view_id
        self._app_address = app_address
        self._view_address = view_address

    def _view_address_for(self, identifier: str) -> str:
        return f"{self._app_address}/view/{encode_segment(identifier)}"

    @staticmethod
    def _widget_children(widget: Widget) -> tuple[str, ...]:
        return tuple(child.address for child in widget.children)

    def inspect(self, canonical_target: str) -> InspectionReport | None:
        if canonicalize_address(canonical_target) != canonical_target:
            raise ControlObjectResolverError("resolver target must be canonical")
        address = parse_address(canonical_target)
        if address.app != self._application.app_id:
            return None
        if not address.chain:
            children = tuple(
                self._view_address_for(identifier)
                for identifier in sorted(self._application.views.identifiers)
            )
            return InspectionReport(
                "app",
                self._application.app_id,
                f"application {self._application.app_id} "
                f"[{self._application.state.value}]",
                children,
            )
        if len(address.chain) == 1 and address.chain[0][0] == "view":
            identifier = address.chain[0][1]
            if not self._application.views.contains(identifier):
                return None
            children = (
                tuple(root.address for root in self._tree.roots)
                if identifier == self._selected_view_id
                else ()
            )
            state = self._application.views.state(identifier)
            availability = self._application.views.availability(identifier)
            return InspectionReport(
                "view",
                identifier,
                f"view {identifier} [{state.value}; {availability.value}]",
                children,
            )
        if (
            len(address.chain) == 2
            and address.chain[0] == ("view", self._selected_view_id)
            and address.chain[1][0] == "widget"
        ):
            identifier = address.chain[1][1]
            widget = self._tree.find(identifier)
            if widget is None or widget.address != canonical_target:
                return None
            return InspectionReport(
                "widget",
                identifier,
                f"{widget.type_name} widget {identifier} [{widget.lifecycle.value}]",
                self._widget_children(widget),
            )
        return None

    def list(self, canonical_scope: str) -> tuple[str, ...] | None:
        report = self.inspect(canonical_scope)
        if report is None:
            return None
        if report.object_class == "app":
            return tuple(
                self._view_address_for(identifier)
                for identifier in sorted(self._application.views.identifiers)
            )
        if (
            report.object_class == "view"
            and report.identifier == self._selected_view_id
        ):
            return tuple(widget.address for widget in self._tree.preorder())
        if report.object_class in {
            "view",
            "overlay",
            "provider",
            "model",
            "command",
            "tag",
            "selection",
            "snapshot",
        }:
            return ()
        return None
