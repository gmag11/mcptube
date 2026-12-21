"""Tests for chunking wiki pages and Reciprocal Rank Fusion."""

from datetime import UTC, datetime

from mcptube.embeddings import (
    PageChunk,
    chunk_page,
    parse_timestamp,
    reciprocal_rank_fusion,
)
from mcptube.wiki.models import (
    ConceptPage,
    EntityCategory,
    EntityPage,
    TopicPage,
    VideoContribution,
    VideoPage,
)


class TestTimestampParsing:
    def test_parses_minutes_and_hours(self):
        assert parse_timestamp("[00:10]") == 10.0
        assert parse_timestamp("02:30") == 150.0
        assert parse_timestamp("1:02:03") == 3723.0

    def test_invalid_returns_none(self):
        assert parse_timestamp("invalid") is None
        assert parse_timestamp("") is None
        assert parse_timestamp("ab:cd") is None


class TestChunkPage:
    def test_short_video_page_chunks_with_metadata(self):
        page = VideoPage(
            slug="video-vid1",
            title="Transformers",
            video_id="vid1",
            summary="Short summary about attention.",
            transcript="[00:10] Self-attention relates tokens.",
            tags=["AI", "transformers"],
        )
        chunks = chunk_page(page)
        assert len(chunks) >= 1
        assert all(isinstance(chunk, PageChunk) for chunk in chunks)
        assert all(chunk.slug == "video-vid1" for chunk in chunks)
        assert all(chunk.page_type == "video" for chunk in chunks)
        assert all(chunk.video_id == "vid1" for chunk in chunks)
        assert all(chunk.title == "Transformers" for chunk in chunks)
        assert all(chunk.tags == ["AI", "transformers"] for chunk in chunks)
        assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))
        assert [chunk.chunk_id for chunk in chunks] == [
            f"video-vid1:{index}" for index in range(len(chunks))
        ]
        transcript_chunks = [chunk for chunk in chunks if chunk.start is not None]
        assert transcript_chunks
        assert transcript_chunks[0].start == 10.0
        assert transcript_chunks[0].end is not None
        assert transcript_chunks[0].end >= transcript_chunks[0].start

    def test_long_transcript_is_split_into_bounded_chunks(self):
        lines = [
            f"[{index // 60:02d}:{index % 60:02d}] "
            + (f"segment {index} about neural network training " * 12)
            for index in range(30)
        ]
        page = VideoPage(
            slug="video-long",
            title="Long Video",
            video_id="long",
            transcript="\n".join(lines),
        )
        chunks = chunk_page(page)
        assert len(chunks) > 2
        assert all(len(chunk.text) <= 2000 for chunk in chunks)
        assert all(chunk.start is not None and chunk.end is not None for chunk in chunks)
        assert all(chunk.end >= chunk.start for chunk in chunks)
        assert len({chunk.chunk_id for chunk in chunks}) == len(chunks)
        # Deterministic across calls.
        assert [chunk.chunk_id for chunk in chunk_page(page)] == [
            chunk.chunk_id for chunk in chunks
        ]

    def test_contributions_keep_video_and_timestamps(self):
        page = TopicPage(
            slug="topic-rag",
            title="RAG",
            synthesis="Retrieval augmented generation combines search and generation.",
            contributions=[
                VideoContribution(
                    video_id="vid-a",
                    title="Video A",
                    channel="Channel",
                    content="RAG uses embeddings to retrieve context.",
                    timestamps=["01:00", "02:30"],
                ),
                VideoContribution(
                    video_id="vid-b",
                    title="Video B",
                    channel="Channel",
                    content="RAG improves factual grounding.",
                    timestamps=["00:15"],
                ),
            ],
            tags=["AI"],
        )
        chunks = chunk_page(page)
        assert len(chunks) == 3
        assert chunks[0].video_id is None
        contribution_chunks = chunks[1:]
        assert contribution_chunks[0].video_id == "vid-a"
        assert contribution_chunks[0].start == 60.0
        assert contribution_chunks[0].end == 150.0
        assert contribution_chunks[1].video_id == "vid-b"

    def test_entity_and_concept_pages_chunked(self):
        entity = EntityPage(
            slug="entity-openai",
            title="OpenAI",
            category=EntityCategory.COMPANY,
            overview="AI research company.",
            video_references=[
                VideoContribution(
                    video_id="vid1",
                    title="Video",
                    channel="Channel",
                    content="OpenAI discussed models.",
                    timestamps=["00:00"],
                )
            ],
        )
        concept = ConceptPage(
            slug="concept-attention",
            title="Attention",
            synthesis="Attention weights tokens by relevance.",
            contributions=[
                VideoContribution(
                    video_id="vid2",
                    title="Video 2",
                    channel="Channel",
                    content="Self-attention is central to transformers.",
                    timestamps=["00:10"],
                )
            ],
        )
        assert len(chunk_page(entity)) == 2
        assert len(chunk_page(concept)) == 2

    def test_empty_page_falls_back_to_title(self):
        page = EntityPage(
            slug="entity-empty",
            title="Empty Entity",
            overview="",
        )
        chunks = chunk_page(page)
        assert len(chunks) == 1
        assert chunks[0].text == "Empty Entity"


def _page(slug: str, title: str = ""):
    return ConceptPage(
        slug=slug,
        title=title or slug,
        synthesis="content",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


class TestReciprocalRankFusion:
    def test_paraphrase_semantic_page_is_included(self):
        keyword = [_page("keyword-page")]
        semantic = [_page("semantic-paraphrase"), _page("keyword-page")]
        results = reciprocal_rank_fusion(keyword, semantic, limit=5)
        assert {page.slug for page in results} == {"semantic-paraphrase", "keyword-page"}

    def test_exact_keyword_match_is_preserved(self):
        keyword = [_page("exact-match"), _page("other")]
        semantic = [_page("semantic-page")]
        results = reciprocal_rank_fusion(keyword, semantic, limit=5)
        assert results[0].slug == "exact-match"
        assert {page.slug for page in results} == {"exact-match", "other", "semantic-page"}

    def test_deduplicates_and_deterministic(self):
        keyword = [_page("b"), _page("a"), _page("b")]
        semantic = [_page("a"), _page("b"), _page("a")]
        results = reciprocal_rank_fusion(keyword, semantic, limit=10)
        assert [page.slug for page in results] == ["a", "b"]
        assert [page.slug for page in reciprocal_rank_fusion(keyword, semantic, limit=10)] == [
            "a",
            "b",
        ]

    def test_respects_limit_and_empty_inputs(self):
        assert reciprocal_rank_fusion([], [], limit=5) == []
        keyword = [_page("a"), _page("b"), _page("c")]
        semantic = [_page("d")]
        assert len(reciprocal_rank_fusion(keyword, semantic, limit=2)) == 2
        assert len(reciprocal_rank_fusion(keyword, semantic, limit=0)) == 0