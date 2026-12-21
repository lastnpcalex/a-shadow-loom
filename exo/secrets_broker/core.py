"""Core security primitives for the isolated `exo-secrets` broker.

Implements:
- C1: Startup manifest SHA-256 integrity verification.
- C3: Broker-owned scrypt password + DPAPI-sealed TOTP auth (no API approval).
- C4: Canonical SHA-256 request hashing + one-shot pending->approved->executing->done.
- C5: 256-bit `poll_token` (stored as SHA-256 digest) required to read results.
- H1: Single-resolve SSRF check + direct connect to validated literal IP with hostname SNI.
- H2: Proxy env ignored / direct socket only.
- H3: Absolute `ssh.exe`, broker-owned empty `-F` file, broker `known_hosts`, locked flags.
- H4: Per-alias SSH command allowlist (default deny arbitrary shell).
- H6: Redaction of raw, base64, URL, double-URL, and JSON-escaped secret forms BEFORE truncation.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.x509.oid import NameOID
import datetime

SECRET_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
HOST_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
HEADER_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")

ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
FORBIDDEN_REQUEST_HEADERS = frozenset({
    "host", "authorization", "proxy-authorization", "cookie",
    "content-length", "transfer-encoding", "connection", "upgrade",
})
METADATA_HOSTNAMES = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
    "metadata",
})

REQUEST_TTL_SECONDS = 600
MAX_PENDING_REQUESTS = 50
MAX_HTTP_RESPONSE_BYTES = 256 * 1024
MAX_HTTP_BODY_BYTES = 256 * 1024
MAX_HTTP_TIMEOUT_SEC = 30
MAX_SSH_OUTPUT_BYTES = 128 * 1024
MAX_SSH_TIMEOUT_SEC = 120
SESSION_TTL_SECONDS = 12 * 3600
MAX_LOGIN_ATTEMPTS = 8
LOGIN_WINDOW_SECONDS = 300

_DPAPI_ENTROPY = b"exo-secrets-broker-v1"
_DPAPI_PREFIX = b"dpapi:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_NAT64_NET = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.ip_network("64:ff9b:1::/48")
_WIN_SSH_EXE = Path(r"C:\Windows\System32\OpenSSH\ssh.exe")


class BrokerError(ValueError):
    """Safe error message that must never carry secret cleartext."""


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


# ── C1: Startup manifest verification ──


def verify_manifest(install_dir: Path) -> None:
    """Verify SHA-256 of every file listed in `manifest.sha256` if present."""
    manifest = install_dir / "manifest.sha256"
    if not manifest.is_file():
        if os.environ.get("EXO_BROKER_REQUIRE_MANIFEST") == "1":
            raise BrokerError("Missing manifest.sha256")
        return
    checked = 0
    for line in manifest.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        expected, rel = line.split("  ", 1)
        target = (install_dir / rel).resolve(strict=False)
        if not target.is_relative_to(install_dir.resolve()):
            raise BrokerError(f"Manifest path escape: {rel}")
        if not target.is_file():
            raise BrokerError(f"Manifest file missing: {rel}")
        actual = sha256_hex(target.read_bytes())
        if not hmac.compare_digest(actual.lower(), expected.lower()):
            raise BrokerError(f"Manifest hash mismatch: {rel}")
        checked += 1
    if checked == 0:
        raise BrokerError("Empty manifest.sha256")


# ── DPAPI & atomic private writes ──


def dpapi_protect(data: bytes, *, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        return data
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buf = ctypes.create_string_buffer(data)
    ent_buf = ctypes.create_string_buffer(_DPAPI_ENTROPY)
    incoming = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    entropy = Blob(len(_DPAPI_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_ubyte)))
    outgoing = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    op = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    op.argtypes = [
        ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob),
    ]
    op.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    ok = op(
        ctypes.byref(incoming), None, ctypes.byref(entropy),
        None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(outgoing),
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        kernel.LocalFree(outgoing.data)


def write_private_atomic(path: Path, data: bytes, *, prefix: str = ".exo-") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# ── H5: Self-signed TLS 1.3 cert + SPKI pin ──


def spki_pin_sha256(cert_pem: bytes) -> str:
    cert = x509.load_pem_x509_certificate(cert_pem)
    spki_der = cert.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(spki_der).hexdigest()


def ensure_tls_cert(data_dir: Path) -> tuple[Path, Path, str]:
    """Generate a loopback EC P-384 TLS certificate (192-bit security) if missing."""
    cert_path = data_dir / "broker-cert.pem"
    key_path = data_dir / "broker-key.pem"
    if cert_path.is_file() and key_path.is_file():
        return cert_path, key_path, spki_pin_sha256(cert_path.read_bytes())

    key = ec.generate_private_key(ec.SECP384R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "exo-secret-broker")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=395))
        .add_extension(
            x509.SubjectAlternativeName([
                x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                x509.DNSName("localhost"),
            ]),
            critical=False,
        )
        .sign(key, hashes.SHA384())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    write_private_atomic(key_path, key_pem, prefix=".bkey-")
    write_private_atomic(cert_path, cert_pem, prefix=".bcert-")
    return cert_path, key_path, spki_pin_sha256(cert_pem)


# ── H6: Secret redaction (BEFORE truncation) ──


def _secret_variants(value: str) -> list[str]:
    candidates = {value}
    stripped = value.strip()
    if stripped:
        candidates.add(stripped)
    out: set[str] = set()
    for item in candidates:
        if len(item) < 4:
            continue
        out.add(item)
        b64 = base64.b64encode(item.encode("utf-8")).decode("ascii")
        out.add(b64)
        out.add(b64.rstrip("="))
        url1 = urllib.parse.quote(item, safe="")
        url2 = urllib.parse.quote(url1, safe="")
        out.add(url1)
        out.add(url2)
        esc = json.dumps(item)[1:-1]
        out.add(esc)
    return sorted(out, key=len, reverse=True)


def redact_secrets(text: str, values: list[str]) -> tuple[str, int]:
    """Redact raw, stripped, base64, single/double URL-encoded, and JSON-escaped forms."""
    redacted = text
    total = 0
    for val in values:
        for variant in _secret_variants(val):
            count = redacted.count(variant)
            if count:
                redacted = redacted.replace(variant, "[REDACTED]")
                total += count
    return redacted, total


# ── H1 & H2: SSRF-safe single-resolve DNS + pinned-IP TLS 1.3 HTTP executor ──


def is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_blocked_ip(ip.ipv4_mapped)
        if ip in _NAT64_NET or ip in _NAT64_LOCAL_NET:
            return True
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return True
    return False


def validate_http_url(url: str, allowed_hosts: list[str]) -> tuple[str, int, str]:
    """Validate HTTPS URL against secret's `allowed_hosts`; returns `(host, port, path_and_query)`."""
    if not isinstance(url, str) or not url or "\x00" in url or "\r" in url or "\n" in url:
        raise BrokerError("Invalid URL")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise BrokerError("http_with_secret requires HTTPS")
    if parsed.username is not None or parsed.password is not None:
        raise BrokerError("URL userinfo is forbidden")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise BrokerError("URL missing hostname")
    if host in METADATA_HOSTNAMES:
        raise BrokerError("Metadata hostname is forbidden")
    try:
        ipaddress.ip_address(host)
        raise BrokerError("IP literal URLs are forbidden")
    except ValueError:
        pass
    if not HOST_RE.fullmatch(host):
        raise BrokerError("Invalid URL hostname")
    allowed = {h.strip().lower().rstrip(".") for h in allowed_hosts if h and h.strip()}
    if not allowed or host not in allowed:
        raise BrokerError(f"Host '{host}' is not in secret's allowed_hosts")
    port = parsed.port or 443
    if port != 443:
        raise BrokerError("Only HTTPS port 443 is permitted")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return host, port, path


def resolve_and_pin_public_ip(host: str, port: int = 443) -> str:
    """Resolve DNS once, reject if ANY returned IP is blocked, return first valid IP literal."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise BrokerError("DNS resolution failed") from exc
    if not infos:
        raise BrokerError("DNS returned no addresses")
    ips: list[str] = []
    for _fam, _type, _proto, _canon, sockaddr in infos:
        raw_ip = sockaddr[0]
        ip = ipaddress.ip_address(raw_ip)
        if is_blocked_ip(ip):
            raise BrokerError(f"Resolved address for '{host}' is in a blocked range")
        ips.append(str(ip))
    return ips[0]


def _sanitize_caller_headers(headers: dict[str, Any] | None, auth_header_name: str) -> dict[str, str]:
    clean: dict[str, str] = {}
    if not headers:
        return clean
    if not isinstance(headers, dict):
        raise BrokerError("headers must be an object")
    auth_lower = auth_header_name.lower()
    for raw_k, raw_v in headers.items():
        if not isinstance(raw_k, str) or not HEADER_NAME_RE.fullmatch(raw_k):
            raise BrokerError(f"Invalid header name: {raw_k!r}")
        if raw_k.lower() in FORBIDDEN_REQUEST_HEADERS or raw_k.lower() == auth_lower:
            continue
        if not isinstance(raw_v, str) or "\r" in raw_v or "\n" in raw_v or "\x00" in raw_v:
            raise BrokerError(f"Invalid header value for '{raw_k}'")
        clean[raw_k] = raw_v
    return clean


def _parse_auth_mode(auth_mode: str) -> tuple[str, str]:
    """Return `(header_name, value_prefix)` for `bearer` or `header:<Name>`."""
    raw = str(auth_mode or "bearer").strip()
    if raw.lower() == "bearer":
        return "Authorization", "Bearer "
    if raw.lower().startswith("header:"):
        hname = raw.split(":", 1)[1].strip()
        if not HEADER_NAME_RE.fullmatch(hname):
            raise BrokerError("Invalid auth_mode header name")
        if hname.lower() in {"host", "content-length", "transfer-encoding", "connection"}:
            raise BrokerError("Forbidden auth_mode header name")
        return hname, ""
    raise BrokerError("auth_mode must be 'bearer' or 'header:<Header-Name>'")


class _PinnedTLSConnection(http.client.HTTPSConnection):
    """Connect directly to a validated IP literal while pinning SNI/cert check to `sni_host`."""

    def __init__(self, pinned_ip: str, sni_host: str, port: int = 443, *, timeout: int = 30, context: ssl.SSLContext):
        super().__init__(pinned_ip, port=port, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip
        self._sni_host = sni_host

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw_sock, server_hostname=self._sni_host)


def execute_http_with_secret(
    *,
    secret_value: str,
    allowed_hosts: list[str],
    method: str,
    url: str,
    headers: dict[str, Any] | None = None,
    body: str | None = None,
    auth_mode: str = "bearer",
    timeout_sec: int = MAX_HTTP_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Perform a direct, pinned-IP, TLS 1.3 HTTPS request with secret header injection."""
    clean_method = str(method or "GET").strip().upper()
    if clean_method not in ALLOWED_METHODS:
        raise BrokerError(f"Unsupported HTTP method: {clean_method}")
    host, port, path = validate_http_url(url, allowed_hosts)
    auth_header, auth_prefix = _parse_auth_mode(auth_mode)
    req_headers = _sanitize_caller_headers(headers, auth_header)
    req_headers["Host"] = host
    req_headers[auth_header] = f"{auth_prefix}{secret_value}"
    req_headers["Accept-Encoding"] = "identity"  # avoid compressed-body scrub bypass
    body_bytes: bytes | None = None
    if body is not None:
        body_bytes = body.encode("utf-8") if isinstance(body, str) else bytes(body)
        if len(body_bytes) > MAX_HTTP_BODY_BYTES:
            raise BrokerError(f"Request body exceeds {MAX_HTTP_BODY_BYTES} bytes")

    pinned_ip = resolve_and_pin_public_ip(host, port)
    timeout = max(1, min(int(timeout_sec or MAX_HTTP_TIMEOUT_SEC), MAX_HTTP_TIMEOUT_SEC))
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED

    conn = _PinnedTLSConnection(pinned_ip, host, port=port, timeout=timeout, context=ctx)
    try:
        conn.request(clean_method, path, body=body_bytes, headers=req_headers)
        resp = conn.getresponse()
        # Read bounded + extra byte to detect truncation; never follow redirects.
        raw_body = resp.read(MAX_HTTP_RESPONSE_BYTES * 2)
        status = resp.status
        resp_headers = {k: v for k, v in resp.getheaders()}
    except BrokerError:
        raise
    except Exception:
        raise BrokerError("Upstream HTTPS request failed") from None
    finally:
        conn.close()

    # H6: Redact BEFORE truncating headers and body.
    redacted_count = 0
    clean_headers: dict[str, str] = {}
    for k, v in resp_headers.items():
        if k.lower() in {"set-cookie", "www-authenticate", "proxy-authenticate"}:
            clean_headers[k] = "[REDACTED_HEADER]"
            continue
        rv, cnt = redact_secrets(v, [secret_value])
        redacted_count += cnt
        clean_headers[k] = rv

    decoded = raw_body.decode("utf-8", errors="replace")
    redacted_body, body_cnt = redact_secrets(decoded, [secret_value])
    redacted_count += body_cnt
    truncated = len(redacted_body.encode("utf-8")) > MAX_HTTP_RESPONSE_BYTES
    if truncated:
        redacted_body = redacted_body.encode("utf-8")[:MAX_HTTP_RESPONSE_BYTES].decode("utf-8", errors="ignore")

    return {
        "status": status,
        "headers": clean_headers,
        "body": redacted_body,
        "truncated": truncated,
        "redacted_count": redacted_count,
    }


# ── H3 & H4: Flag-locked SSH executor via `ssh-agent` ──


def build_locked_ssh_argv(
    *,
    alias: str,
    entry: dict[str, Any],
    remote_command: str,
    empty_config_path: Path,
    known_hosts_path: Path,
    ssh_exe: str | None = None,
) -> list[str]:
    """Construct locked OpenSSH argv with no caller flags or config overrides."""
    exe = ssh_exe or (str(_WIN_SSH_EXE) if os.name == "nt" and _WIN_SSH_EXE.is_file() else "/usr/bin/ssh")
    hostname = str(entry.get("hostname") or "").strip()
    user = str(entry.get("user") or "").strip()
    port = int(entry.get("port") or 22)
    if not hostname or not user or not (1 <= port <= 65535):
        raise BrokerError(f"SSH alias '{alias}' is misconfigured")
    if "\x00" in remote_command or "\r" in remote_command or "\n" in remote_command:
        raise BrokerError("remote_command cannot contain control characters")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", user) or hostname.startswith("-"):
        raise BrokerError(f"SSH alias '{alias}' contains invalid user/host")
    return [
        exe,
        "-T",
        "-F", str(empty_config_path),
        "-p", str(port),
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={known_hosts_path}",
        "-o", f"HostKeyAlias={alias}",
        "-o", "ControlMaster=no",
        "-o", "ControlPath=none",
        "-o", "UpdateHostKeys=no",
        "-o", "CheckHostIP=no",
        "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no",
        "-o", "PreferredAuthentications=publickey",
        "-o", "HostbasedAuthentication=no",
        "-o", "GSSAPIAuthentication=no",
        "-o", "ForwardAgent=no",
        "-o", "ForwardX11=no",
        "-o", "ClearAllForwardings=yes",
        "-o", "PermitLocalCommand=no",
        "-o", "ProxyCommand=none",
        "--",
        f"{user}@{hostname}",
        remote_command,
    ]


def validate_ssh_command_allowed(alias: str, entry: dict[str, Any], remote_command: str) -> None:
    """Default-deny arbitrary shell unless `allow_any_command` is explicitly true."""
    if not isinstance(remote_command, str) or not remote_command.strip():
        raise BrokerError("remote_command must be non-empty")
    if len(remote_command) > 1024:
        raise BrokerError("remote_command exceeds 1024 characters")
    if entry.get("allow_any_command") is True:
        return
    patterns = entry.get("allowed_commands") or []
    if not patterns:
        raise BrokerError(f"SSH alias '{alias}' has no allowed_commands and disallows arbitrary shell")
    for pattern in patterns:
        if re.fullmatch(str(pattern), remote_command):
            return
    raise BrokerError(f"Command is not permitted by SSH alias '{alias}' allowlist")


def execute_ssh_exec(
    *,
    data_dir: Path,
    alias: str,
    entry: dict[str, Any],
    remote_command: str,
    timeout_sec: int = 60,
    redact_values: list[str] | None = None,
) -> dict[str, Any]:
    validate_ssh_command_allowed(alias, entry, remote_command)
    empty_cfg = data_dir / "empty_ssh_config"
    if not empty_cfg.is_file():
        write_private_atomic(empty_cfg, b"", prefix=".sshcfg-")
    known_hosts = data_dir / "known_hosts"
    if not known_hosts.is_file():
        raise BrokerError("Broker known_hosts file is missing")
    argv = build_locked_ssh_argv(
        alias=alias,
        entry=entry,
        remote_command=remote_command,
        empty_config_path=empty_cfg,
        known_hosts_path=known_hosts,
    )
    timeout = max(1, min(int(timeout_sec or 60), MAX_SSH_TIMEOUT_SEC))
    # Minimal environment: inherit only Windows/system essentials + SSH_AUTH_SOCK if set.
    env = {
        k: v for k, v in os.environ.items()
        if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "SSH_AUTH_SOCK", "USERPROFILE", "USERNAME", "TMP", "TEMP"}
    }
    kwargs: dict[str, Any] = {
        "env": env,
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": timeout,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    # Bounded stream readers so a noisy command cannot OOM the broker (M10).
    def _read_bounded(stream, limit: int, holder: list[bytes]) -> None:
        buf = bytearray()
        truncated_flag = False
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                if len(buf) < limit:
                    remaining = limit - len(buf)
                    buf.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        truncated_flag = True
                else:
                    truncated_flag = True
        finally:
            holder.append(bytes(buf))
            holder.append(b"1" if truncated_flag else b"0")

    timed_out = False
    out_holder: list[bytes] = []
    err_holder: list[bytes] = []
    stream_limit = MAX_SSH_OUTPUT_BYTES * 2
    try:
        proc = subprocess.Popen(argv, **kwargs)
        t_out = threading.Thread(target=_read_bounded, args=(proc.stdout, stream_limit, out_holder), daemon=True)
        t_err = threading.Thread(target=_read_bounded, args=(proc.stderr, stream_limit, err_holder), daemon=True)
        t_out.start()
        t_err.start()
        try:
            exit_code: int | None = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait(timeout=5)
            exit_code = None
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        raw_out = out_holder[0] if out_holder else b""
        raw_err = err_holder[0] if err_holder else b""
        stream_truncated = (
            (len(out_holder) > 1 and out_holder[1] == b"1")
            or (len(err_holder) > 1 and err_holder[1] == b"1")
        )
    except FileNotFoundError:
        raise BrokerError("System OpenSSH client (ssh.exe) not found") from None

    scrub = list(redact_values or [])
    out_text, c1 = redact_secrets(raw_out.decode("utf-8", errors="replace"), scrub)
    err_text, c2 = redact_secrets(raw_err.decode("utf-8", errors="replace"), scrub)
    truncated = (
        stream_truncated
        or len(out_text.encode("utf-8")) > MAX_SSH_OUTPUT_BYTES
        or len(err_text.encode("utf-8")) > MAX_SSH_OUTPUT_BYTES
    )
    if truncated:
        out_text = out_text.encode("utf-8")[:MAX_SSH_OUTPUT_BYTES].decode("utf-8", errors="ignore")
        err_text = err_text.encode("utf-8")[:MAX_SSH_OUTPUT_BYTES].decode("utf-8", errors="ignore")
    return {
        "exit_code": exit_code,
        "stdout": out_text,
        "stderr": err_text,
        "truncated": truncated,
        "timed_out": timed_out,
        "redacted_count": c1 + c2,
    }


# ── TOTP helper (RFC 6238, replay-guarded) ──


def totp_code(seed: bytes, counter: int) -> str:
    msg = struct.pack(">Q", counter)
    digest = hmac.new(seed, msg, hashlib.sha1).digest()  # pqc-allow: RFC 6238 TOTP standard requires HMAC-SHA1
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def verify_totp(seed: bytes, code: str, last_counter: int, now: float | None = None) -> int | None:
    cleaned = re.sub(r"\s+", "", str(code or ""))
    if not re.fullmatch(r"\d{6}", cleaned):
        return None
    step = int((now if now is not None else time.time()) // 30)
    for delta in (-1, 0, 1):
        cand = step + delta
        if cand <= last_counter:
            continue
        if hmac.compare_digest(totp_code(seed, cand), cleaned):
            return cand
    return None


# ── Broker state (Vault + SSH hosts + Auth + Approvals SQLite) ──


def canonical_request_hash(kind: str, payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 binding every execution-relevant parameter."""
    if kind == "http":
        body = payload.get("body")
        body_hash = sha256_hex(body if isinstance(body, str) else "") if body is not None else ""
        canonical = {
            "kind": "http",
            "secret_name": str(payload.get("secret_name") or "").strip().upper(),
            "method": str(payload.get("method") or "GET").strip().upper(),
            "url": str(payload.get("url") or "").strip(),
            "auth_mode": str(payload.get("auth_mode") or "bearer").strip(),
            "headers": sorted((str(k), str(v)) for k, v in (payload.get("headers") or {}).items()),
            "body_sha256": body_hash,
        }
    elif kind == "ssh":
        canonical = {
            "kind": "ssh",
            "host_alias": str(payload.get("host_alias") or "").strip().lower(),
            "remote_command": str(payload.get("remote_command") or ""),
            "timeout_sec": max(1, min(int(payload.get("timeout_sec") or 60), MAX_SSH_TIMEOUT_SEC)),
        }
    else:
        raise BrokerError(f"Unsupported request kind: {kind}")
    return sha256_hex(canonical_json(canonical))


class BrokerState:
    """Owns vault, SSH alias registry, broker auth, and one-shot approval queue."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db_path = self.data_dir / "broker.sqlite3"
        self.instance_id = self._load_or_create_instance_id()
        self._init_db()

    def _load_or_create_instance_id(self) -> str:
        p = self.data_dir / "instance_id"
        if p.is_file():
            return p.read_text(encoding="utf-8").strip()
        iid = secrets.token_hex(8)
        write_private_atomic(p, iid.encode("ascii"), prefix=".iid-")
        return iid

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS owner (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    salt BLOB NOT NULL,
                    pw_hash BLOB NOT NULL,
                    totp_seed BLOB NOT NULL,
                    last_counter INTEGER NOT NULL DEFAULT -1
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    expires_at REAL NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS login_attempts (
                    ts REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS requests (
                    request_id TEXT PRIMARY KEY,
                    poll_token_hash TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    request_code TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT,
                    error_text TEXT,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    decided_at REAL
                );
            """)

    # ── Vault helpers ──

    def _load_vault_key(self, *, create: bool) -> bytes | None:
        p = self.data_dir / "vault.key"
        if p.is_file():
            raw = p.read_bytes().strip()
            if raw.startswith(_DPAPI_PREFIX):
                return dpapi_protect(base64.b64decode(raw[len(_DPAPI_PREFIX):], validate=True), decrypt=True)
            return base64.b64decode(raw, validate=True)
        if not create:
            return None
        key = os.urandom(32)
        blob = _DPAPI_PREFIX + base64.b64encode(dpapi_protect(key, decrypt=False)) if os.name == "nt" else base64.b64encode(key)
        write_private_atomic(p, blob, prefix=".vkey-")
        return key

    def _load_vault(self) -> dict[str, Any]:
        p = self.data_dir / "vault.json"
        if not p.is_file():
            return {"version": 1, "cipher": "AES-256-GCM", "secrets": {}}
        return json.loads(p.read_text(encoding="utf-8"))

    def _save_vault(self, data: dict[str, Any]) -> None:
        write_private_atomic(self.data_dir / "vault.json", (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8"), prefix=".vault-")

    def _secret_aad(self, name: str, scope: str, allowed_hosts: list[str], allowed_commands: list[str]) -> bytes:
        return canonical_json([name, scope, sorted(allowed_hosts), sorted(allowed_commands)]).encode("utf-8")

    def _list_secrets_internal(self) -> list[dict[str, Any]]:
        with self._lock:
            raw = self._load_vault()
            out = []
            for name, entry in sorted(raw.get("secrets", {}).items()):
                out.append({
                    "name": name,
                    "description": entry.get("description", ""),
                    "kind": entry.get("kind", "api_key"),
                    "scope": entry.get("scope", "wide"),
                    "allowed_hosts": list(entry.get("allowed_hosts") or []),
                    "allowed_commands": list(entry.get("allowed_commands") or []),
                })
            return out

    def list_secrets_metadata(self) -> list[dict[str, Any]]:
        """Public minimal discovery view (no internal host/command regexes)."""
        return [
            {k: item[k] for k in ("name", "description", "kind", "scope")}
            for item in self._list_secrets_internal()
        ]

    def upsert_secret(
        self,
        *,
        name: str,
        value: str | None,
        description: str = "",
        kind: str = "api_key",
        scope: str = "wide",
        allowed_hosts: list[str] | str | None = None,
        allowed_commands: list[str] | str | None = None,
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip().upper()
        if not SECRET_NAME_RE.fullmatch(clean_name):
            raise BrokerError("Secret name must match ^[A-Z][A-Z0-9_]{1,63}$")
        if isinstance(allowed_hosts, str):
            allowed_hosts = [h.strip() for h in allowed_hosts.split(",") if h.strip()]
        hosts = sorted({str(h).strip().lower().rstrip(".") for h in (allowed_hosts or []) if HOST_RE.fullmatch(str(h).strip().lower().rstrip("."))})
        if isinstance(allowed_commands, str):
            allowed_commands = [c.strip() for c in allowed_commands.split(",") if c.strip()]
        cmds = sorted({str(c).strip() for c in (allowed_commands or []) if str(c).strip()})
        clean_scope = str(scope or "wide").strip().lower()
        if clean_scope not in {"wide", "repos", "local_only"}:
            raise BrokerError("Scope must be wide, repos, or local_only")
        with self._lock:
            raw = self._load_vault()
            existing = raw["secrets"].get(clean_name)
            key = self._load_vault_key(create=True)
            assert key is not None
            if value:
                if len(value) < 8:
                    raise BrokerError("Secret value must be at least 8 characters (prevents redaction bypass)")
                plain = value
            elif existing:
                plain = self._decrypt_entry(key, clean_name, existing)
            else:
                raise BrokerError("Secret value is required")
            nonce = os.urandom(12)
            aad = self._secret_aad(clean_name, clean_scope, hosts, cmds)
            ct = AESGCM(key).encrypt(nonce, plain.encode("utf-8"), aad)
            raw["secrets"][clean_name] = {
                "description": " ".join(str(description or "").split())[:240],
                "kind": str(kind or "api_key"),
                "scope": clean_scope,
                "allowed_hosts": hosts,
                "allowed_commands": cmds,
                "nonce": base64.b64encode(nonce).decode("ascii"),
                "ciphertext": base64.b64encode(ct).decode("ascii"),
                "updated_at": time.time(),
            }
            self._save_vault(raw)
            return {"name": clean_name, "scope": clean_scope, "allowed_hosts": hosts, "allowed_commands": cmds}

    def _decrypt_entry(self, key: bytes, name: str, entry: dict[str, Any]) -> str:
        aad = self._secret_aad(
            name,
            entry.get("scope", "wide"),
            list(entry.get("allowed_hosts") or []),
            list(entry.get("allowed_commands") or []),
        )
        nonce = base64.b64decode(entry["nonce"], validate=True)
        ct = base64.b64decode(entry["ciphertext"], validate=True)
        try:
            return AESGCM(key).decrypt(nonce, ct, aad).decode("utf-8")
        except Exception as exc:
            raise BrokerError(f"Secret '{name}' failed integrity verification") from exc

    def delete_secret(self, name: str) -> bool:
        clean = str(name or "").strip().upper()
        with self._lock:
            raw = self._load_vault()
            if clean not in raw["secrets"]:
                return False
            del raw["secrets"][clean]
            self._save_vault(raw)
            return True

    def _all_secret_values(self) -> list[str]:
        with self._lock:
            raw = self._load_vault()
            key = self._load_vault_key(create=False)
            if not key:
                return []
            values = []
            for name, entry in raw.get("secrets", {}).items():
                try:
                    values.append(self._decrypt_entry(key, name, entry))
                except Exception:
                    continue
            return values

    # ── SSH aliases ──

    def _load_ssh_hosts(self) -> dict[str, Any]:
        p = self.data_dir / "ssh_hosts.json"
        if not p.is_file():
            return {}
        return json.loads(p.read_text(encoding="utf-8"))

    def list_ssh_aliases(self) -> list[dict[str, Any]]:
        """Public minimal SSH alias list (no hostnames, users, or command regexes)."""
        with self._lock:
            hosts = self._load_ssh_hosts()
            return [
                {"alias": alias, "description": entry.get("description", "")}
                for alias, entry in sorted(hosts.items())
            ]

    def list_ssh_aliases_full(self) -> list[dict[str, Any]]:
        with self._lock:
            hosts = self._load_ssh_hosts()
            return [
                {
                    "alias": alias,
                    "description": entry.get("description", ""),
                    "allow_any_command": bool(entry.get("allow_any_command")),
                    "allowed_commands": list(entry.get("allowed_commands") or []),
                }
                for alias, entry in sorted(hosts.items())
            ]

    def upsert_ssh_alias(
        self,
        *,
        alias: str,
        hostname: str,
        user: str,
        port: int = 22,
        description: str = "",
        allowed_commands: list[str] | None = None,
        allow_any_command: bool = False,
    ) -> dict[str, Any]:
        clean = str(alias or "").strip().lower()
        if not ALIAS_RE.fullmatch(clean):
            raise BrokerError("Invalid SSH alias")
        if not hostname or hostname.startswith("-"):
            raise BrokerError("Invalid hostname")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", str(user or "")):
            raise BrokerError("Invalid SSH user")
        pnum = int(port or 22)
        if not (1 <= pnum <= 65535):
            raise BrokerError("Invalid SSH port")
        with self._lock:
            hosts = self._load_ssh_hosts()
            hosts[clean] = {
                "hostname": str(hostname).strip(),
                "user": str(user).strip(),
                "port": pnum,
                "description": str(description or "")[:240],
                "allowed_commands": [str(x) for x in (allowed_commands or []) if str(x).strip()],
                "allow_any_command": bool(allow_any_command),
            }
            write_private_atomic(
                self.data_dir / "ssh_hosts.json",
                (json.dumps(hosts, indent=2, sort_keys=True) + "\n").encode("utf-8"),
                prefix=".ssh-",
            )
            return {"alias": clean, **hosts[clean]}

    # ── C3: Broker-owned auth (scrypt + DPAPI TOTP) ──

    def is_configured(self) -> bool:
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM owner WHERE id=1").fetchone() is not None

    def _hash_password(self, password: str, salt: bytes) -> bytes:
        return hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=2**17,
            r=8,
            p=1,
            maxmem=256 * 1024 * 1024,
            dklen=32,
        )

    def ensure_setup_token(self) -> str:
        """Create a one-time bootstrap token inside the ACL-locked data dir (C3)."""
        p = self.data_dir / "setup.token"
        if self.is_configured():
            if p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass
            return ""
        if p.is_file():
            tok = p.read_text(encoding="utf-8").strip()
            if len(tok) >= 32:
                return tok
        tok = secrets.token_urlsafe(32)
        write_private_atomic(p, tok.encode("ascii"), prefix=".setup-")
        return tok

    def setup_owner(self, password: str, *, setup_token: str | None = None) -> str:
        if len(password or "") < 12:
            raise BrokerError("Password must be at least 12 characters")
        if self.is_configured():
            raise BrokerError("Broker owner is already configured")
        tok_path = self.data_dir / "setup.token"
        if tok_path.is_file():
            expected = tok_path.read_text(encoding="utf-8").strip()
            if not setup_token or not hmac.compare_digest(str(setup_token).strip(), expected):
                raise BrokerError("Invalid setup token (read it from C:\\ProgramData\\ExoSecretBroker\\setup.token)")
        salt = os.urandom(16)
        pw_hash = self._hash_password(password, salt)
        seed = os.urandom(20)
        sealed_seed = dpapi_protect(seed, decrypt=False)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO owner (id, salt, pw_hash, totp_seed, last_counter) VALUES (1, ?, ?, ?, -1)",
                (salt, pw_hash, sealed_seed),
            )
            conn.commit()
        if tok_path.is_file():
            try:
                tok_path.unlink()
            except OSError:
                pass
        return base64.b32encode(seed).decode("ascii").rstrip("=")

    def _allow_login_attempt(self) -> bool:
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM login_attempts WHERE ts < ?", (now - LOGIN_WINDOW_SECONDS,))
            count = conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0]
            if count >= MAX_LOGIN_ATTEMPTS:
                conn.rollback()
                return False
            conn.execute("INSERT INTO login_attempts (ts) VALUES (?)", (now,))
            conn.commit()
            return True

    def login(self, password: str, totp: str) -> str | None:
        if not self._allow_login_attempt():
            return None
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT salt, pw_hash, totp_seed, last_counter FROM owner WHERE id=1").fetchone()
            if not row:
                conn.rollback()
                return None
            if not hmac.compare_digest(self._hash_password(password or "", row["salt"]), row["pw_hash"]):
                conn.rollback()
                return None
            seed = dpapi_protect(row["totp_seed"], decrypt=True)
            counter = verify_totp(seed, totp, row["last_counter"])
            if counter is None:
                conn.rollback()
                return None
            conn.execute("UPDATE owner SET last_counter=? WHERE id=1", (counter,))
            token = secrets.token_urlsafe(32)
            now = time.time()
            conn.execute(
                "INSERT INTO sessions (token_hash, expires_at, created_at) VALUES (?, ?, ?)",
                (sha256_hex(token), now + SESSION_TTL_SECONDS, now),
            )
            conn.commit()
            return token

    def validate_session(self, token: str | None) -> bool:
        if not token:
            return False
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT expires_at FROM sessions WHERE token_hash=?",
                (sha256_hex(token),),
            ).fetchone()
            if not row or row["expires_at"] <= now:
                return False
            return True

    def logout(self, token: str | None) -> None:
        if not token:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (sha256_hex(token),))
            conn.commit()

    # ── C4 & C5: Request queue (pending -> approved(hash) -> executing -> done) ──

    def submit_request(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        if kind == "http":
            clean_name = str(payload.get("secret_name") or "").strip().upper()
            with self._lock:
                vault = self._load_vault()
                entry = vault.get("secrets", {}).get(clean_name)
                if not entry:
                    raise BrokerError(f"Secret '{clean_name}' not found")
                # H4: enforce scope at submission time too.
                scope = str(entry.get("scope") or "wide").lower()
                is_local = bool(payload.get("is_local", False))
                if scope == "local_only" and not is_local:
                    raise BrokerError(f"Secret '{clean_name}' is scoped to local_only models")
                validate_http_url(str(payload.get("url") or ""), list(entry.get("allowed_hosts") or []))
            _parse_auth_mode(str(payload.get("auth_mode") or "bearer"))
            clean_payload = {
                "secret_name": clean_name,
                "method": str(payload.get("method") or "GET").strip().upper(),
                "url": str(payload.get("url") or "").strip(),
                "auth_mode": str(payload.get("auth_mode") or "bearer").strip(),
                "headers": payload.get("headers") or {},
                "body": payload.get("body"),
                "is_local": bool(payload.get("is_local", False)),
                "timeout_sec": max(1, min(int(payload.get("timeout_sec") or MAX_HTTP_TIMEOUT_SEC), MAX_HTTP_TIMEOUT_SEC)),
            }
        elif kind == "ssh":
            alias = str(payload.get("host_alias") or "").strip().lower()
            remote_cmd = str(payload.get("remote_command") or "")
            with self._lock:
                hosts = self._load_ssh_hosts()
                entry = hosts.get(alias)
                if not entry:
                    raise BrokerError(f"SSH alias '{alias}' not found")
                validate_ssh_command_allowed(alias, entry, remote_cmd)
            clean_payload = {
                "host_alias": alias,
                "remote_command": remote_cmd,
                "timeout_sec": max(1, min(int(payload.get("timeout_sec") or 60), MAX_SSH_TIMEOUT_SEC)),
            }
        else:
            raise BrokerError(f"Unsupported request kind: {kind}")

        req_hash = canonical_request_hash(kind, clean_payload)
        req_code = req_hash[:8].upper()
        req_id = secrets.token_urlsafe(18)
        poll_token = secrets.token_urlsafe(32)
        now = time.time()
        expires = now + REQUEST_TTL_SECONDS

        with self._connect() as conn:
            conn.execute("UPDATE requests SET status='expired' WHERE status='pending' AND expires_at < ?", (now,))
            pending_count = conn.execute("SELECT COUNT(*) FROM requests WHERE status='pending'").fetchone()[0]
            if pending_count >= MAX_PENDING_REQUESTS:
                raise BrokerError("Too many pending secret requests; approve or deny existing ones first")
            conn.execute(
                """INSERT INTO requests
                   (request_id, poll_token_hash, kind, payload_json, request_hash, request_code,
                    status, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                (req_id, sha256_hex(poll_token), kind, canonical_json(clean_payload), req_hash, req_code, now, expires),
            )
            conn.commit()
        return {
            "request_id": req_id,
            "poll_token": poll_token,
            "request_code": req_code,
            "request_hash": req_hash,
            "status": "pending",
            "expires_at": expires,
        }

    def poll_request(self, request_id: str, poll_token: str) -> dict[str, Any]:
        if not poll_token:
            raise BrokerError("poll_token required")
        now = time.time()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if not row:
                raise BrokerError("Request not found")
            if not hmac.compare_digest(row["poll_token_hash"], sha256_hex(poll_token)):
                raise BrokerError("Invalid poll_token")
            status = row["status"]
            if status == "pending" and row["expires_at"] < now:
                conn.execute("UPDATE requests SET status='expired' WHERE request_id=?", (request_id,))
                conn.commit()
                status = "expired"
            out: dict[str, Any] = {
                "request_id": row["request_id"],
                "request_code": row["request_code"],
                "status": status,
                "expires_at": row["expires_at"],
            }
            if row["result_json"]:
                out["result"] = json.loads(row["result_json"])
            if row["error_text"]:
                out["error"] = row["error_text"]
            return out

    def list_pending_for_human(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._connect() as conn:
            conn.execute("UPDATE requests SET status='expired' WHERE status='pending' AND expires_at < ?", (now,))
            conn.commit()
            rows = conn.execute(
                "SELECT request_id, kind, payload_json, request_hash, request_code, status, created_at, expires_at "
                "FROM requests WHERE status='pending' ORDER BY created_at DESC LIMIT 50"
            ).fetchall()
            out = []
            for r in rows:
                payload = json.loads(r["payload_json"])
                # Never display raw request body in overview (show byte length/hash only).
                if r["kind"] == "http" and payload.get("body") is not None:
                    payload = {**payload, "body": f"<{len(str(payload['body']))} chars, sha256={sha256_hex(str(payload['body']))[:12]}>"}
                out.append({
                    "request_id": r["request_id"],
                    "kind": r["kind"],
                    "payload": payload,
                    "request_hash": r["request_hash"],
                    "request_code": r["request_code"],
                    "status": r["status"],
                    "created_at": r["created_at"],
                    "expires_at": r["expires_at"],
                })
            return out

    def decide_and_execute(self, request_id: str, *, approve: bool, expected_hash: str) -> dict[str, Any]:
        """One-shot atomic state transition bound to `expected_hash` (C4)."""
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if not row:
                conn.rollback()
                raise BrokerError("Request not found")
            if row["status"] != "pending":
                conn.rollback()
                raise BrokerError(f"Request is already {row['status']}")
            if row["expires_at"] < now:
                conn.execute("UPDATE requests SET status='expired' WHERE request_id=?", (request_id,))
                conn.commit()
                raise BrokerError("Request expired")
            payload = json.loads(row["payload_json"])
            recomputed = canonical_request_hash(row["kind"], payload)
            if not hmac.compare_digest(recomputed, row["request_hash"]) or not hmac.compare_digest(recomputed, expected_hash):
                conn.execute("UPDATE requests SET status='denied', error_text='Hash mismatch', decided_at=? WHERE request_id=?", (now, request_id))
                conn.commit()
                raise BrokerError("Canonical request hash mismatch — execution refused")
            if not approve:
                conn.execute("UPDATE requests SET status='denied', decided_at=? WHERE request_id=?", (now, request_id))
                conn.commit()
                return {"request_id": request_id, "status": "denied"}
            conn.execute("UPDATE requests SET status='executing', decided_at=? WHERE request_id=?", (now, request_id))
            conn.commit()

        # Execute OUTSIDE the DB transaction (one-shot guaranteed by status='executing').
        try:
            if row["kind"] == "http":
                with self._lock:
                    vault = self._load_vault()
                    entry = vault.get("secrets", {}).get(payload["secret_name"])
                    key = self._load_vault_key(create=False)
                    if not entry or not key:
                        raise BrokerError("Secret unavailable")
                    if str(entry.get("scope") or "wide").lower() == "local_only" and not bool(payload.get("is_local", False)):
                        raise BrokerError(f"Secret '{payload['secret_name']}' is scoped to local_only models")
                    secret_val = self._decrypt_entry(key, payload["secret_name"], entry)
                    allowed_hosts = list(entry.get("allowed_hosts") or [])
                result = execute_http_with_secret(
                    secret_value=secret_val,
                    allowed_hosts=allowed_hosts,
                    method=payload["method"],
                    url=payload["url"],
                    headers=payload.get("headers"),
                    body=payload.get("body"),
                    auth_mode=payload.get("auth_mode") or "bearer",
                    timeout_sec=payload.get("timeout_sec") or MAX_HTTP_TIMEOUT_SEC,
                )
            elif row["kind"] == "ssh":
                with self._lock:
                    hosts = self._load_ssh_hosts()
                    entry = hosts.get(payload["host_alias"])
                    if not entry:
                        raise BrokerError("SSH alias unavailable")
                result = execute_ssh_exec(
                    data_dir=self.data_dir,
                    alias=payload["host_alias"],
                    entry=entry,
                    remote_command=payload["remote_command"],
                    timeout_sec=payload.get("timeout_sec") or 60,
                    redact_values=self._all_secret_values(),
                )
            else:
                raise BrokerError("Unsupported request kind")
            with self._connect() as conn:
                conn.execute(
                    "UPDATE requests SET status='done', result_json=? WHERE request_id=?",
                    (canonical_json(result), request_id),
                )
                conn.commit()
            return {"request_id": request_id, "status": "done", "result": result}
        except BrokerError as exc:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE requests SET status='failed', error_text=? WHERE request_id=?",
                    (str(exc), request_id),
                )
                conn.commit()
            return {"request_id": request_id, "status": "failed", "error": str(exc)}
        except Exception:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE requests SET status='failed', error_text='Broker execution error' WHERE request_id=?",
                    (request_id,),
                )
                conn.commit()
            return {"request_id": request_id, "status": "failed", "error": "Broker execution error"}
