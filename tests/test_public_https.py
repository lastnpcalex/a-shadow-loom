"""Security regressions: real local TLS handshakes and isolated caller checks."""

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import ssl
import sys
import threading
import types
import urllib.error
import urllib.request

import certifi
import pytest

from exo.network import public_https


@pytest.fixture
def tls_site(tmp_path):
    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256()))
    ca = tmp_path / "test-ca.pem"
    ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path = tmp_path / "test-key.pem"
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                         serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append(self.path)
            if self.path == "/downgrade":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:1/plaintext")
                self.end_headers()
                return
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/article")
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html><head><title>Test article</title></head><body><article><p>"
                             + b"Synthetic article about laboratory measurements. " * 30
                             + b"</p></article></body></html>")

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.do_GET()

    site = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(ca, key_path)
    site.socket = context.wrap_socket(site.socket, server_side=True)
    thread = threading.Thread(target=site.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://localhost:{site.server_port}", ca, seen
    finally:
        site.shutdown()
        site.server_close()
        thread.join(timeout=3)


def test_public_context_uses_only_explicit_bundle(monkeypatch):
    # Loading the system roots would undo the incident mitigation on Windows.
    def forbidden(*args, **kwargs):
        raise AssertionError("OS root loading must not occur")

    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", forbidden)
    context = public_https.public_ssl_context()
    expected = ssl.create_default_context(cafile=certifi.where())
    assert set(context.get_ca_certs(binary_form=True)) == set(expected.get_ca_certs(binary_form=True))
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_fetch_rejects_untrusted_chain_without_retry(tls_site):
    url, _, seen = tls_site
    with pytest.raises(urllib.error.URLError) as failure:
        public_https.fetch_html(url, timeout=2)
    assert isinstance(failure.value.reason, ssl.SSLCertVerificationError)
    assert seen == []  # No application request after a failed handshake.


def test_fetch_verified_success_http_upgrade_and_hostname_check(tls_site, monkeypatch):
    url, ca, seen = tls_site
    monkeypatch.setattr(certifi, "where", lambda: str(ca))
    assert b"Synthetic article" in public_https.fetch_html(url.replace("https:", "http:"), timeout=2)
    with pytest.raises(urllib.error.URLError) as failure:
        public_https.fetch_html(url.replace("localhost", "127.0.0.1"), timeout=2)
    assert isinstance(failure.value.reason, ssl.SSLCertVerificationError)
    assert seen == ["/"]


def test_fetch_redirects_remain_verified_and_validated(tls_site, monkeypatch):
    url, ca, seen = tls_site
    monkeypatch.setattr(certifi, "where", lambda: str(ca))
    checked = []
    def validate(target):
        checked.append(target)
        return "blocked redirect" if target.endswith("/article") else None

    with pytest.raises(ValueError, match="blocked redirect"):
        public_https.fetch_html(url + "/redirect", timeout=2, validate_url=validate)
    assert checked == [url + "/redirect", url + "/article"]
    with pytest.raises(ValueError, match="away from HTTPS"):
        public_https.fetch_html(url + "/downgrade", timeout=2)
    assert seen == ["/redirect", "/downgrade"]


def test_web_fetch_preserves_extraction_and_fails_closed(tls_site, monkeypatch):
    from exo.mcp import mcp_web_tools as web
    import trafilatura

    url, ca, seen = tls_site
    monkeypatch.setattr(web, "_validate_url", lambda value: None)
    # Any call into the downloader with its insecure retry is a regression.
    def forbidden(*args, **kwargs):
        raise AssertionError("trafilatura downloader must not be called")
    monkeypatch.setattr(trafilatura, "fetch_url", forbidden)
    assert web.web_fetch(url).startswith("Fetch error:")
    assert seen == []

    monkeypatch.setattr(certifi, "where", lambda: str(ca))
    assert "Synthetic article" in web.web_fetch(url)


@pytest.mark.asyncio
async def test_bluesky_resolution_and_authenticated_proxy_use_patched_context(monkeypatch):
    import server

    calls = []
    def urlopen(request, *, context, timeout):
        assert context.check_hostname
        assert context.verify_mode == ssl.CERT_REQUIRED
        expected = public_https.public_ssl_context()
        assert set(context.get_ca_certs(binary_form=True)) == set(expected.get_ca_certs(binary_form=True))
        calls.append(request)
        return types.SimpleNamespace(status=200, read=lambda: b'{"did":"did:plc:synthetic"}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert await server._resolve_bsky_handle("synthetic.test") == "did:plc:synthetic"
    result = await server._do_bsky_proxy("POST", "com.atproto.repo.createRecord",
                                       {"synthetic": True}, auth_header="Bearer synthetic")
    assert result.status_code == 200
    assert calls[1].get_header("Authorization") == "Bearer synthetic"
    assert json.loads(calls[1].data) == {"synthetic": True}


@pytest.mark.asyncio
async def test_bluesky_sends_no_credentials_to_untrusted_peer(tls_site, monkeypatch):
    import server
    url, ca, seen = tls_site
    monkeypatch.setattr(server, "BSKY_API", url)
    with pytest.raises(urllib.error.URLError) as failure:
        await server._do_bsky_proxy("POST", "synthetic", {"synthetic": True},
                                    auth_header="Bearer synthetic")
    assert isinstance(failure.value.reason, ssl.SSLCertVerificationError)
    assert seen == []
    monkeypatch.setattr(certifi, "where", lambda: str(ca))
    response = await server._do_bsky_proxy("POST", "synthetic", {"synthetic": True},
                                          auth_header="Bearer synthetic")
    assert response.status_code == 200
    assert seen == ["/synthetic"]


def test_web_search_uses_verified_transport(monkeypatch):
    from exo.mcp import mcp_web_tools as web
    from exo.network import public_search
    class Search:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def text(self, query, *, max_results):
            return [{"title": "Synthetic", "href": "https://example.test", "body": query}]
    monkeypatch.setattr(public_search, "verified_search", Search)
    assert "Synthetic" in web.web_search("synthetic query")


def test_search_engines_use_verified_transport_before_request(tls_site, monkeypatch):
    from exo.network import public_search
    url, ca, seen = tls_site
    # Poison the native downloader to prove no request can reach it.
    import primp
    monkeypatch.setattr(primp.Client, "request", lambda *a, **k: pytest.fail("native transport used"))
    with public_search.verified_search() as search:
        engines = search._get_engines("text", "google,bing,brave,duckduckgo,mojeek")
        for engine in engines:
            assert isinstance(engine.http_client, public_search.SearchHTTPClient)
            with pytest.raises(__import__("httpx").ConnectError):
                engine.http_client.request("GET", url)
        assert seen == []
    monkeypatch.setattr(certifi, "where", lambda: str(ca))
    with public_search.verified_search() as search:
        for category in ("text", "news"):
            engines = search._get_engines(category, "duckduckgo")
            for engine in engines:
                engine.http_client.client.set_cookies("localhost", {"test": "synthetic"})
                assert engine.http_client.request("GET", url).status_code == 200
                with pytest.raises(ValueError, match="HTTPS"):
                    engine.http_client.request("GET", url + "/downgrade")


@pytest.mark.parametrize("address", ["100.64.0.11", "::ffff:100.64.0.11", "127.0.0.1", "192.168.1.1"])
def test_web_fetch_blocks_tailnet_and_other_internal_addresses(monkeypatch, address):
    import socket
    from exo.mcp import mcp_web_tools as web
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: [(0, 0, 0, "", (address, 0))])
    assert "private/internal" in web._validate_url("https://internal.test")
