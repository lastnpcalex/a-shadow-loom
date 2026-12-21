"""Tests for the post-quantum cryptography (PQC) and TLS hygiene linter."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import pqc_lint


def test_pqc_lint_passes_on_repository():
    findings = pqc_lint.lint(ROOT)
    assert findings == [], f"Unexpected PQC lint findings: {findings}"


def test_pqc_lint_flags_legacy_tls_weak_hash_cipher_and_verify():
    sample = "\n".join([
        "ctx.minimum_version = ssl.TLSVersion.TLSv1_2",
        "digest = hashlib.md5(data).hexdigest()",
        "cipher = Cipher(algorithms.ARC4(key), mode=None)",
        "httpx.get('https://example.com', verify=False)",
        "rsa.generate_private_key(public_exponent=65537, key_size=2048)",
    ])
    rules = {f["rule"] for f in pqc_lint.scan_text("sample.py", sample)}
    assert rules == {
        "legacy_tls_version",
        "weak_hash",
        "weak_cipher",
        "disabled_tls_verify",
        "weak_rsa_key",
    }


def test_pqc_lint_respects_explicit_allow_marker():
    sample = "\n".join([
        "httpx.get('https://127.0.0.1:3000/api/ping', verify=False)  # pqc-allow: loopback self-signed",
        "const id = crypto.createHash('sha1').update(x).digest('hex'); // pqc-allow: non-crypto cache key",
    ])
    assert pqc_lint.scan_text("allowed.py", sample) == []


def test_check_tls_baseline_detects_missing_pq_and_tls13(tmp_path):
    tls = tmp_path / "exo/network/tls.py"
    tls.parent.mkdir(parents=True)
    tls.write_text("# empty\n", encoding="utf-8")
    rules = {f["rule"] for f in pqc_lint.check_tls_baseline(tmp_path)}
    assert rules == {"missing_tls13_min", "missing_pq_kex"}
