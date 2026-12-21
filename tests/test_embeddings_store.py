"""Tests for SQLite embedding storage and semantic search."""


import pytest

from mcptube.embeddings import (
    EmbeddingError,
    IndexMetadata,
    PageChunk,
)
from mcptube.storage.vectorstore import SQLiteEmbeddingStore


def _metadata(model: str = "test-model", dimensions: int = 4) -> IndexMetadata:
    return IndexMetadata(model=model, revision="rev1", dimensions=dimensions)


def _chunk(
    slug: str,
    index: int = 0,
    *,
    text: str = "sample text",
    page_type: str = "topic",
    video_id: str | None = None,
    tags: list[str] | None = None,
) -> PageChunk:
    return PageChunk(
        chunk_id=f"{slug}:{index}",
        slug=slug,
        page_type=page_type,
        title=slug,
        text=text,
        chunk_index=index,
        video_id=video_id,
        start=10.0 if video_id else None,
        end=20.0 if video_id else None,
        tags=tags or [],
    )


@pytest.fixture
def store(tmp_path):
    store = SQLiteEmbeddingStore(tmp_path / "embeddings.db")
    yield store
    store.close()


class TestEmbeddingStoreCRUD:
    def test_replace_and_count(self, store):
        meta = _metadata()
        store.replace_page(
            "topic-a",
            [_chunk("topic-a", 0), _chunk("topic-a", 1)],
            [[1, 0, 0, 0], [0, 1, 0, 0]],
            meta,
        )
        assert store.count_chunks() == 2
        assert store.count_pages() == 1
        assert store.get_metadata() == meta

    def test_replace_page_replaces_only_that_slug(self, store):
        meta = _metadata()
        store.replace_page("topic-a", [_chunk("topic-a", 0)], [[1, 0, 0, 0]], meta)
        store.replace_page("topic-b", [_chunk("topic-b", 0)], [[0, 1, 0, 0]], meta)
        store.replace_page("topic-a", [_chunk("topic-a", 0, text="updated")], [[1, 0, 0, 0]], meta)
        assert store.count_pages() == 2
        assert store.count_chunks() == 2
        hits = store.search([1, 0, 0, 0], limit=1, metadata=meta)
        assert hits[0].slug == "topic-a"
        assert hits[0].text == "updated"

    def test_delete_page(self, store):
        meta = _metadata()
        store.replace_page("topic-a", [_chunk("topic-a")], [[1, 0, 0, 0]], meta)
        store.replace_page("topic-b", [_chunk("topic-b")], [[0, 1, 0, 0]], meta)
        store.delete_page("topic-a")
        assert store.count_pages() == 1
        assert store.count_chunks() == 1
        assert store.search([1, 0, 0, 0], limit=5, metadata=meta)[0].slug == "topic-b"

    def test_file_persistence(self, tmp_path):
        db_path = tmp_path / "embeddings.db"
        meta = _metadata()
        first = SQLiteEmbeddingStore(db_path)
        first.replace_page("topic-a", [_chunk("topic-a")], [[1, 0, 0, 0]], meta)
        first.close()
        assert db_path.exists()

        second = SQLiteEmbeddingStore(db_path)
        try:
            assert second.count_chunks() == 1
            assert second.get_metadata() == meta
        finally:
            second.close()

    def test_invalid_vectors_rejected(self, store):
        meta = _metadata()
        with pytest.raises(EmbeddingError):
            store.replace_page("topic-a", [_chunk("topic-a")], [[1, 0]], meta)
        with pytest.raises(EmbeddingError):
            store.replace_page("topic-a", [], [[1, 0, 0, 0]], meta)
        with pytest.raises(EmbeddingError):
            store.replace_page(
                "topic-a",
                [_chunk("topic-a")],
                [[float("nan"), 0, 0, 0]],
                meta,
            )


class TestEmbeddingStoreSearch:
    def test_ranks_by_cosine_similarity(self, store):
        meta = _metadata()
        store.replace_page("topic-neural", [_chunk("topic-neural")], [[1, 0, 0, 0]], meta)
        store.replace_page("topic-cooking", [_chunk("topic-cooking")], [[0, 1, 0, 0]], meta)
        hits = store.search([0.9, 0.1, 0, 0], limit=5, metadata=meta)
        assert [hit.slug for hit in hits] == ["topic-neural", "topic-cooking"]
        assert hits[0].score > hits[1].score

    def test_deduplicates_chunks_by_slug(self, store):
        meta = _metadata()
        store.replace_page(
            "topic-a",
            [_chunk("topic-a", 0), _chunk("topic-a", 1)],
            [[1, 0, 0, 0], [0.9, 0.1, 0, 0]],
            meta,
        )
        store.replace_page("topic-b", [_chunk("topic-b")], [[0, 1, 0, 0]], meta)
        hits = store.search([1, 0, 0, 0], limit=5, metadata=meta)
        assert len(hits) == 2
        assert len({hit.slug for hit in hits}) == 2
        a_hit = next(hit for hit in hits if hit.slug == "topic-a")
        assert a_hit.chunk_index == 0

    def test_filters_page_type_tag_and_video(self, store):
        meta = _metadata()
        store.replace_page(
            "video-a",
            [_chunk("video-a", page_type="video", video_id="vid1", tags=["AI"])],
            [[1, 0, 0, 0]],
            meta,
        )
        store.replace_page(
            "topic-a",
            [_chunk("topic-a", page_type="topic", video_id="vid2", tags=["ML"])],
            [[1, 0, 0, 0]],
            meta,
        )
        assert [hit.slug for hit in store.search(
            [1, 0, 0, 0], limit=5, metadata=meta, page_type="topic"
        )] == ["topic-a"]
        assert [hit.slug for hit in store.search(
            [1, 0, 0, 0], limit=5, metadata=meta, tag="AI"
        )] == ["video-a"]
        assert [hit.slug for hit in store.search(
            [1, 0, 0, 0], limit=5, metadata=meta, video_id="vid2"
        )] == ["topic-a"]

    def test_stale_metadata_detection(self, store):
        old_meta = _metadata(model="old-model")
        store.replace_page("topic-a", [_chunk("topic-a")], [[1, 0, 0, 0]], old_meta)
        assert store.is_stale(old_meta) is False
        assert store.is_stale(_metadata(model="new-model")) is True
        assert store.is_stale(_metadata(model="old-model", dimensions=8)) is True
        assert store.is_stale(IndexMetadata("old-model", "rev2", 4, 1)) is True

    def test_search_excludes_other_metadata(self, store):
        old_meta = _metadata(model="old-model")
        new_meta = _metadata(model="new-model")
        store.replace_page("topic-a", [_chunk("topic-a")], [[1, 0, 0, 0]], old_meta)
        assert store.search([1, 0, 0, 0], limit=5, metadata=new_meta) == []

    def test_replace_all_rolls_back_on_failure(self, store):
        meta = _metadata()
        store.replace_page("topic-old", [_chunk("topic-old")], [[1, 0, 0, 0]], meta)
        with pytest.raises(EmbeddingError):
            store.replace_all(
                [_chunk("topic-new")],
                [[1, 0]],  # wrong dimensions
                meta,
            )
        assert store.count_pages() == 1
        assert store.search([1, 0, 0, 0], limit=5, metadata=meta)[0].slug == "topic-old"

    def test_replace_all_swaps_index(self, store):
        meta = _metadata()
        store.replace_page("topic-old", [_chunk("topic-old")], [[1, 0, 0, 0]], meta)
        store.replace_all(
            [_chunk("topic-new", 0), _chunk("topic-new", 1)],
            [[0, 1, 0, 0], [0, 0, 1, 0]],
            meta,
        )
        assert store.count_pages() == 1
        assert store.count_chunks() == 2
        assert store.search([0, 1, 0, 0], limit=5, metadata=meta)[0].slug == "topic-new"

    def test_zero_limit_and_dimension_mismatch(self, store):
        meta = _metadata()
        store.replace_page("topic-a", [_chunk("topic-a")], [[1, 0, 0, 0]], meta)
        assert store.search([1, 0, 0, 0], limit=0, metadata=meta) == []
        with pytest.raises(EmbeddingError):
            store.search([1, 0], limit=5, metadata=meta)
        with pytest.raises(EmbeddingError):
            store.search([0, 0, 0, 0], limit=5, metadata=meta)

    def test_search_without_numpy_uses_python_fallback(self, store, monkeypatch):
        import mcptube.storage.vectorstore as vs

        meta = _metadata()
        store.replace_page("topic-a", [_chunk("topic-a")], [[3, 4, 0, 0]], meta)
        monkeypatch.setattr(vs, "np", None)
        hits = store.search([3, 4, 0, 0], limit=1, metadata=meta)
        assert hits and abs(hits[0].score - 1.0) < 1e-5
        hits = store.search([1, 0, 0, 0], limit=1, metadata=meta)
        assert hits and hits[0].score == pytest.approx(0.6, abs=1e-5)