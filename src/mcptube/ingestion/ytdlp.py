"""Shared yt-dlp options for YouTube extraction."""

import io
import logging
import time
from pathlib import Path
from typing import Any

import yt_dlp

from mcptube.config import settings

logger = logging.getLogger(__name__)

_TEMPORARY_ERRORS = ("The page needs to be reloaded", "HTTP Error 429", "HTTP Error 503")
_RETRY_DELAYS = (2, 5)

_JS_RUNTIMES = ("deno", "node", "quickjs", "bun")


def ytdlp_options(**overrides: Any) -> dict[str, Any]:
    """Build yt-dlp options with JS challenge runtimes and optional cookies."""
    options: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "js_runtimes": {runtime: {"path": None} for runtime in _JS_RUNTIMES},
    }
    cookiefile = settings.ytdlp_cookiefile
    if cookiefile:
        # Pass a text stream so yt-dlp can read and rewrite cookies in memory,
        # allowing the original cookies.txt to be mounted read-only.
        options["cookiefile"] = io.StringIO(
            Path(cookiefile).read_text(encoding="utf-8")
        )
    options.update(overrides)
    return options


def extract_info(url: str, options: dict[str, Any]) -> dict[str, Any] | None:
    """Fetch video info without downloading, retrying YouTube's temporary refusals."""
    for delay in (*_RETRY_DELAYS, None):
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                return ydl.extract_info(url, download=False)
        except yt_dlp.utils.DownloadError as e:
            if delay is None or not any(text in str(e) for text in _TEMPORARY_ERRORS):
                raise
            logger.info("Temporary YouTube error, retrying in %ss: %s", delay, e)
            time.sleep(delay)
            if isinstance(cookies := options.get("cookiefile"), io.StringIO):
                cookies.seek(0)
    return None
