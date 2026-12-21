"""Post-quantum cryptography (PQC) and TLS hygiene linter for Loom source code.

Checks maintained Python and JavaScript runtime files for legacy TLS versions,
unjustified certificate verification bypasses, weak hashes/ciphers, and verifies
that `exo/network/tls.py` retains TLS 1.3 enforcement and PQ KEX reporting.

Use `# pqc-allow: <reason>` (or `// pqc-allow: <reason>`) only for explicit,
non-cryptographic uses or documented loopback-only self-signed local relays.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCAN_DIRS = ("exo", "search_space", "static")
SCAN_ROOT_FILES = ("server.py", "admin_server.py", "cc_permission_hook.py", "instance_runtime.py")
SCAN_SUFFIXES = frozenset({".py", ".js", ".mjs", ".cjs"})
SKIP_PARTS = frozenset({"__pycache__", "node_modules", "archive", "vendored", "tests"})

RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "legacy_tls_version",
        re.compile(r"\b(?:TLSVersion\.(?:SSLv3|TLSv1|TLSv1_1|TLSv1_2)|PROTOCOL_(?:SSLv2|SSLv3|TLSv1|TLSv1_1|TLSv1_2))\b"),
        "Enforce TLS 1.3 minimum (ssl.TLSVersion.TLSv1_3) instead of legacy TLS/SSL versions.",
    ),
    (
        "weak_hash",
        re.compile(r"\bhashlib\.(?:md5|sha1)\s*\(|\bcrypto\.createHash\(\s*['\"](?:md5|sha1)['\"]\s*\)", re.IGNORECASE),
        "Avoid MD5/SHA-1; use SHA-256+ (or annotate explicit non-security checksum with `# pqc-allow: <reason>`).",
    ),
    (
        "weak_cipher",
        re.compile(r"\b(?:ARC4|Blowfish|DES3|DES\.new|MODE_ECB|PKCS1v15)\b"),
        "Avoid legacy/broken ciphers or ECB/PKCS1v15 padding; use AES-256-GCM or ChaCha20-Poly1305.",
    ),
    (
        "disabled_tls_verify",
        re.compile(r"\bCERT_NONE\b|\bverify\s*=\s*False\b"),
        "Do not disable TLS certificate verification without explicit `# pqc-allow: <reason>` justification.",
    ),
    (
        "weak_rsa_key",
        re.compile(r"\bkey_size\s*=\s*(?:512|1024|2048)\b"),
        "Use PQ/hybrid schemes (ML-KEM/ML-DSA) or RSA >= 3072 for legacy compatibility only.",
    ),
]

ALLOW_MARKER = re.compile(r"(?:#|//)\s*pqc-allow:\s*\S+")


def iter_source_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for name in SCAN_ROOT_FILES:
        path = root / name
        if path.is_file():
            files.append(path)
    for folder in SCAN_DIRS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in SCAN_SUFFIXES:
                continue
            rel_parts = set(path.relative_to(root).parts)
            if rel_parts & SKIP_PARTS:
                continue
            files.append(path)
    return sorted(set(files))


def scan_text(rel_path: str, text: str) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith(("#", "//")) and "pqc-allow:" not in stripped:
            continue
        if ALLOW_MARKER.search(line):
            continue
        for rule_id, pattern, message in RULES:
            if pattern.search(line):
                findings.append({
                    "path": rel_path,
                    "line": lineno,
                    "rule": rule_id,
                    "message": message,
                    "snippet": stripped[:140],
                })
    return findings


def check_tls_baseline(root: Path) -> list[dict[str, object]]:
    tls_file = root / "exo/network/tls.py"
    if not tls_file.is_file():
        return [{
            "path": "exo/network/tls.py",
            "line": 1,
            "rule": "missing_tls_module",
            "message": "exo/network/tls.py is required for TLS 1.3 and PQ KEX configuration.",
            "snippet": "",
        }]
    text = tls_file.read_text(encoding="utf-8", errors="replace")
    errors: list[dict[str, object]] = []
    if "ssl.TLSVersion.TLSv1_3" not in text:
        errors.append({
            "path": "exo/network/tls.py",
            "line": 1,
            "rule": "missing_tls13_min",
            "message": "exo/network/tls.py must enforce ssl.TLSVersion.TLSv1_3.",
            "snippet": "",
        })
    if "X25519MLKEM768" not in text:
        errors.append({
            "path": "exo/network/tls.py",
            "line": 1,
            "rule": "missing_pq_kex",
            "message": "exo/network/tls.py must reference hybrid PQ key exchange X25519MLKEM768.",
            "snippet": "",
        })
    return errors


def lint(root: Path = ROOT) -> list[dict[str, object]]:
    findings = check_tls_baseline(root)
    for path in iter_source_files(root):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        findings.extend(scan_text(rel, text))
    return findings


def main(argv: list[str] | None = None) -> int:
    findings = lint(ROOT)
    if not findings:
        print(f"PQC lint passed ({len(iter_source_files(ROOT))} files checked).")
        return 0
    for f in findings:
        print(f"{f['path']}:{f['line']} [{f['rule']}] {f['message']}", file=sys.stderr)
        if f["snippet"]:
            print(f"  {f['snippet']}", file=sys.stderr)
    print(f"PQC lint found {len(findings)} issue(s).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
