"""SPKI-pinned loopback client for Loom to submit and poll isolated secret requests."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import ssl
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import serialization

DEFAULT_PIN_FILE = Path(r"C:\ProgramData\ExoSecretBrokerClient\broker-pin.json")


class BrokerClientError(RuntimeError):
    """Raised when the isolated broker is unreachable, unpinned, or refuses a call."""


def load_pin_config() -> dict[str, Any]:
    raw_path = os.environ.get("EXO_SECRET_BROKER_PIN_FILE", "").strip()
    path = Path(raw_path) if raw_path else DEFAULT_PIN_FILE
    if not path.is_file():
        raise BrokerClientError("Isolated secret broker is not configured (broker-pin.json missing)")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("url") or not data.get("spki_sha256"):
        raise BrokerClientError("Invalid broker-pin.json")
    return data


def _verify_spki_pin(sock: ssl.SSLSocket, expected_hex: str) -> None:
    der = sock.getpeercert(binary_form=True)
    if not der:
        raise BrokerClientError("Broker did not present a TLS certificate")
    cert = x509.load_der_x509_certificate(der)
    spki = cert.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    actual = hashlib.sha256(spki).hexdigest()
    if actual.lower() != expected_hex.lower():
        raise BrokerClientError("Broker TLS SPKI pin mismatch — refusing connection")


def _request(method: str, path: str, *, payload: dict | None = None, bearer: str | None = None, timeout: float = 10.0) -> dict[str, Any]:
    cfg = load_pin_config()
    parsed = urlsplit(cfg["url"])
    if parsed.scheme != "https" or (parsed.hostname or "") not in {"127.0.0.1", "::1", "localhost"}:
        raise BrokerClientError("Broker URL must be loopback HTTPS")
    port = parsed.port or 3099
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # pqc-allow: pinned immediately by SPKI SHA-256 on loopback
    conn = http.client.HTTPSConnection(parsed.hostname, port=port, timeout=timeout, context=ctx)
    try:
        conn.connect()
        _verify_spki_pin(conn.sock, cfg["spki_sha256"])
        headers = {"Accept": "application/json"}
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(512 * 1024).decode("utf-8", errors="replace")
        data = json.loads(raw) if raw else {}
        if resp.status >= 400:
            raise BrokerClientError(data.get("error") or f"Broker HTTP {resp.status}")
        return data
    except BrokerClientError:
        raise
    except Exception as exc:
        raise BrokerClientError(f"Isolated secret broker unavailable: {exc}") from exc
    finally:
        conn.close()


def broker_health() -> dict[str, Any]:
    try:
        cfg = load_pin_config()
        health = _request("GET", "/v1/health", timeout=2.0)
        return {"online": True, "url": cfg["url"], **health}
    except Exception as exc:
        return {"online": False, "error": str(exc)}


def submit_request(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _request("POST", "/v1/requests", payload={"kind": kind, "payload": payload})


def poll_request(request_id: str, poll_token: str) -> dict[str, Any]:
    return _request("GET", f"/v1/requests/{request_id}", bearer=poll_token)


def list_broker_secrets() -> dict[str, Any]:
    return _request("GET", "/v1/secrets/metadata")


def list_broker_ssh_aliases() -> dict[str, Any]:
    return _request("GET", "/v1/ssh/aliases")
