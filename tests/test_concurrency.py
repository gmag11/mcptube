"""The web server uses the stores from several worker threads at once."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
import yt_dlp

from mcptube.ingestion import ytdlp
from mcptube.ingestion.frames import FrameExtractionError, FrameExtractor
from mcptube.models import Video
from mcptube.storage.sqlite import SQLiteVideoRepository
from mcptube.wiki.models import TopicPage
from mcptube.wiki.storage import FileWikiRepository


def _hammer(function, calls=4000, workers=12):
    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(function, range(calls)))


def test_video_repository_is_safe_across_threads(tmp_path):
    repo = SQLiteVideoRepository(str(tmp_path / "videos.db"))
    for index in range(20):
        repo.save(Video(video_id=f"video{index}", title="T", channel="C"))
    assert all(_hammer(lambda i: repo.exists(f"video{i % 20}")))
    assert all(
        video.video_id == f"video{i % 20}"
        for i, video in enumerate(_hammer(lambda i: repo.get(f"video{i % 20}")))
    )


def test_wiki_repository_is_safe_across_threads(tmp_path):
    repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=str(tmp_path / "wiki.db"))

    def use(index):
        slug = f"topic-{index % 10}"
        if index % 20 < 10:
            repo.save_page(TopicPage(slug=slug, title=f"Subject {index % 10}", synthesis="x"))
            return True
        return isinstance(repo.search("subject"), list)

    assert all(_hammer(use, calls=200, workers=8))
    assert len(repo.list_pages()) == 10


@pytest.fixture
def frames(tmp_path):
    extractor = FrameExtractor()
    with (
        patch.object(FrameExtractor, "_cache_path", lambda _s, v, t: tmp_path / f"{v}_{t}.jpg"),
        patch.object(FrameExtractor, "_extract_with_ffmpeg") as ffmpeg,
    ):
        yield extractor, ffmpeg


def test_parallel_frames_ask_youtube_once(frames):
    extractor, ffmpeg = frames

    def resolve(_video_id):
        time.sleep(0.02)
        return "https://stream/1"

    with patch.object(FrameExtractor, "_resolve_stream_url", side_effect=resolve) as resolver:
        _hammer(lambda i: extractor.extract_frame("vid", i), calls=20)
    assert resolver.call_count == 1
    assert ffmpeg.call_count == 20


def test_refused_video_is_not_requested_for_every_frame(frames):
    extractor, _ = frames
    error = FrameExtractionError("reload")
    with patch.object(FrameExtractor, "_resolve_stream_url", side_effect=error) as resolver:
        for timestamp in range(10):
            with pytest.raises(FrameExtractionError, match="reload"):
                extractor.extract_frame("vid", timestamp)
        assert resolver.call_count == 1
        extractor._FAILURE_TTL = 0
        extractor._streams.clear()
        for timestamp in range(2):
            with pytest.raises(FrameExtractionError):
                extractor.extract_frame("vid", timestamp)
        assert resolver.call_count == 3


def test_expired_stream_url_is_replaced(frames):
    extractor, ffmpeg = frames
    with patch.object(
        FrameExtractor, "_resolve_stream_url", side_effect=["https://old", "https://new"]
    ):
        extractor.extract_frame("vid", 1)
        ffmpeg.side_effect = [FrameExtractionError("403"), None]
        extractor.extract_frame("vid", 2)
    assert [call.args[0] for call in ffmpeg.call_args_list] == [
        "https://old", "https://old", "https://new",
    ]


@pytest.mark.parametrize(
    ("message", "attempts"), [("The page needs to be reloaded.", 3), ("Private video", 1)]
)
def test_only_temporary_youtube_errors_are_retried(monkeypatch, message, attempts):
    monkeypatch.setattr(ytdlp, "_RETRY_DELAYS", (0, 0))
    with patch.object(yt_dlp, "YoutubeDL") as youtube:
        extract = youtube.return_value.__enter__.return_value.extract_info
        youtube.return_value.__exit__.return_value = False
        extract.side_effect = yt_dlp.utils.DownloadError(message)
        with pytest.raises(yt_dlp.utils.DownloadError):
            ytdlp.extract_info("https://youtu.be/x", {})
    assert extract.call_count == attempts


def test_connections_are_not_shared_between_threads(tmp_path):
    repo = SQLiteVideoRepository(str(tmp_path / "videos.db"))
    other = []
    thread = threading.Thread(target=lambda: other.append(repo._conn))
    thread.start()
    thread.join()
    assert other[0] is not repo._conn
    assert repo._conn is repo._conn
