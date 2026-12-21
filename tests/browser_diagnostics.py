"""Non-asserting main-frame navigation evidence for shared browser fixtures.

Two different browser cases have failed with Playwright "Execution context was
destroyed" during an awaited page.evaluate, and Main's frontend has no reload
or location assignment. Record what actually replaced the document so the
next occurrence names its URL and timing. Many tests reload deliberately, so
this never decides a test outcome.
"""
import json
import time


def record_navigations(page):
    started = time.monotonic()
    events = []

    def stamp(kind, detail=""):
        events.append({"t": round(time.monotonic() - started, 3), "kind": kind, "detail": detail})

    def on_request(request):
        if request.is_navigation_request() and request.frame == page.main_frame:
            source = request.redirected_from.url if request.redirected_from else None
            stamp("document_request", {"method": request.method, "url": request.url, "redirected_from": source})

    page.on("request", on_request)
    page.on("framenavigated", lambda frame: stamp("navigated", frame.url) if frame == page.main_frame else None)
    page.on("load", lambda _page: stamp("load"))
    page.on("crash", lambda _page: stamp("crash"))
    page.on("console", lambda message: stamp("console_" + message.type, message.text[:300])
            if message.type in {"error", "warning"} else None)
    return events


def write_navigations(events, directory):
    """Persist into the case's own temporary directory; echo beyond the first load."""
    (directory / "navigation-evidence.json").write_text(json.dumps(events, indent=1), encoding="utf-8")
    documents = sum(event["kind"] == "document_request" for event in events)
    if documents > 1 or any(event["kind"] == "crash" for event in events):
        print("[BROWSER-NAVIGATION]", json.dumps(events))
