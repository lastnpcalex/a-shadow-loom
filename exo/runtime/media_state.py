"""Central media-job transitions; execution and cost evidence remain separate."""

TERMINAL = frozenset({"completed", "failed", "cancelled"})
TRANSITIONS = {
    "queued": {"submitting", "cancel_requested", "failed"},
    "submitting": {"running", "collecting", "submission_unknown", "cancel_requested", "failed"},
    "running": {"collecting", "cancel_requested", "failed", "submission_unknown"},
    "collecting": {"completed", "failed", "cancel_requested"},
    "cancel_requested": {"cancelled", "collecting", "failed", "submission_unknown"},
    "submission_unknown": set(),
}


def transition_allowed(source, target):
    return target in TRANSITIONS.get(source, set())


def fenced_write(current, supplied, live):
    return current == supplied and live


def recovery_action(state, known_id):
    return "submission_unknown" if state == "submitting" and not known_id else "claim"


def rejection_repair(state, confirmed):
    """A confirmed rejection may terminally repair an unknown submission.

    This is an accounting repair, not an ordinary transition: the job never
    becomes claimable again and no provider result is invented.
    """
    return "failed" if confirmed and state == "submission_unknown" else "none"
