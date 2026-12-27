"""Shared fixtures for mcptube tests."""

import pytest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from mcptube.config import settings
from mcptube.embeddings import EmbeddingBackend, EmbeddingError, IndexMetadata
from mcptube.models import Chapter, TranscriptSegment, Video
from mcptube.storage.sqlite import SQLiteVideoRepository


@pytest.fixture(autouse=True)
def _disable_global_embeddings(monkeypatch):
    """Keep tests independent from local .env embedding settings."""
    monkeypatch.setattr(settings, "embedding_enabled", False)


class FakeEmbeddingBackend(EmbeddingBackend):
    """Deterministic in-memory embedding backend for tests."""

    def __init__(
        self,
        *,
        rules: dict[str, list[float]] | None = None,
        dimensions: int = 4,
        model: str = "fake-embedding-model",
        revision: str = "rev1",
        fail: bool = False,
    ) -> None:
        self.rules = rules or {}
        self.dimensions = dimensions
        self.model = model
        self.revision = revision
        self.fail = fail
        self._metadata = IndexMetadata(
            model=model,
            revision=revision,
            dimensions=dimensions,
            format_version=1,
        )
        self.query_inputs: list[str] = []
        self.document_inputs: list[tuple[str, str | None]] = []

    @property
    def metadata(self) -> IndexMetadata:
        return self._metadata

    def _normalize(self, vector: list[float]) -> list[float]:
        values = list(vector[:self.dimensions])
        values.extend([0.0] * (self.dimensions - len(values)))
        norm = sum(value * value for value in values) ** 0.5
        if norm == 0:
            fallback = [0.0] * self.dimensions
            fallback[-1] = 1.0
            return fallback
        return [value / norm for value in values]

    def _vector_for(self, text: str) -> list[float]:
        lowered = text.lower()
        for keyword, vector in self.rules.items():
            if keyword.lower() in lowered:
                return self._normalize(vector)
        return self._normalize([0.0] * (self.dimensions - 1) + [1.0])

    def embed_query(self, text: str) -> list[float]:
        if self.fail:
            raise EmbeddingError("fake embedding failure")
        self.query_inputs.append(text)
        return self._vector_for(text)

    def embed_documents(
        self,
        texts: list[str],
        titles: list[str | None] | None = None,
    ) -> list[list[float]]:
        if self.fail:
            raise EmbeddingError("fake embedding failure")
        resolved_titles = list(titles) if titles is not None else [None] * len(texts)
        vectors = []
        for text, title in zip(texts, resolved_titles):
            self.document_inputs.append((text, title))
            combined = f"{title or ''} {text}"
            vectors.append(self._vector_for(combined))
        return vectors


@pytest.fixture
def fake_backend_factory():
    return FakeEmbeddingBackend


@pytest.fixture
def fake_backend():
    return FakeEmbeddingBackend()


SAMPLE_WIKI_EXTRACTION = """{
    "video_summary": "A guide to ML concepts including neural networks.",
    "key_timestamps": {"00:00": "Introduction", "00:10": "Neural Networks", "00:21": "Outro"},
    "entities": [{"name": "TechChannel", "category": "organization", "context": "The channel presenting the video.", "timestamps": ["00:00"]}],
    "topics": [{"name": "Neural Networks", "content": "Introduction to neural network layers and neurons.", "timestamps": ["00:10"], "tags": ["AI", "ML"]}],
    "concepts": [{"name": "Backpropagation", "content": "Training method for neural networks.", "timestamps": ["00:10"], "tags": ["ML"]}]
}"""

SAMPLE_CLASSIFY = '["AI", "Tutorial", "Machine Learning"]'


@pytest.fixture
def sample_segments():
    """List of TranscriptSegment objects for testing."""
    return [
        TranscriptSegment(start=0.0, duration=5.0, text="Hello and welcome to this video."),
        TranscriptSegment(start=5.0, duration=4.5, text="Today we'll talk about machine learning."),
        TranscriptSegment(start=9.5, duration=6.0, text="Let's start with neural networks."),
        TranscriptSegment(start=15.5, duration=5.5, text="A neural network has layers of neurons."),
        TranscriptSegment(start=21.0, duration=4.0, text="Thanks for watching, see you next time."),
    ]


@pytest.fixture
def sample_video(sample_segments):
    """Pre-built Video model with transcript and chapters."""
    return Video(
        video_id="dQw4w9WgXcQ",
        title="Intro to Machine Learning",
        description="A beginner's guide to ML concepts.",
        channel="TechChannel",
        duration=25.0,
        thumbnail_url="https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg",
        chapters=[
            Chapter(title="Introduction", start=0.0),
            Chapter(title="Neural Networks", start=9.5),
            Chapter(title="Outro", start=21.0),
        ],
        transcript=sample_segments,
        tags=["AI", "Machine Learning", "Tutorial"],
        added_at=datetime(2025, 6, 15, 12, 0, 0, tzinfo=timezone.utc),
    )


@pytest.fixture
def sqlite_repo(tmp_path):
    """SQLiteVideoRepository backed by in-memory database."""
    return SQLiteVideoRepository(":memory:")


@pytest.fixture
def mock_extractor(sample_video):
    """YouTubeExtractor with mocked yt-dlp returning sample_video."""
    from mcptube.ingestion.youtube import YouTubeExtractor

    extractor = YouTubeExtractor()
    with patch.object(extractor, "extract", return_value=sample_video) as mock:
        extractor._mock = mock
        yield extractor


@pytest.fixture
def mock_llm():
    """LLMClient with mocked litellm.completion.

    Returns wiki extraction JSON on the first call,
    then classification JSON on subsequent calls.
    """
    from mcptube.llm import LLMClient

    #
    # responses = [SAMPLE_WIKI_EXTRACTION, SAMPLE_CLASSIFY]
    responses = [SAMPLE_CLASSIFY, SAMPLE_WIKI_EXTRACTION]

    call_count = {"i": 0}

    def pick_response(*args, **kwargs):
        idx = min(call_count["i"], len(responses) - 1)
        call_count["i"] += 1
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = responses[idx]
        return resp

    with patch("mcptube.llm.litellm.completion") as mock_completion:
        mock_completion.side_effect = pick_response

        with patch.dict("os.environ", {"OPENAI_API_KEY": "test-key-123"}):
            client = LLMClient()
            client._mock_completion = mock_completion
            yield client


@pytest.fixture
def mock_frames(tmp_path):
    """FrameExtractor with mocked subprocess and yt-dlp."""
    from mcptube.ingestion.frames import FrameExtractor

    extractor = FrameExtractor()
    frame_path = tmp_path / "frame.jpg"
    frame_path.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg-data")

    with patch.object(extractor, "extract_frame", return_value=frame_path) as mock:
        extractor._mock = mock
        extractor._test_frame_path = frame_path
        yield extractor


@pytest.fixture
def service(sqlite_repo, mock_extractor, mock_frames, mock_llm, tmp_path):
    """Fully wired McpTubeService with all mocked dependencies."""
    from mcptube.service import McpTubeService
    from mcptube.wiki.engine import WikiEngine
    from mcptube.wiki.storage import FileWikiRepository

    wiki_repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=":memory:")
    wiki_engine = WikiEngine(repo=wiki_repo, llm=mock_llm)

    return McpTubeService(
        repository=sqlite_repo,
        extractor=mock_extractor,
        frame_extractor=mock_frames,
        llm_client=mock_llm,
        wiki_engine=wiki_engine,
    )


@pytest.fixture(autouse=True)
def _isolated_usage(tmp_path_factory, monkeypatch):
    """Keep fake LLM calls out of the user's real usage records."""
    from mcptube import usage

    store = usage.UsageStore(tmp_path_factory.mktemp("usage") / "usage.db")
    monkeypatch.setattr(usage, "get_usage_store", lambda: store)
    return store
