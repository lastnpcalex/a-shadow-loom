"""Backrest component helpers: verified install, config ownership, launch, status."""
import bz2
import hashlib
import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from exo.backup import backrest


def _zip(name: str, payload: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, payload)
    return buffer.getvalue()


def _tar(name: str, payload: bytes) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo(name)
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("system,machine,key", [
    ("Windows", "AMD64", "windows-x86_64"), ("Windows", "ARM64", "windows-arm64"),
    ("Linux", "x86_64", "linux-x86_64"), ("Linux", "aarch64", "linux-arm64"),
    ("Darwin", "arm64", "darwin-arm64"),
])
def test_platform_key(system, machine, key):
    assert backrest.platform_key(system, machine) == key


def test_unsupported_platform_is_refused():
    with pytest.raises(backrest.BackrestError):
        backrest.platform_key("Linux", "riscv64")


def test_every_platform_pins_both_binaries():
    assert set(backrest._BACKREST_ASSETS) == set(backrest._RESTIC_ASSETS)
    for asset, digest in [*backrest._BACKREST_ASSETS.values(), *backrest._RESTIC_ASSETS.values()]:
        assert len(digest) == 64 and int(digest, 16) >= 0, asset


def test_install_writes_verified_windows_binaries(tmp_path, monkeypatch):
    backrest_zip = _zip("backrest.exe", b"backrest-binary")
    restic_zip = _zip("restic_0.19.1_windows_amd64.exe", b"restic-binary")
    monkeypatch.setitem(backrest._BACKREST_ASSETS, "windows-x86_64", ("b.zip", _sha(backrest_zip)))
    monkeypatch.setitem(backrest._RESTIC_ASSETS, "windows-x86_64", ("r.zip", _sha(restic_zip)))
    fetched = []

    def fetch(url):
        fetched.append(url)
        return backrest_zip if url.endswith("b.zip") else restic_zip

    inst = backrest.installation(tmp_path, "windows-x86_64")
    backrest.install(inst, fetch=fetch, key="windows-x86_64")
    assert inst.backrest.read_bytes() == b"backrest-binary"
    assert inst.restic.read_bytes() == b"restic-binary"
    assert inst.backrest.name == "backrest.exe"
    assert any("/v1.14.1/" in url for url in fetched) and any("/v0.19.1/" in url for url in fetched)
    assert backrest.is_installed(inst)


def test_install_unix_tar_and_bz2(tmp_path, monkeypatch):
    archive = _tar("backrest", b"unix-backrest")
    restic = bz2.compress(b"unix-restic")
    monkeypatch.setitem(backrest._BACKREST_ASSETS, "linux-x86_64", ("b.tar.gz", _sha(archive)))
    monkeypatch.setitem(backrest._RESTIC_ASSETS, "linux-x86_64", ("r.bz2", _sha(restic)))
    inst = backrest.installation(tmp_path, "linux-x86_64")
    backrest.install(inst, fetch=lambda url: archive if url.endswith("b.tar.gz") else restic,
                     key="linux-x86_64")
    assert inst.backrest.read_bytes() == b"unix-backrest"
    assert inst.restic.read_bytes() == b"unix-restic"


def test_checksum_mismatch_writes_nothing(tmp_path):
    inst = backrest.installation(tmp_path, "windows-x86_64")
    with pytest.raises(backrest.BackrestError, match="checksum mismatch"):
        backrest.install(inst, fetch=lambda url: b"tampered", key="windows-x86_64")
    assert not inst.backrest.exists() and not inst.restic.exists()
    assert not backrest.is_installed(inst)


def test_new_config_has_one_unscheduled_plan_per_workspace(tmp_path):
    a, b = tmp_path / "alpha", tmp_path / "beta"
    config = backrest.build_config(instance="loom", repository=tmp_path / "repo",
                                   password="secret", workspaces=[a, b], login_hash="aGFzaA==")
    assert config["auth"] == {"disabled": False,
                              "users": [{"name": "loom", "passwordBcrypt": "aGFzaA=="}]}
    repo, = config["repos"]
    assert repo == {"id": "loom", "uri": str(tmp_path / "repo"), "password": "secret",
                    "autoInitialize": True}
    assert config["version"] == backrest.CONFIG_VERSION and config["modno"] == 0
    assert [p["paths"] for p in config["plans"]] == [[str(a.resolve())], [str(b.resolve())]]
    for plan in config["plans"]:
        assert plan["schedule"] == {"disabled": True}
        assert plan["repo"] == "loom"
        assert "scratch" in plan["excludes"] and ".tmp*" in plan["excludes"]


def test_rewrite_preserves_generated_and_owner_fields(tmp_path):
    a, b = tmp_path / "alpha", tmp_path / "beta"
    first = backrest.build_config(instance="loom", repository=tmp_path / "repo",
                                  password="secret", workspaces=[a, b], login_hash="b2xk")
    # What Backrest writes after starting, plus the owner's own dashboard edits.
    first["modno"] = 7
    first["sync"] = {"identity": {"keyid": "generated"}}
    first["auth"]["users"].append({"name": "me", "passwordBcrypt": "aGFzaA=="})
    first["auth"]["disabled"] = True  # an owner switching auth off is overridden
    first["repos"][0].pop("autoInitialize")
    first["repos"][0]["guid"] = "g" * 64
    first["repos"].append({"id": "offsite", "uri": "s3:x"})
    first["plans"][0]["hooks"] = [{"conditions": ["CONDITION_SNAPSHOT_ERROR"]}]
    first["plans"].append({"id": "mine", "repo": "offsite", "paths": ["D:/photos"]})

    second = backrest.build_config(instance="other", repository=tmp_path / "repo",
                                   password="secret", workspaces=[a], login_hash="bmV3",
                                   existing=first)
    assert second["modno"] == 7 and second["sync"] == first["sync"]
    assert second["instance"] == "loom"
    assert second["auth"] == {"disabled": False, "users": [
        {"name": "loom", "passwordBcrypt": "bmV3"}, {"name": "me", "passwordBcrypt": "aGFzaA=="}]}
    loom_repo = next(r for r in second["repos"] if r["id"] == "loom")
    assert loom_repo["guid"] == "g" * 64 and "autoInitialize" not in loom_repo
    assert any(r["id"] == "offsite" for r in second["repos"])
    ids = [p["id"] for p in second["plans"]]
    assert ids == [backrest.plan_id(a), "mine"], "removed workspace's plan dropped; owner plan kept"
    assert second["plans"][0]["hooks"] == first["plans"][0]["hooks"]
    assert first["plans"][1]["id"] == backrest.plan_id(b), "input config is not mutated"


def test_plan_ids_are_stable_and_distinct(tmp_path):
    one, two = tmp_path / "x" / "proj", tmp_path / "y" / "proj"
    assert backrest.plan_id(one) == backrest.plan_id(one)
    assert backrest.plan_id(one) != backrest.plan_id(two)
    assert backrest.plan_id(one).startswith("proj-")


def test_command_binds_loopback_and_disables_windows_tray(tmp_path):
    inst = backrest.installation(tmp_path, "windows-x86_64")
    argv = backrest.command(inst, port=9911, key="windows-x86_64")
    assert argv[argv.index("--bind-address") + 1] == "127.0.0.1:9911"
    assert argv[argv.index("--restic-cmd") + 1] == str(inst.restic)
    assert "--windows-tray=false" in argv
    assert "--windows-tray=false" not in backrest.command(
        backrest.installation(tmp_path, "linux-x86_64"), key="linux-x86_64")
    tailnet = backrest.command(inst, port=9911, host="100.64.0.10", key="windows-x86_64")
    assert tailnet[tailnet.index("--bind-address") + 1] == "100.64.0.10:9911"


@pytest.mark.parametrize("host", ["", "0.0.0.0", "::", "localhost", "example.com"])
def test_bind_address_refuses_every_interface_and_names(host):
    with pytest.raises((backrest.BackrestError, ValueError)):
        backrest.bind_address(host, 9898)


def test_bcrypt_field_is_base64_of_a_verifiable_hash():
    import base64
    import bcrypt
    field = backrest.bcrypt_field("s3cret")
    digest = base64.b64decode(field)
    assert digest.startswith(b"$2") and bcrypt.checkpw(b"s3cret", digest)


def test_config_round_trip(tmp_path):
    inst = backrest.installation(tmp_path, "linux-x86_64")
    assert backrest.read_config(inst) is None
    config = backrest.build_config(instance="loom", repository=tmp_path / "repo",
                                   password="p", workspaces=[tmp_path], login_hash="aA==")
    backrest.write_config(inst, config)
    assert backrest.read_config(inst) == config


def test_summarize_operations_separates_latest_attempt_and_success():
    ops = [
        {"operationBackup": {}, "status": "STATUS_SUCCESS", "unixTimeStartMs": "1000",
         "unixTimeEndMs": "1500", "snapshotId": "s1"},
        {"operationForget": {}, "status": "STATUS_SUCCESS", "unixTimeStartMs": "4000"},
        {"operationBackup": {}, "status": "STATUS_SUCCESS", "dryRun": True, "unixTimeStartMs": "5000"},
        {"operationBackup": {}, "status": "STATUS_ERROR", "unixTimeStartMs": "3000",
         "displayMessage": "repository locked"},
    ]
    summary = backrest.summarize_operations(ops)
    assert summary["latest"]["status"] == "STATUS_ERROR"
    assert summary["latest"]["message"] == "repository locked"
    assert summary["last_success"]["snapshot_id"] == "s1"
    assert summary["last_success"]["ended_ms"] == 1500
    assert backrest.summarize_operations([]) == {"latest": None, "last_success": None}


def test_repository_bytes_counts_files(tmp_path):
    repo = tmp_path / "repo"  # tmp_path also holds the fixture database
    (repo / "data").mkdir(parents=True)
    (repo / "data" / "a").write_bytes(b"x" * 10)
    (repo / "config").write_bytes(b"y" * 5)
    assert backrest.repository_bytes(repo) == 15


def test_default_root_honours_override(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOM_BACKREST_DIR", str(tmp_path / "custom"))
    assert backrest.default_root() == (tmp_path / "custom").resolve()
