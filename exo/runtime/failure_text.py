"""Shared human-readable failure descriptions for provider transport errors.

Every user-visible "[Error: ...]" writer funnels exception-to-text decisions
through :func:`describe_failure` so a message-less exception (httpx's
``ReadTimeout`` has an empty ``str()``) never degrades to a bare class name
in chat. See LOOM_INVARIANTS_SPEC.md Part D (L4, named errors).
"""

from __future__ import annotations

import asyncio

try:  # httpx is a Loom dependency; guarded so the module stays importable
    import httpx
except Exception:  # pragma: no cover - httpx missing is a broken install
    httpx = None

__all__ = ["ProviderTransportError", "describe_failure", "is_timeout"]


# Plain-language stand-ins for exception classes whose str() is empty or
# unreadable. Keys are class names; unknown classes fall back to a generic
# phrase so the text is never just the class name.
_PLAIN_DESCRIPTIONS = {
    "ConnectError": "connection failed",
    "ConnectTimeout": "connection timed out",
    "ReadTimeout": "read timed out",
    "WriteTimeout": "write timed out",
    "PoolTimeout": "connection pool timed out",
    "ReadError": "reading the response failed",
    "WriteError": "sending the request failed",
    "RemoteProtocolError": "the remote server sent an invalid response",
    "LocalProtocolError": "the request could not be built",
    "RequestError": "the request failed",
    "HTTPError": "the request failed",
    "OSError": "a network or system error occurred",
    "TimeoutError": "timed out",
}


def _plain_description(class_name: str) -> str:
    """Human phrase for an exception class with no useful str()."""
    description = _PLAIN_DESCRIPTIONS.get(class_name)
    if description:
        return description
    # CamelCase -> words: "SomeWeirdError" -> "some weird error".
    words = []
    for char in class_name:
        if char.isupper() and words:
            words.append(" ")
        words.append(char.lower())
    return ("".join(words) or "request failed").strip()


def is_timeout(exc: BaseException | None) -> bool:
    """Whether this exception represents a timeout of any transport flavor."""
    if exc is None:
        return False
    # asyncio.TimeoutError is an alias of TimeoutError on Python 3.11+; both
    # are listed so older interpreters stay covered.
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return True
    if httpx is not None and isinstance(exc, httpx.TimeoutException):
        return True
    return False


def _target_from_exception(exc) -> str:
    """Best-effort "METHOD url" from an httpx exception's request object.

    Accessing ``exc.request`` raises RuntimeError in httpx when the request
    was never attached, and building the URL can itself fail — all of it is
    treated as "no target known".
    """
    try:
        request = exc.request
    except Exception:
        return ""
    if request is None:
        return ""
    try:
        method = str(getattr(request, "method", "") or "").upper()
        url = str(getattr(request, "url", "") or "")
    except Exception:
        return ""
    if not url:
        return method
    return f"{method} {url}".strip()


def describe_failure(
    exc: BaseException | None,
    operation: str,
    target: str = "",
    limit_s: float | None = None,
    launched: bool | None = None,
) -> str:
    """Return a non-empty, human sentence describing a failed operation.

    Timeouts say "timed out" (plus "after {limit}s" when the limit is known).
    Other errors include ``str(exc)`` when non-empty, otherwise a plain
    description of the exception class; the class name is appended in
    parentheses for diagnostics. When ``target`` is empty and the exception
    carries an httpx request, its method and URL become the target. When
    ``launched`` is not None, the sentence records whether the provider
    process had started.
    """
    operation = str(operation or "").strip() or "the operation"
    if not target:
        target = _target_from_exception(exc)
    target_text = str(target or "").strip()
    class_name = type(exc).__name__ if exc is not None else ""
    message = str(exc).strip() if exc is not None else ""

    if is_timeout(exc):
        detail = f"{operation} timed out"
        if limit_s is not None:
            try:
                detail = f"{detail} after {float(limit_s):g}s"
            except (TypeError, ValueError):
                pass
        # A timeout raised with its own message (e.g. "goose initialize timed
        # out") keeps that detail for diagnostics; message-less httpx timeouts
        # produce the clean sentence above.
        if message and message.casefold() not in detail.casefold():
            detail = f"{detail} ({message})"
    else:
        detail = f"{operation} failed: {message or _plain_description(class_name)}"
        if class_name:
            detail = f"{detail} ({class_name})"

    if target_text:
        detail = f"{detail} ({target_text})"
    if launched is False:
        detail = f"{detail} — provider was not launched"
    elif launched is True:
        detail = f"{detail} — provider had started"
    return detail


class ProviderTransportError(RuntimeError):
    """A provider transport failure wrapped with the operation it belongs to.

    ``__str__`` is always the human sentence from :func:`describe_failure`,
    so persisting or rendering this exception never shows a bare class name.
    """

    def __init__(
        self,
        operation: str,
        target: str = "",
        limit_s: float | None = None,
        cause: BaseException | None = None,
        launched: bool | None = None,
    ):
        self.operation = operation
        self.target = target
        self.limit_s = limit_s
        self.cause = cause
        self.launched = launched
        super().__init__(self.__str__())

    def __str__(self) -> str:
        return describe_failure(
            self.cause,
            self.operation,
            target=self.target,
            limit_s=self.limit_s,
            launched=self.launched,
        )
