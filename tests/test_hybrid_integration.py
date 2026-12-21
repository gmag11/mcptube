"""Integration tests for hybrid retrieval across engine, service, CLI, and MCP tools."""

from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from mcptube.cli import app
from mcptube.embeddings import EmbeddingIndexer
from mcptube.llm import LLMClient
from mcptube.service import McpTubeService
from mcptube.storage.sqlite import SQLiteVideoRepository
from mcptube.wiki.engine import WikiEngine
from mcptube.wiki.models import VideoPage, WikiPageType
from mcptube.wiki.storage import FileWikiRepository

RULES = {
    "atención": [1, 0, 0, 0],
    "attention": [1, 0, 0, 0],
    "transformer": [1, 0, 0, 0],
    "pasta": [0, 1, 0, 0],
    "cocina": [0, 1, 0, 0],
}

runner = CliRunner()


@pytest.fixture
def video(sample_video):
    return sample_video


@pytest.fixture
def hybrid_components(tmp_path, sample_video, fake_backend_factory):
    backend = fake_backend_factory(rules=RULES)
    from mcptube.storage.vectorstore import SQLiteEmbeddingStore

    store = SQLiteEmbeddingStore(tmp_path / "embeddings.db")
    indexer = EmbeddingIndexer(store, backend)
    wiki_repo = FileWikiRepository(
        wiki_dir=tmp_path / "wiki",
        db_path=tmp_path / "wiki.db",
        embedding_indexer=indexer,
    )
    llm = MagicMock(spec=LLMClient)
    llm.available = True
    llm._complete = MagicMock(return_value="Mocking uses attention mechanisms.")
    llm.answer_question = MagicMock(return_value="Answer from transcripts.")
    llm.classify = MagicMock(return_value=["AI"])
    wiki_engine = WikiEngine(repo=wiki_repo, llm=llm)
    video_repo = SQLiteVideoRepository(str(tmp_path / "videos.db"))
    video_repo.save(sample_video)
    service = McpTubeService(
        repository=video_repo,
        extractor=MagicMock(),
        wiki_engine=wiki_engine,
        llm_client=llm,
        scene_extractor=MagicMock(),
        vision_describer=MagicMock(),
    )
    report_builder = MagicMock()
    report_builder.generate_multi.return_value = "report"
    report_builder.to_markdown.return_value = "rendered"
    report_builder.to_html.return_value = "<html>rendered</html>"
    service._report_builder = report_builder

    video_page = VideoPage(
        slug="video-dQw4w9WgXcQ",
        title="Transformers Explained",
        video_id=sample_video.video_id,
        channel="TechChannel",
        summary="Self-attention mechanisms in transformers.",
        transcript="[00:00] Self-attention is the core idea. [00:10] Backpropagation trains models.",
        tags=["AI"],
    )
    wiki_repo.save_page(video_page)
    yield service, wiki_repo, indexer, store, backend, report_builder
    store.close()


@pytest.fixture
def hybrid_service(hybrid_components):
    return hybrid_components[0]


class TestServiceSearchIntegration:
    def test_service_search_modes_and_filters(self, hybrid_service):
        spanish_query = "mecanismo de atención"
        assert hybrid_service.wiki_search(spanish_query, mode="keyword") == []
        semantic = hybrid_service.wiki_search(spanish_query, mode="semantic")
        assert [page.slug for page in semantic] == ["video-dQw4w9WgXcQ"]
        hybrid = hybrid_service.wiki_search(spanish_query)
        assert [page.slug for page in hybrid] == ["video-dQw4w9WgXcQ"]
        filtered = hybrid_service.wiki_search(
            spanish_query,
            mode="semantic",
            page_type=WikiPageType.VIDEO,
            tag="AI",
        )
        assert [page.slug for page in filtered] == ["video-dQw4w9WgXcQ"]
        assert hybrid_service.wiki_search(
            spanish_query,
            mode="semantic",
            page_type=WikiPageType.TOPIC,
        ) == []

    def test_video_scoped_search_stays_scoped(self, hybrid_service, sample_video):
        results = hybrid_service.search("atención", video_id=sample_video.video_id)
        assert [page.slug for page in results] == ["video-dQw4w9WgXcQ"]
        assert hybrid_service.search(
            "atención",
            video_id=sample_video.video_id,
            tag="missing",
        ) == []

    def test_reindex_embeddings_service(self, hybrid_service):
        stats = hybrid_service.reindex_embeddings()
        assert stats["pages"] >= 1
        assert stats["chunks"] >= 1


class TestAgenticRetrievalIntegration:
    def test_wiki_ask_uses_hybrid_candidates_when_enabled(self, hybrid_components):
        service, _, _, _, _, _ = hybrid_components
        engine = service._wiki
        engine.ask("mecanismo de atención")
        prompt = engine._llm._complete.call_args.args[0]
        relevant_section = prompt.split("## Most Relevant Pages", 1)[1].split(
            "## Question",
            1,
        )[0]
        assert "Transformers Explained" in relevant_section

    def test_wiki_ask_keyword_only_when_disabled(self, tmp_path, sample_video):
        wiki_repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=":memory:")
        page = VideoPage(
            slug="video-disabled",
            title="Transformers Explained",
            video_id=sample_video.video_id,
            summary="Self-attention mechanisms.",
            transcript="[00:00] Self-attention is the core idea.",
        )
        wiki_repo.save_page(page)
        llm = MagicMock(spec=LLMClient)
        llm.available = True
        llm._complete = MagicMock(return_value="No matches.")
        engine = WikiEngine(repo=wiki_repo, llm=llm)
        engine.ask("mecanismo de atención")
        prompt = llm._complete.call_args.args[0]
        relevant_section = prompt.split("## Most Relevant Pages", 1)[1].split(
            "## Question",
            1,
        )[0]
        assert "(No direct matches found)" in relevant_section

    def test_report_from_query_uses_hybrid_candidates(self, hybrid_components, sample_video):
        service, _, _, _, _, report_builder = hybrid_components
        report, rendered = service.generate_report_from_query("mecanismo de atención")
        assert report == "report"
        assert rendered == "rendered"
        report_builder.generate_multi.assert_called_once()
        videos = report_builder.generate_multi.call_args.args[0]
        assert [video.video_id for video in videos] == [sample_video.video_id]


class TestMCPToolIntegration:
    def test_mcp_wiki_search_supports_modes_and_filters(self, hybrid_components, monkeypatch):
        service, _, _, _, _, _ = hybrid_components
        from mcptube import server

        monkeypatch.setattr(server, "_get_service", lambda: service)
        query = "mecanismo de atención"
        assert server.wiki_search(query, mode="keyword") == []
        results = server.wiki_search(query, mode="semantic")
        assert results[0]["slug"] == "video-dQw4w9WgXcQ"
        default_results = server.wiki_search(query)
        assert default_results[0]["slug"] == "video-dQw4w9WgXcQ"
        filtered = server.wiki_search(query, page_type="video", tag="AI")
        assert filtered[0]["slug"] == "video-dQw4w9WgXcQ"

    def test_mcp_wiki_ask_uses_hybrid_candidates(self, hybrid_components, monkeypatch):
        service, _, _, _, _, _ = hybrid_components
        from mcptube import server

        monkeypatch.setattr(server, "_get_service", lambda: service)
        result = server.wiki_ask("mecanismo de atención")
        slugs = [candidate["slug"] for candidate in result["candidates"]]
        assert "video-dQw4w9WgXcQ" in slugs


class TestCLIIntegration:
    def test_cli_search_modes(self, hybrid_components, monkeypatch):
        service = hybrid_components[0]
        monkeypatch.setattr("mcptube.cli._get_service", lambda: service)
        keyword = runner.invoke(
            app,
            ["wiki", "search", "mecanismo de atención", "--mode", "keyword"],
        )
        assert keyword.exit_code == 0
        assert "No results found" in keyword.stdout

        semantic = runner.invoke(
            app,
            ["wiki", "search", "mecanismo de atención", "--mode", "semantic"],
        )
        assert semantic.exit_code == 0
        assert "Transformers Explained" in semantic.stdout

        top_level = runner.invoke(
            app,
            ["search", "mecanismo de atención", "--mode", "hybrid", "--tag", "AI"],
        )
        assert top_level.exit_code == 0
        assert "Transformers Explained" in top_level.stdout

    def test_cli_semantic_unavailable_exits_nonzero(self, tmp_path, monkeypatch):
        wiki_repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=":memory:")
        llm = MagicMock(spec=LLMClient)
        llm.available = False
        service = McpTubeService(
            repository=SQLiteVideoRepository(":memory:"),
            wiki_engine=WikiEngine(repo=wiki_repo, llm=llm),
            llm_client=llm,
        )
        monkeypatch.setattr("mcptube.cli._get_service", lambda: service)
        result = runner.invoke(
            app,
            ["wiki", "search", "test", "--mode", "semantic"],
        )
        assert result.exit_code == 1
        assert "Semantic search requires embeddings" in result.stderr

    def test_cli_reindex_embeddings(self, hybrid_components, monkeypatch):
        service = hybrid_components[0]
        monkeypatch.setattr("mcptube.cli._get_service", lambda: service)
        result = runner.invoke(app, ["reindex-embeddings"])
        assert result.exit_code == 0
        assert "Reindexed" in result.stdout
        assert "chunks" in result.stdout

    def test_cli_reindex_failure_exits_nonzero(self, tmp_path, monkeypatch):
        wiki_repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=":memory:")
        llm = MagicMock(spec=LLMClient)
        llm.available = False
        service = McpTubeService(
            repository=SQLiteVideoRepository(":memory:"),
            wiki_engine=WikiEngine(repo=wiki_repo, llm=llm),
            llm_client=llm,
        )
        monkeypatch.setattr("mcptube.cli._get_service", lambda: service)
        result = runner.invoke(app, ["reindex-embeddings"])
        assert result.exit_code == 1
        assert "not enabled" in result.stderr