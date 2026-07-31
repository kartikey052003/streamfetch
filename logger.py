"""
logger.py – Centralized logging for YouTube Downloader.

Every module imports:
    from logger import get_logger
    log = get_logger(__name__)
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_LOG_DIR  = Path(__file__).parent / "logs"
_LOG_FILE = _LOG_DIR / "app.log"
_FMT      = "%(asctime)s | %(levelname)-8s | %(name)-28s | %(message)s"
_DATE_FMT = "%Y-%m-%d %H:%M:%S"


def _bootstrap() -> None:
    root = logging.getLogger()
    if root.handlers:
        return
    _LOG_DIR.mkdir(exist_ok=True)
    root.setLevel(logging.DEBUG)

    fh = RotatingFileHandler(
        _LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(_FMT, _DATE_FMT))
    root.addHandler(fh)

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter(_FMT, _DATE_FMT))
    root.addHandler(ch)


_bootstrap()


def get_logger(name: str) -> logging.Logger:
    """Return a named logger.

    Args:
        name: Typically ``__name__`` of the calling module.
    """
    return logging.getLogger(name)
