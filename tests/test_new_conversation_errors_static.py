"""Static UI invariant: a refused new-conversation POST must reach the user as a toast."""

from tests.frontend_source import read_frontend_source

from pathlib import Path


REPO = Path(__file__).resolve().parent.parent


def test_create_conversation_button_reports_refusals_as_toasts():
    app_source = read_frontend_source(REPO / 'static' / 'app.js')

    # A bare listener leaves a 403 from POST /api/conversations as an unhandled rejection.
    assert "addEventListener('click', createConversation)" not in app_source
    assert "createConversation().catch(error => showToast(error.detail || error.message" in app_source
