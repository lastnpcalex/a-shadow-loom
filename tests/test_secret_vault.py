"""Tests for Admin-managed shared secrets vault, scopes, allowlists, DPAPI key wrap, and blind exec."""

import base64
import json
import os
import sys
import urllib.parse

import pytest

from exo.core import secret_vault
from exo.core.secret_vault import SecretVaultError


@pytest.fixture
def isolated_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("EXO_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state" / "secrets"


def test_default_scope_is_wide_and_dpapi_wraps_key(isolated_vault):
    meta = secret_vault.upsert_secret(
        name="demo_token",
        value="s3cr3t-value-xyz-987654",
        description="Demo API token",
        kind="api_key",
    )
    assert meta["name"] == "DEMO_TOKEN"
    assert meta["scope"] == "wide"
    assert "value" not in meta
    raw_file = (isolated_vault / "vault.json").read_text(encoding="utf-8")
    assert "s3cr3t-value-xyz-987654" not in raw_file
    assert "AES-256-GCM" in raw_file
    if os.name == "nt":
        assert (isolated_vault / "vault.key").read_bytes().startswith(b"dpapi:")

    revealed = secret_vault.reveal_secret("DEMO_TOKEN")
    assert revealed["value"] == "s3cr3t-value-xyz-987654"


def test_scope_and_allowlist_aad_tamper_fails_decryption(isolated_vault):
    secret_vault.upsert_secret(
        name="SCOPED_KEY",
        value="super-secret-value-1234",
        scope="local_only",
        allowed_commands=["gh"],
    )
    vault_path = isolated_vault / "vault.json"
    data = json.loads(vault_path.read_text(encoding="utf-8"))
    data["secrets"]["SCOPED_KEY"]["allowed_commands"] = []
    vault_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SecretVaultError, match="integrity verification"):
        secret_vault.reveal_secret("SCOPED_KEY")


def test_three_core_scopes_wide_repos_and_local_only(isolated_vault, tmp_path):
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()

    secret_vault.upsert_secret(name="WIDE_TOK", value="w-123456", scope="wide")
    secret_vault.upsert_secret(name="LOCAL_TOK", value="l-123456", scope="local_only")
    secret_vault.upsert_secret(name="REPO_TOK", value="r-123456", scope="repos", allowed_repos=[str(repo_a)])

    cloud_b = {s["name"] for s in secret_vault.list_for_agent(conversation_id=1, is_local=False, workspace_dir=str(repo_b))}
    assert cloud_b == {"WIDE_TOK"}

    local_b = {s["name"] for s in secret_vault.list_for_agent(conversation_id=1, is_local=True, workspace_dir=str(repo_b))}
    assert local_b == {"WIDE_TOK", "LOCAL_TOK"}

    cloud_a = {s["name"] for s in secret_vault.list_for_agent(conversation_id=1, is_local=False, workspace_dir=str(repo_a))}
    assert cloud_a == {"WIDE_TOK", "REPO_TOK"}


def test_command_allowlist_and_host_normalization(isolated_vault):
    meta = secret_vault.upsert_secret(
        name="GH_TOK",
        value="ghp_test_value_12345",
        scope="wide",
        allowed_commands=["gh", "git"],
        allowed_hosts="API.GITHUB.COM, github.com",
    )
    assert meta["allowed_commands"] == ["gh", "git"]
    assert meta["allowed_hosts"] == ["api.github.com", "github.com"]

    with pytest.raises(SecretVaultError, match="not allowed with command"):
        secret_vault.exec_with_secrets(
            conversation_id=1,
            is_local=False,
            argv=[sys.executable, "-c", "print('nope')"],
            secret_map={"GITHUB_TOKEN": "GH_TOK"},
        )

    assert secret_vault._command_matches_allowlist(r"C:\Program Files\GitHub CLI\gh.exe", ["gh"])
    assert not secret_vault._command_matches_allowlist(r"C:\Windows\System32\cmd.exe", ["gh"])


def test_blind_exec_injects_and_redacts_variants(isolated_vault):
    val = "TopSecretToken+99/ab"
    secret_vault.upsert_secret(name="BLIND_KEY", value=val, scope="wide")
    script = (
        "import base64, os, urllib.parse; "
        "v=os.environ['MY_TOK']; "
        "print('raw=' + v); "
        "print('b64=' + base64.b64encode(v.encode()).decode()); "
        "print('url=' + urllib.parse.quote(v, safe='')); "
        "print('ok=' + str(len(v)))"
    )
    res = secret_vault.exec_with_secrets(
        conversation_id=1,
        is_local=False,
        argv=[sys.executable, "-c", script],
        secret_map={"MY_TOK": "BLIND_KEY"},
        timeout_sec=15,
    )
    assert res["exit_code"] == 0
    assert res["redacted_count"] >= 3
    assert val not in res["stdout"]
    assert base64.b64encode(val.encode()).decode() not in res["stdout"]
    assert urllib.parse.quote(val, safe="") not in res["stdout"]
    assert f"ok={len(val)}" in res["stdout"]


def test_blind_exec_refuses_unauthorized_scope_and_reserved_env(isolated_vault):
    secret_vault.upsert_secret(name="LOCAL_ONLY_KEY", value="secret-local-9999", scope="local_only")
    with pytest.raises(SecretVaultError, match="not authorized"):
        secret_vault.exec_with_secrets(
            conversation_id=1,
            is_local=False,
            argv=[sys.executable, "-c", "print('hi')"],
            secret_map={"TOK": "LOCAL_ONLY_KEY"},
        )
    with pytest.raises(SecretVaultError, match="cannot be overridden"):
        secret_vault.exec_with_secrets(
            conversation_id=1,
            is_local=True,
            argv=[sys.executable, "-c", "print('hi')"],
            secret_map={"PATH": "LOCAL_ONLY_KEY"},
        )
