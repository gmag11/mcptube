"""Tests for adding videos in the background."""

import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

from mcptube.config import settings
from mcptube.ingestion.queue import AlreadyQueuedError, IngestionQueue
from mcptube.ingestion.youtube import ExtractionError
from mcptube.llm import LLMClient
from mcptube.models import TranscriptSegment, Video
from mcptube.service import McpTubeService
from mcptube.storage.sqlite import SQLiteVideoRepository
from mcptube.wiki.engine import WikiEngine
from mcptube.wiki.storage import FileWikiRepository

URL = "https://youtu.be/"
EMPTY_WIKI = '{"video_summary": "S", "entities": [], "topics": [], "concepts": []}'


def _wait(condition):
    for _ in range(300):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _finished(queue):
    return all(job["status"] in ("done", "error") for job in queue.list())


def test_videos_are_added_one_at_a_time_and_failures_do_not_stop_the_queue():
    running, peak, gate = [], [], threading.Event()

    def ingest(url, text_only, on_progress):
        running.append(url)
        peak.append(len(running))
        on_progress("vision", 3, 10, "Title")
        gate.wait(3)
        running.remove(url)
        if url.endswith("b" * 11):
            raise ExtractionError("private video")
        return "warning" if text_only else None

    queue = IngestionQueue(ingest)
    queue.add(URL + "a" * 11)
    queue.add(URL + "b" * 11)
    queue.add(URL + "c" * 11, text_only=True)
    _wait(lambda: queue.list()[0]["total"] == 10)
    first, second, _ = queue.list()
    assert (first["status"], first["stage"], first["done"]) == ("running", "vision", 3)
    assert first["title"] == "Title"
    assert second["status"] == "queued"
    with pytest.raises(AlreadyQueuedError):
        queue.add(URL + "b" * 11)
    with pytest.raises(ExtractionError):
        queue.add("not a url")

    gate.set()
    _wait(lambda: _finished(queue))
    assert [(j["status"], j["message"]) for j in queue.list()] == [
        ("done", None), ("error", "private video"), ("done", "warning"),
    ]
    assert max(peak) == 1
    queue.add(URL + "b" * 11)  # can be retried once finished
    _wait(lambda: _finished(queue))


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "frames_dir", tmp_path / "frames")
    monkeypatch.setattr(settings, "auth_enabled", False)
    llm = MagicMock(spec=LLMClient)
    llm.available = True
    llm.classify.return_value = ["AI"]
    llm._complete.return_value = EMPTY_WIKI
    extractor = MagicMock()
    extractor.extract.side_effect = lambda url: Video(
        video_id=url[-11:], title="A video", channel="C",
        transcript=[TranscriptSegment(start=0, duration=1, text="Hi")],
    )
    vision = MagicMock()
    vision.describe_frames.return_value = []
    scenes = MagicMock()
    scenes.extract_scene_frames.return_value = [{}] * 7
    repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=str(tmp_path / "wiki.db"))
    return McpTubeService(
        repository=SQLiteVideoRepository(str(tmp_path / "videos.db")), extractor=extractor,
        wiki_engine=WikiEngine(repo, llm), llm_client=llm,
        scene_extractor=scenes, vision_describer=vision,
    )


@pytest.fixture
def client(service):
    from mcptube import server

    with (
        patch.object(server, "_get_service", return_value=service),
        TestClient(server.mcp.http_app()) as test_client,
    ):
        yield test_client


def test_service_reports_every_stage(service):
    stages = []
    service.add_video(URL + "a" * 11, on_progress=lambda *args: stages.append(args[:3]))
    assert list(dict.fromkeys(stages)) == [
        ("transcript", 0, 0), ("frames", 0, 0), ("vision", 0, 7), ("wiki", 0, 0),
    ]


def test_background_api(client, service):
    body = {"url": URL + "a" * 11, "background": True}
    started = client.post("/api/videos", json=body)
    assert started.status_code == 202
    assert started.json()["job"]["video_id"] == "a" * 11
    _wait(lambda: _finished(service.ingestion_queue))
    tasks = client.get("/api/tasks").json()
    assert (tasks["videos"][0]["status"], tasks["videos"][0]["message"]) == ("done", None)
    assert tasks["videos"][0]["title"] == "A video"
    assert tasks["translation"] == {"status": "idle"}
    assert client.get("/api/videos/" + "a" * 11).status_code == 200

    assert client.post("/api/videos", json=body).status_code == 409
    assert client.post("/api/videos", json={**body, "url": "nope"}).status_code == 422


def test_missing_wiki_is_reported(client, service):
    service._llm._complete.return_value = "not json"
    client.post("/api/videos", json={"url": URL + "a" * 11, "background": True})
    _wait(lambda: _finished(service.ingestion_queue))
    job = client.get("/api/tasks").json()["videos"][0]
    assert job["status"] == "done"
    assert "wiki pages could not be built" in job["message"]
