"""Security regression tests for the isolated `exo-secrets` broker."""

import base64
import ipaddress
import json
import urllib.parse
from pathlib import Path

import pytest

from exo.secrets_broker import core


def test_manifest_verification_detects_tampering(tmp_path):
    f = tmp_path / "svc.py"
    f.write_text("print('ok')\n", encoding="utf-8")
    h = core.sha256_hex(f.read_bytes())
    (tmp_path / "manifest.sha256").write_text(f"{h}  svc.py\n", encoding="utf-8")
    core.verify_manifest(tmp_path)

    f.write_text("print('pwned')\n", encoding="utf-8")
    with pytest.raises(core.BrokerError, match="hash mismatch"):
        core.verify_manifest(tmp_path)


def test_ssrf_url_and_ip_blocking():
    allowed = ["api.github.com"]
    assert core.validate_http_url("https://api.github.com/user", allowed) == ("api.github.com", 443, "/user")

    bad_urls = [
        "http://api.github.com/user",            # non-HTTPS
        "https://user:pass@api.github.com/user", # userinfo
        "https://api.github.com:8443/user",      # non-443 port
        "https://127.0.0.1/admin",               # IP literal
        "https://evil.example.com/hook",         # not in allowed_hosts
        "https://metadata.google.internal/",     # metadata host
    ]
    for url in bad_urls:
        with pytest.raises(core.BrokerError):
            core.validate_http_url(url, allowed)

    blocked_ips = [
        "127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.9",
        "169.254.169.254", "100.64.0.1", "0.0.0.0",
        "::1", "::ffff:127.0.0.1", "fc00::1", "fe80::1", "64:ff9b::127.0.0.1",
    ]
    for ip_str in blocked_ips:
        assert core.is_blocked_ip(ipaddress.ip_address(ip_str)), f"Should block {ip_str}"
    assert not core.is_blocked_ip(ipaddress.ip_address("140.82.121.6"))


def test_redact_handles_raw_b64_single_and_double_url_and_json():
    secret = "tok+ab/cd=1234"
    b64 = base64.b64encode(secret.encode()).decode()
    url1 = urllib.parse.quote(secret, safe="")
    url2 = urllib.parse.quote(url1, safe="")
    text = f"raw={secret} b64={b64} u1={url1} u2={url2}"
    scrubbed, count = core.redact_secrets(text, [secret])
    assert count >= 4
    for leak in (secret, b64, url1, url2):
        assert leak not in scrubbed


def test_ssh_argv_hardened_and_default_deny_commands(tmp_path):
    empty_cfg = tmp_path / "empty_ssh_config"
    empty_cfg.write_text("", encoding="utf-8")
    known = tmp_path / "known_hosts"
    known.write_text("", encoding="utf-8")
    entry = {
        "hostname": "gpu.example.net",
        "user": "alex",
        "port": 2222,
        "allowed_commands": [r"nvidia-smi", r"ls [A-Za-z0-9_./-]+"],
    }

    with pytest.raises(core.BrokerError, match="not permitted"):
        core.validate_ssh_command_allowed("gpu", entry, "cat ~/.ssh/id_ed25519")
    core.validate_ssh_command_allowed("gpu", entry, "nvidia-smi")

    # Default deny when allowed_commands is empty and allow_any_command is false.
    with pytest.raises(core.BrokerError, match="disallows arbitrary shell"):
        core.validate_ssh_command_allowed("gpu", {"hostname": "gpu.example.net", "user": "alex"}, "id")

    argv = core.build_locked_ssh_argv(
        alias="gpu",
        entry=entry,
        remote_command="nvidia-smi",
        empty_config_path=empty_cfg,
        known_hosts_path=known,
        ssh_exe=r"C:\Windows\System32\OpenSSH\ssh.exe",
    )
    assert argv[0] == r"C:\Windows\System32\OpenSSH\ssh.exe"
    assert "-F" in argv and str(empty_cfg) in argv
    assert "ProxyCommand=none" in argv
    assert "StrictHostKeyChecking=yes" in argv
    assert "ForwardAgent=no" in argv
    assert "PermitLocalCommand=no" in argv
    assert "HostKeyAlias=gpu" in argv
    assert "--" in argv
    assert argv[-2:] == ["alex@gpu.example.net", "nvidia-smi"]


def test_poll_token_and_hash_bound_one_shot_approval(tmp_path, monkeypatch):
    state = core.BrokerState(tmp_path / "broker")
    state.upsert_secret(
        name="GH_TOK",
        value="ghp_secret_value_123456",
        allowed_hosts=["api.github.com"],
    )
    submitted = state.submit_request("http", {
        "secret_name": "GH_TOK",
        "method": "GET",
        "url": "https://api.github.com/user",
    })
    assert submitted["status"] == "pending"

    # C5: missing or wrong poll_token must fail.
    with pytest.raises(core.BrokerError, match="poll_token"):
        state.poll_request(submitted["request_id"], "")
    with pytest.raises(core.BrokerError, match="poll_token"):
        state.poll_request(submitted["request_id"], "wrong-token")
    assert state.poll_request(submitted["request_id"], submitted["poll_token"])["status"] == "pending"

    # C4: wrong expected_hash must refuse & deny.
    with pytest.raises(core.BrokerError, match="mismatch"):
        state.decide_and_execute(submitted["request_id"], approve=True, expected_hash="0" * 64)
    assert state.poll_request(submitted["request_id"], submitted["poll_token"])["status"] == "denied"

    # C4: valid one-shot approval executes once and refuses replay.
    sub2 = state.submit_request("http", {
        "secret_name": "GH_TOK",
        "method": "GET",
        "url": "https://api.github.com/user",
    })
    monkeypatch.setattr(
        core,
        "execute_http_with_secret",
        lambda **kw: {"status": 200, "headers": {}, "body": "ok", "truncated": False, "redacted_count": 0},
    )
    done = state.decide_and_execute(sub2["request_id"], approve=True, expected_hash=sub2["request_hash"])
    assert done["status"] == "done"
    with pytest.raises(core.BrokerError, match="already done"):
        state.decide_and_execute(sub2["request_id"], approve=True, expected_hash=sub2["request_hash"])
    polled = state.poll_request(sub2["request_id"], sub2["poll_token"])
    assert polled["status"] == "done"
    assert polled["result"]["status"] == 200


def test_broker_auth_totp_replay_guard(tmp_path):
    state = core.BrokerState(tmp_path / "broker")
    tok_req = state.ensure_setup_token()
    assert len(tok_req) >= 32
    with pytest.raises(core.BrokerError, match="setup token"):
        state.setup_owner("correct-horse-battery-staple!", setup_token="wrong")
    seed_b32 = state.setup_owner("correct-horse-battery-staple!", setup_token=tok_req)
    assert not (tmp_path / "broker" / "setup.token").exists()
    padded = seed_b32 + "=" * ((8 - len(seed_b32) % 8) % 8)
    seed = base64.b32decode(padded)
    import time
    code = core.totp_code(seed, int(time.time() // 30))
    tok = state.login("correct-horse-battery-staple!", code)
    assert tok and state.validate_session(tok)
    # Replay of same TOTP code must fail.
    assert state.login("correct-horse-battery-staple!", code) is None


def test_manifest_handles_utf8_bom(tmp_path):
    f = tmp_path / "svc.py"
    f.write_text("print('ok')\n", encoding="utf-8")
    h = core.sha256_hex(f.read_bytes())
    (tmp_path / "manifest.sha256").write_bytes(b"\xef\xbb\xbf" + f"{h}  svc.py\n".encode("utf-8"))
    core.verify_manifest(tmp_path)


def test_scope_and_min_secret_length_enforced(tmp_path):
    state = core.BrokerState(tmp_path / "broker")
    with pytest.raises(core.BrokerError, match="at least 8"):
        state.upsert_secret(name="TOO_SHORT", value="abc", allowed_hosts=["api.github.com"])
    state.upsert_secret(
        name="LOCAL_API",
        value="local_secret_123456",
        scope="local_only",
        allowed_hosts=["api.github.com"],
    )
    with pytest.raises(core.BrokerError, match="local_only"):
        state.submit_request("http", {
            "secret_name": "LOCAL_API",
            "method": "GET",
            "url": "https://api.github.com/user",
            "is_local": False,
        })
    ok = state.submit_request("http", {
        "secret_name": "LOCAL_API",
        "method": "GET",
        "url": "https://api.github.com/user",
        "is_local": True,
    })
    assert ok["status"] == "pending"
