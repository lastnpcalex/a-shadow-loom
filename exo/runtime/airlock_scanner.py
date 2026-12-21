"""Deterministic local handoff hygiene scanner for the cooperative airlock.

Scans proposed sensitive subagent handoffs strictly inside the local backend
before auto-release or human review. Uses bounded, linear-time regex patterns
and a zero-width/NFKC normalization secondary check so accidental PII, secrets,
outside-workspace paths, custom workspace blocklist terms, and obfuscated
tricks fail closed into human review.
"""
from __future__ import annotations

from collections import Counter
import ntpath
import os
from pathlib import Path
import re
import time
import unicodedata

AIRLOCK_MODES = frozenset({"strict", "guarded", "trusted_local"})
MAX_HANDOFF_CHARS = 32000
MAX_BLOCKLIST_TERMS = 200
MAX_BLOCKLIST_TERM_LEN = 120
MAX_STORED_FINDINGS = 50

_EXTRA_INVISIBLE = frozenset("\u180e\u3164\u115f\u1160\u00ad\u034f\uffa0")

_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_SECRET_TOKEN_RE = re.compile(
    r"(?:"
    r"sk-ant-[A-Za-z0-9_-]{16,}"
    r"|sk-or-v1-[A-Za-z0-9]{16,}"
    r"|sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{30,}"
    r"|xox[baprs]-[0-9A-Za-z-]{10,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|(?i:(?<![A-Za-z0-9])(?:api[_-]?key|secret(?:[_-]?access)?[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd|bearer)"
    r"(?:\s*[:=]\s*|\s+)[\"']?[A-Za-z0-9_./+=-]{12,}[\"']?)"
    r")"
)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,128}\.[A-Za-z]{2,24}\b"
)
_SSN_RE = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
_PHONE_RE = re.compile(
    r"(?<![0-9A-Fa-f-])(?:\+?1[-.\s]?)?(?:\(\d{3}\)[-.\s]?|\d{3}[-.\s])\d{3}[-.\s]\d{4}(?![0-9A-Fa-f-])"
)
_WIN_EXT_PATH_RE = re.compile(r"\\\\[?.]\\[^\s\"'`<>|*]+")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'`<>|*?]+")
_UNC_PATH_RE = re.compile(r"\\\\[A-Za-z0-9._-]+\\[^\s\"'`<>|*?]+")
_FWD_UNC_PATH_RE = re.compile(r"(?<![A-Za-z0-9:/])//[A-Za-z0-9._-]+/[^\s\"'`<>|*?]+")
_POSIX_HOME_PATH_RE = re.compile(r"(?<![A-Za-z0-9_.-])/(?:Users|home)/[^\s\"'`<>|*?]+")

_REPLACEMENTS = {
    "private_key": "[REDACTED:PRIVATE_KEY]",
    "secret_token": "[REDACTED:SECRET]",
    "ssn": "[REDACTED:SSN]",
    "blocklist": "[REDACTED:BLOCKLIST]",
    "email": "[REDACTED:EMAIL]",
    "phone": "[REDACTED:PHONE]",
    "external_path": "[REDACTED:PATH]",
}

_PRIORITY = {
    "private_key": 7,
    "secret_token": 6,
    "ssn": 5,
    "blocklist": 4,
    "email": 3,
    "phone": 2,
    "external_path": 1,
}


def normalize_mode(value: str | None, *, default: str | None = None) -> str:
    """Validate and canonicalize an airlock policy mode."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if default is not None:
            return default
        raise ValueError("Airlock mode is required (strict, guarded, or trusted_local).")
    if not isinstance(value, str):
        raise ValueError("Airlock mode must be a string.")
    cleaned = value.strip().lower()
    if cleaned not in AIRLOCK_MODES:
        raise ValueError("Airlock mode must be one of: strict, guarded, trusted_local.")
    return cleaned


def _is_invisible_char(ch: str) -> bool:
    return ch in _EXTRA_INVISIBLE or unicodedata.category(ch) == "Cf"


def _strip_invisible(text: str) -> str:
    return "".join(ch for ch in text if not _is_invisible_char(ch))


def _normalize_with_map(raw: str) -> tuple[str, list[tuple[int, int]]]:
    norm_chars: list[str] = []
    norm_to_raw: list[tuple[int, int]] = []
    for idx, ch in enumerate(raw):
        if _is_invisible_char(ch):
            continue
        norm_ch = unicodedata.normalize("NFKC", ch)
        for out_ch in norm_ch:
            norm_chars.append(out_ch)
            norm_to_raw.append((idx, idx + 1))
    return "".join(norm_chars), norm_to_raw


def normalize_blocklist(terms) -> list[str]:
    """Normalize a workspace blocklist of literal terms."""
    if terms is None:
        return []
    if isinstance(terms, str):
        raw_items = re.split(r"[\r\n,]+", terms)
    elif isinstance(terms, (list, tuple)):
        raw_items = list(terms)
    else:
        raise ValueError("Blocklist must be a list of strings or newline-separated text.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, str):
            raise ValueError("Each blocklist entry must be a string.")
        term = item.strip()
        if len(term) < 2:
            continue
        if len(term) > MAX_BLOCKLIST_TERM_LEN:
            raise ValueError(f"Blocklist entries must be at most {MAX_BLOCKLIST_TERM_LEN} characters.")
        key = term.casefold()
        if key in seen:
            continue
        if len(cleaned) >= MAX_BLOCKLIST_TERMS:
            raise ValueError(f"Blocklist supports at most {MAX_BLOCKLIST_TERMS} entries.")
        seen.add(key)
        cleaned.append(term)
    return cleaned


def _mask_preview(category: str, snippet: str) -> str:
    if category == "private_key":
        return "-----BEGIN …PRIVATE KEY-----"
    if category == "secret_token":
        if len(snippet) <= 10:
            return "***"
        return f"{snippet[:4]}…({len(snippet)}c)"
    if category == "ssn":
        return "***-**-****"
    if category == "email":
        local, _, dom = snippet.partition("@")
        if not dom:
            return "***@***"
        dom_head, _, dom_tld = dom.rpartition(".")
        dom_label = f"{dom_head[:1]}…{('.' + dom_tld) if dom_tld else ''}" if dom_head else f"{dom[:1]}…"
        return f"{local[:1]}…@{dom_label}"
    if category == "phone":
        digits = re.sub(r"\D", "", snippet)
        return f"***-***-{digits[-4:]}" if len(digits) >= 4 else "***"
    if category == "blocklist":
        if len(snippet) < 4:
            return "***"
        return f"{snippet[:1]}…{snippet[-1:]} ({len(snippet)}c)"
    if category == "external_path":
        norm = snippet.replace("\\", "/").rstrip("/")
        leaf = norm.rsplit("/", 1)[-1] if "/" in norm else norm
        if len(leaf) > 32:
            leaf = f"…{leaf[-28:]}"
        return f"…/{leaf}" if leaf else "[external path]"
    if len(snippet) > 48:
        return f"{snippet[:16]}…{snippet[-12:]}"
    return snippet


def _canonical_win_path(raw_path: str) -> str | None:
    text = str(raw_path or "").strip()
    if text.startswith("\\\\.\\") or text.lower().startswith("\\\\?\\globalroot"):
        return None
    if text.lower().startswith("\\\\?\\unc\\"):
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        text = text[4:]
    elif text.startswith("//"):
        text = "\\\\" + text[2:]
    if re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith("\\\\"):
        return ntpath.normcase(ntpath.normpath(text.replace("/", "\\")))
    return None


def _path_inside_workspace(raw_path: str, workspace_root: str | None) -> bool:
    if not workspace_root:
        return False
    raw_str = str(raw_path or "").strip()
    if raw_str.startswith("\\\\.\\") or raw_str.lower().startswith("\\\\?\\globalroot"):
        return False
    win_cand = _canonical_win_path(raw_str)
    if win_cand is not None:
        ws_raw = str(workspace_root).strip()
        ws_win = _canonical_win_path(ws_raw)
        if ws_win is None:
            return False
        ws_cmp = ws_win.rstrip("\\")
        cand_cmp = win_cand.rstrip("\\")
        return cand_cmp == ws_cmp or cand_cmp.startswith(ws_cmp + "\\")
    try:
        ws_norm = os.path.normcase(os.path.abspath(os.path.expanduser(str(workspace_root))))
        cand_norm = os.path.normcase(os.path.abspath(raw_str))
    except OSError:
        return False
    ws_path = Path(ws_norm)
    cand_path = Path(cand_norm)
    return cand_path == ws_path or ws_path in cand_path.parents


def _trim_path_end(text: str, start: int, end: int) -> int:
    while end > start and text[end - 1] in ".,;:)]}":
        end -= 1
    return end


def _collect_raw_matches(
    text: str,
    *,
    workspace_root: str | None = None,
    blocklist: list[str] | None = None,
) -> list[dict]:
    findings: list[dict] = []

    def _add(category: str, start: int, end: int, label: str = "") -> None:
        if start >= end:
            return
        snippet = text[start:end]
        findings.append({
            "category": category,
            "start": start,
            "end": end,
            "replacement": _REPLACEMENTS[category],
            "match_preview": _mask_preview(category, label or snippet),
        })

    for m in _PRIVATE_KEY_RE.finditer(text):
        _add("private_key", m.start(), m.end())
    for m in _SECRET_TOKEN_RE.finditer(text):
        _add("secret_token", m.start(), m.end())
    for m in _EMAIL_RE.finditer(text):
        _add("email", m.start(), m.end())
    for m in _SSN_RE.finditer(text):
        _add("ssn", m.start(), m.end())
    for m in _PHONE_RE.finditer(text):
        _add("phone", m.start(), m.end())

    seen_path_spans: set[tuple[int, int]] = set()
    for regex in (_WIN_EXT_PATH_RE, _WIN_PATH_RE, _UNC_PATH_RE, _FWD_UNC_PATH_RE, _POSIX_HOME_PATH_RE):
        for m in regex.finditer(text):
            end = _trim_path_end(text, m.start(), m.end())
            if end <= m.start():
                continue
            span = (m.start(), end)
            if span in seen_path_spans or any(s <= m.start() and end <= e for s, e in seen_path_spans):
                continue
            seen_path_spans.add(span)
            candidate = text[m.start():end]
            if _path_inside_workspace(candidate, workspace_root):
                continue
            _add("external_path", m.start(), end, candidate)

    for term in (blocklist or ()):
        if not term:
            continue
        term_re = re.compile(re.escape(term), re.IGNORECASE)
        for m in term_re.finditer(text):
            _add("blocklist", m.start(), m.end(), text[m.start():m.end()])

    return findings


def _scan_all(
    text: str,
    *,
    workspace_root: str | None = None,
    blocklist: list[str] | None = None,
) -> tuple[list[dict], dict]:
    raw = text if isinstance(text, str) else ""
    normalized_terms = normalize_blocklist(blocklist)
    raw_findings = _collect_raw_matches(raw, workspace_root=workspace_root, blocklist=normalized_terms)

    normalized_text, norm_to_raw = _normalize_with_map(raw)
    obfuscated_findings: list[dict] = []
    norm_bag: Counter[tuple[str, str]] = Counter()
    if normalized_text != raw:
        norm_matches = _collect_raw_matches(
            normalized_text, workspace_root=workspace_root, blocklist=normalized_terms,
        )
        raw_bag = Counter(
            (
                item["category"],
                unicodedata.normalize("NFKC", _strip_invisible(raw[item["start"]:item["end"]])),
            )
            for item in raw_findings
        )
        norm_bag = Counter(
            (item["category"], normalized_text[item["start"]:item["end"]])
            for item in norm_matches
        )
        extra = norm_bag - raw_bag
        for item in norm_matches:
            key = (item["category"], normalized_text[item["start"]:item["end"]])
            if extra.get(key, 0) <= 0:
                continue
            extra[key] -= 1
            cat = item["category"]
            if norm_to_raw and 0 <= item["start"] < item["end"] <= len(norm_to_raw):
                raw_start = norm_to_raw[item["start"]][0]
                raw_end = norm_to_raw[item["end"] - 1][1]
            else:
                raw_start = None
                raw_end = None
            obfuscated_findings.append({
                "category": f"obfuscated_{cat}",
                "start": raw_start,
                "end": raw_end,
                "replacement": _REPLACEMENTS[cat] if raw_start is not None else "",
                "match_preview": f"[obfuscated {cat}]",
            })

    full_nfkc = unicodedata.normalize("NFKC", _strip_invisible(raw))
    if full_nfkc != normalized_text and full_nfkc != raw:
        full_matches = _collect_raw_matches(
            full_nfkc, workspace_root=workspace_root, blocklist=normalized_terms,
        )
        full_bag = Counter((item["category"], full_nfkc[item["start"]:item["end"]]) for item in full_matches)
        extra_full = full_bag - norm_bag
        for (cat, _snippet), count in sorted(extra_full.items()):
            for _ in range(count):
                obfuscated_findings.append({
                    "category": f"obfuscated_{cat}",
                    "start": None,
                    "end": None,
                    "replacement": "",
                    "match_preview": f"[obfuscated {cat}]",
                })

    all_findings = [*raw_findings, *obfuscated_findings]
    all_findings.sort(key=lambda item: (item["start"] is None, item["start"] or 0, -(item["end"] or 0)))
    finding_count = len(all_findings)
    categories = sorted({item["category"] for item in all_findings})
    scan = {
        "clean": finding_count == 0,
        "finding_count": finding_count,
        "categories": categories,
        "findings": all_findings[:MAX_STORED_FINDINGS],
        "truncated": finding_count > MAX_STORED_FINDINGS,
        "scanned_at": time.time(),
    }
    return all_findings, scan


def scan_handoff(
    text: str,
    *,
    workspace_root: str | None = None,
    blocklist: list[str] | None = None,
) -> dict:
    """Scan a handoff string for PII, secrets, external paths, blocklist terms, and obfuscation."""
    return _scan_all(text, workspace_root=workspace_root, blocklist=blocklist)[1]


def scan_and_redact(
    text: str,
    *,
    workspace_root: str | None = None,
    blocklist: list[str] | None = None,
) -> tuple[dict, str, bool]:
    """Scan a handoff, redact all detected spans (including >50 & mapped obfuscations), and verify cleanliness."""
    raw = text if isinstance(text, str) else ""
    all_findings, scan = _scan_all(raw, workspace_root=workspace_root, blocklist=blocklist)
    redacted = redact_text(raw, all_findings)
    if not all_findings:
        return scan, raw, True
    rescan = scan_handoff(redacted, workspace_root=workspace_root, blocklist=blocklist)
    return scan, redacted, bool(rescan["clean"])


def _finding_priority(category: str) -> int:
    if category in _PRIORITY:
        return _PRIORITY[category]
    if category.startswith("obfuscated_"):
        base = category[len("obfuscated_"):]
        return _PRIORITY.get(base, 0) + 10
    return 0


def redact_text(text: str, findings: list[dict]) -> str:
    """Replace all spanned findings cleanly without corrupting overlapping offsets."""
    if not isinstance(text, str) or not text or not findings:
        return text if isinstance(text, str) else ""
    n = len(text)
    spans = [
        item for item in findings
        if isinstance(item.get("start"), int)
        and isinstance(item.get("end"), int)
        and 0 <= item["start"] < item["end"] <= n
        and isinstance(item.get("replacement"), str)
        and item["replacement"]
    ]
    if not spans:
        return text
    spans.sort(key=lambda item: (item["start"], -item["end"], -_finding_priority(item.get("category", ""))))
    merged: list[dict] = []
    for item in spans:
        if not merged or item["start"] >= merged[-1]["end"]:
            merged.append(dict(item))
            continue
        prev = merged[-1]
        prev_pri = _finding_priority(prev.get("category", ""))
        cur_pri = _finding_priority(item.get("category", ""))
        prev["end"] = max(prev["end"], item["end"])
        if cur_pri > prev_pri:
            prev["category"] = item["category"]
            prev["replacement"] = item["replacement"]

    out: list[str] = []
    cursor = 0
    for item in merged:
        out.append(text[cursor:item["start"]])
        out.append(item["replacement"])
        cursor = item["end"]
    out.append(text[cursor:])
    return "".join(out)
