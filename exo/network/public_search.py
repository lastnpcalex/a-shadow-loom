"""DDGS search with an exclusive certifi trust store.

DDGS 9's primp transport adds custom roots to its built-in roots. Supplying
certifi alone therefore does not remove compromised roots. Replace each
engine's transport before dispatch, without changing third-party globals.
"""

from contextlib import contextmanager
from urllib.parse import urlsplit

import httpx

from exo.network.public_https import public_ssl_context


class SearchHTTPClient:
    """Small DDGS transport adapter; each request owns and closes its socket."""

    def __init__(self, *, proxy=None, timeout=5, headers=None):
        self.client = self  # DDGS engines use client.set_cookies().
        self.headers = dict(headers or {})
        self.cookies = httpx.Cookies()
        self.proxy = proxy
        self.timeout = timeout
        self.context = public_ssl_context()

    def set_cookies(self, url, cookies):
        domain = urlsplit(url).hostname if "://" in url else url
        for name, value in cookies.items():
            self.cookies.set(name, value, domain=domain)

    @staticmethod
    def _require_https(request):
        if request.url.scheme != "https":
            raise ValueError("Search requests and redirects must use HTTPS")

    def request(self, method, url, **kwargs):
        with httpx.Client(
            verify=self.context, timeout=self.timeout, proxy=self.proxy,
            headers=self.headers, cookies=self.cookies, trust_env=False,
            follow_redirects=True, event_hooks={"request": [self._require_https]},
        ) as client:
            return client.request(method, url, **kwargs)


@contextmanager
def verified_search():
    # Lazy import keeps optional search dependencies out of other HTTPS callers.
    # Import from ddgs.ddgs to avoid the lazy proxy metaclass which bypasses subclassing.
    from ddgs.ddgs import DDGS

    class VerifiedDDGS(DDGS):
        def _get_engines(self, category, backend):
            engines = super()._get_engines(category, backend)
            for engine in engines:
                if not isinstance(engine.http_client, SearchHTTPClient):
                    engine.http_client = SearchHTTPClient(
                        proxy=self._proxy, timeout=self._timeout,
                        headers=engine.headers_update,
                    )
            return engines

        def extract(self, *args, **kwargs):
            # DDGS.extract creates a separate native client. Article callers
            # use public_https.fetch_html plus trafilatura instead.
            raise ValueError("Use the verified article downloader for extraction")

    with VerifiedDDGS() as search:
        yield search
