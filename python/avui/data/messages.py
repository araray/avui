"""Translation seam for data/provider/command and secret messages (B06-I1B).

Call sites never assemble user-visible sentences by concatenation: every
message is one stable language-neutral message ID from the canonical English
catalog (``resources/i18n/avui.catalog.en.v1.json``) rendered through the
I0 localization foundation with typed named arguments
(:class:`~avui.i18n.Argument` factories keep an argument's type bound to its
payload). Machine keys — provider ids, states, operations, secret error
kinds, parameter names — pass as ``text`` arguments and are never translated;
secret values are never passed as arguments at all, so no formatting path can
interpolate them.

The English fragment below is the compiled form of this domain's canonical
catalog entries: it keeps the same message text and comments as
``resources/i18n/avui.catalog.en.v1.json`` (checked by
``python/tests/test_data_messages.py``) so installed packages render the same
messages without file I/O. English fallback and ASCII-safe behavior come from
:class:`~avui.i18n.AsciiLocalization` (AVUI-I18N-004); formatting never reads
or mutates the process locale.

The :func:`translate` marker is the seam the i18n lint extracts
(``scripts/i18n_lint.py extract``): every literal passed here must exist in
the canonical catalog.
"""

from __future__ import annotations

from typing import Mapping

from avui.i18n import (
    Argument,
    AsciiLocalization,
    Catalog,
    CatalogChain,
    Formatter,
    Locale,
)

_CATALOG_DOCUMENT: Mapping[str, object] = {
    "catalog_id": "avui.data",
    "fallback": [],
    "language": "en",
    "messages": {
        "data.command.output_exceeded": {
            "comment": "Byte bounds are machine numbers; the sentence around "
            "them is the catalog entry.",
            "text": "output exceeded max_output ({max_output:number} bytes)",
        },
        "data.command.param_missing": {
            "comment": "Parameter names are machine keys passed as text, never "
            "translated.",
            "text": "missing value for parameter '{name:text}' "
            "(no implicit empty-string substitution, AVUI-DAT-016)",
        },
        "data.command.param_slot_unterminated": {
            "comment": "The literal '{params.' prefix is escaped through the "
            "doubled-brace grammar.",
            "text": "unterminated '{{params.' slot in command string",
        },
        "data.command.secret_slot_unterminated": {
            "comment": "Carries no secret material: only the reference grammar "
            "failure.",
            "text": "unterminated secret reference in command string",
        },
        "data.command.shell_warning_failed": {
            "text": "command provider shell warning callback failed"
        },
        "data.command.template_bound": {
            "text": "resolved command string exceeds the runtime bound"
        },
        "data.command.timeout": {"text": "timeout after {timeout_ms:number} ms"},
        "data.provider.flow_controlled": {
            "text": "provider {provider:text} is flow-controlled"
        },
        "data.provider.invalid_state": {
            "comment": "States and operations are machine keys passed as text, "
            "never translated.",
            "text": "provider {provider:text}: cannot {operation:text} "
            "from state {state:text}",
        },
        "data.provider.manager_shutdown": {
            "text": "provider manager or application scope is shut down"
        },
        "data.provider.not_manually_refreshable": {
            "text": "provider {provider:text} is not manually refreshable"
        },
        "data.provider.poll.degraded": {
            "text": "provider {provider:text} refresh returned degraded data"
        },
        "data.provider.poll.failed": {
            "text": "provider {provider:text} refresh failed"
        },
        "data.provider.poll.no_sample": {
            "text": "provider {provider:text} refreshed without a new sample"
        },
        "data.provider.poll.refreshed": {"text": "provider {provider:text} refreshed"},
        "data.provider.refresh.accepted": {
            "text": "provider {provider:text} refresh accepted"
        },
        "data.provider.refresh.invalid_state": {
            "text": "provider {provider:text} cannot refresh from state {state:text}"
        },
        "data.provider.refresh.not_refreshable": {
            "text": "provider {provider:text} is not in a refreshable state"
        },
        "data.provider.refresh.queued_overlap": {
            "text": "provider {provider:text} refresh queued by overlap policy"
        },
        "data.provider.refresh.queued_tail_kill": {
            "text": "provider {provider:text} refresh queued after cancelling "
            "the active tail sweep"
        },
        "data.provider.refresh.rejected_executor": {
            "text": "provider {provider:text} refresh rejected by the bounded executor"
        },
        "data.provider.refresh.skipped_overlap": {
            "text": "provider {provider:text} refresh skipped by overlap policy"
        },
        "data.provider.refresh.skipped_parallel_cap": {
            "text": "provider {provider:text} refresh skipped at parallel overlap cap"
        },
        "secrets.resolution.failed": {
            "comment": "The kind is a closed machine key "
            "(avui.secrets.SecretError); reference identity only, never a "
            "secret value.",
            "text": "secret reference resolution failed: {kind:text}",
        },
    },
    "schema": "avui.catalog/v1",
    "version": "1.0.0",
}

_CHAIN = CatalogChain([Catalog(_CATALOG_DOCUMENT)])
_FORMATTER = Formatter(_CHAIN, AsciiLocalization(), Locale.parse("en"))

# Message IDs carried by this module that are consumed from
# ``avui.secrets`` (kept importable without ``avui.data`` at import time).
__all__ = ["translate"]


def translate(message_id: str, args: Mapping[str, Argument] | None = None) -> str:
    """Render the catalog message ``message_id`` with typed ``args``.

    Formatting is total and bounded (AVUI-I18N-002/004): a missing message or
    argument degrades to the bounded ``{...}`` sentinel and never raises, so
    call sites stay on the structured error path.
    """

    return _FORMATTER.format(message_id, args).text
