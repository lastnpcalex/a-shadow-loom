"""Pre-send continuity preview for the composer.

Advisory and read-only: it runs the production resume rule for the selected
model so the UI can warn *before* a send. The turn still makes the real
decision, including the async manual-checkpoint and completed-Codex-boundary
checks this preview deliberately does not perform. It never admits, launches
or persists anything.
"""

from exo.context.provider_contract import harness_label
from exo.context.provider_contract import _has_content_blocks
from exo.context.provider_contract import select_resume_session


def _in_flight_draft(message) -> bool:
    """True for the empty assistant row a running turn is still writing.

    A new draft has no lifecycle until its provider finishes and no content until
    the first output arrives. Startup repair labels abandoned drafts ``interrupted``
    once they are 30 minutes old, so an unlabelled empty assistant row is a turn
    still in progress.
    """
    return (
        message.get("role") == "assistant"
        and not str(message.get("turn_lifecycle_state") or "").strip()
        and not str(message.get("content") or "").strip()
        and not _has_content_blocks(message)
    )


def preview_continuity(branch, cc_model, in_flight_ids=()) -> dict:
    """Classify the next turn as fresh, resuming, or rebuilding from history."""
    from exo.runtime.model_routing import session_mode_for_cc_model

    messages = list(branch or [])
    # A send made during a stream is dispatched only after that turn settles, so
    # judge the settled branch rather than the draft the stream is still filling.
    # The registry names live drafts even once they have streamed text.
    if messages and (_in_flight_draft(messages[-1]) or messages[-1].get("id") in in_flight_ids):
        messages = messages[:-1]
    target_mode = session_mode_for_cc_model(cc_model)
    models_match = None
    model_switch = None
    if target_mode == "goose":
        # The Goose handler compares normalized model labels, so the preview
        # must too or a label-only change would look like a model boundary.
        # It also retargets a same-backend session in place when the window does
        # not shrink, so the composer cannot promise a rebuild for a switch the
        # turn will make natively.
        from exo.providers import goose_client

        def models_match(recorded, target):
            return goose_client.model_label(recorded) == goose_client.model_label(target)

        model_switch = goose_client.can_switch_model_in_session

    decision = select_resume_session(
        messages, target_mode, target_model=cc_model, models_match=models_match,
        model_switch=model_switch,
    )
    boundary = next(
        (message for message in messages if message.get("id") == decision.message_id),
        None,
    ) or {}
    source_mode = str(boundary.get("cc_session_mode") or "")
    if decision.reason == "no_assistant_session":
        kind = "fresh"
    elif decision.can_resume:
        kind = "resume"
    else:
        kind = "rebuild"
    return {
        "kind": kind,
        "reason": decision.reason,
        "target_mode": target_mode,
        "target_harness": harness_label(target_mode),
        "source_mode": source_mode,
        "source_harness": harness_label(source_mode) if source_mode else "",
        "boundary_message_id": decision.message_id,
    }
