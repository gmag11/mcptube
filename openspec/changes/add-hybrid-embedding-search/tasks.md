# Tasks

## 1. Dependencies and configuration

- [x] 1.1 Add an optional `embeddings` extra (local CPU runtime, tokenizer, NumPy) to `pyproject.toml` and verify the default install still succeeds without it
- [x] 1.2 Add embedding settings (`enabled`, model, revision, dimensions, backend, cache dir) to `src/mcptube/config.py` and `.env.example`, and verify validation/default tests pass
- [x] 1.3 Implement the local EmbeddingGemma 2 text adapter with task prefixes, MRL dimensions, FP32/BF16 guard, and model cache under `MCPTUBE_DATA_DIR`; verify unit tests cover vector shape, normalization, and finite values

## 2. SQLite embedding storage and chunking

- [x] 2.1 Replace the unused Chroma scaffold with a SQLite embedding store (`embeddings.db`) storing chunks, vectors, and model metadata; verify CRUD/delete tests pass
- [x] 2.2 Implement page chunking that preserves page type, video ID, chunk index, and transcript timestamp ranges; verify tests cover short pages, long transcripts, and deterministic chunk IDs
- [x] 2.3 Implement vector similarity search with cosine scoring and per-slug deduplication; verify ranking and deduplication tests pass

## 3. Incremental indexing and reindexing

- [x] 3.1 Hook embedding indexing into wiki page save/update/delete paths so changed pages replace their chunks and deleted pages remove them; verify integration tests pass
- [x] 3.2 Ensure embedding failures during page ingestion log a warning and do not fail the save; verify failure-isolation test passes
- [x] 3.3 Add model metadata mismatch detection and stale-index handling; verify stale semantic search is rejected and hybrid falls back to keyword
- [x] 3.4 Add `mcptube reindex-embeddings` command with transactional rebuild and processed counts; verify success and failure exit-code tests pass

## 4. Hybrid retrieval and search modes

- [x] 4.1 Implement FTS5 + cosine reciprocal rank fusion with configurable candidate pool and page deduplication; verify fusion tests cover paraphrase and exact-keyword scenarios
- [x] 4.2 Add `mode` (`keyword`, `semantic`, `hybrid`) to repository/service search paths with correct defaults, fallback, and semantic error behavior; verify tests for all modes
- [x] 4.3 Preserve page-type, tag, and video-scoping filters in semantic/hybrid paths; verify filter-scope tests pass
- [x] 4.4 Expose optional `mode` on CLI and MCP `wiki_search` and library search without changing existing response shapes; verify MCP integration tests pass

## 5. Q&A, reports, and synthesis integration

- [x] 5.1 Update `wiki_ask`, `ask_video`, `ask_videos`, `generate_report_from_query`, and `synthesize` candidate retrieval to use configured hybrid search with keyword fallback; verify existing tests still pass
- [x] 5.2 Add integration tests confirming hybrid candidates are used when enabled and keyword behavior is unchanged when disabled

## 6. Documentation, Docker, and validation

- [x] 6.1 Document configuration, model cache, reindex workflow, fallback behavior, and the deferred reranker/multimodal rationale in `README.md`
- [x] 6.2 Add optional embedding extra installation support/documentation for Docker without baking model weights; verify multi-architecture image build configuration remains valid
- [x] 6.3 Run the full test suite and `openspec validate add-hybrid-embedding-search --strict`; verify all pass
- [x] 6.4 Run a manual smoke test with a mixed English/Spanish paraphrase query, confirming hybrid improves results and keyword-only mode still works
