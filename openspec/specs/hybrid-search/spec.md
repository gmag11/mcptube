# hybrid-search Specification

## Purpose

Provide keyword, semantic, and hybrid retrieval over ingested wiki knowledge so users and MCP clients can find relevant pages even when queries use different wording or languages.

## Requirements

### Requirement: Hybrid retrieval combines keyword and semantic signals

When embeddings are enabled and the index is current, the system SHALL combine keyword ranking and semantic vector similarity into a fused ranking of wiki pages. Results MUST be deduplicated by page slug, keeping the best ranked evidence for each page, and MUST be returned in a deterministic order.

#### Scenario: Paraphrase query finds semantically related page
- **WHEN** a query shares little or no lexical overlap with a relevant wiki page but is semantically related
- **THEN** hybrid retrieval MUST include that page in the results ranked ahead of unrelated pages

#### Scenario: Exact keyword matches are preserved
- **WHEN** a query contains a distinctive term present in a wiki page
- **THEN** hybrid retrieval MUST preserve the keyword match in the fused result set

#### Scenario: Chunk matches are deduplicated by page
- **WHEN** multiple chunks from the same wiki page match a query
- **THEN** hybrid retrieval MUST return that page only once using its best-ranked chunk

#### Scenario: Hybrid falls back to keyword search
- **WHEN** embeddings are disabled, unavailable, or stale while hybrid mode is requested
- **THEN** the system MUST return keyword search results without failing the request

### Requirement: Selectable search modes with backward compatibility

Wiki search and library search SHALL accept an optional `mode` parameter with values `keyword`, `semantic`, or `hybrid`. When embeddings are enabled and current, the default mode MUST be `hybrid`; otherwise the default MUST be `keyword`. Existing callers that do not pass `mode` MUST continue receiving the same page result structure as before.

#### Scenario: Existing caller remains compatible
- **WHEN** an existing CLI or MCP client invokes search without specifying a mode
- **THEN** the response MUST retain the existing wiki page list structure and field semantics

#### Scenario: Keyword mode works without embeddings
- **WHEN** a caller requests `mode=keyword` and embeddings are disabled or unavailable
- **THEN** the system MUST return FTS5 keyword results without requiring the embedding model

#### Scenario: Semantic mode requires a current index
- **WHEN** a caller requests `mode=semantic` and embeddings are disabled, unavailable, or stale
- **THEN** the system MUST return a clear actionable error instead of silent empty results or stale vectors

#### Scenario: Semantic mode excludes unrelated pages
- **WHEN** a caller requests `mode=semantic` with a current index
- **THEN** the system MUST return pages ranked by semantic similarity to the query using the existing page result structure

### Requirement: Filters and scoping apply to all search modes

Hybrid and semantic search SHALL honor the same page-type, tag, and video-scoping filters as keyword search where those filters are supported, and MUST NOT return pages outside the requested scope.

#### Scenario: Page type and tag filters are preserved
- **WHEN** a caller applies a page-type or tag filter to hybrid or semantic search
- **THEN** returned pages MUST satisfy the filter and only matching pages from the embedding index may be considered

#### Scenario: Video-scoped search stays scoped
- **WHEN** a caller searches with a video identifier
- **THEN** returned results MUST be limited to the content associated with that video, consistent with existing scoped search behavior

### Requirement: Q&A, reports, and synthesis use configured retrieval

The system SHALL use the configured search behavior for candidate retrieval in wiki Q&A, video Q&A, cross-video reports, and synthesis, and SHALL preserve existing answer/report output contracts and source attribution.

#### Scenario: Wiki Q&A retrieves candidates with hybrid search
- **WHEN** embeddings are enabled and a user asks a question through wiki Q&A
- **THEN** candidate pages MUST be selected using hybrid retrieval and the answer MUST retain existing citation/source attribution behavior

#### Scenario: Report and synthesis retrieval benefit from hybrid search
- **WHEN** embeddings are enabled and a user generates a report or synthesis from a query
- **THEN** candidate pages MUST be selected using hybrid retrieval while the returned report/synthesis data structure remains compatible

#### Scenario: Disabled embeddings preserve previous retrieval behavior
- **WHEN** embeddings are disabled or unavailable
- **THEN** Q&A, reports, and synthesis MUST continue using existing keyword retrieval behavior
