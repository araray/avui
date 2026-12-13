"""AC-23 (AC-AGENT) acceptance scenario pack: composer mention-by-ID guard.

WID-069's migration guard (DESIGN part 14, input editing) and the
AGT-025 sign-off precondition (part 20, next extensions): until the
composer migrates to the shared completion service, hosts install mention
candidates through the existing ``AgentCompletionRegistry`` — candidates
whose ``insert_text`` embeds the stable agent ID. The pack proves that
recorded fallback end to end.
"""

from .scenarios import build_registry

__all__ = ["build_registry"]
