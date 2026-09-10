"""Structured extra-gate plumbing for the Table 13.9 optional extras.

Internal module (no compatibility promise; the curated surface never names
it). It realizes the packaging half of AVUI-PY-024 and AVUI-PY-025:

* :data:`GATES` is the single capability-truth catalog of the ``mcp``,
  ``ahp``, ``http``, ``devtools``, and ``compat`` extras declared in
  ``python/pyproject.toml``, naming the modules each extra gates;
* :func:`require_extra` and :func:`gated_import` convert an absent or
  unimportable gated feature into a structured
  :class:`avui.errors.CapabilityError` that names the missing extra and the
  ``pip install avui[<extra>]`` remediation (ADR-0005: the canonical
  distribution name is quoted), instead of surfacing a bare ``ImportError``;
* the gate only proves importability. Installing an extra never enables a
  feature: the declaration and consent gates of file 10 §11.1.1 still apply,
  both control adapters default to disabled, and nothing here mutates
  registries, capability profiles, or configuration.

The extra names exist even where the gated feature ships with no
third-party requirement or is not yet implemented (see :data:`GATES`), so
consumer metadata can depend on ``avui[<extra>]`` today and the gate keeps
reporting the realized capability honestly.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from types import ModuleType
from typing import Callable, Mapping

from avui.errors import CapabilityError

DISTRIBUTION = "avui"

Importer = Callable[[str], ModuleType]


@dataclass(frozen=True)
class ExtraGate:
    """Capability truth for one optional extra of the distribution."""

    name: str
    summary: str
    modules: tuple[str, ...]
    implemented: bool


GATES: Mapping[str, ExtraGate] = {
    "mcp": ExtraGate(
        name="mcp",
        summary=(
            "MCP adapter (server + client modes) per file 10 §11.4 "
            "(avui.mcp)."
        ),
        modules=("avui.mcp",),
        implemented=True,
    ),
    "ahp": ExtraGate(
        name="ahp",
        summary=(
            "AHP adapter (embedded host + client modes) per file 10 §11.5 "
            "(avui.ahp)."
        ),
        modules=("avui.ahp",),
        implemented=True,
    ),
    "http": ExtraGate(
        name="http",
        summary=(
            "HTTP/REST and socket providers per RAT §8: reserved extra "
            "name; the provider surface is not implemented in this "
            "realization yet."
        ),
        modules=(),
        implemented=False,
    ),
    "devtools": ExtraGate(
        name="devtools",
        summary=(
            "Richer inspector, profiling, and debug overlays per file 13 "
            "(avui.tools and the observability overlay/debug surfaces)."
        ),
        modules=("avui.tools", "avui.observability.overlay"),
        implemented=True,
    ),
    "compat": ExtraGate(
        name="compat",
        summary=(
            "Legacy AVUI/AVUI2 migration adapters per file 15 (the "
            "`config migrate` command adapter and the AC-21 migration "
            "scenario runner)."
        ),
        modules=("avui.cli_migration", "avui.migration_scenarios"),
        implemented=True,
    ),
}

_REMEDIATION_TEMPLATE = f"pip install {DISTRIBUTION}[{{name}}]"


def _gate(name: str) -> ExtraGate:
    try:
        return GATES[name]
    except KeyError:
        raise CapabilityError(
            f"unknown optional extra {name!r}",
            code="capability.extra.unknown",
            context={"extra": name, "known": sorted(GATES)},
            remediation=(
                f"Use one of the declared extras: {', '.join(sorted(GATES))}."
            ),
        ) from None


def _remediation(name: str) -> str:
    return _REMEDIATION_TEMPLATE.format(name=name)


def missing_extra_error(
    name: str,
    cause: ImportError,
    *,
    missing_module: str | None = None,
) -> CapabilityError:
    """Build the structured failure for an unavailable gated feature."""
    gate = _gate(name)
    context: dict[str, object] = {
        "extra": gate.name,
        "distribution": DISTRIBUTION,
        "cause": type(cause).__name__,
    }
    if missing_module is not None:
        context["missingModule"] = missing_module
    return CapabilityError(
        f"the {gate.name!r} extra is required but its feature is not "
        f"available in this installation: {cause}",
        code="capability.extra.missing",
        context=context,
        remediation=_remediation(gate.name),
        summary=(
            f"optional feature requires the {gate.name!r} extra "
            f"({_remediation(gate.name)})"
        ),
        detail=gate.summary,
    )


def unimplemented_extra_error(name: str) -> CapabilityError:
    """Build the structured failure for a reserved, unimplemented extra."""
    gate = _gate(name)
    return CapabilityError(
        f"the {gate.name!r} extra is declared as capability truth but its "
        "feature surface is not implemented in this realization",
        code="capability.unavailable",
        context={"extra": gate.name, "status": "reserved"},
        remediation=(
            f"The {gate.name!r} extra exists so consumer metadata can "
            "reference the capability; no implementation is installable yet."
        ),
        summary=f"the {gate.name!r} extra is reserved and not implemented yet",
        detail=gate.summary,
    )


def require_extra(name: str, *, importer: Importer = import_module) -> None:
    """Prove the gated feature of ``name`` is importable, or fail structured.

    Returns silently when the extra's gated modules import. Raises a
    structured :class:`avui.errors.CapabilityError` when the extra is
    reserved without an implementation, or when a gated module cannot be
    imported in this installation. The check never enables, registers, or
    starts anything.
    """
    gate = _gate(name)
    if not gate.implemented:
        raise unimplemented_extra_error(name)
    for module_name in gate.modules:
        gated_import(name, module_name, importer=importer)


def gated_import(
    name: str,
    module_name: str,
    *,
    importer: Importer = import_module,
) -> ModuleType:
    """Import one gated module, converting import failures into structured
    :class:`avui.errors.CapabilityError` records (AVUI-PY-025)."""
    try:
        return importer(module_name)
    except ImportError as error:
        raise missing_extra_error(name, error, missing_module=module_name) from error
