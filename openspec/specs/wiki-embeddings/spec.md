# wiki-embeddings Specification

## Purpose

Maintain optional local semantic embeddings for wiki pages and transcript chunks in SQLite so retrieval can understand paraphrases and multiple languages without a separate vector database.

## Requirements

### Requirement: Optional local embedding index

The system SHALL provide an opt-in local embedding index for wiki content and SHALL keep ingestion and keyword search fully functional when embeddings are disabled or unavailable.

#### Scenario: Default keyword-only operation
- **WHEN** embedding support is not enabled
- **THEN** ingestion and search MUST work using keyword retrieval without downloading model weights or requiring optional embedding dependencies

#### Scenario: Embeddings enabled
- **WHEN** the user enables embeddings through documented configuration
- **THEN** the system MUST load the configured local text model and maintain embeddings for searchable wiki content

#### Scenario: Embedding failure does not break ingestion
- **WHEN** model download, model loading, or embedding generation fails while saving or updating a wiki page
- **THEN** the wiki page MUST still be saved, a warning MUST be logged, and keyword search MUST continue working

### Requirement: Reproducible local model configuration

The system SHALL allow configuring the local embedding model identifier, model revision, output dimensions, and cache location, and SHALL persist model identity, revision, and dimensions with the stored index. Model weights MUST NOT be included in the package or downloaded during installation, and SHALL be cached in a persistent local directory when embeddings are enabled.

#### Scenario: Configuration persists model metadata
- **WHEN** embeddings are generated and stored for wiki content
- **THEN** the index MUST record the model identifier, revision, output dimensions, and embedding format version used to produce the vectors

#### Scenario: Matryoshka dimensions are configurable
- **WHEN** the user configures a supported truncated dimension such as 256, 512, or 768
- **THEN** stored and query vectors MUST use that dimension and cosine similarity MUST be computed between normalized vectors of the configured dimension

#### Scenario: Local-only operation
- **WHEN** embeddings are enabled
- **THEN** embedding generation MUST run locally without requiring external API keys or sending content to external services

### Requirement: SQLite-backed chunk and vector storage

The system SHALL persist searchable chunks and their embeddings in a local SQLite database under the configured data directory. Each stored chunk MUST retain the page slug, page type, video identifier and transcript timestamp range when applicable, chunk index, chunk text, and embedding vector. Saving a page MUST replace its previous chunks and vectors, and deleting a page MUST remove all chunks and vectors for that page.

#### Scenario: Page save indexes chunks
- **WHEN** embedding support is enabled and a wiki page is created or updated
- **THEN** the system MUST store updated chunks and vectors for that page slug and MUST remove superseded chunks for the same slug

#### Scenario: Page deletion removes embeddings
- **WHEN** a wiki page or video is deleted
- **THEN** all stored chunks and vectors for the deleted page slugs MUST be removed from the embedding store

#### Scenario: Long content is chunked with metadata
- **WHEN** a wiki page contains long transcript or contribution content
- **THEN** the system MUST split it into bounded chunks that preserve page metadata and transcript timestamp ranges instead of embedding the entire page as one vector

### Requirement: Reindexing and stale index handling

The system SHALL provide a CLI command `mcptube reindex-embeddings` that rebuilds the embedding index for all current wiki pages using the active configuration. The system SHALL detect when stored vectors were produced with a different model, revision, dimensions, or format version and MUST NOT return those stale vectors as semantic search results.

#### Scenario: Model change invalidates old vectors
- **WHEN** the configured embedding model, revision, dimensions, or format version differs from the stored metadata
- **THEN** semantic search MUST treat the stored index as stale, hybrid search MUST fall back to keyword results, and explicit semantic mode MUST return a clear error requiring reindexing

#### Scenario: Full reindex rebuilds the index
- **WHEN** the user runs `mcptube reindex-embeddings`
- **THEN** the command MUST rebuild chunks and vectors for all current wiki pages, update the stored model metadata, report the number of processed pages and chunks, and exit successfully

#### Scenario: Reindex failure is reported
- **WHEN** reindexing cannot load the model or complete
- **THEN** the command MUST exit with a non-zero status and print an actionable error without corrupting the previously stored index
