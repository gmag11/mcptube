# Proposal

## Why

MCPTube's retrieval is currently keyword-only: SQLite FTS5 indexes wiki pages with an English-oriented tokenizer. Queries that use Spanish, synonyms, paraphrases, or cross-language wording often miss relevant pages, which limits the usefulness of `wiki_ask`, `search_library`, reports, and synthesis.

A local embedding layer can improve recall without external APIs or per-query costs. MCPTube is single-user and already persists its knowledge in SQLite and JSON files, so a lightweight SQLite-backed hybrid index is proportionate. EmbeddingGemma 2 (Apache 2.0) is a good fit for CPU-only deployments: the text encoder is 270M parameters, supports 100+ languages, and offers Matryoshka dimensions (128-768) for compact storage.

## What Changes

- Add an optional local text embedding index for wiki pages and transcript chunks using EmbeddingGemma 2 (text encoder only), configurable via environment variables and disabled by default with graceful fallback to keyword search.
- Persist chunks, vectors, and model metadata in SQLite under the existing data directory; support incremental updates on page save/delete and a full reindex command.
- Add hybrid retrieval that combines FTS5 keyword ranking with vector cosine similarity (reciprocal rank fusion), plus explicit `keyword`, `semantic`, and `hybrid` modes.
- Integrate hybrid candidate retrieval into existing search, Q&A, report, and synthesis flows and expose an optional `mode` parameter on existing search tools without breaking their current contracts.
- Replace the unused ChromaDB scaffolding with the SQLite-backed store; do not add a reranking model in this change; keep multimodal image/video/audio embeddings out of scope for an optional future extension.
- Document configuration, model cache behavior, CLI reindexing, and Docker/optional dependency usage; add unit and integration tests.

## Capabilities

### New Capabilities

- `wiki-embeddings`: optional local embedding configuration, chunking, SQLite vector persistence, incremental maintenance, model-change detection, and full reindexing.
- `hybrid-search`: keyword, semantic, and hybrid retrieval behavior, result fusion, filters, fallbacks, and integration with existing search/Q&A/report flows.

### Modified Capabilities

(None; no existing OpenSpec capabilities are defined in this repository.)

## Impact

- **Code**: `src/mcptube/config.py`, new embedding modules under `src/mcptube/embeddings/`, `src/mcptube/storage/vectorstore.py` (replace/deprecate the unused Chroma scaffold), `src/mcptube/wiki/` storage/engine/repository, `src/mcptube/service.py`, `src/mcptube/server.py`, `src/mcptube/cli.py`, `pyproject.toml`, `.env.example`, `Dockerfile`/`docker-compose.yaml` options, `README.md`, and tests.
- **Storage**: new SQLite tables/file under `MCPTUBE_DATA_DIR` (e.g. `embeddings.db`); model weights cached under the persistent data directory or configured cache path, not baked into the image.
- **APIs/tools**: existing MCP tool names and response shapes remain compatible; `wiki_search` and library search gain an optional `mode` parameter. New CLI command `mcptube reindex-embeddings`.
- **Dependencies**: optional `embeddings` extra (local CPU inference runtime, tokenizer, numerical library); default install and image continue working without it. No ChromaDB dependency and no reranking model.
