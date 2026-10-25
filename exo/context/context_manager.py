"""Branch selection and approximate display counts.

Keep the complete source branch here. Direct Weave requests are admitted and,
when needed, compacted by weave_runtime using the selected llama-server model.
Legacy summaries are not trusted as proof that an omitted prefix was covered.
"""

from exo.core.config import config
from exo.core import database as db
import logging

logger = logging.getLogger(__name__)


def estimate_tokens(text: str) -> int:
    """Conservative token estimate (rough: 1 token per ~3 chars)."""
    return len(text) // 3


def estimate_messages_tokens(messages: list[dict]) -> int:
    """Estimate total tokens for a list of messages."""
    total = 0
    for msg in messages:
        total += estimate_tokens(msg.get("content", ""))
        total += 4  # role/formatting overhead
    return total


async def get_context_for_generation(
    conv_id: int, character: dict = None, leaf_id: int | None = None
) -> dict:
    """Build the context window for generation.

    Returns:
        {
            "summary": str or None,
            "verbatim_messages": list[dict],
            "total_tokens": int,
            "was_compactified": bool,
        }
    """
    branch = await db.get_branch_to_root(leaf_id) if leaf_id is not None else await db.get_active_branch(conv_id)
    if not branch:
        return {
            "summary": None,
            "verbatim_messages": [],
            "total_tokens": 0,
            "was_compactified": False,
        }

    # Estimate system prompt overhead
    system_overhead = 2000
    if character:
        system_overhead += estimate_tokens(character.get("personality", ""))
        system_overhead += estimate_tokens(character.get("scenario", ""))
        for ex in character.get("example_messages", []):
            system_overhead += estimate_tokens(ex.get("content", ""))

    available_budget = config.max_context_tokens - system_overhead
    total_branch_tokens = sum(msg.get("token_estimate", 0) for msg in branch)

    # If everything fits, no compactification needed
    if total_branch_tokens <= available_budget:
        return {
            "summary": None,
            "verbatim_messages": branch,
            "total_tokens": total_branch_tokens + system_overhead,
            "was_compactified": False,
        }

    # This function has no model/template capacity and cannot safely discard
    # evidence. WeaveRun admits the fully assembled request and saves an exact,
    # revision-bound same-model checkpoint before omitting any old messages.
    return {
        "summary": None,
        "verbatim_messages": branch,
        "total_tokens": total_branch_tokens + system_overhead,
        "was_compactified": False,
    }


async def update_rolling_summary(conv_id: int):
    """No-op. Legacy local Gemma background summarizer is retired."""
    return
