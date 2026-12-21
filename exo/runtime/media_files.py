"""Bounded media verification and exclusive workspace publication."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from exo.core.media_contract import MediaError, relative_path
from exo.runtime.image_generation import inspect_image

MAX_BYTES = 32 * 1024 * 1024
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".mp4": "video/mp4"}


def inspect(path):
    path = Path(path)
    if path.suffix.lower() not in MIME:
        raise MediaError("invalid_request", "Supported media encodings are PNG, JPEG, WebP, MP3, WAV and MP4")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if not 0 < len(raw) <= MAX_BYTES:
        raise MediaError("invalid_request", "Media must contain 1 byte to 32 MiB")
    metadata = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "mime": MIME[path.suffix.lower()]}
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        metadata.update(inspect_image(path))
    else:
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            raise MediaError("backend_unavailable", "ffprobe is required to verify audio/video files", status=503)
        if path.suffix.lower() == ".mp4" and (len(raw) < 12 or raw[4:8] != b"ftyp"):
            raise MediaError("invalid_request", "File is not an MP4 container")
        if path.suffix.lower() == ".wav" and (raw[:4] != b"RIFF" or raw[8:12] != b"WAVE"):
            raise MediaError("invalid_request", "File is not WAV audio")
        try:
            result = subprocess.run([ffprobe, "-v", "error", "-show_entries",
                                     "format=format_name,duration:stream=codec_type,codec_name,width,height",
                                     "-of", "json", str(path)], capture_output=True, timeout=10,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode or len(result.stdout) > 65536:
                raise ValueError()
            report = json.loads(result.stdout)
            duration = float(report["format"]["duration"])
            if not 0 < duration <= 600:
                raise ValueError()
            streams = report["streams"]
            if path.suffix.lower() == ".mp3" and ("mp3" not in report["format"]["format_name"]
                    or not any(s.get("codec_name") == "mp3" for s in streams)):
                raise ValueError()
            videos = [s for s in streams if s.get("codec_type") == "video"]
            if path.suffix.lower() == ".mp4":
                if not videos or any(s.get("width", 0) * s.get("height", 0) > 40_000_000 for s in videos):
                    raise ValueError()
                metadata.update(width=videos[0]["width"], height=videos[0]["height"])
            elif videos or not any(s.get("codec_type") == "audio" for s in streams):
                raise ValueError()
            metadata["duration_seconds"] = duration
        except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as exc:
            raise MediaError("collection_failed", "Media decoder could not verify the output") from exc
    return {**metadata, "verified": True}


def read_asset(workspace, asset):
    target = relative_path(workspace, asset["path"])
    with target.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != asset["sha256"]:
        raise MediaError("invalid_request", "Reference changed since asset registration; register it again")
    return raw


def publish(workspace, relative, raw):
    target = relative_path(workspace, relative)
    if not 0 < len(raw) <= MAX_BYTES:
        raise MediaError("collection_failed", "Output is empty or exceeds 32 MiB")
    target.parent.mkdir(parents=True, exist_ok=True)
    # An exclusive temporary file followed by a hard link makes publication
    # atomic and refuses collisions. Never replace an existing user file.
    import tempfile
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".loom-media-", suffix=target.suffix,
                                         delete=False) as handle:
            temp = Path(handle.name)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        metadata = inspect(temp)
        target = relative_path(workspace, relative)
        os.link(temp, target)
        return {**metadata, "path": target.relative_to(Path(workspace).resolve()).as_posix()}
    finally:
        if temp:
            temp.unlink(missing_ok=True)
