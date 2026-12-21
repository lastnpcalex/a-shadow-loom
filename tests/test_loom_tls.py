"""Tests for Loom TLS 1.3 enforcement and post-quantum key-exchange support."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import socket
import ssl
import threading

import pytest
import uvicorn

from exo.network import tls as loom_tls


@pytest.fixture
def ephemeral_cert(tmp_path):
    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def test_configure_uvicorn_tls_disabled_for_plain_http():
    async def dummy_app(scope, receive, send):
        pass

    uv_config = uvicorn.Config(dummy_app, host="127.0.0.1", port=0)
    info = loom_tls.configure_uvicorn_tls(uv_config)
    assert info["enabled"] is False
    assert info["tls13_only"] is False
    assert info["pq_kex"] is None


def test_configure_uvicorn_tls_enforces_tls13_and_rejects_tls12(ephemeral_cert):
    cert_path, key_path = ephemeral_cert

    async def dummy_app(scope, receive, send):
        pass

    uv_config = uvicorn.Config(
        dummy_app,
        host="127.0.0.1",
        port=0,
        ssl_certfile=str(cert_path),
        ssl_keyfile=str(key_path),
    )
    info = loom_tls.configure_uvicorn_tls(uv_config)
    assert info["enabled"] is True
    assert info["tls13_only"] is True
    assert uv_config.ssl is not None
    assert uv_config.ssl.minimum_version == ssl.TLSVersion.TLSv1_3
    expected_pq = "X25519MLKEM768" if ssl.OPENSSL_VERSION_INFO >= (3, 5, 0, 0, 0) else None
    assert info["pq_kex"] == expected_pq

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]

    def accept_two():
        for _ in range(2):
            conn, _ = srv.accept()
            try:
                wrapped = uv_config.ssl.wrap_socket(conn, server_side=True)
                wrapped.close()
            except (ssl.SSLError, OSError):
                conn.close()

    thread = threading.Thread(target=accept_two, daemon=True)
    thread.start()
    try:
        legacy_ctx = ssl.create_default_context(cafile=str(cert_path))
        legacy_ctx.check_hostname = False
        legacy_ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        with pytest.raises(ssl.SSLError):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
                legacy_ctx.wrap_socket(raw, server_hostname="localhost")

        modern_ctx = loom_tls.local_tls_client_context(cert_path)
        assert modern_ctx.minimum_version == ssl.TLSVersion.TLSv1_3
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            with modern_ctx.wrap_socket(raw, server_hostname="localhost") as tls_sock:
                assert tls_sock.version() == "TLSv1.3"
    finally:
        thread.join(timeout=3)
        srv.close()


def test_tls_runtime_status_matches_openssl_version():
    status = loom_tls.tls_runtime_status()
    expected_pq = ssl.OPENSSL_VERSION_INFO >= (3, 5, 0, 0, 0)
    assert status["openssl"] == ssl.OPENSSL_VERSION
    assert status["pq_supported"] is expected_pq
    assert status["pq_kex"] == ("X25519MLKEM768" if expected_pq else None)


def test_preferred_python_executable_prefers_venv_when_active_lacks_pq(tmp_path, monkeypatch):
    venv_py = (
        tmp_path / ".venv" / "Scripts" / "python.exe"
        if loom_tls.sys.platform == "win32"
        else tmp_path / ".venv" / "bin" / "python"
    )
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")

    monkeypatch.setattr(loom_tls, "supports_post_quantum_kex", lambda: False)
    assert loom_tls.preferred_python_executable(tmp_path, current="/old/python") == str(venv_py)

    monkeypatch.setattr(loom_tls, "supports_post_quantum_kex", lambda: True)
    assert loom_tls.preferred_python_executable(tmp_path, current="/pq/python") == "/pq/python"


def test_preferred_python_executable_falls_back_without_venv(tmp_path, monkeypatch):
    monkeypatch.setattr(loom_tls, "supports_post_quantum_kex", lambda: False)
    assert loom_tls.preferred_python_executable(tmp_path, current="/old/python") == "/old/python"
