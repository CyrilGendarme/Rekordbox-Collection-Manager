"""Build YouTube-check videos from audio tracks already stored on the radio VPS."""

from __future__ import annotations

import json
import logging
import os
import posixpath
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from src.core.radio_sync.actions import (
    _run_ssh_with_retry,
    VpsTarget,
)

logger = logging.getLogger(__name__)

MAX_VIDEO_SECONDS = 2 * 60 * 60
VALIDATION_DIR_NAME = ".radio_validation"
DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads"
AUDIO_EXTENSIONS = (".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac")
ProgressCallback = Callable[[str], None]


@dataclass
class ValidationResult:
    pending: int = 0
    rendered: list[str] = field(default_factory=list)
    downloaded: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)


def _upload_bytes(target: VpsTarget, remote_path: str, data: bytes) -> None:
    partial_path = remote_path + ".part"
    with target.connect() as client:
        with client.open_sftp() as sftp:
            with sftp.open(partial_path, "wb") as stream:
                stream.write(data)
    _run_ssh_with_retry(
        target,
        f"mv -f {shlex.quote(partial_path)} {shlex.quote(remote_path)}",
    )


def _download_file(target: VpsTarget, remote_path: str, local_path: Path) -> None:
    local_path.parent.mkdir(parents=True, exist_ok=True)
    partial_path = local_path.with_name(local_path.name + ".part")
    try:
        with target.connect() as client:
            with client.open_sftp() as sftp:
                sftp.get(remote_path, str(partial_path))
        os.replace(partial_path, local_path)
    except Exception:
        if partial_path.exists():
            partial_path.unlink()
        raise


def _remote_durations(target: VpsTarget) -> dict[str, float]:
    root = target.remote_dir.rstrip("/")
    quoted_root = shlex.quote(root)
    extensions = " -o ".join(
        f"-iname {shlex.quote(f'*{extension}')}" for extension in AUDIO_EXTENSIONS
    )
    command = (
        f"find {quoted_root} -type f \\( {extensions} \\) -print0 | "
        "while IFS= read -r -d '' file; do "
        f"duration=$(ffprobe -v error -show_entries format=duration "
        f"-of default=noprint_wrappers=1:nokey=1 \"$file\" 2>/dev/null); "
        "case \"$duration\" in ''|N/A) continue;; esac; "
        f"printf '%s\\t%s\\n' \"${{file#{root}/}}\" \"$duration\"; "
        "done"
    )
    output = _run_ssh_with_retry(target, command)
    durations: dict[str, float] = {}
    for line in output.splitlines():
        relative, separator, value = line.partition("\t")
        if not separator:
            continue
        try:
            duration = float(value)
        except ValueError:
            logger.warning("Ignoring invalid remote duration for %s: %s", relative, value)
            continue
        if duration > 0:
            durations[relative] = duration
    return durations


def _remote_absolute_dir(target: VpsTarget) -> str:
    """Resolve the configured remote directory from the VPS shell's cwd."""
    root = target.remote_dir.rstrip("/")
    output = _run_ssh_with_retry(
        target,
        f"cd {shlex.quote(root)} && pwd -P",
    ).strip()
    if not output or "\n" in output:
        raise RuntimeError(f"Could not resolve VPS radio directory: {target.remote_dir}")
    return output


def _read_manifest(target: VpsTarget, manifest_path: str) -> set[str]:
    try:
        output = _run_ssh_with_retry(target, f"cat {shlex.quote(manifest_path)}")
    except RuntimeError as exc:
        if "No such file" in str(exc):
            return set()
        raise
    try:
        value = json.loads(output)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid validation manifest on VPS: {exc}") from exc
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RuntimeError("Invalid validation manifest on VPS: expected a list of paths.")
    return set(value)


def _next_video_index(target: VpsTarget, validation_dir: str) -> int:
    output = _run_ssh_with_retry(
        target,
        f"find {shlex.quote(validation_dir)} -maxdepth 1 -type f "
        "-name 'validation_*.mp4' -printf '%f\\n'",
    )
    indices = []
    for name in output.splitlines():
        try:
            indices.append(int(name.removeprefix("validation_").removesuffix(".mp4")))
        except ValueError:
            continue
    return max(indices, default=0) + 1


def _remote_video_names(target: VpsTarget, validation_dir: str) -> list[str]:
    output = _run_ssh_with_retry(
        target,
        f"find {shlex.quote(validation_dir)} -maxdepth 1 -type f "
        "-name 'validation_*.mp4' -printf '%f\\n'",
    )
    return sorted(name for name in output.splitlines() if name)


def _concat_entry(remote_path: str) -> str:
    # ffmpeg concat files use single-quoted paths; escape the only special
    # character that can terminate such a quoted path.
    return "file '" + remote_path.replace("'", r"'\''") + "'\n"


def build_validation_videos(
    target: VpsTarget,
    progress: ProgressCallback | None = None,
    download_dir: Path | None = None,
) -> ValidationResult:
    """Render all remote audio not present in the persistent validation manifest."""
    report = progress or (lambda message: logger.info(message))
    local_download_dir = download_dir or DEFAULT_DOWNLOAD_DIR
    validation_dir = posixpath.join(target.remote_dir, VALIDATION_DIR_NAME)
    manifest_path = posixpath.join(validation_dir, "manifest.json")
    _run_ssh_with_retry(target, f"mkdir -p {shlex.quote(validation_dir)}")

    durations = _remote_durations(target)
    tried = _read_manifest(target, manifest_path)
    pending = sorted(path for path in durations if path not in tried)
    result = ValidationResult(pending=len(pending))
    report(f"{len(pending)} unvalidated track(s) found on the VPS.")
    absolute_root = _remote_absolute_dir(target)
    if pending:
        next_video_index = _next_video_index(target, validation_dir)
        batches: list[list[str]] = []
        current: list[str] = []
        current_duration = 0.0
        for relative in pending:
            duration = durations[relative]
            if duration > MAX_VIDEO_SECONDS:
                result.failed.append((relative, "Track is longer than the 2-hour video limit."))
                report(f"Skipped {relative}: longer than 2 hours.")
                continue
            if current and current_duration + duration > MAX_VIDEO_SECONDS:
                batches.append(current)
                current, current_duration = [], 0.0
            current.append(relative)
            current_duration += duration
        if current:
            batches.append(current)

        for batch in batches:
            output_name = f"validation_{next_video_index:03d}.mp4"
            next_video_index += 1
            output_path = posixpath.join(validation_dir, output_name)
            list_path = posixpath.join(validation_dir, f"{output_name}.concat.txt")
            content = "".join(
                _concat_entry(posixpath.join(absolute_root, relative))
                for relative in batch
            ).encode("utf-8")
            try:
                _upload_bytes(target, list_path, content)
                command = (
                    f"ffmpeg -y -v error -f concat -safe 0 -i {shlex.quote(list_path)} "
                    f"-f lavfi -i color=c=black:s=1280x720:r=1 "
                    f"-map 1:v:0 -map 0:a:0 -c:v libx264 -tune stillimage "
                    f"-pix_fmt yuv420p -c:a aac -b:a 192k -shortest "
                    f"{shlex.quote(output_path)} && rm -f {shlex.quote(list_path)}"
                )
                _run_ssh_with_retry(target, command)
                tried.update(batch)
                _upload_bytes(
                    target,
                    manifest_path,
                    json.dumps(sorted(tried), indent=2).encode("utf-8"),
                )
                result.rendered.append(output_name)
                report(f"Created {output_name} ({len(batch)} track(s)).")
            except Exception as exc:
                result.failed.append((output_name, str(exc)))
                report(f"FAILED {output_name}: {exc}")

    for output_name in _remote_video_names(target, validation_dir):
        local_path = local_download_dir / output_name
        if local_path.exists():
            continue
        try:
            _download_file(
                target,
                posixpath.join(absolute_root, VALIDATION_DIR_NAME, output_name),
                local_path,
            )
            result.downloaded.append(str(local_path))
            report(f"Downloaded {output_name} to {local_path}.")
        except Exception as exc:
            result.failed.append((output_name, f"Download failed: {exc}"))
            report(f"DOWNLOAD FAILED {output_name}: {exc}")
    return result
