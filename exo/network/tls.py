"""TLS 1.3 and post-quantum key-agreement configuration for Loom servers and local clients."""

from __future__ import annotations

from pathlib import Path
import ssl
import sys


def supports_post_quantum_kex() -> bool:
    """Return True when the active OpenSSL library supports X25519MLKEM768 (3.5+)."""
    return ssl.OPENSSL_VERSION_INFO >= (3, 5, 0, 0, 0)


def tls_runtime_status() -> dict[str, object]:
    """Report active OpenSSL version and post-quantum KEX capability."""
    supported = supports_post_quantum_kex()
    return {
        "openssl": ssl.OPENSSL_VERSION,
        "pq_supported": supported,
        "pq_kex": "X25519MLKEM768" if supported else None,
    }


def preferred_python_executable(root: str | Path, current: str | None = None) -> str:
    """Prefer the repository's `.venv` Python when the active runtime lacks PQ KEX.

    When the active interpreter already has OpenSSL 3.5+ (supports X25519MLKEM768),
    keep it unchanged. When running under an older interpreter (e.g. OpenSSL 3.0.x),
    automatically switch spawned Loom hosts to `<root>/.venv` if present.
    """
    active = current or sys.executable
    if supports_post_quantum_kex():
        return active
    base = Path(root)
    candidate = (
        base / ".venv" / "Scripts" / "python.exe"
        if sys.platform == "win32"
        else base / ".venv" / "bin" / "python"
    )
    if candidate.is_file():
        return str(candidate)
    return active


def harden_server_ssl_context(ctx: ssl.SSLContext) -> ssl.SSLContext:
    """Enforce TLS 1.3 minimum on a server context without restricting PQ curves.

    OpenSSL 3.5+ negotiates X25519MLKEM768 with X25519 fallback by default under
    TLS 1.3; TLS 1.3 symmetric cipher suites remain at their secure defaults.
    """
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    return ctx


def local_tls_client_context(cafile: str | Path) -> ssl.SSLContext:
    """Build a fail-closed TLS 1.3 client context pinned to the local server cert."""
    ctx = ssl.create_default_context(cafile=str(cafile))
    ctx.check_hostname = False
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    return ctx


def configure_uvicorn_tls(uv_config) -> dict[str, object]:
    """Load and harden Uvicorn's SSLContext for TLS 1.3 and PQ key exchange."""
    if getattr(uv_config, "is_ssl", False):
        if not getattr(uv_config, "loaded", False):
            uv_config.load()
        if uv_config.ssl is not None:
            harden_server_ssl_context(uv_config.ssl)
    enabled = bool(getattr(uv_config, "is_ssl", False) and getattr(uv_config, "ssl", None) is not None)
    pq_kex = "X25519MLKEM768" if (enabled and supports_post_quantum_kex()) else None
    return {
        "enabled": enabled,
        "tls13_only": enabled,
        "pq_kex": pq_kex,
        "openssl": ssl.OPENSSL_VERSION,
    }
