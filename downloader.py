"""
downloader.py – Core download engine using yt-dlp.

Responsibilities:
  • Fetch video metadata (title, channel, duration, thumbnail, resolutions)
  • Download video at a chosen resolution with automatic fallback
  • Download audio-only and convert to MP3 via FFmpeg
  • Retry with exponential back-off (up to MAX_RETRIES attempts)
  • Emit real-time progress through an optional callback
  • Categorise every error into a user-friendly message
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import yt_dlp

from logger import get_logger
from utils import (
    DOWNLOAD_DIR,
    add_history_entry,
    check_internet,
    find_ffmpeg,
    sanitize_filename,
    verify_download,
)

log = get_logger(__name__)

MAX_RETRIES      = 3
RETRY_BASE_DELAY = 2.0   # seconds; doubles each retry


# ══════════════════════════════════════════════════════════════════════════════
# Data containers
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class VideoInfo:
    """Metadata for a single YouTube video."""
    title:                 str
    channel:               str
    duration_seconds:      int
    thumbnail_url:         str
    webpage_url:           str
    available_resolutions: list[str] = field(default_factory=list)
    description:           str = ""

    @property
    def duration_str(self) -> str:
        """HH:MM:SS or MM:SS string."""
        s = self.duration_seconds
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


@dataclass
class DownloadResult:
    """Outcome returned by every public download function."""
    success:       bool
    file_path:     str = ""
    error_message: str = ""
    error_type:    str = ""   # "network" | "youtube" | "file" | "library" | "unknown"


# ══════════════════════════════════════════════════════════════════════════════
# Error categorisation
# ══════════════════════════════════════════════════════════════════════════════

def _categorise(exc: Exception) -> tuple[str, str]:
    """Map *exc* to ``(type_tag, user_message)``."""
    msg = str(exc).lower()

    # YouTube-level
    if any(k in msg for k in ("video unavailable", "private video", "has been removed")):
        return "youtube", "This video is unavailable (private, removed, or restricted)."
    if "age" in msg and "restrict" in msg:
        return "youtube", "This video is age-restricted and cannot be downloaded without sign-in."
    if "copyright" in msg or "has been blocked" in msg:
        return "youtube", "This video is blocked due to copyright restrictions."
    if "is a live" in msg or ("live" in msg and "stream" in msg):
        return "youtube", "Live streams cannot be downloaded directly."
    if "region" in msg or "not available in your country" in msg:
        return "youtube", "This video is geo-restricted and not available in your region."
    if "playlist" in msg:
        return "youtube", "Playlist URLs are not supported. Please use a single video URL."

    # Network
    if any(k in msg for k in ("network", "connection", "timeout", "dns", "socket", "ssl", "urlopen", "http error")):
        return "network", "Network error. Check your internet connection and try again."

    # File / disk
    if "permission" in msg or "access denied" in msg:
        return "file", "Permission denied. Cannot write to the downloads folder."
    if "no space" in msg or "disk full" in msg:
        return "file", "Disk full. Free up space and try again."

    # Library / FFmpeg
    if "ffmpeg" in msg or "ffprobe" in msg:
        return "library", "FFmpeg is required for this format. Install FFmpeg and try again."
    if "no formats" in msg or "requested format" in msg:
        return "library", "No downloadable format found for the selected quality."

    return "unknown", f"Unexpected error: {exc}"


# ══════════════════════════════════════════════════════════════════════════════
# Metadata fetch
# ══════════════════════════════════════════════════════════════════════════════

def fetch_video_info(url: str) -> VideoInfo:
    """Extract metadata for the video at *url* without downloading.

    Args:
        url: YouTube video URL.

    Returns:
        A populated :class:`VideoInfo`.

    Raises:
        ValueError:  Known, user-facing problems (unavailable, age-restricted …).
        RuntimeError: Unexpected yt-dlp failures.
    """
    log.info("Fetching info: %s", url)
    opts = {"quiet": True, "no_warnings": True, "skip_download": True}

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as exc:
        _, msg = _categorise(exc)
        raise ValueError(msg) from exc
    except Exception as exc:
        raise RuntimeError(f"Failed to fetch video info: {exc}") from exc

    if info is None:
        raise ValueError("Could not retrieve video information.")

    # Collect unique resolutions that have a real video stream
    seen: set[str] = set()
    resolutions: list[str] = []
    for fmt in info.get("formats", []):
        h = fmt.get("height")
        if h and fmt.get("vcodec", "none") != "none":
            label = f"{h}p"
            if label not in seen:
                seen.add(label)
                resolutions.append(label)
    resolutions.sort(key=lambda x: int(x.rstrip("p")))

    return VideoInfo(
        title                 = info.get("title", "Unknown Title"),
        channel               = info.get("uploader") or info.get("channel", "Unknown"),
        duration_seconds      = int(info.get("duration") or 0),
        thumbnail_url         = info.get("thumbnail", ""),
        webpage_url           = info.get("webpage_url", url),
        available_resolutions = resolutions,
        description           = (info.get("description") or "")[:500],
    )


# ══════════════════════════════════════════════════════════════════════════════
# Progress hook factory
# ══════════════════════════════════════════════════════════════════════════════

def _make_hook(cb: Optional[Callable[[dict], None]]) -> Callable[[dict], None]:
    """Wrap *cb* as a yt-dlp progress hook, normalising the data first."""

    def _fmt_speed(bps: float) -> str:
        if bps <= 0:   return "–"
        if bps >= 1e6: return f"{bps/1e6:.1f} MB/s"
        if bps >= 1e3: return f"{bps/1e3:.0f} KB/s"
        return f"{bps:.0f} B/s"

    def _fmt_eta(s: Optional[int]) -> str:
        if s is None or s < 0: return "–"
        m, sec = divmod(int(s), 60)
        h, m   = divmod(m, 60)
        if h:  return f"{h}h {m}m"
        if m:  return f"{m}m {sec}s"
        return f"{sec}s"

    def hook(d: dict) -> None:
        if cb is None:
            return
        status = d.get("status", "")
        if status == "downloading":
            total      = d.get("total_bytes") or d.get("total_bytes_estimate") or 1
            downloaded = d.get("downloaded_bytes", 0)
            cb({
                "status":   "downloading",
                "percent":  min(100.0, downloaded / total * 100),
                "speed":    _fmt_speed(d.get("speed") or 0),
                "eta":      _fmt_eta(d.get("eta")),
                "filename": d.get("filename", ""),
            })
        elif status == "finished":
            cb({"status": "finished", "percent": 100.0, "speed": "", "eta": ""})
        elif status == "error":
            cb({"status": "error",    "percent": 0.0,   "speed": "", "eta": ""})

    return hook


# ══════════════════════════════════════════════════════════════════════════════
# yt-dlp option builders
# ══════════════════════════════════════════════════════════════════════════════

def _video_opts(height: int, out_tmpl: str, ffmpeg: Optional[str], hook: Callable) -> dict:
    return {
        "format": (
            f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]"
            f"/bestvideo[height<={height}]+bestaudio"
            f"/best[height<={height}]"
            "/bestvideo+bestaudio/best"
        ),
        "outtmpl":              out_tmpl + ".%(ext)s",
        "merge_output_format":  "mp4",
        "ffmpeg_location":      ffmpeg,
        "progress_hooks":       [hook],
        "quiet":                True,
        "no_warnings":          True,
        "retries":              3,
        "fragment_retries":     5,
        "http_chunk_size":      10 * 1024 * 1024,
    }


def _audio_opts(out_tmpl: str, ffmpeg: Optional[str], hook: Callable) -> dict:
    return {
        "format":    "bestaudio/best",
        "outtmpl":   out_tmpl + ".%(ext)s",
        "postprocessors": [{
            "key":              "FFmpegExtractAudio",
            "preferredcodec":   "mp3",
            "preferredquality": "192",
        }],
        "ffmpeg_location": ffmpeg,
        "progress_hooks":  [hook],
        "quiet":           True,
        "no_warnings":     True,
        "retries":         3,
        "fragment_retries": 5,
    }


# ══════════════════════════════════════════════════════════════════════════════
# Internal download helper
# ══════════════════════════════════════════════════════════════════════════════

def _resolve_path(base: str, prefer_ext: str = "") -> str:
    """Find the actual file yt-dlp wrote (it appends the extension).

    Args:
        base:       Stem path without extension (as passed to outtmpl).
        prefer_ext: Try this extension first, e.g. '.mp3' for audio.
    """
    p = Path(base)
    if p.exists():
        return str(p)
    if prefer_ext:
        preferred = p.parent / (p.stem + prefer_ext)
        if preferred.exists():
            return str(preferred)
    _TEMP = {".part", ".ytdl", ".tmp"}
    matches = [m for m in sorted(p.parent.glob(f"{p.stem}.*")) if m.suffix not in _TEMP]
    return str(matches[0]) if matches else base


def _run_download(url: str, opts: dict, expected_base: str,
                  prefer_ext: str = "") -> DownloadResult:
    """Execute one yt-dlp download and verify the result."""
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
    except yt_dlp.utils.DownloadError as exc:
        etype, emsg = _categorise(exc)
        return DownloadResult(success=False, error_message=emsg, error_type=etype)
    except Exception as exc:
        etype, emsg = _categorise(exc)
        return DownloadResult(success=False, error_message=emsg, error_type=etype)

    actual = _resolve_path(expected_base, prefer_ext)
    ok, msg = verify_download(actual)
    if not ok:
        return DownloadResult(success=False, error_message=msg, error_type="file")
    return DownloadResult(success=True, file_path=actual)


# ══════════════════════════════════════════════════════════════════════════════
# Public API
# ══════════════════════════════════════════════════════════════════════════════

def download_video(
    url:               str,
    resolution:        str = "720p",
    progress_callback: Optional[Callable[[dict], None]] = None,
    video_info:        Optional[VideoInfo] = None,
) -> DownloadResult:
    """Download a YouTube video at *resolution* with retry + fallback.

    Args:
        url:               YouTube video URL.
        resolution:        Target quality, e.g. ``"720p"``.
        progress_callback: Optional function receiving progress dicts.
        video_info:        Pre-fetched VideoInfo to avoid a redundant network call.

    Returns:
        A :class:`DownloadResult`.
    """
    if not check_internet():
        return DownloadResult(success=False, error_message="No internet connection.", error_type="network")

    DOWNLOAD_DIR.mkdir(exist_ok=True)
    ffmpeg  = find_ffmpeg()
    height  = int(resolution.rstrip("p")) if resolution.endswith("p") else 720
    hook    = _make_hook(progress_callback)

    # Use pre-fetched info if provided, otherwise fetch (one network call only)
    if video_info is not None:
        title = video_info.title
        stem  = sanitize_filename(title)
    else:
        try:
            info  = fetch_video_info(url)
            title = info.title
            stem  = sanitize_filename(title)
        except Exception:
            title = "video"
            stem  = "video"

    out_base = str(DOWNLOAD_DIR / f"{stem}_{resolution}")
    opts     = _video_opts(height, out_base, ffmpeg, hook)

    last: DownloadResult = DownloadResult(success=False, error_message="Download did not start.")

    for attempt in range(1, MAX_RETRIES + 1):
        log.info("Video attempt %d/%d – %s @ %s", attempt, MAX_RETRIES, url, resolution)
        result = _run_download(url, opts, out_base)

        if result.success:
            add_history_entry(title, url, result.file_path, resolution)
            log.info("Video download succeeded: %s", result.file_path)
            return result

        last = result
        log.warning("Attempt %d failed (%s): %s", attempt, result.error_type, result.error_message)

        if result.error_type in {"youtube", "file"}:
            break                          # non-transient – no point retrying

        if attempt < MAX_RETRIES:
            delay = RETRY_BASE_DELAY * (2 ** (attempt - 1))
            log.info("Waiting %.1fs before retry…", delay)
            time.sleep(delay)

    # ── fallback: best available format ──────────────────────────────────────
    if last.error_type not in {"youtube", "file"}:
        log.info("Trying fallback (best available)…")
        fb_base = str(DOWNLOAD_DIR / f"{stem}_best")
        fb_opts = _video_opts(9999, fb_base, ffmpeg, hook)
        fb      = _run_download(url, fb_opts, fb_base)
        if fb.success:
            add_history_entry(title, url, fb.file_path, "best available")
            return fb

    return last


def download_audio(
    url:               str,
    progress_callback: Optional[Callable[[dict], None]] = None,
    video_info:        Optional[VideoInfo] = None,
) -> DownloadResult:
    """Download audio-only from *url* and convert to MP3 via FFmpeg.

    Args:
        url:               YouTube video URL.
        progress_callback: Optional function receiving progress dicts.
        video_info:        Pre-fetched VideoInfo to avoid a redundant network call.

    Returns:
        A :class:`DownloadResult`.
    """
    if not check_internet():
        return DownloadResult(success=False, error_message="No internet connection.", error_type="network")

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return DownloadResult(
            success=False,
            error_message="FFmpeg is required for MP3 downloads.\nInstall it from https://ffmpeg.org/download.html",
            error_type="library",
        )

    DOWNLOAD_DIR.mkdir(exist_ok=True)
    hook = _make_hook(progress_callback)

    # Use pre-fetched info if provided to avoid a second network round-trip
    if video_info is not None:
        title = video_info.title
        stem  = sanitize_filename(title)
    else:
        try:
            info  = fetch_video_info(url)
            title = info.title
            stem  = sanitize_filename(title)
        except Exception:
            title = "audio"
            stem  = "audio"

    out_base = str(DOWNLOAD_DIR / f"{stem}_audio")
    opts     = _audio_opts(out_base, ffmpeg, hook)

    last: DownloadResult = DownloadResult(success=False, error_message="Audio download did not start.")

    for attempt in range(1, MAX_RETRIES + 1):
        log.info("Audio attempt %d/%d – %s", attempt, MAX_RETRIES, url)
        # prefer_ext=.mp3 ensures we pick the converted file, not the .webm temp
        result = _run_download(url, opts, out_base, prefer_ext=".mp3")

        if result.success:
            add_history_entry(title, url, result.file_path, "MP3")
            log.info("Audio download succeeded: %s", result.file_path)
            return result

        last = result
        log.warning("Audio attempt %d failed (%s): %s", attempt, result.error_type, result.error_message)

        if result.error_type in {"youtube", "file", "library"}:
            break

        if attempt < MAX_RETRIES:
            delay = RETRY_BASE_DELAY * (2 ** (attempt - 1))
            log.info("Waiting %.1fs before retry…", delay)
            time.sleep(delay)

    return last
