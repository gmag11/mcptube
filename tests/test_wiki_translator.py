"""Tests for translating existing wiki pages."""

import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from mcptube.cli import app
from mcptube.config import settings
from mcptube.llm import LLMClient, LLMError
from mcptube.models import Video
from mcptube.service import McpTubeService
from mcptube.storage.sqlite import SQLiteVideoRepository
from mcptube.wiki.engine import WikiEngine
from mcptube.wiki.models import (
    EntityPage,
    FrameDescription,
    TopicPage,
    VideoContribution,
    VideoPage,
)
from mcptube.wiki.storage import FileWikiRepository


def _translate(prompt, max_tokens=0):
    """Fake LLM: prefixes every requested value."""
    payload = json.loads(prompt[prompt.index("\n{") : prompt.index("\n}") + 2])
    return json.dumps({key: f"ES {text}" for key, text in payload.items()})


def _contribution(content="Said", language=""):
    return VideoContribution(
        video_id="vid", title="Video title", channel="C", content=content, language=language
    )


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "language", "Spanish")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "frames_dir", tmp_path / "frames")
    monkeypatch.setattr(settings, "auth_enabled", False)
    llm = MagicMock(spec=LLMClient)
    llm.available = True
    llm._complete.side_effect = _translate
    repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=":memory:")
    repo.save_page(VideoPage(
        slug="video-vid", title="Video title", video_id="vid", summary="Summary",
        key_timestamps={"00:10": "Intro"}, transcript="[00:10] Hello", tags=["News", "AI"],
        key_frames=[FrameDescription(filename="a.jpg", timestamp=1, description="A slide")],
    ))
    repo.save_page(EntityPage(
        slug="entity-x", title="Neural nets", overview="About", tags=["tool"],
        video_references=[_contribution()],
    ))
    repo.save_page(TopicPage(
        slug="topic-y", title="Learning", synthesis="Syn", tags=["News"],
        contributions=[_contribution("Old"), _contribution("Nuevo", "Spanish")],
    ))
    videos = SQLiteVideoRepository(":memory:")
    videos.save(Video(video_id="vid", title="Video title", channel="C", tags=["News", "AI"]))
    return McpTubeService(
        repository=videos, wiki_engine=WikiEngine(repo, llm), llm_client=llm,
        scene_extractor=MagicMock(), vision_describer=MagicMock(),
    )


def _run(service, **kwargs):
    return service.translate_wiki(service.plan_wiki_translation(**kwargs))


def test_translates_generated_text_only(service):
    assert len(_run(service).translated) == 3

    video = service.wiki_show("video-vid")
    assert (video.title, video.transcript) == ("Video title", "[00:10] Hello")
    assert (video.summary, video.key_timestamps) == ("ES Summary", {"00:10": "ES Intro"})
    assert video.key_frames[0].description == "ES A slide"
    assert video.tags == ["ES News", "ES AI"]
    assert service.get_info("vid").tags == ["ES News", "ES AI"]

    entity = service.wiki_show("entity-x")
    assert (entity.title, entity.overview, entity.tags) == ("ES Neural nets", "ES About", ["tool"])
    topic = service.wiki_show("topic-y")
    assert [c.content for c in topic.contributions] == ["ES Old", "Nuevo"]
    assert topic.contributions[0].title == "Video title"

    assert service.plan_wiki_translation().pages == []
    assert service.wiki_history("topic-y")[0].title == "Learning"


def test_limit_and_single_page(service):
    assert len(service.plan_wiki_translation(limit=1).pages) == 1
    assert [p.slug for p in _run(service, slug="entity-x").translated] == ["entity-x"]
    assert len(service.plan_wiki_translation().pages) == 2
    with pytest.raises(ValueError, match="not found"):
        service.plan_wiki_translation(slug="nope")


def test_requires_a_language(service, monkeypatch):
    monkeypatch.setattr(settings, "language", None)
    with pytest.raises(ValueError, match="MCPTUBE_LANGUAGE"):
        service.plan_wiki_translation()


def test_long_page_spans_several_requests(service, monkeypatch):
    monkeypatch.setattr("mcptube.wiki.translator.WikiTranslator._MAX_BATCH_CHARS", 5)
    plan = service.plan_wiki_translation()
    assert plan.requests > 5
    assert len(service.translate_wiki(plan).translated) == 3
    assert service._llm._complete.call_count == plan.requests


def test_unusable_answers_are_retried_in_parts(service):
    def one_at_a_time(prompt, max_tokens=0):
        answer = json.loads(_translate(prompt))
        return json.dumps(answer) if len(answer) == 1 or "ES AI" in answer.values() else "{}"

    service._llm._complete.side_effect = one_at_a_time
    result = _run(service)
    assert len(result.translated) == 3
    assert result.failed == []


def test_failed_page_is_left_untouched_and_pending(service):
    def fail_entity(prompt, max_tokens=0):
        return "nope" if "Neural nets" in prompt else _translate(prompt)

    service._llm._complete.side_effect = fail_entity
    result = _run(service)
    assert result.failed == ["entity-x"]
    assert service.wiki_show("entity-x").overview == "About"
    assert [p.slug for p in service.plan_wiki_translation().pages] == ["entity-x"]


def test_provider_error_stops_the_run(service, monkeypatch):
    monkeypatch.setattr("mcptube.wiki.translator.WikiTranslator._MAX_BATCH_CHARS", 1)
    tags_done = []

    def fail_after_tags(prompt, max_tokens=0):
        if not tags_done:
            tags_done.append(True)
            return _translate(prompt)
        raise LLMError("no credit")

    service._llm._complete.side_effect = fail_after_tags
    with pytest.raises(LLMError, match="no credit"):
        _run(service)


def test_page_changed_meanwhile_is_not_overwritten(service):
    plan = service.plan_wiki_translation(slug="topic-y")
    changed = service.wiki_show("topic-y")
    changed.synthesis = "Newer"
    service._wiki._repo.save_page(changed)
    assert service.translate_wiki(plan).failed == ["topic-y"]
    assert service.wiki_show("topic-y").synthesis == "Newer"


def test_cli_warns_and_asks_before_spending(service):
    with patch("mcptube.cli._get_service", return_value=service):
        runner = CliRunner()
        dry = runner.invoke(app, ["wiki", "translate", "--dry-run"])
        assert dry.exit_code == 0
        assert "tokens" in dry.output and "minutes" in dry.output
        assert runner.invoke(app, ["wiki", "translate"], input="n\n").exit_code == 1
        service._llm._complete.assert_not_called()
        done = runner.invoke(app, ["wiki", "translate", "--yes"])
        assert done.exit_code == 0 and "Translated 3 pages" in done.output
        assert "Nothing to translate" in runner.invoke(app, ["wiki", "translate"]).output


@pytest.fixture
def client(service):
    from mcptube import server

    with (
        patch.object(server, "_get_service", return_value=service),
        TestClient(server.mcp.http_app()) as test_client,
    ):
        yield test_client


class TestApi:
    URL = "/api/wiki/translation"

    def test_background_job(self, client, service):
        gate = threading.Event()

        def wait(prompt, max_tokens=0):
            gate.wait(5)
            return _translate(prompt)

        service._llm._complete.side_effect = wait
        before = client.get(self.URL).json()
        assert before["language"] == "Spanish"
        assert before["pending"]["pages"] == 3
        assert before["pending"]["tokens"][0] <= before["pending"]["tokens"][1]

        started = client.post(self.URL)
        assert started.status_code == 202
        assert started.json()["job"] == {"status": "running", "done": 0, "failed": 0, "total": 3}
        assert client.post(self.URL).status_code == 409
        gate.set()
        for _ in range(100):
            data = client.get(self.URL).json()
            if data["job"]["status"] != "running":
                break
            time.sleep(0.02)
        assert data["job"] == {"status": "done", "done": 3, "failed": 0, "total": 3}
        assert data["pending"]["pages"] == 0

    def test_rejected_without_language_or_llm(self, client, service, monkeypatch):
        service._llm.available = False
        assert client.post(self.URL).json()["code"] == "llm_unavailable"
        service._llm.available = True
        monkeypatch.setattr(settings, "language", None)
        assert client.post(self.URL).json()["code"] == "language_not_set"
        assert client.get(self.URL).json()["pending"] is None

    def test_only_administrators_can_start_it(self, client, service, monkeypatch):
        from mcptube.auth import AuthService, reset_login_throttle

        reset_login_throttle()
        monkeypatch.setattr(settings, "auth_enabled", True)
        monkeypatch.setattr(settings, "public_url", None)
        auth = AuthService(settings)
        auth.create_user("admin", "password-123")
        auth.create_user("member", "password-123")
        assert client.get(self.URL).status_code == 401
        for username, expected in (("member", 403), ("admin", 202)):
            client.cookies.clear()
            login = client.post(
                "/api/auth/login", json={"username": username, "password": "password-123"}
            )
            headers = {"X-CSRF-Token": login.json()["csrf_token"]}
            assert client.get(self.URL).json()["allowed"] is (expected == 202)
            assert client.post(self.URL, headers=headers).status_code == expected
