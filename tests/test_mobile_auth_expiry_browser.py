"""Sign-in expiry discovered over HTTP while the mobile WebSocket cannot open.

A handshake rejected for an expired session reaches the page as an ordinary
1006 close, so the socket alone cannot say why it keeps failing. The 401 body
below is the one Main's auth gate returns; the socket outage is a dead port.
No cookie or pairing state is simulated beyond that response.
"""
import pytest

from tests.test_fullstack_queue_isolation import _free_port
from tests.test_lifecycle_handoff_browser import lifecycle_browser


@pytest.mark.parametrize("lifecycle_browser", [{"mobile": True}], indirect=True)
async def test_http_401_during_socket_outage_reports_expiry_and_stops_retrying(lifecycle_browser):
    page, conv, client, workspace = lifecycle_browser
    dead_port = _free_port()
    await page.add_init_script(f"""(() => {{
        const Native = window.WebSocket;
        window.socketAttempts = 0;
        window.WebSocket = new Proxy(Native, {{ construct(target, args) {{
            if (sessionStorage.getItem('auth-outage') === '1') {{
                window.socketAttempts++;
                const url = new URL(args[0]); url.port = '{dead_port}';
                args = [url.toString(), ...args.slice(1)];
            }}
            return new target(...args);
        }} }});
    }})();""")
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_function("State.ws?.readyState === WebSocket.OPEN && !State._restoringView")
    await page.locator("#user-input").fill("Draft kept across expiry")

    async def expired(route):
        await route.fulfill(status=401, content_type="application/json", headers={"cache-control": "no-store"},
                            body='{"detail": "This browser is not paired with Loom. Open /pair to pair it."}')

    await page.route("**/api/generations", expired)
    await page.route("**/api/conversations/*/cursor/*", expired)
    await page.evaluate("""() => {
        sessionStorage.setItem('auth-outage', '1');
        State.ws.close(1000, 'Controlled mobile socket loss');
    }""")
    await page.wait_for_function("State.ws?._authExpired === true", timeout=20_000)
    status = await page.locator("#btn-send").get_attribute("data-connection-status")
    assert "Sign-in expired" in status
    assert await page.evaluate("_wsReconnectTimer") is None
    assert await page.locator("#user-input").input_value() == "Draft kept across expiry"

    # Retrying has stopped: no further socket attempts while the page waits.
    attempts = await page.evaluate("socketAttempts")
    await page.wait_for_timeout(2500)
    assert await page.evaluate("socketAttempts") == attempts
    assert "Sign-in expired" in await page.locator("#btn-send").get_attribute("data-connection-status")
