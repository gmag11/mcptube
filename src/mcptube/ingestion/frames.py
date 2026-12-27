"""Frame extraction from YouTube videos via yt-dlp + ffmpeg."""

import logging
import subprocess
import threading
import time
from pathlib import Path

import yt_dlp

from mcptube.config import settings
from mcptube.ingestion.ytdlp import extract_info, ytdlp_options

logger = logging.getLogger(__name__)


class FrameExtractionError(Exception):
    """Raised when frame extraction fails."""


class FrameExtractor:
    """Extracts individual frames from YouTube videos.

    Uses yt-dlp to resolve direct stream URLs (ffmpeg cannot read
    YouTube page URLs directly), then ffmpeg to seek and extract
    a single frame. Frames are cached on disk to avoid re-extraction.
    """

    _STREAM_TTL = 3600  # YouTube stream URLs last about six hours
    _FAILURE_TTL = 60

    def __init__(self) -> None:
        self._streams: dict[str, tuple[str | FrameExtractionError, float]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def extract_frame(self, video_id: str, timestamp: float) -> Path:
        """Extract a single frame at the given timestamp.

        Args:
            video_id: YouTube video ID.
            timestamp: Time in seconds to extract frame at.

        Returns:
            Path to the extracted JPEG frame.

        Raises:
            FrameExtractionError: If extraction fails.
        """
        # Check cache first
        cache_path = self._cache_path(video_id, timestamp)
        if cache_path.exists():
            logger.info("Frame cache hit: %s", cache_path)
            return cache_path

        stream_url, reused = self._stream_url(video_id)
        try:
            self._extract_with_ffmpeg(stream_url, timestamp, cache_path)
        except FrameExtractionError:
            if not reused:
                raise
            # The remembered URL may no longer be valid.
            stream_url, _ = self._stream_url(video_id, rejected=stream_url)
            self._extract_with_ffmpeg(stream_url, timestamp, cache_path)

        return cache_path

    def _stream_url(self, video_id: str, rejected: str | None = None) -> tuple[str, bool]:
        """Return the video's stream URL and whether it was already known.

        A report needs dozens of frames from the same video. Asking YouTube for each
        one, often in parallel, is slow and gets the server temporarily refused, so
        results are shared, and failures are remembered for a short while.
        """
        with self._guard:
            lock = self._locks.setdefault(video_id, threading.Lock())
        with lock:
            known = self._streams.get(video_id)
            if known and time.monotonic() < known[1] and known[0] != rejected:
                if isinstance(known[0], FrameExtractionError):
                    raise FrameExtractionError(str(known[0]))
                return known[0], True
            try:
                url = self._resolve_stream_url(video_id)
            except FrameExtractionError as e:
                self._streams[video_id] = (e, time.monotonic() + self._FAILURE_TTL)
                raise
            self._streams[video_id] = (url, time.monotonic() + self._STREAM_TTL)
            return url, False

    def _resolve_stream_url(self, video_id: str) -> str:
        """Resolve a direct stream URL from a YouTube video ID."""
        url = f"https://www.youtube.com/watch?v={video_id}"
        ydl_opts = ytdlp_options(
            format="best[ext=mp4]/best",
            skip_download=True,
        )
        try:
            info = extract_info(url, ydl_opts)
            if info is None:
                raise FrameExtractionError(f"yt-dlp returned no info for: {video_id}")
            stream_url = info.get("url")
            if not stream_url:
                raise FrameExtractionError(f"No stream URL resolved for: {video_id}")
            return stream_url
        except yt_dlp.utils.DownloadError as e:
            raise FrameExtractionError(f"Failed to resolve stream URL: {e}") from e

    def _extract_with_ffmpeg(self, stream_url: str, timestamp: float, output: Path) -> None:
        """Use ffmpeg to seek and extract a single JPEG frame."""
        output.parent.mkdir(parents=True, exist_ok=True)

        cmd = [
            "ffmpeg",
            "-ss", str(timestamp),
            "-i", stream_url,
            "-frames:v", "1",
            "-q:v", "2",
            "-y",
            str(output),
        ]

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode != 0 or not output.exists():
                raise FrameExtractionError(
                    f"ffmpeg failed (code {result.returncode}): {result.stderr[:200]}"
                )
            logger.info("Frame extracted: %s", output)
        except subprocess.TimeoutExpired:
            raise FrameExtractionError(f"ffmpeg timed out extracting frame at {timestamp}s")
        except FileNotFoundError:
            raise FrameExtractionError(
                "ffmpeg not found. Install it: https://ffmpeg.org/download.html"
            )

    @staticmethod
    def _cache_path(video_id: str, timestamp: float) -> Path:
        """Generate a deterministic cache path for a frame."""
        settings.frames_dir.mkdir(parents=True, exist_ok=True)
        return settings.frames_dir / f"{video_id}_{timestamp:.2f}.jpg"
