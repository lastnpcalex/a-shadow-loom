"""Workspace-to-external file push airlock: validation, grants, backup and copy."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import time
import uuid

from exo.runtime import agent_access
from exo.web import loom_instances
from exo.workspace import workspace_safety


MAX_PUSH_FILES = 100
MAX_PUSH_FILE_BYTES = 256 * 1024 * 1024
MAX_PUSH_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_PUSH_BACKUP_BYTES = 64 * 1024 * 1024
_COPY_CHUNK_BYTES = 1024 * 1024
_ONEDRIVE_LOCK_WINERRORS = frozenset({5, 32, 33})


class PushValidationError(ValueError):
    """Malformed, missing or out-of-limits push request (HTTP 400)."""


class PushPolicyError(PermissionError):
    """Boundary, link or child-scope refusal (HTTP 403)."""


@dataclass(frozen=True)
class PlannedPushItem:
    source_path: Path
    source_rel: str
    source_size: int
    source_sha256: str
    dest_file: Path
    dest_dir: Path
    will_overwrite: bool
    existing_bytes: int | None
    will_create_dir: bool
    already_granted: bool


@dataclass(frozen=True)
class PushPlan:
    workspace: str
    items: list[PlannedPushItem]
    grant_scope_options: list[str]
    default_grant_dir: str
    warnings: list[str]

    @property
    def all_granted(self) -> bool:
        return bool(self.items) and all(item.already_granted for item in self.items)

    def to_ui_payload(self) -> dict:
        return {
            "workspace": self.workspace,
            "files": [
                {
                    "source_rel": item.source_rel,
                    "destination": str(item.dest_file),
                    "dest_dir": str(item.dest_dir),
                    "bytes": item.source_size,
                    "will_overwrite": item.will_overwrite,
                    "existing_bytes": item.existing_bytes,
                    "will_create_dir": item.will_create_dir,
                    "already_granted": item.already_granted,
                }
                for item in self.items
            ],
            "grant_scope_options": list(self.grant_scope_options),
            "default_grant_dir": self.default_grant_dir,
            "warnings": list(self.warnings),
        }


def _check_clean_path_string(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise PushValidationError(f"{label} must be a non-empty path.")
    cleaned = value.strip()
    # Control characters and Windows-reserved punctuation are never valid in a
    # real path, and rejecting them keeps approval cards free of markup.
    if any(ord(ch) < 32 for ch in cleaned):
        raise PushValidationError(f"{label} cannot contain control characters.")
    if any(ch in cleaned for ch in '"<>|?*'):
        raise PushValidationError(f'{label} cannot contain any of: " < > | ? *')
    if ":" in cleaned.removeprefix(Path(cleaned).drive):
        raise PushValidationError(f"{label} cannot reference an alternate data stream.")
    return cleaned


def _reject_links(path: Path, label: str) -> None:
    """Reject symlinks and junctions without blocking OneDrive cloud reparse tags."""
    abs_path = Path(os.path.abspath(str(path.expanduser())))
    parts = abs_path.parts
    if not parts:
        return
    cur = Path(parts[0])
    for part in parts[1:]:
        cur = cur / part
        try:
            is_link = cur.is_symlink() or (hasattr(cur, "is_junction") and cur.is_junction())
        except OSError:
            is_link = False
        if is_link:
            raise PushPolicyError(f"{label} traverses a symlink or junction: {cur}")


def _sha256_and_size(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_COPY_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_PUSH_FILE_BYTES:
                raise PushValidationError(
                    f"Source file exceeds {MAX_PUSH_FILE_BYTES // (1024 * 1024)} MiB limit: {path.name}"
                )
            digest.update(chunk)
    return digest.hexdigest(), total


def grant_covers(grant_dir: str, target_dir: Path) -> bool:
    """Component-aware, case-normalized containment check for saved folder grants."""
    try:
        g = os.path.normcase(os.path.abspath(str(Path(grant_dir).expanduser())))
        t = os.path.normcase(os.path.abspath(str(Path(target_dir).expanduser())))
        return os.path.commonpath((g, t)) == g
    except (ValueError, OSError):
        return False


def normalize_push_items(
    *,
    destination_dir: str = "",
    sources: list[str] | None = None,
    items: list[dict] | None = None,
) -> list[tuple[str, str, bool]]:
    """Normalize either batch ``(destination_dir, sources)`` or explicit ``items``."""
    dest_dir = str(destination_dir or "").strip()
    if items is not None:
        if dest_dir or sources is not None:
            raise PushValidationError("Provide either destination_dir + sources or items, not both.")
        if not isinstance(items, list) or not items:
            raise PushValidationError("Provide at least one item to push.")
        if len(items) > MAX_PUSH_FILES:
            raise PushValidationError(f"Push batch exceeds {MAX_PUSH_FILES} files.")
        normalized: list[tuple[str, str, bool]] = []
        for idx, entry in enumerate(items):
            if not isinstance(entry, dict):
                raise PushValidationError(f"Item #{idx + 1} must be an object with source and destination.")
            src = _check_clean_path_string(entry.get("source"), f"Item #{idx + 1} source")
            dst = _check_clean_path_string(entry.get("destination"), f"Item #{idx + 1} destination")
            normalized.append((src, dst, False))
        return normalized

    if not dest_dir or sources is None:
        raise PushValidationError("Provide destination_dir and sources, or items.")
    dest_dir = _check_clean_path_string(dest_dir, "destination_dir")
    if not isinstance(sources, list) or not sources:
        raise PushValidationError("Provide at least one source file.")
    if len(sources) > MAX_PUSH_FILES:
        raise PushValidationError(f"Push batch exceeds {MAX_PUSH_FILES} files.")
    return [
        (_check_clean_path_string(src, f"Source #{idx + 1}"), dest_dir, True)
        for idx, src in enumerate(sources)
    ]


def _forbidden_grant_ceiling(path: Path) -> bool:
    resolved = path.expanduser().resolve(strict=False)
    if resolved == resolved.parent:
        return True
    try:
        home = Path.home().resolve(strict=False)
    except Exception:
        return False
    return resolved == home or resolved == home.parent


def compute_grant_scope_options(unapproved_dirs: list[Path], workspace: str) -> list[str]:
    """Return up to 4 safe ancestor folders (tightest first) for 'Allow always'."""
    if not unapproved_dirs:
        return []
    try:
        common = Path(os.path.commonpath([str(d) for d in unapproved_dirs])).resolve(strict=False)
    except (ValueError, OSError):
        return []

    options: list[str] = []
    candidate = common
    for _ in range(4):
        if _forbidden_grant_ceiling(candidate):
            break
        try:
            _reject_links(candidate, "Grant destination")
        except PushPolicyError:
            break
        err, _warn = loom_instances.push_destination_policy_error(candidate, workspace)
        if err:
            break
        options.append(str(candidate))
        parent = candidate.parent
        if parent == candidate:
            break
        candidate = parent
    return options


def validate_grant_dir_for_settings(workspace: str, destination_dir: str) -> Path:
    """Validate an explicit folder added via Settings as a workspace push grant."""
    cleaned = _check_clean_path_string(destination_dir, "destination_dir")
    raw = Path(cleaned).expanduser()
    if not raw.is_absolute():
        raise PushValidationError("Grant folder must be an absolute path.")
    _reject_links(raw, "Grant folder")
    resolved = raw.resolve(strict=False)
    if _forbidden_grant_ceiling(resolved):
        raise PushPolicyError("Grant folder is too broad (drive root or user home ceiling).")
    if resolved.exists() and not resolved.is_dir():
        raise PushValidationError("Grant folder points to an existing file, not a directory.")
    err, _warn = loom_instances.push_destination_policy_error(resolved, workspace)
    if err:
        raise PushPolicyError(err)
    return resolved


def plan_push(
    workspace: str,
    *,
    destination_dir: str = "",
    sources: list[str] | None = None,
    items: list[dict] | None = None,
    grants: list[dict] | None = None,
    child_run: dict | None = None,
) -> PushPlan:
    """Validate sources, destinations, policy rules, child read scope, and existing grants."""
    ws_clean = _check_clean_path_string(workspace, "workspace")
    ws_abs = Path(os.path.abspath(str(Path(ws_clean).expanduser())))
    _reject_links(ws_abs, "Workspace")
    ws_path = ws_abs.resolve()
    if not ws_path.is_dir():
        raise PushValidationError("Workspace directory does not exist.")

    read_scopes: list[str] = []
    if child_run:
        if agent_access.sensitive(child_run):
            raise PushPolicyError("Sensitive children require a human-released handoff and cannot push files externally.")
        read_scopes = agent_access.scopes(child_run)[0]

    normalized = normalize_push_items(destination_dir=destination_dir, sources=sources, items=items)
    planned_items: list[PlannedPushItem] = []
    warnings: list[str] = []
    seen_destinations: set[str] = set()
    total_bytes = 0

    for src_raw, dst_raw, is_dir_hint in normalized:
        src_p = Path(src_raw).expanduser()
        src_candidate = Path(os.path.abspath(str(src_p if src_p.is_absolute() else (ws_path / src_p))))
        _reject_links(src_candidate, "Source file")
        source_path = src_candidate.resolve(strict=False)
        if not source_path.is_relative_to(ws_path) or source_path == ws_path:
            raise PushPolicyError(f"Source file must be inside the workspace: {src_raw}")
        if not source_path.exists() or not source_path.is_file():
            raise PushValidationError(f"Source file not found: {src_raw}")
        if child_run and not any(agent_access.contains(scope, str(source_path)) for scope in read_scopes):
            raise PushPolicyError(f"Source file is outside child read scope: {src_raw}")

        source_sha256, source_size = _sha256_and_size(source_path)
        total_bytes += source_size
        if total_bytes > MAX_PUSH_TOTAL_BYTES:
            raise PushValidationError(
                f"Total push batch exceeds {MAX_PUSH_TOTAL_BYTES // (1024 * 1024)} MiB limit."
            )

        dst_p = Path(dst_raw).expanduser()
        if not dst_p.is_absolute():
            raise PushValidationError(f"Destination must be an absolute path: {dst_raw}")
        dst_abs = Path(os.path.abspath(str(dst_p)))
        if dst_abs == dst_abs.parent:
            raise PushValidationError("Destination cannot be a filesystem root.")
        _reject_links(dst_abs, "Push destination")
        dst_resolved = dst_abs.resolve(strict=False)

        if is_dir_hint or dst_raw.endswith(("/", "\\")) or (dst_resolved.exists() and dst_resolved.is_dir()):
            dest_dir = dst_resolved
            dest_file = dest_dir / source_path.name
        else:
            dest_file = dst_resolved
            dest_dir = dest_file.parent

        if not dest_file.name or dest_file.name in {".", ".."} or dest_file == dest_dir:
            raise PushValidationError(f"Invalid destination filename: {dst_raw}")
        _reject_links(dest_file, "Push destination")
        if dest_file.exists() and dest_file.is_dir():
            raise PushValidationError(f"Destination points to an existing directory: {dest_file}")

        dest_norm = os.path.normcase(str(dest_file))
        if dest_norm in seen_destinations:
            raise PushValidationError(f"Duplicate destination in push batch: {dest_file}")
        seen_destinations.add(dest_norm)

        err, warn = loom_instances.push_destination_policy_error(
            dest_dir, str(ws_path), filenames=[dest_file.name]
        )
        if err:
            raise PushPolicyError(err)
        if warn and warn not in warnings:
            warnings.append(warn)

        already_granted = any(grant_covers(g["destination_dir"], dest_dir) for g in (grants or []))
        will_overwrite = dest_file.exists()
        existing_bytes = dest_file.stat().st_size if will_overwrite and dest_file.is_file() else None
        will_create_dir = not dest_dir.exists()
        source_rel = source_path.relative_to(ws_path).as_posix()

        planned_items.append(
            PlannedPushItem(
                source_path=source_path,
                source_rel=source_rel,
                source_size=source_size,
                source_sha256=source_sha256,
                dest_file=dest_file,
                dest_dir=dest_dir,
                will_overwrite=will_overwrite,
                existing_bytes=existing_bytes,
                will_create_dir=will_create_dir,
                already_granted=already_granted,
            )
        )

    unapproved_dirs = [item.dest_dir for item in planned_items if not item.already_granted]
    grant_scope_options = compute_grant_scope_options(unapproved_dirs, str(ws_path))
    default_grant_dir = grant_scope_options[0] if grant_scope_options else ""
    return PushPlan(
        workspace=str(ws_path),
        items=planned_items,
        grant_scope_options=grant_scope_options,
        default_grant_dir=default_grant_dir,
        warnings=warnings,
    )


def _is_transient_lock_error(exc: OSError) -> bool:
    return isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in _ONEDRIVE_LOCK_WINERRORS


def _read_bytes_with_retry(path: Path, *, attempts: int = 4, sleep_fn=time.sleep) -> bytes:
    for attempt in range(attempts):
        try:
            with path.open("rb") as handle:
                return handle.read(MAX_PUSH_BACKUP_BYTES + 1)
        except OSError as exc:
            if attempt + 1 < attempts and _is_transient_lock_error(exc):
                sleep_fn(0.15 * (attempt + 1))
                continue
            raise


def _replace_with_retry(src: Path, dst: Path, *, attempts: int = 5, sleep_fn=time.sleep) -> None:
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if attempt + 1 < attempts and _is_transient_lock_error(exc):
                sleep_fn(0.15 * (attempt + 1))
                continue
            raise


def _check_backup_cap(dest_file: Path, size: int) -> None:
    if size > MAX_PUSH_BACKUP_BYTES:
        raise PushValidationError(
            f"Refusing to overwrite {dest_file.name}: existing file exceeds the "
            f"{MAX_PUSH_BACKUP_BYTES // (1024 * 1024)} MiB recovery backup cap."
        )


def _backup_existing_destination(
    dest_file: Path,
    *,
    conv_id: int,
    run_id: str,
) -> str:
    """Save an external recovery copy before overwriting an existing destination file."""
    _check_backup_cap(dest_file, dest_file.stat().st_size)
    data = _read_bytes_with_retry(dest_file)
    _check_backup_cap(dest_file, len(data))
    digest = hashlib.sha256(data).hexdigest()
    recovery_dir = workspace_safety.default_recovery_root() / "push-overwrites"
    blob_rel = workspace_safety._store_blob(recovery_dir / "blobs", digest, data)
    backup_id = uuid.uuid4().hex
    manifest = {
        "backup_id": backup_id,
        "conv_id": conv_id,
        "run_id": run_id,
        "destination": str(dest_file),
        "bytes": len(data),
        "sha256": digest,
        "blob": blob_rel,
        "captured_at": time.time(),
    }
    workspace_safety._write_json_atomic(recovery_dir / "manifests" / f"{backup_id}.json", manifest)
    return backup_id


def _revalidate_push_destination(item: PlannedPushItem, workspace: Path) -> None:
    _reject_links(item.dest_file, "Push destination")
    if item.dest_file.is_dir():
        raise PushValidationError(f"Destination points to an existing directory: {item.dest_file}")
    err, _warn = loom_instances.push_destination_policy_error(
        item.dest_dir, str(workspace), filenames=[item.dest_file.name]
    )
    if err:
        raise PushPolicyError(err)
    if item.dest_file.is_file():
        _check_backup_cap(item.dest_file, item.dest_file.stat().st_size)


def _copy_approved_source(item: PlannedPushItem, source: Path, target) -> None:
    changed = "Source file changed while copying; request the push again."
    digest = hashlib.sha256()
    copied_bytes = 0
    try:
        with source.open("rb") as handle:
            while chunk := handle.read(_COPY_CHUNK_BYTES):
                copied_bytes += len(chunk)
                if copied_bytes > item.source_size:
                    raise PushValidationError(changed)
                target.write(chunk)
                digest.update(chunk)
        target.flush()
        os.fsync(target.fileno())
    except OSError as exc:
        raise PushValidationError(changed) from exc
    if copied_bytes != item.source_size or digest.hexdigest() != item.source_sha256:
        raise PushValidationError(changed)


def execute_push(plan: PushPlan, *, conv_id: int, run_id: str) -> list[dict]:
    """Verify all staged bytes before backing up or replacing any destination."""
    ws_abs = Path(os.path.abspath(plan.workspace))
    _reject_links(ws_abs, "Workspace")
    ws_path = ws_abs.resolve()

    for item in plan.items:
        _revalidate_push_destination(item, ws_path)

    staged: list[tuple[PlannedPushItem, Path]] = []
    try:
        for item in plan.items:
            _reject_links(item.dest_dir, "Push destination")
            item.dest_dir.mkdir(parents=True, exist_ok=True)
            temp = item.dest_dir / f".loom-push-{uuid.uuid4().hex}.tmp"
            with temp.open("xb") as target:
                staged.append((item, temp))
                _reject_links(item.source_path, "Source file")
                resolved_src = item.source_path.resolve(strict=False)
                if not resolved_src.is_relative_to(ws_path) or resolved_src == ws_path:
                    raise PushPolicyError(f"Source file must be inside the workspace: {item.source_rel}")
                _copy_approved_source(item, resolved_src, target)

        for item, _temp in staged:
            _revalidate_push_destination(item, ws_path)

        results: list[dict] = []
        for item, temp in staged:
            _reject_links(item.dest_file, "Push destination")
            overwritten = item.dest_file.is_file()
            backup_id = _backup_existing_destination(item.dest_file, conv_id=conv_id, run_id=run_id) if overwritten else None
            _replace_with_retry(temp, item.dest_file)
            results.append({
                "source": item.source_rel,
                "destination": str(item.dest_file),
                "bytes": item.source_size,
                "sha256": item.source_sha256,
                "overwritten": overwritten,
                "backup_id": backup_id,
            })
        return results
    finally:
        for _item, temp in staged:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
