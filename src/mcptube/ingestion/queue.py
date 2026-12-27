"""Background queue for adding videos, with progress for the dashboard."""

import logging
import threading
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any

from mcptube.ingestion.youtube import YouTubeExtractor

logger = logging.getLogger(__name__)

Progress = Callable[..., None]


class AlreadyQueuedError(Exception):
    """Raised when the video is already waiting or being added."""


class IngestionQueue:
    """Adds videos one at a time, so that they do not compete to update the same pages.

    Jobs are kept in memory: those not finished are lost if the server restarts.
    """

    _MAX_FINISHED = 20

    def __init__(self, ingest: Callable[..., str | None]) -> None:
        """Args:
        ingest: Adds a video given url, text_only and on_progress. Returns a warning, if any.
        """
        self._ingest = ingest
        self._lock = threading.Lock()
        self._jobs: list[dict[str, Any]] = []
        self._pending: deque[tuple[dict[str, Any], str, bool]] = deque()
        self._working = False

    def list(self) -> list[dict[str, Any]]:
        """Return recent jobs, oldest first."""
        with self._lock:
            return [dict(job) for job in self._jobs]

    def add(self, url: str, text_only: bool = False) -> dict[str, Any]:
        """Queue a video.

        Raises:
            ExtractionError: If the URL is not a YouTube video.
            AlreadyQueuedError: If the video is already in the queue.
        """
        video_id = YouTubeExtractor.parse_video_id(url)
        with self._lock:
            if any(
                job["video_id"] == video_id and job["status"] in ("queued", "running")
                for job in self._jobs
            ):
                raise AlreadyQueuedError(f"Video is already being added: {video_id}")
            job = {
                "id": uuid.uuid4().hex, "video_id": video_id, "title": None, "status": "queued",
                "stage": None, "done": 0, "total": 0, "message": None,
            }
            self._jobs.append(job)
            self._pending.append((job, url, text_only))
            if not self._working:
                self._working = True
                threading.Thread(target=self._work, name="video-ingestion", daemon=True).start()
            return dict(job)

    def _work(self) -> None:
        while True:
            with self._lock:
                if not self._pending:
                    self._working = False
                    return
                job, url, text_only = self._pending.popleft()
                job["status"] = "running"
            self._run(job, url, text_only)

    def _run(self, job: dict[str, Any], url: str, text_only: bool) -> None:
        def on_progress(
            stage: str, done: int = 0, total: int = 0, title: str | None = None
        ) -> None:
            if stage != job["stage"]:
                logger.info("Adding video %s: %s", job["video_id"], stage)
            with self._lock:
                job.update(stage=stage, done=done, total=total, title=title or job["title"])

        try:
            outcome = {
                "status": "done",
                "message": self._ingest(url, text_only=text_only, on_progress=on_progress),
            }
        except Exception as e:
            logger.exception("Could not add video %s", job["video_id"])
            outcome = {"status": "error", "message": str(e) or type(e).__name__}
        with self._lock:
            job.update(outcome)
            finished = [item for item in self._jobs if item["status"] in ("done", "error")]
            for old in finished[: -self._MAX_FINISHED]:
                self._jobs.remove(old)
        logger.info("Adding video %s: %s", job["video_id"], outcome["status"])
