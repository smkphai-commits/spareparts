"""Robust local .env persistence for Windows deployments."""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import Mapping

from dotenv import set_key


def _replace_staged_file(staged: Path, path: Path) -> None:
    """Replace the target, retrying transient Windows access-denied errors."""
    last_error: PermissionError | None = None
    delays = (0.10, 0.25, 0.50, 0.75)
    for attempt, delay in enumerate(delays):
        try:
            os.replace(staged, path)
            return
        except PermissionError as exc:
            last_error = exc
            # Windows maps the read-only file attribute to the write bit.
            # Clear it before retrying, but do not alter other permissions.
            if path.exists():
                try:
                    os.chmod(path, path.stat().st_mode | stat.S_IWRITE)
                except OSError:
                    pass
            if attempt < len(delays) - 1:
                time.sleep(delay)

    raise PermissionError(
        f"Windows denied replacing '{path}' (WinError 5). The existing "
        ".env file was not replaced. Close any editor that has .env open, "
        "verify .env is not read-only, and grant the Windows account running "
        "Streamlit Modify permission on the application folder. Then restart "
        "Streamlit and try Save again."
    ) from last_error


def save_env_settings(env_path: str | Path, settings: Mapping[str, str]) -> None:
    """Apply several values to a dotenv file with one final replacement.

    Existing keys/comments/unrelated settings are preserved by using
    python-dotenv's set_key on a staged copy. On Windows, read-only attributes
    are cleared for the target if replacement is denied, and a few short
    retries allow temporary file-lock/antivirus scans to finish. If all
    attempts fail, the original file is left in place and a helpful error is
    raised.
    """
    path = Path(env_path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)

    fd, staged_name = tempfile.mkstemp(
        prefix=".env_settings_", suffix=".tmp", dir=str(path.parent)
    )
    os.close(fd)
    staged = Path(staged_name)
    try:
        if path.exists():
            shutil.copyfile(path, staged)
        else:
            staged.write_text("", encoding="utf-8")

        # The staging file must be writable even if the original .env was
        # inherited with a read-only attribute from a copied deployment.
        try:
            os.chmod(staged, staged.stat().st_mode | stat.S_IWRITE)
        except OSError:
            pass

        for key, value in settings.items():
            set_key(str(staged), str(key), str(value), quote_mode="always")

        _replace_staged_file(staged, path)
    finally:
        try:
            if staged.exists():
                staged.unlink()
        except OSError:
            pass


def remove_env_settings(path: str | Path, keys: set[str] | list[str] | tuple[str, ...]) -> list[str]:
    """Remove retired key assignments from a dotenv file, preserving all other lines.

    This is used for obsolete global mail recipient/schedule settings after their
    one-time migration into email profiles. Values are not logged or returned.
    """
    target = Path(path).resolve()
    if not target.exists():
        return []

    retired = {str(key).strip() for key in keys if str(key).strip()}
    if not retired:
        return []

    import re
    pattern = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
    original = target.read_text(encoding="utf-8-sig")
    kept_lines: list[str] = []
    removed: list[str] = []
    for line in original.splitlines(keepends=True):
        match = pattern.match(line)
        key = match.group(1) if match else None
        if key in retired:
            removed.append(key)
            continue
        kept_lines.append(line)

    if not removed:
        return []

    fd, staged_name = tempfile.mkstemp(
        prefix=".env_settings_", suffix=".tmp", dir=str(target.parent)
    )
    os.close(fd)
    staged = Path(staged_name)
    try:
        staged.write_text("".join(kept_lines), encoding="utf-8", newline="")
        try:
            os.chmod(staged, staged.stat().st_mode | stat.S_IWRITE)
        except OSError:
            pass
        _replace_staged_file(staged, target)
    finally:
        try:
            if staged.exists():
                staged.unlink()
        except OSError:
            pass
    return sorted(set(removed))
