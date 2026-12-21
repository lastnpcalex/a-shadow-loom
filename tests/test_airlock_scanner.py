"""Unit tests for the deterministic local cooperative airlock hygiene scanner."""
import time

import pytest

from exo.runtime import airlock_scanner as scanner


def test_scanner_detects_pii_secrets_keys_and_redacts_cleanly():
    sample = (
        "Contact Alice at alice.smith@example.edu or (714) 555-0199.\n"
        "SSN: 123-45-6789\n"
        "Token sk-ant-api03-abcdefghijklmnop and AKIAIOSFODNN7EXAMPLE leaked.\n"
        "Header -----BEGIN RSA PRIVATE KEY-----\n"
    )
    res = scanner.scan_handoff(sample)
    assert res["clean"] is False
    assert set(res["categories"]) == {"email", "phone", "ssn", "secret_token", "private_key"}
    assert res["finding_count"] >= 6

    redacted = scanner.redact_text(sample, res["findings"])
    assert "alice.smith@example.edu" not in redacted
    assert "555-0199" not in redacted
    assert "123-45-6789" not in redacted
    assert "sk-ant-api03" not in redacted
    assert "AKIAIOSFODNN7EXAMPLE" not in redacted
    assert "BEGIN RSA PRIVATE KEY" not in redacted
    assert "[REDACTED:EMAIL]" in redacted
    assert "[REDACTED:PHONE]" in redacted
    assert "[REDACTED:SSN]" in redacted
    assert "[REDACTED:SECRET]" in redacted
    assert "[REDACTED:PRIVATE_KEY]" in redacted
    assert scanner.scan_handoff(redacted)["clean"] is True


def test_scanner_avoids_uuids_and_iso_dates_and_scopes_workspace_paths(tmp_path):
    ws = tmp_path / "course-ws"
    ws.mkdir()
    inside = ws / "inputs" / "notes.md"
    outside = tmp_path / "Grades" / "roster.csv"
    clean_text = (
        f"Run a4f9c210-8e3b-4c21-9b12-deadbeef1234 finished on 2026-12-08. "
        f"Inside path {inside} had no issues and build status is ok."
    )
    res_clean = scanner.scan_handoff(clean_text, workspace_root=str(ws))
    assert res_clean["clean"] is True, res_clean

    flagged_text = (
        f"Copied from {outside}, also saw \\\\fileserver\\private\\exam.pdf, "
        "//corp-nas/private/grades.csv, \\\\?\\UNC\\secret-nas\\share\\key.txt, "
        "and /Users/alice/.ssh/id_ed25519."
    )
    res_flagged = scanner.scan_handoff(flagged_text, workspace_root=str(ws))
    assert res_flagged["clean"] is False
    assert res_flagged["categories"] == ["external_path"]
    assert res_flagged["finding_count"] == 5
    redacted = scanner.redact_text(flagged_text, res_flagged["findings"])
    assert str(outside) not in redacted
    assert "\\\\fileserver\\private\\exam.pdf" not in redacted
    assert "//corp-nas/private/grades.csv" not in redacted
    assert "\\\\?\\UNC\\secret-nas\\share\\key.txt" not in redacted
    assert "/Users/alice/.ssh/id_ed25519" not in redacted
    assert not scanner._path_inside_workspace("C:\\ws\\..\\Grades\\roster.csv", "C:\\ws")
    assert scanner._path_inside_workspace("C:\\ws\\inputs\\..\\notes.md", "C:\\ws")


def test_scanner_enforces_blocklist_and_zero_width_or_nfkc_obfuscation():
    text = "Prepared report for Project Nightingale with case-insensitive secret."
    res = scanner.scan_handoff(text, blocklist=["  project nightingale ", "x"])  # 'x' (<2 chars) dropped
    assert res["clean"] is False
    assert res["categories"] == ["blocklist"]
    assert "[REDACTED:BLOCKLIST]" in scanner.redact_text(text, res["findings"])
    assert "Project Nightingale" not in res["findings"][0]["match_preview"]

    for zw in ("Mail a\u200blice@example.edu about it.", "Mail alice\u3164@example.edu and bob\u180e@example.org."):
        scan_zw, redacted_zw, clean_zw = scanner.scan_and_redact(zw)
        assert scan_zw["clean"] is False
        assert "obfuscated_email" in scan_zw["categories"]
        assert clean_zw is True
        assert scanner.scan_handoff(redacted_zw)["clean"] is True
        assert "@" not in redacted_zw

    unrelated_zw = "Note\u200b: alice@example.edu"
    res_unrelated = scanner.scan_handoff(unrelated_zw)
    assert res_unrelated["clean"] is False
    assert res_unrelated["categories"] == ["email"]
    assert "alice@example.edu" not in res_unrelated["findings"][0]["match_preview"]

    fullwidth = "Token ｓｋ－ａｎｔ－ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐ here."
    scan_fw, redacted_fw, clean_fw = scanner.scan_and_redact(fullwidth)
    assert scan_fw["clean"] is False
    assert "obfuscated_secret_token" in scan_fw["categories"]
    assert clean_fw is True
    assert "[REDACTED:SECRET]" in redacted_fw
    assert scanner.scan_handoff(redacted_fw)["clean"] is True

    prefixed = "MY_API_KEY=abcdefghij123456 and AWS_SECRET_ACCESS_KEY=\"secretvalue987654321\""
    scan_env, redacted_env, clean_env = scanner.scan_and_redact(prefixed)
    assert scan_env["clean"] is False
    assert scan_env["categories"] == ["secret_token"]
    assert scan_env["finding_count"] == 2
    assert clean_env is True
    assert "abcdefghij123456" not in redacted_env
    assert "secretvalue987654321" not in redacted_env


def test_scanner_caps_stored_findings_and_handles_large_text_in_linear_time():
    many_emails = " ".join(f"user{i}@example.com" for i in range(80))
    start = time.monotonic()
    res, redacted_all, redacted_clean = scanner.scan_and_redact(many_emails)
    elapsed = time.monotonic() - start
    assert elapsed < 1.0
    assert res["finding_count"] == 80
    assert len(res["findings"]) == scanner.MAX_STORED_FINDINGS
    assert res["truncated"] is True
    assert redacted_clean is True
    assert "@" not in redacted_all

    # Adversarial repeating prefix never triggers backtracking spikes.
    adversarial = ("api_key = " + "a" * 5) * 2000
    t0 = time.monotonic()
    res_adv = scanner.scan_handoff(adversarial[:32000])
    assert (time.monotonic() - t0) < 0.5
    assert isinstance(res_adv["clean"], bool)

    with pytest.raises(ValueError):
        scanner.normalize_mode("bogus")
    assert scanner.normalize_mode(" Guarded ") == "guarded"
    with pytest.raises(ValueError, match="at most"):
        scanner.normalize_blocklist([f"term-{i:03d}" for i in range(scanner.MAX_BLOCKLIST_TERMS + 1)])
