"""Shared yt-dlp options for YouTube extraction."""

import io
from pathlib import Path
from typing import Any

from mcptube.config import settings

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