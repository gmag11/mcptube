# Design

## Context

See `proposal.md` for motivation and scope. Current implementation facts that shape this design:

- `FileWikiRepository` (`src/mcptube/wiki/storage.py`) stores pages as JSON files and maintains an FTS5 table in `wiki.db` using the `porter unicode61` tokenizer.
- `ChromaVectorStore` (`src/mcptube/storage/vectorstore.py`) is unused by runtime code, and `chromadb` is not declared in `pyproject.toml`.
- `wiki/storage.py` currently returns whole `WikiPageBase` models from search; MCP tools and CLI expect that shape.
- MCPTube is a single-user, local-first application; the Docker data directory is already persisted through the `mcptube-data` volume.
- The project ships multi-architecture Docker images (`linux/amd64`, `linux/arm64`), so optional native dependencies must work on both platforms or remain opt-in/separately documented.

## Goals / Non-Goals

**Goals:**

- Improve recall for Spanish, multilingual, synonym, and paraphrase queries while keeping keyword precision.
- Keep embeddings optional, local-only, and safe to disable; no external API or API keys.
- Use SQLite for vector persistence to match the single-user deployment model and existing storage stack.
- Preserve existing MCP tool names, response models, and zero-config behavior.
- Keep initial CPU and storage costs modest on x86_64 and arm64.

**Non-Goals:**

- No dedicated vector database (ChromaDB, Qdrant, etc.) in this change.
- No cross-encoder reranking model in the baseline (revisit only with retrieval evaluation data showing a need).
- No image, video-frame, or audio embeddings in the initial change; EmbeddingGemma 2 is multimodal capable, but its vision/audio encoders add significant CPU cost and should be a separate opt-in change.
- No embedding weights added to the Docker image or Python package.
- No changes to wiki page schemas, version history semantics, or existing tool result shapes beyond an optional `mode` parameter.

## Decisions

### SQLite instead of ChromaDB

Use a separate SQLite database (`embeddings.db` in `MCPTUBE_DATA_DIR`) with tables for chunks/vectors and index metadata. Store vectors as compact float32 BLOBs and compute cosine similarity in-process with NumPy over the candidate rows. This is justified because:

- One user, one process, small-to-moderate library (order of thousands to tens of thousands of chunks) does not need ANN indexing or a database server.
- SQLite is already a project dependency via the standard library; backups, volume mounts, and reset behavior match existing `mcptube.db`/`wiki.db`.
- It avoids Chroma's supply-chain/downloadable default embedding model, process/dependency overhead, and version coupling; the legacy Chroma scaffold and its tests can be removed or replaced.
- A separate DB keeps FTS5 writes and embedding rebuilds independent; deleting `embeddings.db` cleanly rebuilds semantic data without touching wiki files.
- If the corpus later outgrows brute force, the stored rows can be migrated to `sqlite-vec` or another index without changing external behavior.

Alternative rejected: resurrecting `ChromaVectorStore`; it adds an undeclared dependency and a second persistence system without a single-user benefit.

### Embedding runtime and model adapter

- Model: EmbeddingGemma 2 text encoder (`google/embeddinggemma-2`), Apache 2.0, 270M text backbone, 8K context, 100+ languages. Optional extra `embeddings` will carry a local CPU runtime (initial target: ONNX Runtime + tokenizer + NumPy), not PyTorch, to keep image size and arm64 install practical.
- Weights are resolved on first enabled use and cached under `<data_dir>/models` (overridable), persisted by the Docker volume; never baked into the image. Pin/record the model revision in metadata.
- Use the model's required task prefixes (query prefix for queries, document prefix with page title for chunks) inside the adapter.
- Support Matryoshka output dimensions 128/256/512/768 with **256 as default** for compact storage; persist exact dimensions/format version and reject mismatches until reindexed.
- Use FP32 (or BF16 only where supported) on CPU; explicitly never FP16 because EmbeddingGemma 2 can emit NaNs/degraded vectors.
- Keep an `EmbeddingBackend` interface so a local HTTP backend or multimodal encoders can be added later without changing retrieval/storage contracts.

### Chunking and metadata

- Chunk by natural transcript segments / structured page sections, targeting roughly 400-600 tokens per chunk with modest overlap, bounded well below the 8K context window.
- Store metadata: `slug`, `page_type`, `video_id` (when applicable), `start`/`end` timestamps (transcript chunks), `chunk_index`, `title`, `text`, `vector`, plus model/revision/dimensions/format version.
- Deterministic chunk IDs (`<slug>:<chunk_index>`) make updates idempotent; saving a page replaces all its chunks, deleting removes them.

### Fusion and ranking

- Use Reciprocal Rank Fusion (default `k=60`) over FTS5 rank and cosine-similarity rank; take a candidate pool larger than `limit` (e.g. 4x) before fusing, then deduplicate by page slug keeping the best chunk.
- Do not add a reranking model yet: the existing LLM agent in `wiki_ask`/reports already reads candidate pages and reasons over them, and adding a cross-encoder would add CPU latency, memory, and another model download. Re-evaluate after collecting retrieval quality/latency measurements.
- Expose `mode: keyword | semantic | hybrid`; default is `hybrid` when enabled/current and `keyword` otherwise. `semantic` with unavailable/stale index returns a clear error; `hybrid` falls back to keyword with a warning.

### Configuration and failure handling

Proposed environment variables (all under `MCPTUBE_` prefix):

- `MCPTUBE_EMBEDDING_ENABLED` (default `false`)
- `MCPTUBE_EMBEDDING_MODEL` (default `google/embeddinggemma-2`, local path also accepted)
- `MCPTUBE_EMBEDDING_REVISION` (optional pinned revision)
- `MCPTUBE_EMBEDDING_DIMENSIONS` (default `256`; 128/256/512/768)
- `MCPTUBE_EMBEDDING_BACKEND` (default `onnx`)
- `MCPTUBE_EMBEDDING_CACHE_DIR` (default `<data_dir>/models`)

Embedding/index failures during page save log a warning and never block wiki ingestion. Hybrid retrieval falls back to keyword; startup does not download or load the model until enabled and needed. `mcptube reindex-embeddings` rebuilds atomically (build into temporary tables/transaction or swap DB) so a failed reindex leaves the previous index usable.

### Integration points

- Replace/wire indexing in `wiki/storage.py` save/delete paths (or service layer) via an optional indexer dependency.
- Update `McpTubeService.wiki_search`/`search` and `WikiEngine` retrieval used by `wiki_ask`, `ask_video`, `ask_videos`, `generate_report_from_query`, `synthesize`.
- Add optional `mode` parameter to CLI and MCP `wiki_search` (and library search where exposed); keep defaults compatible.
- Add CLI `mcptube reindex-embeddings` with counts/status output.
- Update `.env.example`, `README.md`, optional extra in `pyproject.toml`, and optional Docker build support for the embedding extra (documenting model cache volume; do not bundle weights).

## Risks / Trade-offs

- [Model download size/first-use latency] → Cache under persistent data dir, make opt-in, document offline pre-download; model loads lazily once per process.
- [CPU memory/latency of text model] → Use 270M text-only backbone with ONNX/quantized-friendly runtime and 256-dim MRL default; batch document embeddings during ingestion and cache query embeddings per process.
- [Brute-force search cost at scale] → Target single-user corpus; measure latency in tests/docs; keep schema compatible with a future `sqlite-vec` index.
- [arm64 runtime wheel/performance differences] → Verify optional extra installation/runtime on both Docker platforms; keep feature opt-in so default images/builds are unaffected.
- [EmbeddingGemma FP16 issue] → Document and enforce FP32/BF16 path; add adapter tests checking finite, normalized vectors.
- [Stale model/index mismatch] → Persist metadata and refuse stale semantic results; provide explicit reindex command with transactional behavior.
- [Quality regressions due to fusion weights] → Keep keyword mode and FTS5 fallback; add a small multilingual/paraphrase evaluation fixture and tune RRF empirically.
- [Reranking false assumption] → Explicitly defer reranker; evaluate top-k quality after hybrid retrieval before adding another model.

## Migration Plan

1. Add optional schema/config and initialize an empty `embeddings.db` lazily when embeddings are enabled; existing installations remain keyword-only with no data migration or downloads.
2. For users enabling embeddings, run `mcptube reindex-embeddings` once to index existing wiki pages; new/updated pages index incrementally.
3. Rollback: set `MCPTUBE_EMBEDDING_ENABLED=false` (or remove the optional extra); keyword search and existing tools continue working; `embeddings.db` can be deleted.
4. If the legacy unused `ChromaVectorStore` module is removed, update/remove its tests without affecting runtime behavior.
