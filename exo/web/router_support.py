"""Shared helpers for composable Admin routers.

Routers take callables so owned state and instance transports resolve per
request. The entry point keeps its original endpoint names by re-exporting the
mounted endpoint instead of defining a second copy of the body.
"""

from fastapi import APIRouter


def endpoint_for(router: APIRouter, path: str, *, method: str | None = None):
    """Return the mounted endpoint so existing callers keep their own names."""
    for route in router.routes:
        if getattr(route, "path", None) != path:
            continue
        if method is None or method in (getattr(route, "methods", None) or ()):
            return route.endpoint
    raise KeyError(path)
