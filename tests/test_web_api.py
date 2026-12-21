"""Tests for the web dashboard API, report persistence and auth scaffold."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

from mcptube.auth import build_auth_provider, get_auth_status
from mcptube.config import Settings, settings
from mcptube.discovery import DiscoveredVideo
from mcptube.ingestion.youtube import YouTubeExtractor
from mcptube.llm import LLMClient
from mcptube.models import Chapter, TranscriptSegment, Video
from mcptube.report import FrameSelection, Report, ReportSection
from mcptube.report_store import ReportStore
from mcptube.service import McpTubeService
from mcptube.storage.sqlite import SQLiteVideoRepository
from mcptube.wiki.engine import WikiEngine
from mcptube.wiki.models import EntityPage, VideoPage
from mcptube.wiki.storage import FileWikiRepository


def _sample_video() -> Video:
    return Video(
        video_id="dQw4w9WgXcQ",
        title="Intro to Machine Learning",
        description="A beginner's guide.",
        channel="TechChannel",
        duration=25.0,
        tags=["AI", "Tutorial"],
        chapters=[Chapter(title="Introduction", start=0.0)],
        transcript=[
            TranscriptSegment(start=0.0, duration=5.0, text="Hello and welcome."),
            TranscriptSegment(start=5.0, duration=5.0, text="Energy-based models explained."),
        ],
    )


@pytest.fixture
def web_service(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(settings, "frames_dir", tmp_path / "frames")
    monkeypatch.setattr(settings, "embedding_cache_dir", tmp_path / "models")
    settings.ensure_dirs()

    repo = SQLiteVideoRepository(str(tmp_path / "videos.db"))
    video = _sample_video()
    repo.save(video)

    llm = MagicMock(spec=LLMClient)
    llm.available = False
    wiki_repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=tmp_path / "wiki.db")
    wiki_repo.save_page(VideoPage(
        slug="video-dQw4w9WgXcQ",
        title=video.title,
        video_id=video.video_id,
        channel=video.channel,
        summary="Energy-based models and machine learning basics.",
        tags=["AI"],
        key_timestamps={"00:05": "Energy-based models"},
    ))
    wiki_repo.save_page(EntityPage(
        slug="entity-techchannel",
        title="TechChannel",
        category="company",
        overview="Channel about machine learning.",
        tags=["AI"],
    ))

    extractor = YouTubeExtractor()
    with patch.object(extractor, "extract", return_value=video):
        service = McpTubeService(
            repository=repo,
            extractor=extractor,
            wiki_engine=WikiEngine(repo=wiki_repo, llm=llm),
            llm_client=llm,
            scene_extractor=MagicMock(),
            vision_describer=MagicMock(),
            report_store=ReportStore(tmp_path / "reports"),
        )
    return service


@pytest.fixture
def client(web_service):
    from mcptube import server

    with patch.object(server, "_get_service", return_value=web_service), TestClient(server.mcp.http_app()) as test_client:
        yield test_client


class TestDashboardAndApi:
    def test_index_and_static_assets(self, client):
        index = client.get("/")
        assert index.status_code == 200
        assert "MCPTube" in index.text
        assert "/static/app.js" in index.text
        css = client.get("/static/app.css")
        assert css.status_code == 200
        assert "text/css" in css.headers["content-type"]
        assert client.get("/static/../config.py").status_code == 404

    def test_health_and_auth_status(self, client):
        health = client.get("/api/health")
        assert health.status_code == 200
        body = health.json()
        assert body["status"] == "ok"
        assert body["auth"]["enabled"] is False
        assert body["auth"]["implemented"] is False

    def test_overview_uses_real_counts(self, client):
        response = client.get("/api/overview")
        assert response.status_code == 200
        data = response.json()
        assert data["stats"]["videos"] == 1
        assert data["stats"]["transcript_coverage"] == 100
        assert data["stats"]["wiki_pages"] == 2
        assert data["stats"]["wiki_counts"]["video"] == 1
        assert data["stats"]["wiki_counts"]["entity"] == 1
        assert data["recent_videos"][0]["segments"] == 2
        assert data["embeddings"]["status"] == "disabled"

    def test_videos_list_detail_and_remove(self, client):
        listing = client.get("/api/videos")
        assert listing.status_code == 200
        items = listing.json()["items"]
        assert len(items) == 1
        assert items[0]["segments"] == 2
        assert items[0]["has_transcript"] is True

        detail = client.get("/api/videos/dQw4w9WgXcQ")
        assert detail.status_code == 200
        video = detail.json()
        assert video["title"] == "Intro to Machine Learning"
        assert len(video["transcript"]) == 2
        assert video["wiki"]["slug"] == "video-dQw4w9WgXcQ"

        removed = client.delete("/api/videos/dQw4w9WgXcQ")
        assert removed.status_code == 200
        assert removed.json()["status"] == "removed"
        assert client.get("/api/videos/dQw4w9WgXcQ").status_code == 404

    def test_add_video_and_duplicate(self, client):
        # Existing video is rejected as duplicate.
        duplicate = client.post("/api/videos", json={"url": "https://youtu.be/dQw4w9WgXcQ"})
        assert duplicate.status_code == 409

        # Invalid URL is rejected by the extractor.
        invalid = client.post("/api/videos", json={"url": "not-a-url"})
        assert invalid.status_code == 422

    def test_search_modes_and_filters(self, client):
        result = client.get("/api/search", params={"q": "energy", "mode": "keyword"})
        assert result.status_code == 200
        data = result.json()
        assert data["mode"] == "keyword"
        assert data["results"]
        assert any(page["slug"] == "video-dQw4w9WgXcQ" for page in data["results"])

        filtered = client.get(
            "/api/search",
            params={"q": "machine", "mode": "keyword", "page_type": "entity"},
        )
        assert filtered.status_code == 200
        assert [page["slug"] for page in filtered.json()["results"]] == ["entity-techchannel"]

        semantic = client.get("/api/search", params={"q": "energy", "mode": "semantic"})
        assert semantic.status_code == 400

    def test_wiki_list_and_detail(self, client):
        listing = client.get("/api/wiki")
        assert listing.status_code == 200
        data = listing.json()
        assert data["counts"]["all"] == 2
        assert "AI" in data["tags"]

        detail = client.get("/api/wiki/entity-techchannel")
        assert detail.status_code == 200
        page = detail.json()
        assert page["page_type"] == "entity"
        assert page["overview"] == "Channel about machine learning."
        assert page["history"] == []

        missing = client.get("/api/wiki/missing")
        assert missing.status_code == 404

    def test_ask_returns_503_without_llm(self, client):
        response = client.post("/api/ask", json={"question": "What is this about?"})
        assert response.status_code == 503
        assert "LLM" in response.json()["error"]

    def test_embeddings_disabled_stats_and_reindex_error(self, client):
        response = client.get("/api/embeddings")
        assert response.status_code == 200
        data = response.json()
        assert data["enabled"] is False
        assert data["available"] is False
        assert data["status"] == "disabled"
        assert data["chunks"] == 0
        assert data["wiki_pages"] == 2

        reindex = client.post("/api/embeddings/reindex")
        assert reindex.status_code == 400
        assert "not enabled" in reindex.json()["error"].lower()

    def test_discovery_fallback_marks_library_items(self, client, web_service):
        videos = [
            DiscoveredVideo(
                video_id="dQw4w9WgXcQ",
                title="Already in library",
                channel="TechChannel",
                duration=25,
            ),
            DiscoveredVideo(
                video_id="abc12345678",
                title="New find",
                channel="Other",
                duration=120,
                description="A description",
            ),
        ]
        with patch.object(web_service, "search_youtube_videos", return_value=videos):
            response = client.get("/api/discovery", params={"topic": "ml"})
        assert response.status_code == 200
        data = response.json()
        assert data["clustered"] is False
        assert data["total_found"] == 2
        by_id = {item["video_id"]: item for item in data["results"]}
        assert by_id["dQw4w9WgXcQ"]["in_library"] is True
        assert by_id["abc12345678"]["in_library"] is False


class TestReportsApi:
    def _report(self) -> Report:
        return Report(
            title="Weekly AI Briefing",
            summary="A summary across videos.",
            sections=[
                ReportSection(
                    heading="Overview",
                    content="Content paragraph.",
                    frames=[
                        FrameSelection(
                            video_id="dQw4w9WgXcQ",
                            timestamp=5.0,
                            reason="Diagram on screen",
                        )
                    ],
                )
            ],
            key_takeaways=["Key point one"],
        )

    def test_report_round_trip_and_frames(self, client, web_service):
        report_builder = MagicMock()
        report_builder.generate_single.return_value = self._report()
        report_builder.to_markdown.return_value = "# report"
        report_builder.to_html.return_value = "<html>report</html>"
        web_service._report_builder = report_builder

        created = client.post(
            "/api/reports",
            json={"kind": "single", "video_id": "dQw4w9WgXcQ", "query": "energy"},
        )
        assert created.status_code == 201
        saved = created.json()
        report_id = saved["id"]
        assert saved["kind"] == "single"
        assert saved["source_video_ids"] == ["dQw4w9WgXcQ"]
        assert saved["report"]["sections"][0]["heading"] == "Overview"

        listing = client.get("/api/reports")
        assert listing.status_code == 200
        assert listing.json()["counts"]["single"] == 1
        assert listing.json()["items"][0]["id"] == report_id

        detail = client.get(f"/api/reports/{report_id}")
        assert detail.status_code == 200
        assert detail.json()["report"]["key_takeaways"] == ["Key point one"]

        # Missing frame path falls back to the frame extractor; mock it.
        frame_file = Path(web_service._report_store.directory).parent / "frame.jpg"
        frame_file.write_bytes(b"\xff\xd8\xff\xe0fake")
        with patch.object(web_service, "get_frame", return_value=frame_file):
            frame = client.get(f"/api/reports/{report_id}/frames/0/0")
        assert frame.status_code == 200
        assert frame.content.startswith(b"\xff\xd8")

        deleted = client.delete(f"/api/reports/{report_id}")
        assert deleted.status_code == 200
        assert client.get(f"/api/reports/{report_id}").status_code == 404
        assert client.delete(f"/api/reports/{report_id}").status_code == 404

    def test_cross_video_report_requires_query(self, client):
        response = client.post("/api/reports", json={"kind": "cross-video", "query": ""})
        assert response.status_code == 400

    def test_synthesis_requires_videos_and_topic(self, client):
        response = client.post("/api/reports", json={"kind": "synthesis", "query": "topic"})
        assert response.status_code == 400


class TestReportStore:
    def test_save_list_get_delete(self, tmp_path):
        store = ReportStore(tmp_path / "reports")
        report = Report(
            title="Stored report",
            summary="Summary",
            sections=[ReportSection(heading="H", content="C")],
            key_takeaways=["T"],
        )
        saved = store.save(
            kind="synthesis",
            report=report,
            query="topic",
            source_video_ids=["a", "b"],
            tags=["AI"],
        )
        assert saved["source_video_ids"] == ["a", "b"]
        listing = store.list_reports()
        assert len(listing) == 1
        assert listing[0]["id"] == saved["id"]
        loaded = store.get_report(saved["id"])
        assert loaded["report"]["title"] == "Stored report"
        assert store.get_report("../../etc/passwd") is None
        assert store.delete_report(saved["id"]) is True
        assert store.delete_report(saved["id"]) is False


class TestAuthScaffold:
    def test_disabled_by_default(self):
        status = get_auth_status(Settings())
        assert status == {
            "enabled": False,
            "implemented": False,
            "provider": "none",
            "configured": False,
            "oidc_configured": False,
        }
        assert build_auth_provider(Settings()) is None

    def test_oidc_status_reports_configuration_without_secrets(self):
        config = Settings(
            auth_enabled=True,
            auth_provider="oidc",
            oidc_issuer_url="https://id.example.test",
            oidc_client_id="client-id",
            oidc_client_secret="top-secret",
        )
        status = get_auth_status(config)
        assert status["enabled"] is True
        assert status["configured"] is True
        assert status["oidc_configured"] is True
        assert "top-secret" not in str(status)

    def test_oidc_enabled_fails_closed_until_implemented(self):
        config = Settings(
            auth_enabled=True,
            auth_provider="oidc",
            oidc_issuer_url="https://id.example.test",
            oidc_client_id="client-id",
            oidc_client_secret="secret",
        )
        with pytest.raises(NotImplementedError, match="not implemented"):
            build_auth_provider(config)

    def test_oidc_enabled_requires_settings(self):
        config = Settings(auth_enabled=True, auth_provider="oidc")
        with pytest.raises(RuntimeError, match="MCPTUBE_OIDC_ISSUER_URL"):
            build_auth_provider(config)

    def test_unknown_provider_rejected(self):
        config = Settings(auth_enabled=True, auth_provider="magic")
        with pytest.raises(ValueError, match="Unsupported authentication provider"):
            build_auth_provider(config)


class TestEmbeddingStats:
    def test_enabled_embedding_stats_report_real_counts(
        self, tmp_path, monkeypatch, fake_backend_factory
    ):
        from mcptube.embeddings import EmbeddingIndexer
        from mcptube.storage.vectorstore import SQLiteEmbeddingStore

        monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
        monkeypatch.setattr(settings, "frames_dir", tmp_path / "frames")
        monkeypatch.setattr(settings, "embedding_cache_dir", tmp_path / "models")
        monkeypatch.setattr(settings, "embedding_enabled", True)
        settings.ensure_dirs()

        store = SQLiteEmbeddingStore(tmp_path / "embeddings.db")
        backend = fake_backend_factory(rules={"energy": [1, 0, 0, 0], "machine": [0, 1, 0, 0]})
        indexer = EmbeddingIndexer(store, backend)
        wiki_repo = FileWikiRepository(
            wiki_dir=tmp_path / "wiki",
            db_path=tmp_path / "wiki.db",
            embedding_indexer=indexer,
        )
        wiki_repo.save_page(VideoPage(
            slug="video-dQw4w9WgXcQ",
            title="Energy models",
            video_id="dQw4w9WgXcQ",
            summary="Energy-based models explained.",
            tags=["AI"],
        ))
        repo = SQLiteVideoRepository(str(tmp_path / "videos.db"))
        repo.save(_sample_video())
        llm = MagicMock(spec=LLMClient)
        llm.available = False
        service = McpTubeService(
            repository=repo,
            extractor=YouTubeExtractor(),
            wiki_engine=WikiEngine(repo=wiki_repo, llm=llm),
            llm_client=llm,
            scene_extractor=MagicMock(),
            vision_describer=MagicMock(),
            report_store=ReportStore(tmp_path / "reports"),
        )
        try:
            stats = service.embedding_stats()
            assert stats["status"] == "healthy"
            assert stats["available"] is True
            assert stats["chunks"] > 0
            assert stats["indexed_pages"] == 1
            assert stats["wiki_pages"] == 1
            assert stats["chunks_by_page_type"]["video"] == stats["chunks"]
            assert stats["chunks_by_video"]["dQw4w9WgXcQ"] == stats["chunks"]
            result = service.reindex_embeddings()
            assert result["pages"] == 1
            assert result["chunks"] == stats["chunks"]
        finally:
            store.close()
