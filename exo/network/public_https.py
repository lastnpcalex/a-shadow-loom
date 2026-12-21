"""Fail-closed TLS for Internet callers, independent of Windows' root store.

Keep local Loom/self-signed connections separate. Do not use trafilatura's
downloader: it can retry certificate failures with verification disabled.
"""

import ssl
import urllib.request
from urllib.parse import urlsplit, urlunsplit

import certifi


def public_ssl_context() -> ssl.SSLContext:
    """Use only the maintained certifi roots, with hostname verification on."""
    return ssl.create_default_context(cafile=certifi.where())


class _HTTPSRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, validate_url=None):
        self.validate_url = validate_url

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise ValueError("Refusing a redirect away from HTTPS")
        if self.validate_url:
            error = self.validate_url(newurl)
            if error:
                raise ValueError(error)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_html(url: str, *, timeout: float = 20,
               user_agent: str = "Mozilla/5.0 (compatible; EXO web fetch)",
               validate_url=None) -> bytes:
    """Download HTML over verified HTTPS; never retry with weaker TLS.

    Upgrade initial HTTP URLs and reject plaintext redirects. Return bytes so
    the extractor can detect the document's encoding. Limit response size.
    """
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("A public HTTP(S) URL without credentials is required")
    url = urlunsplit(parsed._replace(scheme="https"))
    if validate_url:
        error = validate_url(url)
        if error:
            raise ValueError(error)
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=public_ssl_context()),
        _HTTPSRedirects(validate_url),
    )
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with opener.open(request, timeout=timeout) as response:
        content = response.read(10_000_001)
    if len(content) > 10_000_000:
        raise ValueError("Page exceeds the 10 MB fetch limit")
    return content
