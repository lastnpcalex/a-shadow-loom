"""Loopback-only dashboard for the Slop extension routing pilot."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent
PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Slop Route Probe</title>
<style>
    :root { color-scheme: light dark; font: 1rem system-ui, sans-serif; }
    body { max-width: 38rem; margin: 12vh auto; padding: 0 1.5rem; }
    code { overflow-wrap: anywhere; }
    button { font: inherit; padding: .55rem .9rem; }
</style>
<main>
    <h1>Slop Route Probe</h1>
    <p id="route">Waiting for the script to load.</p>
    <button id="ping" disabled>Run API check</button>
    <p id="result" role="status"></p>
</main>
<script src="./probe.js" defer></script>
</html>
"""


class ProbeHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/":
            self.reply("text/html; charset=utf-8", PAGE.encode())
        elif path == "/probe.js":
            self.reply("text/javascript; charset=utf-8", (ROOT / "probe.js").read_bytes())
        elif path in {"/health", "/api/ping"}:
            self.reply("application/json", b'{"ok":true,"service":"slop-route-probe"}')
        else:
            self.send_error(404)

    def reply(self, content_type, body):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), ProbeHandler) as server:
        server.serve_forever()
