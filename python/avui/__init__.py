"""AVUI/Python — Python 3.11+ realization of the AVUI TUI framework.

The declarative pipeline, pinned Unicode text engine, backend-neutral rendering
data plane, ten-stage frame pipeline, bounded asyncio-native runtime, headless
backend, POSIX stdlib-curses backend, bounded raw VT input normalizer,
production POSIX direct ANSI/VT Backend with layered capability discovery,
production Windows preferred-VT/semantic-legacy direct backend tiering, and
bounded scenario-scoped hosted-child ConPTY sessions,
shared tag/predicate/index core, and semantic style/theme engine are
implemented. The integer-only layout engine,
inspection/fallback contracts, and complete Stack/Dock/Overlay/Scroll/Flex/
Grid/Frame/ViewStack/SplitPane policy set are also native. Remaining staged
platform and framework surfaces are tracked in ``AGENTS_CONTEXT.md``. The
typed reactive-property system, common Widget dual interface, owned lifecycle
tree, data presentation states, and stable-name widget registry are complete;
live custom registries can also project exact inert declarative catalogs
without invoking their factories;
the native Label/Text control and Stack/Dock/Overlay/ScrollView widget wrappers
are complete. The registered-name transform service and native ProgressBar are
also complete, followed by canonical key identity, the layered Keymap, and the
semantic CommandRegistry, central FocusManager, two-phase EventRouter, and
concrete WidgetTree integration. The native Button and its correlated async/
modal-confirmation lifecycle are complete, as is the grapheme-safe native
TextInput with validator, clipboard, cursor, and privacy integration. The
bounded multiline TextBuffer and wrap-cache substrate are also complete;
the native virtualized TextView now adds follow mode, bounded search,
highlights, selection/copy, safe SGR opt-in rendering, semantic commands, and
lifecycle integration. The native TextArea editor is also complete with
grapheme-safe multiline editing, visual-row navigation, cursor/selection,
clipboard, search/highlight, and bounded-buffer integration. Native ListView
is complete over the native observable scalar/object/keyed-list/selection
model foundation, stable-key virtualization primitives, and registered item-
renderer service. Native Table is complete over the bounded record-buffer and
typed TableModel substrate, including sampled widths, keyed two-dimensional
interaction, bounded filter/sort paths, and viewport-only rendering.
The staged native catalog additionally includes Checkbox, RadioGroup, Toggle,
TreeView, Select, Menu, CommandPalette, Dialog, StatusBar, and
NotificationCenter with separate schema-backed factory sets. Native
CanvasWidget now adds typed stable-name renderer registration, runtime-only
in-code callbacks, immutable render context, and local bounded Painter
enforcement through its own staged factory set. Native Flex and Grid widgets
now wrap the complete layout policies with bounded schema-backed properties,
ordinary live binding, clipped child painting, and a separate staged factory
set. Native Frame/panel now adds the themed exact-one-child box-model wrapper,
bounded title/footer/padding properties, capability-selected border glyphs,
and border-only/dot collapse behavior through its own staged factory set.
Native Tabs/ViewStack now adds bounded reactive activation, mounted hidden
inactive pages, zero inactive geometry, retained page-local state, and per-page
focus restoration through a separate staged factory set and the real frame
pipeline.
Native SplitPane completes the staged container runtime with bounded live
axis/weight/minimum configuration, persistent exact ratios, themed dividers,
captured pointer resizing, teardown-safe router ownership, and a two-frame
headless path.
The native core also exposes the complete Schema 3.1 ``avui://`` address
codec: exact one-pass UTF-8 segment encoding/decoding, canonical comparison,
typed failures, and every Table 3.10 legal object chain.
Application-scoped named live/frozen selection sets now build on that codec
and the tag index with exact ``avui.selection/v1`` inspection, stable widget
IDs, document ranks/reasons, frozen dangling accounting, and generation-aware
live revisions.
The uniform local group-operation engine now snapshots query or selection
targets in document order, isolates and accounts for every target, and applies
the total show/hide/collapse and enable/disable rows through normal WidgetTree
state and focus behavior. It also assigns heterogeneous reactive properties
against each target's own declaration with atomic rollback and exact results,
focuses the first fully eligible member in stable document order, and applies
or removes normalized style classes without disturbing other tag authorities.
It also invokes local semantic commands with handler-free request preflight,
stable per-member context, enablement-aware skips, async acceptance, and
target-local failure isolation, and refreshes every transitively bound provider
with lifecycle-aware, once-per-request, per-target result aggregation.
One committed cross-runtime corpus now proves that the direct, indexed, style,
and event-channel selector consumers share membership, ordering, and
diagnostics.
Choice popups,
Dialog, and notifications reuse the real overlay, focus, event, scheduler, and
command infrastructure; Dialog also provides the concrete bounded FIFO service
for Button confirmations. StatusBar uses the live binding/provider graph for
refresh, while NotificationCenter adds bounded timed/persistent policy,
overflow, acknowledgement, accessibility, and Dialog-backed history.
The native data runtime now includes immutable sample envelopes, the complete
provider lifecycle and manager, deterministic retry/freshness scheduling, and
real static/callable/timer/test providers behind a closed registry. All eleven
data parsers are native and total, with shared-corpus parity, deterministic
step-bounded regex matching, and an incremental hostile-byte sanitization
pipeline. Managed POSIX execution, point-of-use secret resolution, safe
parameter substitution, pre-parser redaction, and the bounded command runner
are native as well. The managed pull CommandProvider now completes lifecycle,
monotonic scheduling/retry, bounded overlap, rebind cancellation, and manager
delivery over that command path. The native bounded CommandStreamProvider adds
non-retaining incremental execution/parsing, 512-record-or-50-ms batching,
source-pausing buffer backpressure, observable loss accounting, retry/rebind/
cancellation ownership, and generation-safe append delivery. Stable native
factories now construct both command provider forms. Native bounded file
read/tail is complete too, including off-writer parsing, persistent incremental
tail state, replace/truncate rotation detection, point-of-use secret path
resolution and redaction, buffer backpressure, slow-probe recovery, and its
stable registry factory.
The closed Linux system-provider surface is native as well, with bounded,
typed load-average snapshots and total-parser-backed memory records flowing
through the ordinary pull-provider lifecycle and stable registry factory.
Typed in-process channels are native too, with lifecycle-scoped shared-core
selectors, strict keyboard isolation, bounded append buffering, observable
loss accounting, lane-2 delivery, and a stable injected-service factory.
The native combined provider completes the core provider matrix with push or
pull latest-all/latest-any snapshots, transactional member subscriptions,
declared merge behavior, and bounded rejection of underspecified joins.
The per-binding bounded queue is native as well, including every update mode,
overflow policy, window aggregation, and exact overload accounting required by
the end-to-end backpressure chain. The canonical ``avui.binding/v1``
declaration, namespaced references, structured error records, and explicit
widget-property adapter registry now provide the inert endpoint contract for
the live binding engine as well. Live provider/model/widget endpoint resolution
and mixed registered/restricted-expression transform compilation are now
side-effect-free native Python services too.
"""

from ._release_identity import distribution_version  # noqa: E402

# rich.__version__-style package metadata (AGT-033): the committed
# pyproject.toml keeps the placeholder 0.0.0 on purpose; an installed
# wheel reports its real metadata version here, and the
# AVUI_DISTRIBUTION_VERSION fixture override lets release-gate proofs
# run against a non-placeholder version without ever bumping the
# committed one. distribution_version() is stdlib-only, so resolving
# before the sibling imports below keeps __version__ available during
# any circular re-entry.
__version__ = distribution_version()

from ._command import command  # noqa: E402
from .app import Application  # noqa: E402
from .dom import Container, View, Widget, reactive  # noqa: E402
from .errors import (  # noqa: E402  (version stays available during re-entry)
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
)
from .typing import (  # noqa: E402
    AsyncCloseable,
    BackendFactory,
    Clock,
    Closeable,
    EventHandler,
    JsonScalar,
    JsonValue,
    MaybeAwaitable,
)
from ._agent_profile import AgentUiProfile, agent_ui_profile  # noqa: E402

__all__ = [
    "AgentUiProfile",
    "Application",
    "ArgumentError",
    "AsyncCloseable",
    "AvuiError",
    "BackendFactory",
    "BackendError",
    "BindingError",
    "CapabilityError",
    "CommandError",
    "Clock",
    "Closeable",
    "Container",
    "ConfigurationError",
    "DuplicateIdError",
    "ErrorCategory",
    "EventHandler",
    "JsonScalar",
    "JsonValue",
    "LayoutError",
    "LifecycleError",
    "MaybeAwaitable",
    "PersistenceError",
    "PluginError",
    "ProviderError",
    "RenderError",
    "ValidationError",
    "View",
    "Widget",
    "WidgetError",
    "WidgetNotFoundError",
    "__version__",
    "agent_ui_profile",
    "command",
    "reactive",
]
