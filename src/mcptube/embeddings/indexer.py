"""Embedding indexer coordinating chunking, model inference, and SQLite storage."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING

from mcptube.config import Settings
from mcptube.embeddings.backend import EmbeddingBackend, create_embedding_backend
from mcptube.embeddings.chunker import chunk_page
from mcptube.embeddings.models import (
    EmbeddingError,
    IndexMetadata,
    SearchHit,
)
from mcptube.wiki.models import WikiPageBase

if TYPE_CHECKING:
    from mcptube.storage.vectorstore import SQLiteEmbeddingStore

logger = logging.getLogger(__name__)


class EmbeddingIndexer:
    """Builds and queries the optional embedding index."""

    def __init__(
        self,
        store: SQLiteEmbeddingStore,
        backend: EmbeddingBackend,
    ) -> None:
        self._store = store
        self._backend = backend

    @property
    def store(self) -> SQLiteEmbeddingStore:
        return self._store

    @property
    def backend(self) -> EmbeddingBackend:
        return self._backend

    @property
    def metadata(self) -> IndexMetadata:
        return self._backend.metadata

    def is_enabled(self) -> bool:
        return True

    def is_index_stale(self) -> bool:
        """Return True if the stored index does not match the active model config."""
        return self._store.is_stale(self.metadata)

    def index_page(self, page: WikiPageBase) -> int:
        """Embed and store all chunks for a page, replacing previous chunks."""
        chunks = chunk_page(page)
        if not chunks:
            self._store.delete_page(page.slug)
            return 0
        texts = [chunk.text for chunk in chunks]
        titles = [chunk.title for chunk in chunks]
        vectors = self._backend.embed_documents(texts, titles)
        if len(vectors) != len(chunks):
            raise EmbeddingError("Embedding backend returned an unexpected vector count")
        self._store.replace_page(page.slug, chunks, vectors, self.metadata)
        return len(chunks)

    def delete_page(self, slug: str) -> None:
        """Remove a page's chunks and vectors."""
        self._store.delete_page(slug)

    def semantic_search(
        self,
        query: str,
        *,
        limit: int = 10,
        page_type: str | None = None,
        tag: str | None = None,
        video_id: str | None = None,
    ) -> list[SearchHit]:
        """Return semantic matches; rejects a stale index."""
        if self.is_index_stale():
            raise EmbeddingError(
                "Embedding index is stale for the configured model. "
                "Run `mcptube reindex-embeddings` to rebuild it."
            )
        if self._store.count_chunks() == 0:
            return []
        if not query.strip():
            return []
        try:
            query_vector = self._backend.embed_query(query)
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError(f"Embedding query failed: {exc}") from exc
        return self._store.search(
            query_vector,
            limit=limit,
            metadata=self.metadata,
            page_type=page_type,
            tag=tag,
            video_id=video_id,
        )

    def reindex(self, pages: Sequence[WikiPageBase]) -> dict[str, int]:
        """Rebuild the full index atomically for the given pages."""
        all_chunks = []
        all_vectors: list[list[float]] = []
        for page in pages:
            chunks = chunk_page(page)
            if not chunks:
                continue
            texts = [chunk.text for chunk in chunks]
            titles = [chunk.title for chunk in chunks]
            vectors = self._backend.embed_documents(texts, titles)
            if len(vectors) != len(chunks):
                raise EmbeddingError("Embedding backend returned an unexpected vector count")
            all_chunks.extend(chunks)
            all_vectors.extend(vectors)
        self._store.replace_all(all_chunks, all_vectors, self.metadata)
        stats = {"pages": len(pages), "chunks": len(all_chunks)}
        logger.info(
            "Embedding reindex complete: %d pages, %d chunks",
            stats["pages"],
            stats["chunks"],
        )
        return stats


def build_embedding_indexer(settings: Settings) -> EmbeddingIndexer | None:
    """Build the configured embedding indexer, or None when disabled."""
    if not settings.embedding_enabled:
        return None
    from mcptube.storage.vectorstore import SQLiteEmbeddingStore

    backend = create_embedding_backend(settings)
    if backend is None:
        return None
    store = SQLiteEmbeddingStore(settings.embedding_db_path)
    return EmbeddingIndexer(store=store, backend=backend)