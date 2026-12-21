"""Optional local embedding storage, chunking, and retrieval support."""

from mcptube.embeddings.backend import (
    EmbeddingBackend,
    EmbeddingGemmaOnnxBackend,
    create_embedding_backend,
    format_document,
    format_query,
    normalize_embedding,
)
from mcptube.embeddings.chunker import chunk_page, parse_timestamp
from mcptube.embeddings.fusion import (
    HYBRID_CANDIDATE_POOL,
    RRF_K,
    reciprocal_rank_fusion,
)
from mcptube.embeddings.indexer import EmbeddingIndexer, build_embedding_indexer
from mcptube.embeddings.models import (
    EMBEDDING_FORMAT_VERSION,
    VALID_EMBEDDING_DIMENSIONS,
    EmbeddingError,
    EmbeddingUnavailableError,
    IndexMetadata,
    PageChunk,
    SearchHit,
)

__all__ = [
    "EMBEDDING_FORMAT_VERSION",
    "HYBRID_CANDIDATE_POOL",
    "RRF_K",
    "VALID_EMBEDDING_DIMENSIONS",
    "EmbeddingBackend",
    "EmbeddingError",
    "EmbeddingGemmaOnnxBackend",
    "EmbeddingIndexer",
    "EmbeddingUnavailableError",
    "IndexMetadata",
    "PageChunk",
    "SearchHit",
    "build_embedding_indexer",
    "chunk_page",
    "create_embedding_backend",
    "format_document",
    "format_query",
    "normalize_embedding",
    "parse_timestamp",
    "reciprocal_rank_fusion",
]