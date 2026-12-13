"""Distribution-identity resolution for the release contract (AGT-033).

Stdlib-only module: ``avui/__init__`` imports it before any sibling
package to resolve ``__version__``, so it must never import another
``avui`` module at import time. Everything here is inert: no terminal,
no network, no optional-engine import.

The distribution identity of an installed wheel is the metadata version
(``rich.__version__``-style package metadata), which release tooling
must prove non-placeholder before a promoted build. The in-repo source
keeps ``pyproject.toml`` at the placeholder ``0.0.0`` on purpose; the
fixture mechanisms below (environment override and the fixture-built wheel
of ``scripts/build_fixture_wheel.py``) exist so every release-gate
proof runs against a real, non-placeholder version without ever bumping
the committed one.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
import os
import re

DISTRIBUTION_NAME = "avui"

#: Versions that carry no identity at all: release tooling must reject
#: them for promoted builds (AGT-033, NEXT ``wairu-python-profile.md``).
PLACEHOLDER_VERSIONS = frozenset({"0.0.0"})

#: The committed source placeholder; also the resolution fallback when no
#: installed distribution metadata exists (pure ``PYTHONPATH`` runs).
SOURCE_PLACEHOLDER_VERSION = "0.0.0"

#: Test/fixture override for the resolved distribution version. Setting it
#: never changes any committed metadata; both the CLI ``version`` surface
#: and :func:`avui.agent_ui_profile` resolve through the same function,
#: so every surface stays in agreement under the override.
ENV_DISTRIBUTION_VERSION = "AVUI_DISTRIBUTION_VERSION"

#: Default version stamped into fixture-built wheels
#: (``scripts/build_fixture_wheel.py``). A real-looking minor version
#: with no local segment, so the full promotable-identity contract
#: (non-placeholder, publishable, build identity attached) can be proven
#: on it; the gate report labels every artifact as fixture evidence.
ENV_FIXTURE_VERSION = "AVUI_FIXTURE_VERSION"
DEFAULT_FIXTURE_VERSION = "0.1.0"

#: PEP 440 local segment (``+local``): valid versions, but not
#: publishable, so promotion tooling rejects them.
_LOCAL_SEGMENT = re.compile(r"\+")


def fixture_version() -> str:
    """The version fixture-built wheels stamp (env-overridable)."""

    override = os.environ.get(ENV_FIXTURE_VERSION, "").strip()
    return override or DEFAULT_FIXTURE_VERSION


def distribution_version() -> str:
    """Resolve this installation's distribution version, inertly.

    Order: the ``AVUI_DISTRIBUTION_VERSION`` fixture override, then the
    installed package metadata (``importlib.metadata``), then the
    committed source placeholder. Called once at ``avui`` import time
    for ``__version__`` and again per lookup by the CLI ``version``
    surface and the agent-profile probe, so the override is honored by
    the queryable surfaces without rewriting ``avui.__version__``.
    """

    override = os.environ.get(ENV_DISTRIBUTION_VERSION, "").strip()
    if override:
        return override
    try:
        return version(DISTRIBUTION_NAME)
    except PackageNotFoundError:
        return SOURCE_PLACEHOLDER_VERSION


def is_placeholder_version(candidate: str) -> bool:
    """True when ``candidate`` is an ambiguous placeholder version."""

    return candidate.strip() in PLACEHOLDER_VERSIONS or not candidate.strip()


def has_local_segment(candidate: str) -> bool:
    """True when ``candidate`` carries a PEP 440 local ``+segment``."""

    return _LOCAL_SEGMENT.search(candidate) is not None


def placeholder_rejection_reason(candidate: str) -> str | None:
    """The AGT-033 promotion reason for ``candidate``, or None.

    Only the placeholder rejection is normative for promoted builds; local
    segments are reported separately by the verdict in
    :mod:`avui._agent_profile` because they are legitimate installed
    identities that simply never promote.
    """

    if is_placeholder_version(candidate):
        return (
            f"placeholder version {candidate.strip()!r} is ambiguous; "
            "release tooling must reject it for promoted builds"
        )
    return None
