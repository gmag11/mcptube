"""SQLite-backed chunk and vector storage for optional semantic search."""

import json
import logging
import math
import sqlite3
from array import array
from collections.abc import Sequence
from pathlib import Path

from mcptube.storage.connection import ThreadLocalConnection
from mcptube.config import settings
from mcptube.embeddings.models import (
    EmbeddingError,
    IndexMetadata,
    PageChunk,
    SearchHit,
)

try:  # Optional dependency; pure-Python fallback keeps base installs working.
    import numpy as np
except ImportError:  # pragma: no cover - exercised only without embeddings extra
    np = None

logger = logging.getLogger(__name__)


def _encode_vector(vector: Sequence[float]) -> bytes:
    values = array("f", (float(value) for value in vector))
    return values.tobytes()


def _decode_vector(blob: bytes) -> list[float]:
    values = array("f")
    values.frombytes(blob)
    return list(values)


class SQLiteEmbeddingStore:
    """SQLite persistence for wiki chunks, vectors, and model metadata.

    Single-user deployments use brute-force cosine similarity over stored
    float32 vectors. This avoids a vector database dependency while keeping
    the storage format compatible with a future ANN index.
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            db_path = settings.embedding_db_path
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            self._db_path = str(Path(self._db_path).expanduser())
        self._connections = ThreadLocalConnection(self._db_path)
        self._create_schema()

    @property
    def _conn(self) -> sqlite3.Connection:
        """The calling thread's connection."""
        return self._connections.get()

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS embedding_meta (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS embedding_chunks (
                chunk_id       TEXT PRIMARY KEY,
                slug           TEXT NOT NULL,
                page_type      TEXT NOT NULL,
                title          TEXT NOT NULL DEFAULT '',
                text           TEXT NOT NULL,
                chunk_index    INTEGER NOT NULL,
                video_id       TEXT,
                start_sec      REAL,
                end_sec        REAL,
                tags           TEXT NOT NULL DEFAULT '[]',
                model          TEXT NOT NULL,
                revision       TEXT NOT NULL,
                dimensions     INTEGER NOT NULL,
                format_version INTEGER NOT NULL,
                vector         BLOB NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_embedding_chunks_slug
                ON embedding_chunks(slug);
            CREATE INDEX IF NOT EXISTS idx_embedding_chunks_video
                ON embedding_chunks(video_id);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._connections.close()

    # --- Metadata ---

    def get_metadata(self) -> IndexMetadata | None:
        rows = self._conn.execute("SELECT key, value FROM embedding_meta").fetchall()
        if not rows:
            return None
        data = {row["key"]: row["value"] for row in rows}
        try:
            return IndexMetadata(
                model=data["model"],
                revision=data["revision"],
                dimensions=int(data["dimensions"]),
                format_version=int(data["format_version"]),
            )
        except (KeyError, ValueError):
            return None

    def _set_metadata(self, cursor: sqlite3.Cursor, metadata: IndexMetadata) -> None:
        values = {
            "model": metadata.model,
            "revision": metadata.revision,
            "dimensions": str(metadata.dimensions),
            "format_version": str(metadata.format_version),
        }
        for key, value in values.items():
            cursor.execute(
                "INSERT OR REPLACE INTO embedding_meta (key, value) VALUES (?, ?)",
                (key, value),
            )

    def is_stale(self, metadata: IndexMetadata) -> bool:
        """Return True if stored vectors do not match the active config."""
        if self.count_chunks() == 0:
            return False
        stored = self.get_metadata()
        if stored != metadata:
            return True
        row = self._conn.execute(
            """
            SELECT 1 FROM embedding_chunks
            WHERE model != ? OR revision != ? OR dimensions != ? OR format_version != ?
            LIMIT 1
            """,
            (
                metadata.model,
                metadata.revision,
                metadata.dimensions,
                metadata.format_version,
            ),
        ).fetchone()
        return row is not None

    # --- CRUD ---

    def count_chunks(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS count FROM embedding_chunks").fetchone()
        return int(row["count"])

    def count_pages(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(DISTINCT slug) AS count FROM embedding_chunks"
        ).fetchone()
        return int(row["count"])

    def count_chunks_by_page_type(self) -> dict[str, int]:
        """Return chunk counts grouped by wiki page type."""
        rows = self._conn.execute(
            "SELECT page_type, COUNT(*) AS count FROM embedding_chunks GROUP BY page_type"
        ).fetchall()
        return {row["page_type"]: int(row["count"]) for row in rows}

    def count_chunks_by_video(self) -> dict[str, int]:
        """Return chunk counts grouped by referenced video ID."""
        rows = self._conn.execute(
            """
            SELECT video_id, COUNT(*) AS count
            FROM embedding_chunks
            WHERE video_id IS NOT NULL
            GROUP BY video_id
            """
        ).fetchall()
        return {row["video_id"]: int(row["count"]) for row in rows}

    def replace_page(
        self,
        slug: str,
        chunks: Sequence[PageChunk],
        vectors: Sequence[Sequence[float]],
        metadata: IndexMetadata,
    ) -> None:
        """Replace all chunks and vectors for a single page transactionally."""
        self._validate_vectors(chunks, vectors, metadata)
        cursor = self._conn.cursor()
        try:
            cursor.execute("BEGIN")
            cursor.execute("DELETE FROM embedding_chunks WHERE slug = ?", (slug,))
            self._set_metadata(cursor, metadata)
            self._insert_chunks(cursor, chunks, vectors, metadata)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def replace_all(
        self,
        chunks: Sequence[PageChunk],
        vectors: Sequence[Sequence[float]],
        metadata: IndexMetadata,
    ) -> None:
        """Replace the complete index in one transaction."""
        self._validate_vectors(chunks, vectors, metadata)
        cursor = self._conn.cursor()
        try:
            cursor.execute("BEGIN")
            cursor.execute("DELETE FROM embedding_chunks")
            cursor.execute("DELETE FROM embedding_meta")
            self._set_metadata(cursor, metadata)
            self._insert_chunks(cursor, chunks, vectors, metadata)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def _validate_vectors(
        self,
        chunks: Sequence[PageChunk],
        vectors: Sequence[Sequence[float]],
        metadata: IndexMetadata,
    ) -> None:
        if len(chunks) != len(vectors):
            raise EmbeddingError("Chunk and vector counts must match")
        for vector in vectors:
            if len(vector) != metadata.dimensions:
                raise EmbeddingError(
                    f"Vector dimension mismatch: expected {metadata.dimensions}, got {len(vector)}"
                )
            if any(not math.isfinite(float(value)) for value in vector):
                raise EmbeddingError("Cannot store non-finite embedding values")

    def _insert_chunks(
        self,
        cursor: sqlite3.Cursor,
        chunks: Sequence[PageChunk],
        vectors: Sequence[Sequence[float]],
        metadata: IndexMetadata,
    ) -> None:
        cursor.executemany(
            """
            INSERT OR REPLACE INTO embedding_chunks (
                chunk_id, slug, page_type, title, text, chunk_index,
                video_id, start_sec, end_sec, tags,
                model, revision, dimensions, format_version, vector
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    chunk.chunk_id,
                    chunk.slug,
                    chunk.page_type,
                    chunk.title,
                    chunk.text,
                    chunk.chunk_index,
                    chunk.video_id,
                    chunk.start,
                    chunk.end,
                    json.dumps(chunk.tags),
                    metadata.model,
                    metadata.revision,
                    metadata.dimensions,
                    metadata.format_version,
                    sqlite3.Binary(_encode_vector(vector)),
                )
                for chunk, vector in zip(chunks, vectors)
            ],
        )

    def delete_page(self, slug: str) -> None:
        """Remove all chunks and vectors for a wiki page slug."""
        self._conn.execute("DELETE FROM embedding_chunks WHERE slug = ?", (slug,))
        self._conn.commit()

    # --- Search ---

    def search(
        self,
        query_vector: Sequence[float],
        *,
        limit: int = 10,
        metadata: IndexMetadata,
        page_type: str | None = None,
        tag: str | None = None,
        video_id: str | None = None,
    ) -> list[SearchHit]:
        """Return the top semantically similar chunks, deduplicated by slug."""
        if limit <= 0:
            return []
        if len(query_vector) != metadata.dimensions:
            raise EmbeddingError(
                f"Query dimension mismatch: expected {metadata.dimensions}, got {len(query_vector)}"
            )
        if any(not math.isfinite(float(value)) for value in query_vector):
            raise EmbeddingError("Query vector contains non-finite values")
        query_norm = math.sqrt(sum(float(value) ** 2 for value in query_vector))
        if query_norm <= 0.0:
            raise EmbeddingError("Query vector has zero norm")

        sql = """
            SELECT chunk_id, slug, page_type, title, text, chunk_index,
                   video_id, start_sec, end_sec, tags, vector
            FROM embedding_chunks
            WHERE model = ? AND revision = ? AND dimensions = ? AND format_version = ?
        """
        params: list = [
            metadata.model,
            metadata.revision,
            metadata.dimensions,
            metadata.format_version,
        ]
        if page_type:
            sql += " AND page_type = ?"
            params.append(page_type)
        if video_id:
            sql += " AND video_id = ?"
            params.append(video_id)
        rows = self._conn.execute(sql, params).fetchall()
        if tag:
            filtered = []
            for row in rows:
                try:
                    tags = json.loads(row["tags"] or "[]")
                except ValueError:
                    tags = []
                if tag in tags:
                    filtered.append(row)
            rows = filtered
        if not rows:
            return []

        blobs = [row["vector"] for row in rows]
        if np is not None:
            matrix = np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(
                len(rows),
                metadata.dimensions,
            )
            query = np.asarray(query_vector, dtype=np.float32)
            norms = np.linalg.norm(matrix, axis=1) * float(query_norm)
            scores = (matrix @ query) / np.clip(norms, 1e-9, None)
            score_values = scores.tolist()
        else:
            query = [float(value) for value in query_vector]
            score_values = []
            for row in rows:
                vector = _decode_vector(row["vector"])
                norm = math.sqrt(sum(value * value for value in vector)) * query_norm
                dot = sum(a * b for a, b in zip(vector, query))
                score_values.append(dot / max(norm, 1e-9))

        ranked = sorted(
            zip(rows, score_values),
            key=lambda item: (-float(item[1]), item[0]["chunk_id"]),
        )
        hits: list[SearchHit] = []
        seen_slugs: set[str] = set()
        for row, score in ranked:
            slug = row["slug"]
            if slug in seen_slugs:
                continue
            seen_slugs.add(slug)
            hits.append(SearchHit(
                chunk_id=row["chunk_id"],
                slug=slug,
                page_type=row["page_type"],
                title=row["title"],
                text=row["text"],
                score=float(score),
                chunk_index=int(row["chunk_index"]),
                video_id=row["video_id"],
                start=row["start_sec"],
                end=row["end_sec"],
            ))
            if len(hits) >= limit:
                break
        return hits