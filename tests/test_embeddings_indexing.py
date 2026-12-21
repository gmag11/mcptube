"""Integration tests for embedding indexing, hybrid search, and failure handling."""

import pytest

from mcptube.embeddings import (
    EmbeddingError,
    EmbeddingIndexer,
    IndexMetadata,
)
from mcptube.storage.vectorstore import SQLiteEmbeddingStore
from mcptube.wiki.models import (
    ConceptPage,
    EntityCategory,
    EntityPage,
    TopicPage,
    VideoContribution,
    VideoPage,
    WikiPageType,
)
from mcptube.wiki.storage import FileWikiRepository

RULES = {
    "atención": [1, 0, 0, 0],
    "attention": [1, 0, 0, 0],
    "transformer": [1, 0, 0, 0],
    "backpropagation": [0.8, 0.2, 0, 0],
    "receta": [0, 1, 0, 0],
    "cocina": [0, 1, 0, 0],
    "pasta": [0, 1, 0, 0],
    "cooking": [0, 1, 0, 0],
    "research": [0, 0, 1, 0],
}


@pytest.fixture
def embedding_store(tmp_path):
    store = SQLiteEmbeddingStore(tmp_path / "embeddings.db")
    yield store
    store.close()


@pytest.fixture
def semantic_backend(fake_backend_factory):
    return fake_backend_factory(rules=RULES)


@pytest.fixture
def ml_page():
    return VideoPage(
        slug="video-ml",
        title="Transformers Explained",
        video_id="vidml",
        channel="Channel",
        summary="Machine learning models built with self-attention.",
        transcript="[00:10] Backpropagation trains the transformer network.",
        tags=["AI"],
    )


@pytest.fixture
def cooking_page():
    return TopicPage(
        slug="topic-cooking",
        title="Cooking Pasta",
        synthesis="A simple recipe for cooking pasta at home.",
        contributions=[
            VideoContribution(
                video_id="vidcook",
                title="Cooking Video",
                channel="Kitchen",
                content="Boil water and add pasta.",
                timestamps=["01:30"],
            )
        ],
        tags=["food"],
    )


@pytest.fixture
def enabled_repo(tmp_path, embedding_store, semantic_backend):
    indexer = EmbeddingIndexer(embedding_store, semantic_backend)
    return FileWikiRepository(
        wiki_dir=tmp_path / "wiki",
        db_path=tmp_path / "wiki.db",
        embedding_indexer=indexer,
    )


class TestEmbeddingIndexer:
    def test_index_page_and_delete(self, embedding_store, semantic_backend, ml_page):
        indexer = EmbeddingIndexer(embedding_store, semantic_backend)
        count = indexer.index_page(ml_page)
        assert count >= 1
        assert embedding_store.count_chunks() == count
        assert embedding_store.get_metadata() == semantic_backend.metadata

        hits = indexer.semantic_search("mecanismo de atención", limit=5)
        assert hits
        assert hits[0].slug == "video-ml"
        assert hits[0].video_id == "vidml"

        indexer.delete_page(ml_page.slug)
        assert embedding_store.count_chunks() == 0

    def test_index_page_replaces_updated_chunks(self, embedding_store, semantic_backend, ml_page):
        indexer = EmbeddingIndexer(embedding_store, semantic_backend)
        indexer.index_page(ml_page)
        ml_page.summary = "Updated summary about attention mechanisms with more content."
        ml_page.transcript = "[00:10] Updated transcript line."
        updated = indexer.index_page(ml_page)
        assert updated == embedding_store.count_chunks()
        hits = indexer.semantic_search("atención", limit=5)
        assert hits[0].slug == "video-ml"

    def test_reindex_reports_counts(self, embedding_store, semantic_backend, ml_page, cooking_page):
        indexer = EmbeddingIndexer(embedding_store, semantic_backend)
        stats = indexer.reindex([ml_page, cooking_page])
        assert stats["pages"] == 2
        assert stats["chunks"] == embedding_store.count_chunks()
        assert stats["chunks"] >= 2

    def test_reindex_failure_preserves_previous_index(self, embedding_store, semantic_backend, ml_page, fake_backend_factory):
        good = EmbeddingIndexer(embedding_store, semantic_backend)
        good.index_page(ml_page)
        previous_chunks = embedding_store.count_chunks()

        failing_backend = fake_backend_factory(rules=RULES, fail=True)
        failing = EmbeddingIndexer(embedding_store, failing_backend)
        with pytest.raises(EmbeddingError):
            failing.reindex([ml_page])
        assert embedding_store.count_chunks() == previous_chunks
        assert embedding_store.search(
            [1, 0, 0, 0],
            limit=5,
            metadata=semantic_backend.metadata,
        )[0].slug == "video-ml"


class TestHybridRepositorySearch:
    def test_enabled_repo_indexes_saved_and_deleted_pages(self, enabled_repo, ml_page):
        enabled_repo.save_page(ml_page)
        assert enabled_repo.embedding_indexer.store.count_chunks() > 0
        enabled_repo.delete_page(ml_page.slug)
        assert enabled_repo.embedding_indexer.store.count_chunks() == 0

    def test_keyword_search_without_embeddings(self, tmp_path, ml_page):
        repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=":memory:")
        repo.save_page(ml_page)
        results = repo.search("Transformers", mode="keyword")
        assert [page.slug for page in results] == ["video-ml"]
        assert repo.search("mecanismo de atención", mode="keyword") == []
        with pytest.raises(EmbeddingError):
            repo.search("mecanismo de atención", mode="semantic")
        # Hybrid falls back to keyword when embeddings are disabled.
        assert repo.search("Transformers", mode="hybrid")[0].slug == "video-ml"

    def test_default_mode_is_keyword_when_disabled(self, tmp_path, ml_page):
        repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=":memory:")
        repo.save_page(ml_page)
        assert [page.slug for page in repo.search("Transformers")] == ["video-ml"]
        assert repo.search("mecanismo de atención") == []

    def test_semantic_paraphrase_finds_page_without_lexical_overlap(self, enabled_repo, ml_page):
        enabled_repo.save_page(ml_page)
        assert enabled_repo.search("cómo funciona el mecanismo de atención", mode="keyword") == []
        semantic = enabled_repo.search(
            "cómo funciona el mecanismo de atención",
            mode="semantic",
        )
        assert [page.slug for page in semantic] == ["video-ml"]

    def test_default_mode_is_hybrid_when_enabled_and_current(self, enabled_repo, ml_page):
        enabled_repo.save_page(ml_page)
        results = enabled_repo.search("mecanismo de atención")
        assert [page.slug for page in results] == ["video-ml"]

    def test_hybrid_preserves_exact_keyword_match(self, enabled_repo, ml_page, cooking_page):
        enabled_repo.save_page(ml_page)
        enabled_repo.save_page(cooking_page)
        results = enabled_repo.search("backpropagation", mode="hybrid")
        assert results[0].slug == "video-ml"
        results = enabled_repo.search("receta de cocina", mode="hybrid")
        assert results[0].slug == "topic-cooking"

    def test_invalid_mode_raises(self, enabled_repo):
        with pytest.raises(ValueError):
            enabled_repo.search("test", mode="bogus")

    def test_filters_in_semantic_and_hybrid_paths(
        self,
        enabled_repo,
        ml_page,
        cooking_page,
    ):
        entity = EntityPage(
            slug="entity-attention",
            title="Attention",
            category=EntityCategory.CONCEPT if hasattr(EntityCategory, "CONCEPT") else EntityCategory.OTHER,
            overview="An attention concept.",
            tags=["AI"],
        )
        enabled_repo.save_page(ml_page)
        enabled_repo.save_page(cooking_page)
        enabled_repo.save_page(entity)

        semantic = enabled_repo.search("atención", mode="semantic", page_type=WikiPageType.ENTITY)
        assert [page.slug for page in semantic] == ["entity-attention"]
        hybrid = enabled_repo.search(
            "atención",
            mode="hybrid",
            tag="food",
        )
        assert [page.slug for page in hybrid] == ["topic-cooking"]
        keyword = enabled_repo.search(
            "Cooking",
            mode="keyword",
            page_type=WikiPageType.TOPIC,
        )
        assert [page.slug for page in keyword] == ["topic-cooking"]

    def test_semantic_and_hybrid_respect_tag_filter(self, enabled_repo, ml_page, cooking_page):
        enabled_repo.save_page(ml_page)
        enabled_repo.save_page(cooking_page)
        results = enabled_repo.search("atención", mode="hybrid", tag="AI")
        assert [page.slug for page in results] == ["video-ml"]
        assert enabled_repo.search("atención", mode="hybrid", tag="missing") == []

    def test_save_failure_is_isolated(self, tmp_path, embedding_store, fake_backend_factory, ml_page):
        failing_backend = fake_backend_factory(rules=RULES, fail=True)
        indexer = EmbeddingIndexer(embedding_store, failing_backend)
        repo = FileWikiRepository(
            wiki_dir=tmp_path / "wiki",
            db_path=":memory:",
            embedding_indexer=indexer,
        )
        repo.save_page(ml_page)
        assert repo.get_page("video-ml") is not None
        assert repo.search("Transformers", mode="keyword")[0].slug == "video-ml"
        assert repo.search("Transformers", mode="hybrid")[0].slug == "video-ml"

    def test_semantic_failure_returns_clear_error(self, tmp_path, embedding_store, fake_backend_factory, ml_page):
        backend = fake_backend_factory(rules=RULES)
        indexer = EmbeddingIndexer(embedding_store, backend)
        repo = FileWikiRepository(
            wiki_dir=tmp_path / "wiki",
            db_path=":memory:",
            embedding_indexer=indexer,
        )
        repo.save_page(ml_page)
        backend.fail = True
        with pytest.raises(EmbeddingError, match="fake embedding failure"):
            repo.search("atención", mode="semantic")
        # Hybrid falls back to keyword results instead of failing.
        assert repo.search("Transformers", mode="hybrid")[0].slug == "video-ml"

    def test_stale_index_rejected_and_hybrid_falls_back(
        self,
        tmp_path,
        embedding_store,
        semantic_backend,
        fake_backend_factory,
        ml_page,
    ):
        indexer = EmbeddingIndexer(embedding_store, semantic_backend)
        repo = FileWikiRepository(
            wiki_dir=tmp_path / "wiki",
            db_path=tmp_path / "wiki.db",
            embedding_indexer=indexer,
        )
        repo.save_page(ml_page)

        new_backend = fake_backend_factory(rules=RULES, model="new-model")
        new_indexer = EmbeddingIndexer(embedding_store, new_backend)
        stale_repo = FileWikiRepository(
            wiki_dir=tmp_path / "wiki",
            db_path=tmp_path / "wiki.db",
            embedding_indexer=new_indexer,
        )
        assert new_indexer.is_index_stale() is True
        assert stale_repo._resolve_search_mode(None) == "keyword"
        with pytest.raises(EmbeddingError, match="stale"):
            stale_repo.search("atención", mode="semantic")
        # Explicit hybrid falls back to keyword.
        fallback = stale_repo.search("Transformers", mode="hybrid")
        assert [page.slug for page in fallback] == ["video-ml"]

        stats = stale_repo.reindex_embeddings()
        assert stats["pages"] >= 1
        assert new_indexer.is_index_stale() is False
        assert stale_repo.search("atención", mode="semantic")[0].slug == "video-ml"

    def test_reindex_requires_embeddings(self, tmp_path):
        repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=":memory:")
        with pytest.raises(EmbeddingError, match="not enabled"):
            repo.reindex_embeddings()

    def test_empty_index_hybrid_returns_keyword_without_model_call(
        self,
        enabled_repo,
        semantic_backend,
        ml_page,
    ):
        enabled_repo.save_page(ml_page)
        # Force an empty index while embeddings remain enabled.
        semantic_backend.fail = True
        enabled_repo.embedding_indexer.store.replace_all(
            [],
            [],
            IndexMetadata(
                model=semantic_backend.metadata.model,
                revision=semantic_backend.metadata.revision,
                dimensions=semantic_backend.metadata.dimensions,
                format_version=semantic_backend.metadata.format_version,
            ),
        )
        results = enabled_repo.search("Transformers", mode="hybrid")
        assert [page.slug for page in results] == ["video-ml"]
        assert semantic_backend.query_inputs == []

    def test_concept_and_entity_chunks_are_searchable(self, enabled_repo):
        concept = ConceptPage(
            slug="concept-scaling",
            title="Scaling Laws",
            synthesis="Performance scales with compute and data.",
            tags=["AI"],
        )
        entity = EntityPage(
            slug="entity-openai",
            title="OpenAI",
            category=EntityCategory.COMPANY,
            overview="A research company.",
        )
        enabled_repo.save_page(concept)
        enabled_repo.save_page(entity)
        assert enabled_repo.search("Scaling", mode="keyword")[0].slug == "concept-scaling"
        assert enabled_repo.search("research company", mode="semantic")[0].slug == "entity-openai"