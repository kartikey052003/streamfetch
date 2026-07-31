"""
gui.py – CustomTkinter GUI for YouTube Downloader.

Layout (top → bottom):
  ┌──────────────────────────────────────────────────┐
  │  Header: URL entry + Fetch button                 │
  ├────────────────┬─────────────────────────────────┤
  │  Thumbnail     │  Title / Channel / Duration      │
  │                │  Resolution picker               │
  │                │  Download Video  /  Download MP3 │
  ├────────────────┴─────────────────────────────────┤
  │  Progress bar  │  %  │  Speed  │  ETA             │
  ├──────────────────────────────────────────────────┤
  │  Status message                                   │
  ├──────────────────────────────────────────────────┤
  │  Download History (scrollable)                    │
  └──────────────────────────────────────────────────┘
"""

from __future__ import annotations

import io
import os
import platform
import subprocess
import threading
from pathlib import Path
from tkinter import messagebox
from typing import Optional

import customtkinter as ctk
import requests
from PIL import Image

from downloader import download_audio, download_video, fetch_video_info, VideoInfo
from logger import get_logger
from utils import (
    check_internet,
    get_history,
    is_playlist_url,
    is_valid_url,
    is_youtube_url,
    verify_ffmpeg,
)

log = get_logger(__name__)

# ── appearance ─────────────────────────────────────────────────────────────────
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

# Colour palette
C_GREEN  = "#1DB954"
C_RED    = "#E5534B"
C_AMBER  = "#F0A500"
C_BLUE   = "#4A9EFF"
C_PURPLE = "#8B5CF6"
C_GREY   = "#8B8B8B"

RESOLUTIONS = ["144p", "240p", "360p", "480p", "720p", "1080p"]


class App(ctk.CTk):
    """Root application window."""

    def __init__(self) -> None:
        super().__init__()
        self.title("YouTube Downloader")
        self.geometry("880x740")
        self.minsize(720, 620)

        self._info:        Optional[VideoInfo] = None
        self._downloading: bool                = False

        self._build_ui()
        self._check_ffmpeg_async()
        log.info("App started")

    # ══════════════════════════════════════════════════════════════════════
    # UI construction
    # ══════════════════════════════════════════════════════════════════════

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(4, weight=1)   # history expands

        self._build_header()
        self._build_info_panel()
        self._build_progress_panel()
        self._build_status_bar()
        self._build_history_panel()

    # ── header ─────────────────────────────────────────────────────────────
    def _build_header(self) -> None:
        f = ctk.CTkFrame(self, corner_radius=10)
        f.grid(row=0, column=0, padx=16, pady=(16, 6), sticky="ew")
        f.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            f, text="YouTube Downloader",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).grid(row=0, column=0, columnspan=2, pady=(14, 6))

        self._url_var = ctk.StringVar()
        self._url_entry = ctk.CTkEntry(
            f, textvariable=self._url_var,
            placeholder_text="Paste a YouTube URL here and press Enter or click Fetch…",
            height=40, font=ctk.CTkFont(size=13),
        )
        self._url_entry.grid(row=1, column=0, padx=(14, 6), pady=(0, 14), sticky="ew")
        self._url_entry.bind("<Return>", lambda _e: self._on_fetch())

        self._fetch_btn = ctk.CTkButton(
            f, text="Fetch Info", width=120, height=40,
            fg_color=C_BLUE, hover_color="#2563EB",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_fetch,
        )
        self._fetch_btn.grid(row=1, column=1, padx=(0, 14), pady=(0, 14))

    # ── video info panel ───────────────────────────────────────────────────
    def _build_info_panel(self) -> None:
        f = ctk.CTkFrame(self, corner_radius=10)
        f.grid(row=1, column=0, padx=16, pady=6, sticky="ew")
        f.grid_columnconfigure(1, weight=1)

        # thumbnail placeholder
        self._thumb_label = ctk.CTkLabel(f, text="No\nThumbnail", width=176, height=99,
                                         corner_radius=6, fg_color="#1a1a2e")
        self._thumb_label.grid(row=0, column=0, rowspan=5, padx=14, pady=14, sticky="nw")

        # text fields
        self._var_title = ctk.StringVar(value="–")
        self._var_ch    = ctk.StringVar(value="–")
        self._var_dur   = ctk.StringVar(value="–")

        ctk.CTkLabel(f, textvariable=self._var_title,
                     font=ctk.CTkFont(size=15, weight="bold"),
                     wraplength=530, justify="left",
                     ).grid(row=0, column=1, padx=8, pady=(14, 2), sticky="w")

        ctk.CTkLabel(f, textvariable=self._var_ch,
                     font=ctk.CTkFont(size=12), text_color=C_GREY,
                     ).grid(row=1, column=1, padx=8, sticky="w")

        ctk.CTkLabel(f, textvariable=self._var_dur,
                     font=ctk.CTkFont(size=12), text_color=C_GREY,
                     ).grid(row=2, column=1, padx=8, sticky="w")

        # resolution picker
        res_row = ctk.CTkFrame(f, fg_color="transparent")
        res_row.grid(row=3, column=1, padx=8, pady=(10, 4), sticky="w")

        ctk.CTkLabel(res_row, text="Resolution:", font=ctk.CTkFont(size=12)).pack(side="left", padx=(0, 8))
        self._var_res = ctk.StringVar(value="720p")
        self._res_menu = ctk.CTkOptionMenu(
            res_row, variable=self._var_res, values=RESOLUTIONS,
            width=110, state="disabled",
        )
        self._res_menu.pack(side="left")

        # download buttons
        btn_row = ctk.CTkFrame(f, fg_color="transparent")
        btn_row.grid(row=4, column=1, padx=8, pady=(4, 14), sticky="w")

        self._btn_video = ctk.CTkButton(
            btn_row, text="⬇  Download Video", width=170, height=38,
            fg_color=C_GREEN, hover_color="#15803D",
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled", command=self._on_download_video,
        )
        self._btn_video.pack(side="left", padx=(0, 12))

        self._btn_audio = ctk.CTkButton(
            btn_row, text="🎵  Download MP3", width=160, height=38,
            fg_color=C_PURPLE, hover_color="#6D28D9",
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled", command=self._on_download_audio,
        )
        self._btn_audio.pack(side="left")

    # ── progress panel ─────────────────────────────────────────────────────
    def _build_progress_panel(self) -> None:
        f = ctk.CTkFrame(self, corner_radius=10)
        f.grid(row=2, column=0, padx=16, pady=6, sticky="ew")
        f.grid_columnconfigure(0, weight=1)

        self._progress = ctk.CTkProgressBar(f, height=18, corner_radius=8)
        self._progress.set(0)
        self._progress.grid(row=0, column=0, padx=14, pady=(14, 6), sticky="ew")

        stats = ctk.CTkFrame(f, fg_color="transparent")
        stats.grid(row=1, column=0, padx=14, pady=(0, 14), sticky="ew")
        stats.grid_columnconfigure((0, 1, 2), weight=1)

        self._var_pct   = ctk.StringVar(value="0%")
        self._var_speed = ctk.StringVar(value="–")
        self._var_eta   = ctk.StringVar(value="–")

        for col, (lbl, var) in enumerate([
            ("Progress", self._var_pct),
            ("Speed",    self._var_speed),
            ("ETA",      self._var_eta),
        ]):
            cell = ctk.CTkFrame(stats, fg_color="transparent")
            cell.grid(row=0, column=col, sticky="ew")
            ctk.CTkLabel(cell, text=lbl, font=ctk.CTkFont(size=11), text_color=C_GREY).pack()
            ctk.CTkLabel(cell, textvariable=var, font=ctk.CTkFont(size=13, weight="bold")).pack()

    # ── status bar ─────────────────────────────────────────────────────────
    def _build_status_bar(self) -> None:
        self._var_status = ctk.StringVar(value="Ready – paste a URL above to get started.")
        self._lbl_status = ctk.CTkLabel(
            self, textvariable=self._var_status,
            font=ctk.CTkFont(size=12), text_color=C_GREY, anchor="w",
        )
        self._lbl_status.grid(row=3, column=0, padx=18, pady=2, sticky="w")

    # ── history panel ──────────────────────────────────────────────────────
    def _build_history_panel(self) -> None:
        f = ctk.CTkFrame(self, corner_radius=10)
        f.grid(row=4, column=0, padx=16, pady=(4, 16), sticky="nsew")
        f.grid_columnconfigure(0, weight=1)
        f.grid_rowconfigure(1, weight=1)

        hdr = ctk.CTkFrame(f, fg_color="transparent")
        hdr.grid(row=0, column=0, padx=12, pady=(10, 4), sticky="ew")
        hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(hdr, text="Download History",
                     font=ctk.CTkFont(size=13, weight="bold")).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            hdr, text="Refresh", width=80, height=28,
            fg_color=C_GREY, hover_color="#555",
            command=self._refresh_history,
        ).grid(row=0, column=1)

        self._history_frame = ctk.CTkScrollableFrame(f, height=150)
        self._history_frame.grid(row=1, column=0, padx=10, pady=(0, 10), sticky="nsew")
        self._history_frame.grid_columnconfigure(0, weight=1)

        self._refresh_history()

    # ══════════════════════════════════════════════════════════════════════
    # Event handlers
    # ══════════════════════════════════════════════════════════════════════

    def _on_fetch(self) -> None:
        url = self._url_var.get().strip()
        if not url:
            self._status("Please enter a YouTube URL.", C_RED); return
        if not is_valid_url(url):
            self._status("Invalid URL – must start with https://", C_RED); return
        if not is_youtube_url(url):
            self._status("Not a YouTube URL.", C_RED); return
        if is_playlist_url(url):
            self._status("Playlists not supported – paste a single video URL.", C_AMBER); return
        if not check_internet():
            self._status("No internet connection detected.", C_RED); return

        self._lock_buttons()
        self._status("Fetching video info…", C_BLUE)
        threading.Thread(target=self._worker_fetch, args=(url,), daemon=True).start()

    def _worker_fetch(self, url: str) -> None:
        try:
            info = fetch_video_info(url)
            self.after(0, self._apply_info, info)
        except (ValueError, RuntimeError) as exc:
            self.after(0, self._status, str(exc), C_RED)
            self.after(0, self._unlock_buttons, False)
        except Exception as exc:
            log.exception("Unexpected fetch error")
            self.after(0, self._status, f"Unexpected error: {exc}", C_RED)
            self.after(0, self._unlock_buttons, False)

    def _apply_info(self, info: VideoInfo) -> None:
        self._info = info
        self._var_title.set(info.title)
        self._var_ch.set(f"📺  {info.channel}")
        self._var_dur.set(f"⏱  {info.duration_str}")

        avail = info.available_resolutions or RESOLUTIONS
        self._res_menu.configure(values=avail)
        self._var_res.set("720p" if "720p" in avail else avail[-1])
        self._res_menu.configure(state="normal")

        self._unlock_buttons(True)
        self._status("Video info loaded – choose a quality and click Download.", C_GREEN)

        if info.thumbnail_url:
            threading.Thread(target=self._load_thumb, args=(info.thumbnail_url,), daemon=True).start()

    def _load_thumb(self, url: str) -> None:
        try:
            resp = requests.get(url, timeout=10)
            resp.raise_for_status()
            img = Image.open(io.BytesIO(resp.content)).resize((176, 99), Image.LANCZOS)
            ctk_img = ctk.CTkImage(light_image=img, dark_image=img, size=(176, 99))
            # Keep strong reference on the label itself to prevent garbage collection
            def _apply(image: ctk.CTkImage) -> None:
                self._thumb_label.configure(image=image, text="")
                self._thumb_label._ctk_image = image   # prevent GC
            self.after(0, _apply, ctk_img)
        except Exception as exc:
            log.debug("Thumbnail error: %s", exc)

    def _on_download_video(self) -> None:
        if self._info is None or self._downloading:
            return
        self._start_download("video", self._var_res.get())

    def _on_download_audio(self) -> None:
        if self._info is None or self._downloading:
            return
        ok, msg = verify_ffmpeg()
        if not ok:
            messagebox.showerror("FFmpeg Required", msg)
            return
        self._start_download("audio")

    def _start_download(self, mode: str, resolution: str = "720p") -> None:
        self._downloading = True
        self._lock_buttons()
        self._reset_progress()
        url = self._info.webpage_url  # type: ignore[union-attr]
        label = f"{resolution} video" if mode == "video" else "MP3 audio"
        self._status(f"Downloading {label}…", C_BLUE)
        threading.Thread(
            target=self._worker_download, args=(url, mode, resolution), daemon=True
        ).start()

    def _worker_download(self, url: str, mode: str, resolution: str) -> None:
        def cb(data: dict) -> None:
            self.after(0, self._on_progress, data)

        try:
            if mode == "video":
                result = download_video(url, resolution, progress_callback=cb, video_info=self._info)
            else:
                result = download_audio(url, progress_callback=cb, video_info=self._info)
        except Exception as exc:
            log.exception("Download worker crash")
            self.after(0, self._finish_download, False, "", f"Unexpected error: {exc}")
            return

        self.after(0, self._finish_download, result.success, result.file_path, result.error_message)

    def _finish_download(self, ok: bool, file_path: str, err: str) -> None:
        self._downloading = False
        self._unlock_buttons(self._info is not None)
        self._refresh_history()

        if ok:
            self._progress.set(1.0)
            self._var_pct.set("100%")
            self._status("✅  Download complete!", C_GREEN)
            folder = str(Path(file_path).parent)
            if messagebox.askyesno("Done!", f"Saved to:\n{file_path}\n\nOpen downloads folder?"):
                self._open_folder(folder)
        else:
            self._status(f"❌  {err}", C_RED)
            messagebox.showerror("Download Failed", err)

    # ══════════════════════════════════════════════════════════════════════
    # Progress updates
    # ══════════════════════════════════════════════════════════════════════

    def _on_progress(self, data: dict) -> None:
        status = data.get("status", "")
        if status == "downloading":
            pct = data.get("percent", 0.0)
            self._progress.set(pct / 100)
            self._var_pct.set(f"{pct:.1f}%")
            self._var_speed.set(data.get("speed", "–"))
            self._var_eta.set(data.get("eta", "–"))
        elif status == "finished":
            self._progress.set(0.97)
            self._var_pct.set("Processing…")
            self._status("Post-processing with FFmpeg…", C_AMBER)

    def _reset_progress(self) -> None:
        self._progress.set(0)
        self._var_pct.set("0%")
        self._var_speed.set("–")
        self._var_eta.set("–")

    # ══════════════════════════════════════════════════════════════════════
    # History
    # ══════════════════════════════════════════════════════════════════════

    def _refresh_history(self) -> None:
        for w in self._history_frame.winfo_children():
            w.destroy()

        entries = list(reversed(get_history()))
        if not entries:
            ctk.CTkLabel(self._history_frame, text="No downloads yet.",
                         text_color=C_GREY, font=ctk.CTkFont(size=12)).grid(pady=10)
            return

        for i, e in enumerate(entries):
            row = ctk.CTkFrame(self._history_frame, corner_radius=6)
            row.grid(row=i, column=0, pady=3, sticky="ew")
            row.grid_columnconfigure(0, weight=1)

            ctk.CTkLabel(row, text=e.get("title", "?")[:65],
                         font=ctk.CTkFont(size=12, weight="bold"),
                         ).grid(row=0, column=0, padx=10, pady=(5, 1), sticky="w")
            ctk.CTkLabel(row,
                         text=f"{e.get('format','?')}  ·  {e.get('date','?')[:10]}",
                         font=ctk.CTkFont(size=11), text_color=C_GREY,
                         ).grid(row=1, column=0, padx=10, pady=(0, 5), sticky="w")
            ctk.CTkButton(
                row, text="📁", width=34, height=28,
                fg_color="transparent", hover_color="#333",
                command=lambda fp=e.get("file_path", ""): self._open_folder(str(Path(fp).parent)),
            ).grid(row=0, column=1, rowspan=2, padx=8)

    # ══════════════════════════════════════════════════════════════════════
    # Helpers
    # ══════════════════════════════════════════════════════════════════════

    def _open_folder(self, folder: str) -> None:
        """Open a folder in the system file explorer (cross-platform)."""
        try:
            if platform.system() == "Windows":
                os.startfile(folder)          # opens Explorer
            elif platform.system() == "Darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception as exc:
            log.warning("Could not open folder %s: %s", folder, exc)
            messagebox.showinfo("Downloads folder", folder)

    def _status(self, msg: str, color: str = C_GREY) -> None:
        self._var_status.set(msg)
        self._lbl_status.configure(text_color=color)
        log.debug("Status: %s", msg)

    def _lock_buttons(self) -> None:
        for btn in (self._fetch_btn, self._btn_video, self._btn_audio):
            btn.configure(state="disabled")

    def _unlock_buttons(self, has_info: bool) -> None:
        self._fetch_btn.configure(state="normal")
        state = "normal" if has_info else "disabled"
        self._btn_video.configure(state=state)
        self._btn_audio.configure(state=state)

    def _check_ffmpeg_async(self) -> None:
        def _check() -> None:
            ok, _ = verify_ffmpeg()
            if not ok:
                self.after(0, self._status,
                           "⚠️  FFmpeg not found – MP3 downloads will be unavailable.", C_AMBER)
        threading.Thread(target=_check, daemon=True).start()
