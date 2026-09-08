"""MCP adapters over the C1 adapter-host seam.

The projection cores never touch the neutral control plane directly when
hosted: an adapter registers with the application-scoped
:class:`avui.control.AdapterHost`, starts only after explicit author/user
enablement, and receives an :class:`avui.control.AdapterSessionApi` — the only
control authority it holds. One neutral agent session per peer is opened
through the api, and every envelope re-enters the seam's per-request rechecks
(enablement, session ownership/activity, rate/subscription bounds,
same-application targeting) before reaching the central-queue dispatcher
(AVUI-CTL-008…018/021…024, AVUI-MCP-012).

``cancel``/``reject`` are narrow exposures of the neutral dispatcher/session
owners (single-request cancellation and pre-active session rejection have no
AdapterSessionApi verb); the seam header explicitly permits exposing those
owners without duplicating them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

from avui.control import (
    AdapterDescriptor,
    AdapterSessionApi,
    CapabilityGrant,
    ClientIdentity,
    SessionAdapter,
)

from .client import (
    McpClientCore,
    McpImportPolicy,
    McpServerDescriptor,
    Transport,
)
from .projection import CommandToolSource, McpServerExposure
from .protocol import McpLimits
from .server import McpServerCore

GrantIssuer = Callable[[ClientIdentity, str], Iterable[CapabilityGrant]]
Pump = Callable[[], object]
NotificationSink = Callable[[str, Mapping[str, object]], None]
CommandSourceProvider = Callable[[], tuple[CommandToolSource, ...]]
CancelRequest = Callable[[str], object]
RejectSession = Callable[[str, str, str], object]


class McpServerAdapter:
    """The C1 adapter face of the MCP server projection core.

    start() builds the projection core on the session api the host grants;
    stop() closes it and tolerates repeated invocation. Wire transports
    (B04-MT) reach the running core through :attr:`core`.
    """

    def __init__(
        self,
        *,
        app_address: str,
        exposure: McpServerExposure,
        server_info: Mapping[str, str],
        limits: McpLimits | None = None,
        allow_compat: bool = False,
        grant_issuer: GrantIssuer | None = None,
        command_sources: CommandSourceProvider | None = None,
        pump: Pump | None = None,
        notification_sink: NotificationSink | None = None,
        cancel: CancelRequest | None = None,
        reject: RejectSession | None = None,
        name: str = "mcp",
        version: str = "1.0",
        origin: str = "local",
    ) -> None:
        if not isinstance(exposure, McpServerExposure):
            raise TypeError("MCP server adapter requires an McpServerExposure")
        self._descriptor = AdapterDescriptor(name, version, SessionAdapter.MCP, origin)
        self._app_address = app_address
        self._exposure = exposure
        self._server_info = dict(server_info)
        self._limits = limits
        self._allow_compat = allow_compat
        self._grant_issuer = grant_issuer
        self._command_sources = command_sources
        self._pump = pump
        self._notification_sink = notification_sink
        self._cancel = cancel
        self._reject = reject
        self._core: McpServerCore | None = None

    def descriptor(self) -> AdapterDescriptor:
        return self._descriptor

    @property
    def core(self) -> McpServerCore | None:
        """The running projection core, or None before start/after stop."""

        return self._core

    def start(self, api: AdapterSessionApi) -> None:
        if not isinstance(api, AdapterSessionApi):
            raise TypeError("adapter start requires an AdapterSessionApi")
        if self._core is not None:
            return
        self._core = McpServerCore(
            exposure=self._exposure,
            server_info=self._server_info,
            limits=self._limits,
            allow_compat=self._allow_compat,
            app_address=self._app_address,
            grant_issuer=self._grant_issuer,
            command_sources=self._command_sources,
            pump=self._pump,
            notification_sink=self._notification_sink,
            session_api=api,
            cancel=self._cancel,
            reject=self._reject,
        )

    def stop(self) -> None:
        if self._core is None:
            return
        self._core.close()
        self._core = None


class McpClientAdapter:
    """The C1 adapter face of one external MCP server relationship.

    Registration with the AdapterHost gives the import relationship the same
    enablement gate and lifecycle audit as the serving side; the one neutral
    session per external server is opened through the seam at connect().
    """

    def __init__(
        self,
        *,
        server: McpServerDescriptor,
        transport: Transport,
        policy: McpImportPolicy | None = None,
        limits: McpLimits | None = None,
        allow_compat: bool = False,
        reject: RejectSession | None = None,
        name: str = "mcp-client",
        version: str = "1.0",
        origin: str = "remote",
    ) -> None:
        self._descriptor = AdapterDescriptor(name, version, SessionAdapter.MCP, origin)
        self._reject = reject
        self._core = McpClientCore(
            descriptor=server,
            transport=transport,
            policy=policy,
            limits=limits,
            allow_compat=allow_compat,
        )

    def descriptor(self) -> AdapterDescriptor:
        return self._descriptor

    @property
    def core(self) -> McpClientCore:
        return self._core

    def start(self, api: AdapterSessionApi) -> None:
        if not isinstance(api, AdapterSessionApi):
            raise TypeError("adapter start requires an AdapterSessionApi")
        if self._core.session_api is not None:
            return
        self._core.attach_session_api(api, reject=self._reject)

    def stop(self) -> None:
        if self._core.status == "running":
            self._core.close("adapter stopped")
