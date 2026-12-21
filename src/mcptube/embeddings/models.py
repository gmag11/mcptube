"""Shared models and errors for the optional embedding subsystem."""

from dataclasses import dataclass, field

EMBEDDING_FORMAT_VERSION = 1
VALID_EMBEDDING_DIMENSIONS = (128, 256, 512, 768)


class EmbeddingError(RuntimeError):
    """Base error for embedding indexing and semantic search failures."""


class EmbeddingUnavailableError(EmbeddingError):
    """Raised when embedding support is disabled or cannot be loaded."""


@dataclass(frozen=True)
class IndexMetadata:
    """Metadata identifying the model and vector format stored in the index."""

    model: str
    revision: str
    dimensions: int
    format_version: int = EMBEDDING_FORMAT_VERSION


@dataclass
class PageChunk:
    """A searchable chunk of a wiki page with provenance metadata."""

    chunk_id: str
    slug: str
    page_type: str
    title: str
    text: str
    chunk_index: int
    video_id: str | None = None
    start: float | None = None
    end: float | None = None
    tags: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SearchHit:
    """A semantic search result for a single chunk."""

    chunk_id: str
    slug: str
    page_type: str
    title: str
    text: str
    score: float
    chunk_index: int = 0
    video_id: str | None = None
    start: float | None = None
    end: float | None = None