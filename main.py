"""
main.py – Entry point for the YouTube Downloader application.

Run with:
    python main.py
"""

import sys
from pathlib import Path


def _check_dependencies() -> bool:
    """Verify required packages are installed BEFORE importing anything else."""
    missing = []
    for pkg, import_name in [
        ("customtkinter", "customtkinter"),
        ("yt_dlp",        "yt_dlp"),
        ("Pillow",        "PIL"),
        ("requests",      "requests"),
    ]:
        try:
            __import__(import_name)
        except ImportError:
            missing.append(pkg)

    if missing:
        print("=" * 60)
        print("ERROR: Missing dependencies. Run this to fix it:")
        print()
        print("    pip install -r requirements.txt")
        print()
        print("Missing:", ", ".join(missing))
        print("=" * 60)
        return False
    return True


def main() -> None:
    # ── dependency check FIRST – before any project imports ──────────────
    if not _check_dependencies():
        sys.exit(1)

    # Only import project modules after we know deps are present
    from pathlib import Path
    from logger import get_logger
    from utils import DOWNLOAD_DIR

    log = get_logger(__name__)
    log.info("YouTube Downloader starting…")

    # Ensure output folders exist
    DOWNLOAD_DIR.mkdir(exist_ok=True)
    Path("logs").mkdir(exist_ok=True)

    from gui import App
    app = App()
    app.mainloop()
    log.info("Application closed")


if __name__ == "__main__":
    main()
