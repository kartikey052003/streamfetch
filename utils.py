"""
utils.py – Utility helpers for YouTube Downloader.

Covers:
  • URL validation (format, YouTube domain, playlist detection)
  • Safe filename generation
  • FFmpeg detection & verification
  • Internet connectivity probe
  • Download history (JSON persistence)
  • Post-download file verification
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from logger import get_logger

log = get_logger(__name__)

# ── paths ──────────────────────────────────────────────────────────────────────
_BASE         = Path(__file__).parent
DOWNLOAD_DIR  = _BASE / "downloads"
HISTORY_FILE  = DOWNLOAD_DIR / "history.json"

# ── constants ──────────────────────────────────────────────────────────────────
_YT_DOMAINS = {
    "youtube.com", "www.youtube.com",
    "youtu.be", "m.youtube.com", "music.youtube.com",
}
_ILLEGAL = r'\/:*?"<>|'


# ══════════════════════════════════════════════════════════════════════════════
# URL helpers
# ══════════════════════════════════════════════════════════════════════════════

def is_valid_url(url: str) -> bool:
    """Return True if *url* has a valid http/https scheme and host."""
    try:
        p = urlparse(url.strip())
        return p.scheme in {"http", "https"} and bool(p.netloc)
    except Exception:
        return False


def is_youtube_url(url: str) -> bool:
    """Return True if *url* belongs to a recognised YouTube domain."""
    try:
        netloc = urlparse(url.strip()).netloc.lower()
        return netloc in _YT_DOMAINS or netloc.removeprefix("www.") in _YT_DOMAINS
    except Exception:
        return False


def is_playlist_url(url: str) -> bool:
    """Return True if *url* is a playlist (has list= but no v= param)."""
    try:
        params = parse_qs(urlparse(url.strip()).query)
        return "list" in params and "v" not in params
    except Exception:
        return False


# ══════════════════════════════════════════════════════════════════════════════
# Safe filename
# ══════════════════════════════════════════════════════════════════════════════

def sanitize_filename(name: str, max_len: int = 180) -> str:
    """Strip illegal characters and trim *name* to a filesystem-safe string.

    Args:
        name:    Raw title string.
        max_len: Maximum character length of the result.

    Returns:
        A clean filename string (no extension).
    """
    name = unicodedata.normalize("NFKC", name)
    for ch in _ILLEGAL:
        name = name.replace(ch, "_")
    name = re.sub(r"[\x00-\x1f\x7f]", "_", name)   # control chars
    name = re.sub(r"_+", "_", name).strip(" ._")    # collapse & trim
    return (name or "video")[:max_len]


# ══════════════════════════════════════════════════════════════════════════════
# FFmpeg
# ══════════════════════════════════════════════════════════════════════════════

def find_ffmpeg() -> Optional[str]:
    """Locate the ffmpeg executable.

    Checks PATH first, then common install locations.

    Returns:
        Absolute path string, or ``None`` if not found.
    """
    path = shutil.which("ffmpeg")
    if path:
        log.debug("ffmpeg via PATH: %s", path)
        return path

    for candidate in [
        Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
        Path(r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"),
        Path("/usr/local/bin/ffmpeg"),
        Path("/opt/homebrew/bin/ffmpeg"),
        Path("/usr/bin/ffmpeg"),
    ]:
        if candidate.is_file():
            log.debug("ffmpeg at fallback: %s", candidate)
            return str(candidate)

    log.warning("ffmpeg not found")
    return None


def verify_ffmpeg() -> tuple[bool, str]:
    """Check that FFmpeg is present and callable.

    Returns:
        ``(True, version_string)`` on success, ``(False, error_message)`` otherwise.
    """
    path = find_ffmpeg()
    if not path:
        return False, (
            "FFmpeg is not installed or not on PATH.\n"
            "MP3 downloads require FFmpeg.\n"
            "Get it at: https://ffmpeg.org/download.html"
        )
    try:
        r = subprocess.run([path, "-version"], capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            ver = (r.stdout.splitlines() or ["unknown"])[0]
            log.info("FFmpeg OK – %s", ver)
            return True, ver
        return False, f"FFmpeg exited with code {r.returncode}"
    except subprocess.TimeoutExpired:
        return False, "FFmpeg version check timed out."
    except Exception as exc:
        return False, f"FFmpeg check failed: {exc}"


# ══════════════════════════════════════════════════════════════════════════════
# Internet connectivity
# ══════════════════════════════════════════════════════════════════════════════

def check_internet(timeout: int = 5) -> bool:
    """Probe 8.8.8.8:53 to confirm internet is reachable."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(("8.8.8.8", 53))
        sock.close()
        return True
    except OSError:
        log.warning("Internet check failed")
        return False


# ══════════════════════════════════════════════════════════════════════════════
# Download history
# ══════════════════════════════════════════════════════════════════════════════

def _load_history() -> list[dict]:
    if not HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as exc:
        log.error("History load error: %s", exc)
        return []


def _save_history(history: list[dict]) -> None:
    HISTORY_FILE.parent.mkdir(exist_ok=True)
    try:
        HISTORY_FILE.write_text(
            json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except Exception as exc:
        log.error("History save error: %s", exc)


def add_history_entry(title: str, url: str, file_path: str, fmt: str = "") -> None:
    """Append a completed download record to history.json."""
    history = _load_history()
    history.append({
        "title":     title,
        "url":       url,
        "file_path": file_path,
        "format":    fmt,
        "date":      datetime.now().isoformat(timespec="seconds"),
    })
    _save_history(history)
    log.info("History saved: %s", title)


def get_history() -> list[dict]:
    """Return all history entries (oldest first)."""
    return _load_history()


def clear_history() -> None:
    """Delete all history entries."""
    _save_history([])
    log.info("History cleared")


# ══════════════════════════════════════════════════════════════════════════════
# File verification
# ══════════════════════════════════════════════════════════════════════════════

def verify_download(file_path: str) -> tuple[bool, str]:
    """Verify the downloaded file exists, is non-empty, and is readable.

    Returns:
        ``(True, info_message)`` or ``(False, error_message)``.
    """
    p = Path(file_path)
    if not p.exists():
        return False, f"File not found: {file_path}"
    size = p.stat().st_size
    if size == 0:
        return False, "Downloaded file is empty."
    try:
        with open(p, "rb") as fh:
            fh.read(16)
    except OSError as exc:
        return False, f"File not readable: {exc}"
    log.info("Verified %s (%.1f KB)", p.name, size / 1024)
    return True, f"OK – {size:,} bytes"
