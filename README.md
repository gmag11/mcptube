# 🎬 mcptube-vision

**YouTube video knowledge engine — transcripts, vision, and persistent wiki.**

[![PyPI](https://img.shields.io/pypi/v/mcptube)](https://pypi.org/project/mcptube/)
[![Python](https://img.shields.io/pypi/pyversions/mcptube)](https://pypi.org/project/mcptube/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

mcptube-vision transforms YouTube videos into a persistent, structured knowledge base using both transcripts and visual frame analysis. Built on the [Karpathy LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) pattern: knowledge compounds with every video you add.

> **Evolved from [mcptube](https://pypi.org/project/mcptube/) v0.1** — mcptube-vision replaces semantic chunk search with a persistent wiki that gets smarter with every video ingested.

---

## 🧠 How It Works

Traditional video tools re-discover knowledge from scratch on every query. mcptube-vision is different:

```
           mcptube v0.1                    mcptube-vision
    ┌─────────────────────┐         ┌─────────────────────────┐
    │ Query → vector search│         │ Video ingested → LLM     │
    │ → raw chunks → LLM  │         │ extracts knowledge →     │
    │ → answer (from scratch│        │ wiki pages created →     │
    │   every time)        │         │ cross-references built   │
    └─────────────────────┘         │                         │
                                    │ Query → FTS5 + agent    │
                                    │ → reasons over compiled  │
                                    │   knowledge → answer     │
                                    └─────────────────────────┘
```

| | v0.1 (Video Search Engine) | vision (Video Knowledge Engine) |
|---|---|---|
| **On ingest** | Chunk transcript, embed in vector DB | LLM watches + reads, writes wiki pages |
| **On query** | Find similar chunks | Agent reasons over compiled knowledge |
| **Frames** | Timestamp or keyword extraction | Scene-change detection + vision model |
| **Cross-video** | Re-search all chunks each time | Connections already in the wiki |
| **Over time** | Library of isolated videos | Compounding knowledge base |

---

## 🏗️ Technical Architecture

mcptube-vision is built around a core insight: **video knowledge should compound, not be re-discovered**. Every architectural decision flows from this principle.

### System Overview

```mermaid
flowchart TD
    YT[YouTube URL] --> EXT[YouTubeExtractor\ntranscript + metadata]
    EXT --> FRAMES[SceneFrameExtractor\nffmpeg scene-change detection]
    FRAMES --> VISION[VisionDescriber\nLLM vision model]
    VISION --> WIKI_EXT[WikiExtractor\nLLM knowledge extraction]
    EXT --> WIKI_EXT
    WIKI_EXT --> WIKI_ENG[WikiEngine\nmerge + update]
    WIKI_ENG --> FILE[FileWikiRepository\nJSON pages on disk]
    WIKI_ENG --> FTS[SQLite FTS5\nsearch index]
    FILE --> AGENT[Ask Agent\nFTS5 → LLM reasoning]
    FTS --> AGENT
    FILE --> CLI[CLI / MCP Server]
    FTS --> CLI

    subgraph Ingestion Pipeline
        EXT
        FRAMES
        VISION
        WIKI_EXT
    end

    subgraph Knowledge Store
        WIKI_ENG
        FILE
        FTS
    end

    subgraph Retrieval
        AGENT
    end
```
The system overview shows three distinct subsystems connected by a unidirectional data flow. The **Ingestion Pipeline** (left) transforms a raw YouTube URL into structured knowledge through four stages: transcript extraction, scene-change frame detection, vision-model description, and LLM-powered knowledge extraction. Each stage enriches the signal — raw video becomes text, text becomes typed knowledge objects.

The **Knowledge Store** (center) is the persistent layer. The WikiEngine applies merge semantics — deciding whether to create new pages or append to existing ones — then writes JSON files to disk and updates the FTS5 search index in parallel. These two stores serve different access patterns: files for full-page reads and exports, FTS5 for sub-millisecond keyword retrieval.

The **Retrieval** layer (right) combines both stores. The Ask Agent first narrows via FTS5, then loads full pages from disk, and finally reasons over candidates with structural awareness from the wiki TOC. The CLI and MCP Server sit alongside as thin presentation layers — they never contain business logic.


---

### Ingestion Flow

```mermaid
sequenceDiagram
    participant User
    participant CLI
    participant YouTubeExtractor
    participant SceneFrameExtractor
    participant VisionDescriber
    participant WikiExtractor
    participant WikiEngine
    participant FileRepo
    participant FTS5

    User->>CLI: mcptube add <url>
    CLI->>YouTubeExtractor: fetch transcript + metadata
    YouTubeExtractor-->>CLI: segments, duration, channel

    CLI->>SceneFrameExtractor: extract scene frames (ffmpeg)
    SceneFrameExtractor-->>CLI: frame images (scene_000x.jpg)

    CLI->>VisionDescriber: describe frames (LLM vision)
    VisionDescriber-->>CLI: frame descriptions (prose)

    CLI->>WikiExtractor: extract knowledge\n(transcript + frame descriptions)
    WikiExtractor-->>CLI: entities, topics, concepts, video page

    CLI->>WikiEngine: merge into wiki
    WikiEngine->>FileRepo: write/update JSON pages\n(append entities, rewrite synthesis)
    WikiEngine->>FTS5: update search index
    FileRepo-->>WikiEngine: ✅
    FTS5-->>WikiEngine: ✅
    WikiEngine-->>CLI: wiki processed
    CLI-->>User: ✅ Added + Wiki: full_analysis
```

The ingestion flow is a **write-once pipeline** — LLM-heavy at ingest time, but never repeated for the same video. This is the key cost tradeoff: invest tokens upfront to build compiled knowledge, so retrieval is cheap.

The sequence shows two critical branching points. First, after transcript extraction, the pipeline forks into vision processing (scene frames → LLM vision descriptions) and feeds both streams into the WikiExtractor. This dual-signal approach means the LLM sees both what was *said* and what was *shown* — critical for content like coding tutorials or slide-based lectures where the transcript alone misses visual information.

Second, the WikiEngine merge step is where knowledge compounding happens. Rather than blindly writing new pages, it checks for existing entities, topics, and concepts — appending new video contributions to existing pages and rewriting synthesis summaries. This is why ingesting video #10 makes the wiki smarter about videos #1–9 too: shared concepts get richer synthesis with each new source.

The final FTS5 index update runs synchronously after the file write, ensuring search consistency. There is no eventual-consistency window — once `add_video` returns, all new knowledge is immediately searchable.

---

### Retrieval Flow

```mermaid
sequenceDiagram
    participant User
    participant CLI
    participant FTS5
    participant FileRepo
    participant Agent

    User->>CLI: mcptube ask "What is RLHF?"

    CLI->>FTS5: keyword search (sanitized query)
    FTS5-->>CLI: candidate page slugs (ranked)

    CLI->>FileRepo: load candidate pages (JSON)
    FileRepo-->>CLI: wiki pages (entities, topics, concepts)

    CLI->>FileRepo: load wiki TOC
    FileRepo-->>CLI: table of contents (all page titles + types)

    CLI->>Agent: candidates + TOC + question
    Agent-->>CLI: reasoned answer with source citations

    CLI-->>User: answer + (source-slug) citations
```

The retrieval flow is deliberately **two-stage** to balance cost and intelligence. The first stage — FTS5 keyword search — runs entirely locally with zero LLM tokens, narrowing thousands of wiki pages to a ranked handful in milliseconds. Query sanitization strips special characters (e.g. `?`, `!`) that would break FTS5 syntax, ensuring robustness for natural-language questions.

The second stage loads two types of context for the agent: the **candidate pages** (full detail — summaries, contributions, entity references) and the **wiki TOC** (a compact structural map of all knowledge). The TOC is critical — it gives the agent awareness of what it *doesn't* know. Without it, the agent would hallucinate answers from weak matches. With it, the agent can reason: "The wiki has pages on RLHF and scaling laws, but nothing on quantum computing — so I should say I don't have that information."

In CLI mode (BYOK), the agent is an LLM call that synthesizes the final answer with source citations. In MCP server mode (passthrough), this stage returns the raw candidates and TOC to the client — letting the client's own model (Copilot, Claude, Gemini) do the reasoning. This dual-mode design means the server never requires an API key when used via MCP.

---

### Subsystem Breakdown

#### 1. Ingestion Pipeline

**YouTubeExtractor** pulls transcript segments via `youtube-transcript-api` and video metadata via `yt-dlp`. Transcripts are chunked by natural segment boundaries, not fixed token windows — preserving semantic coherence.

**SceneFrameExtractor** uses ffmpeg's perceptual scene-change filter (`select='gt(scene,{threshold})'`) rather than fixed-interval sampling. This is deliberate: fixed intervals waste tokens on static frames (slides held for 30s), while scene-change detection captures *transitions* — the moments of highest information density. The threshold (default `0.4`) is configurable.

**VisionDescriber** sends detected frames to a vision-capable LLM (GPT-4o, Claude, Gemini — auto-detected via API key priority). Frame descriptions are plain prose, not structured JSON, to maximise the LLM's descriptive latitude.

**Why this matters:** A transcript of a coding tutorial misses the code on screen. Scene-change vision capture recovers that signal without the token cost of dense fixed-interval sampling.

---

#### 2. WikiEngine — The Novel Core ⭐

Inspired by the [Karpathy LLM Wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f), this is the most architecturally distinctive component.

**WikiExtractor** takes the combined transcript + frame descriptions and prompts an LLM to extract four typed knowledge objects:

| Type | Semantics | Update Policy |
|------|-----------|---------------|
| `video` | Immutable per-video summary + timestamps | Write-once |
| `entity` | People, tools, companies | Append-only — new references added, never overwritten |
| `topic` | Broad themes (e.g. "Scaling Laws") | Synthesis rewritten; per-video contributions immutable |
| `concept` | Specific ideas (e.g. "RLHF") | Synthesis rewritten; per-video contributions immutable |

**WikiEngine** handles merge semantics — when a new video references an existing entity or concept, it integrates the new evidence without destroying prior contributions. This is a **CRDT-like append model** for knowledge, not a vector store replacement index.

**Why this matters:** Vector stores are retrieval indexes — they don't synthesize. Two videos about "attention mechanisms" produce two isolated chunks. The WikiEngine merges them into a single `concept-attention-mechanisms` page with a synthesis that evolves as evidence accumulates. Knowledge compounds.

Version history is maintained for all non-immutable pages — every synthesis rewrite is snapshotted, enabling full auditability.

---

#### 3. Storage Layer

**FileWikiRepository** stores wiki pages as JSON on disk, one file per page. Chosen over a document DB deliberately:
- Human-readable and git-diffable
- Trivially exportable to markdown/HTML
- Schema evolution without migrations

**SQLite FTS5** maintains a parallel search index over page titles, tags, and content as the zero-config, deterministic baseline. An optional local embedding layer (EmbeddingGemma 2 text encoder) stores vectors in SQLite (`embeddings.db`) and adds semantic recall for paraphrases and multilingual queries, fused with FTS5 via Reciprocal Rank Fusion.

**Why not ChromaDB/Pinecone?** MCPTube is single-user and wiki pages are already compiled knowledge rather than raw chunks; a separate vector database server adds operational and dependency overhead without a benefit at this scale. SQLite storage keeps backups, volumes, and reset behavior simple, and keyword search still works if embeddings are disabled or unavailable.

---

#### 4. Hybrid Retrieval Agent ⭐

The `ask` command uses a deliberate two-stage pattern:

1. **Candidate retrieval** — FTS5 keyword search (milliseconds, zero LLM cost), optionally fused with local semantic candidates from the embedding index (RRF)
2. **LLM agent** — receives candidates + the wiki table of contents, reasons about relevance, synthesizes a grounded answer with source citations

**Why this matters over RAG:** Standard RAG retrieves chunks and generates. The agent here retrieves *compiled knowledge pages* and *reasons*. The wiki TOC gives the agent structural awareness of what knowledge exists — enabling it to correctly say "I don't have information about X" rather than hallucinating from weak chunk matches.

---

#### 5. MCP Server

Exposes all subsystems as tools consumable by any MCP-compatible client. Report and synthesis tools use a **passthrough pattern** — returning structured data for the client's own LLM to analyse, rather than making a second LLM call server-side. This avoids double-billing and lets the client model apply its own reasoning style.

---

### Key Design Decisions

| Decision | Alternative Considered | Reason |
|----------|----------------------|--------|
| Scene-change frame extraction | Fixed-interval sampling | Higher signal/token ratio |
| Wiki knowledge model | Vector store chunks | Knowledge compounds; no re-discovery per query |
| FTS5 retrieval | Embedding similarity | Deterministic zero-cost baseline; optional local embeddings add semantic recall |
| SQLite embedding storage | ChromaDB/vector DB | Single-user scale does not need a separate vector database |
| File-based wiki storage | SQLite/document DB | Human-readable, git-diffable, zero migrations |
| Append-only entity updates | Full rewrite | Source attribution preserved; full auditability |
| Passthrough MCP reports | Server-side LLM | Avoids double-billing; client model reasons |

---

## ✨ Features

| Feature | CLI | MCP Server |
|---------|:---:|:----------:|
| Add/remove YouTube videos | ✅ | ✅ |
| Wiki knowledge base (auto-built) | ✅ | ✅ |
| Scene-change frame extraction + vision analysis | ✅ | ✅ |
| Full-text wiki search (FTS5) | ✅ | ✅ |
| Agentic Q&A over wiki | ✅ | ✅ |
| Browse wiki pages (entities, topics, concepts) | ✅ | ✅ |
| Wiki version history | ✅ | ✅ |
| Wiki export (markdown, HTML) | ✅ | — |
| Illustrated reports (single & cross-video) | ✅ (BYOK) | ✅ (passthrough) |
| YouTube discovery + clustering | ✅ (BYOK) | ✅ |
| Cross-video synthesis | ✅ (BYOK) | ✅ (passthrough) |
| Text-only processing mode | ✅ | ✅ |

**BYOK** = Bring Your Own Key (Anthropic, OpenAI, or Google)
**Passthrough** = The MCP client's own LLM does the analysis

---

## 📦 Installation

### Prerequisites

- **Python 3.12 or 3.13**
- **ffmpeg** — required for frame extraction ([install guide](https://ffmpeg.org/download.html))
- **Node.js, Deno, or Bun** — required by yt-dlp's JavaScript challenge solver for some YouTube videos (`yt-dlp-ejs` is installed as a Python dependency)

### Recommended: pipx

```bash
pipx install mcptube --python python3.12
```

### Alternative: pip

```bash
python3.12 -m venv venv
source venv/bin/activate
pip install mcptube
```

### Verify installation

```bash
mcptube --help
```

### Docker (server mode)

The repository includes a `Dockerfile`, `docker-compose.yaml`, and a `setup-mcptube.sh` helper. The image builds this fork from source using `uv` and bundles Python 3.12, ffmpeg, Deno (for yt-dlp JS challenges), `yt-dlp`, and `yt-dlp-ejs`.

```bash
cp .env.example .env    # optional: add your BYOK LLM API keys
./setup-mcptube.sh
```

Or run Docker Compose directly (use a fresh build to get the latest `yt-dlp`):

```bash
docker compose build --pull --no-cache && docker compose up -d
```

The MCP server is exposed at `http://127.0.0.1:9093/mcp`, the web dashboard is served at `http://127.0.0.1:9093/`, and library data is persisted in the `mcptube-data` volume. Configure your MCP client with the `/mcp` URL (see [MCP Client Setup](#-mcp-client-setup)).

- The port is bound to `127.0.0.1` because authentication is not implemented yet. Change it in `docker-compose.yaml` if you need LAN access.
- `yt-dlp` is installed as a dependency at image build time and does not update automatically. Rebuild without cache to always pick up the latest version:

```bash
docker compose build --pull --no-cache && docker compose up -d
```

### Published image and CI

The GitHub Actions workflow `.github/workflows/docker-publish.yml` builds and publishes multi-architecture images (`linux/amd64` and `linux/arm64`) to GHCR (`ghcr.io/<owner>/<repo>`):

- **On tag push**: always builds and publishes the image.
- **Monthly** (first day of the month at 06:00 UTC): checks the latest `yt-dlp` version on PyPI and compares it with the `io.mcptube.yt-dlp.version` label of the published `latest` image, building only if they differ.
- **Manual**: can be triggered with `workflow_dispatch`.

Image tags:

- `<version>-<yt-dlp version>` — e.g. `0.2.2-2026.12.12`, using the Git tag version (without leading `v`) or the latest Git tag on scheduled runs, falling back to `pyproject.toml` when there are no tags.
- `<major>` and `<major>.<minor>` — e.g. `0` and `0.2`.
- `latest`.

All aliases are updated together on every build. The image is pulled with `docker pull ghcr.io/<owner>/<repo>:latest`. Packages are private by default; set the package visibility to public if you want anonymous pulls.

---

## 🚀 Quick Start

```bash
# 1. Add a video (builds wiki automatically)
mcptube add "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

# 2. Add with text-only processing (cheaper, faster)
mcptube add "https://www.youtube.com/watch?v=abc123" --text-only

# 3. Browse the wiki
mcptube wiki list
mcptube wiki show "video-dQw4w9WgXcQ"

# 4. Search the knowledge base
mcptube search "main topic"

# 5. Ask a question (agentic retrieval over wiki)
mcptube ask "What are the key ideas discussed?"

# 6. View the table of contents
mcptube wiki toc
```

> 💡 **Always wrap multi-word arguments in double quotes.**

---
## 📖 CLI Reference

### Library Management

| Command | Description | Example |
|---------|-------------|---------|
| `mcptube add "<url>"` | Ingest video + build wiki (full analysis) | `mcptube add "https://youtu.be/dQw4w9WgXcQ"` |
| `mcptube add "<url>" --text-only` | Ingest without vision processing | `mcptube add "https://youtu.be/abc" --text-only` |
| `mcptube list` | List all videos with tags | `mcptube list` |
| `mcptube info <query>` | Show full video details (transcript, chapters) | `mcptube info 1` |
| `mcptube remove <query>` | Remove video + clean wiki references | `mcptube remove 1` |

> `<query>` can be a video index number, video ID, or partial title.

---

### Wiki Knowledge Base

| Command | Description | Example |
|---------|-------------|---------|
| `mcptube wiki list` | Browse all wiki pages | `mcptube wiki list` |
| `mcptube wiki list --type <type>` | Filter by type: `video`, `entity`, `topic`, `concept` | `mcptube wiki list --type concept` |
| `mcptube wiki list --tag <tag>` | Filter by tag | `mcptube wiki list --tag AI` |
| `mcptube wiki show <slug>` | Read a specific wiki page in full | `mcptube wiki show "entity-openai"` |
| `mcptube wiki search "<query>"` | Full-text search across all wiki pages | `mcptube wiki search "attention"` |
| `mcptube wiki toc` | Table of contents (all pages, compact) | `mcptube wiki toc` |
| `mcptube wiki history <slug>` | Version history for a wiki page | `mcptube wiki history "topic-ml"` |
| `mcptube wiki export` | Export all pages as markdown (default) | `mcptube wiki export -o wiki_export/` |
| `mcptube wiki export --format html` | Export all pages as single HTML file | `mcptube wiki export --format html -o wiki.html` |
| `mcptube wiki export --page <slug>` | Export a single page | `mcptube wiki export --page "entity-openai" -o openai.md` |

---

### Search & Ask

| Command | Description | Example |
|---------|-------------|---------|
| `mcptube search "<query>"` | Search wiki (hybrid by default when embeddings enabled) | `mcptube search "transformers"` |
| `mcptube search "<query>" --mode keyword` | Force keyword-only search | `mcptube search "transformers" --mode keyword` |
| `mcptube ask "<question>"` | Agentic Q&A over wiki (BYOK) | `mcptube ask "What is self-attention?"` |
| `mcptube reindex-embeddings` | Rebuild optional embedding index | `mcptube reindex-embeddings` |

---

### Frames

| Command | Description | Example |
|---------|-------------|---------|
| `mcptube frame <query> <timestamp>` | Extract frame at exact timestamp (seconds) | `mcptube frame 1 30.5` |
| `mcptube frame-query <query> "<description>"` | Extract frame by transcript match | `mcptube frame-query 1 "when they show the diagram"` |

---

### Analysis & Reports (BYOK)

| Command | Description | Example |
|---------|-------------|---------|
| `mcptube classify <query>` | LLM classify + tag a video | `mcptube classify 1` |
| `mcptube report <query>` | Generate illustrated report for one video | `mcptube report 1` |
| `mcptube report <query> --focus "<topic>"` | Guide report with a focus query | `mcptube report 1 --focus "RLHF"` |
| `mcptube report <query> --format html -o <file>` | Save report as HTML | `mcptube report 1 --format html -o report.html` |
| `mcptube report-query "<topic>"` | Cross-video report on a topic | `mcptube report-query "scaling laws"` |
| `mcptube report-query "<topic>" --tag <tag>` | Cross-video report filtered by tag | `mcptube report-query "AI" --tag research` |
| `mcptube report-query "<topic>" -o <file>` | Save cross-video report | `mcptube report-query "AI" --format html -o report.html` |
| `mcptube synthesize-cmd "<topic>" -v <id> -v <id>` | Cross-video theme synthesis | `mcptube synthesize-cmd "RLHF" -v id1 -v id2` |
| `mcptube synthesize-cmd "<topic>" -v <id> --format html -o <file>` | Save synthesis as HTML | `mcptube synthesize-cmd "AI" -v id1 --format html -o out.html` |
| `mcptube discover "<topic>"` | Search YouTube, cluster results (no ingest) | `mcptube discover "prompt engineering"` |

---

### Server

| Command | Description |
|---------|-------------|
| `mcptube serve` | Start MCP server + web dashboard over HTTP (default `127.0.0.1:9093`) |
| `mcptube serve --stdio` | Use stdio transport instead of HTTP (for Claude Desktop) |
| `mcptube serve --host <host> --port <port>` | Custom host/port |
| `mcptube serve --reload` | Hot-reload mode for development |

---

## 🖥️ Web Dashboard

`mcptube serve` also serves a responsive dashboard at `http://<host>:<port>/` (MCP remains at `/mcp`). Every screen reads real data from the library:

- **Overview** — real library counts, recent pages/videos, and search pipeline status.
- **Search** — hybrid, semantic or keyword search with page-type and tag filters.
- **Video Library** — filter/sort/paginate videos, add or remove videos, inspect transcripts and chapters, extract frames.
- **Wiki Pages** — browse/filter pages, inspect entities, topics, concepts and video notes, rebuild embeddings.
- **Ask Wiki** — grounded Q&A with cited sources and retrieval details (requires a configured LLM provider).
- **Embeddings & Index** — runtime status, per-type chunk distribution, configuration, storage sizes and reindex action.
- **Reports** — generate and persist single-video, cross-video and theme-synthesis reports in `<data_dir>/reports`.
- **Discovery** — search YouTube by topic and add results to the library.

The JSON API is available under `/api/*` (for example `GET /api/overview`, `GET /api/search?q=...`, `POST /api/videos`). The dashboard supersedes mock-only design elements from the FigCraft source such as saved searches, playlist import, log viewers and unsupported filters; only operations backed by the service layer are exposed.

### Authentication

Authentication is **disabled by default** (`MCPTUBE_AUTH_ENABLED=false`). When enabled, the dashboard, `/api/*` and `/mcp` require authentication, while the current unauthenticated behavior is unchanged when disabled.

#### Local accounts

Local accounts use username/password credentials with scrypt password hashes stored in `<data_dir>/auth.db`. Sessions are server-side, delivered as `HttpOnly`/`SameSite=Lax` cookies (marked `Secure` when `MCPTUBE_PUBLIC_URL` is HTTPS), and mutating API calls require an `X-CSRF-Token` header.

- The **first local user created is automatically an administrator** (whether created through registration or CLI).
- If an **administrator unlinks their OIDC identity while local password sign-in is disabled, local sign-in is automatically re-enabled** (persisted setting) to prevent administrator lockout; non-admin unlinks do not change the global local-sign-in setting.
- Local self-registration is controlled by `MCPTUBE_AUTH_ALLOW_REGISTRATION` (default `true`) and can be disabled/enabled at runtime by an administrator in **Account → Administration**. When disabled, `POST /api/auth/register` returns HTTP 403 and the login page hides the registration form.
- Local username/password sign-in is controlled by `MCPTUBE_AUTH_LOCAL_ENABLED` (default `true`) and can also be disabled/enabled at runtime by an administrator. Disabling it blocks password login and registration while keeping OIDC login available. Existing sessions remain until logout/expiry, and CLI commands remain available as break-glass recovery.
- Admins can also toggle both settings with `mcptube auth set-registration on|off` and `mcptube auth set-local-login on|off`.

CLI administration:

| Command | Description |
|---------|-------------|
| `mcptube auth create-user <username> [--display-name ...] [--email ...]` | Create a local account (interactive password prompt; first user is admin) |
| `mcptube auth set-password <username>` | Reset password and revoke sessions/tokens |
| `mcptube auth list-users` | List accounts with status and role |
| `mcptube auth disable-user <username>` / `enable-user <username>` | Disable or re-enable an account |
| `mcptube auth create-token <username> [--name ...] [--expires-in-days N]` | Create a personal access token (printed once) |
| `mcptube auth set-registration on\|off` | Toggle local self-registration |
| `mcptube auth set-local-login on\|off` | Toggle local username/password sign-in |

#### Authentik / OIDC

OIDC is enabled when `MCPTUBE_OIDC_ISSUER_URL`, `MCPTUBE_OIDC_CLIENT_ID` and `MCPTUBE_OIDC_CLIENT_SECRET` are all set. In Authentik create an OAuth2/OIDC confidential provider (Authorization Code grant, scopes `openid profile email`) and register **both** redirect URIs:

- `{MCPTUBE_PUBLIC_URL}{MCPTUBE_OIDC_REDIRECT_PATH}` (default `/auth/callback`) for dashboard login and account linking.
- `{MCPTUBE_PUBLIC_URL}{MCPTUBE_OIDC_MCP_REDIRECT_PATH}` (default `/auth/mcp/callback`) for MCP OAuth clients.

For MCP OAuth clients to stay signed in, also add Authentik's `offline_access` scope mapping (*authentik default OAuth Mapping: OpenID 'offline_access'*) to the provider's selected scopes. Authentik access tokens last 5 minutes by default and it only issues refresh tokens for that scope. MCPTube requests it automatically for MCP sign-in when the provider advertises it (restart MCPTube after changing the provider, then sign in again from the MCP client). MCP access tokens then last 1 hour and are renewed until the provider's refresh token expires. The Docker image keeps this OAuth state (encrypted) in the data volume via `FASTMCP_HOME`, so MCP sign-ins survive container recreation.

OIDC identities are **never auto-provisioned or matched by email**. Sign in locally first, open **Account**, and click **Link Authentik** to bind the OIDC subject to your local user. OIDC login (dashboard and MCP OAuth) only succeeds for identities linked to an enabled local user. Unlinking is available from Account with confirmation and keeps local password login working; if an administrator unlinks while local password sign-in is disabled, local sign-in is automatically re-enabled to avoid lockout.

#### MCP authentication (OAuth and bearer token)

When auth is enabled:

- **OAuth**: MCP clients that support OAuth use the standard FastMCP metadata routes under `/.well-known/*` and the OIDC provider through the MCP proxy; only linked local users are authorized.
- **Personal access tokens**: create a token in **Account → Personal access tokens** (or via CLI). Use it as `Authorization: Bearer mcpt_pat_...` against `/mcp` (and `/api/*`). Tokens are shown once, stored hashed, can have an expiry, and can be revoked at any time. Disabling or deleting a user invalidates their tokens.

#### Reverse proxy and public URL

TLS termination and the public domain are managed by your reverse proxy. Set `MCPTUBE_PUBLIC_URL` to the externally reachable HTTPS origin (for example `https://mcptube.example.com`) so OIDC redirect URIs, MCP OAuth metadata, and `Secure` cookies use the public origin. Proxy `/`, `/api/*`, `/static/*`, `/auth/*`, `/mcp`, and `/.well-known/*` to MCPTube, preserving `Host`, `Cookie`, `Set-Cookie`, `Authorization` and `Location` headers. Do not rely on untrusted forwarded headers for auth decisions; `MCPTUBE_PUBLIC_URL` is the source of truth.

#### Configuration reference

| Variable | Purpose |
|----------|---------|
| `MCPTUBE_AUTH_ENABLED` | Enable authentication (default `false`) |
| `MCPTUBE_PUBLIC_URL` | External HTTPS origin used behind the reverse proxy (required with OIDC) |
| `MCPTUBE_AUTH_SESSION_TTL_HOURS` | Web session lifetime in hours (default `168`) |
| `MCPTUBE_AUTH_COOKIE_SECURE` | Explicit Secure cookie override (defaults to HTTPS public URL) |
| `MCPTUBE_AUTH_LOCAL_ENABLED` | Initial default for local password sign-in (default `true`) |
| `MCPTUBE_AUTH_ALLOW_REGISTRATION` | Initial default for local self-registration (default `true`) |
| `MCPTUBE_OIDC_ISSUER_URL` | OIDC issuer URL (for example Authentik application issuer) |
| `MCPTUBE_OIDC_CLIENT_ID` / `MCPTUBE_OIDC_CLIENT_SECRET` | OIDC client credentials |
| `MCPTUBE_OIDC_DISPLAY_NAME` | Label shown for the OIDC login button (default `Authentik`) |
| `MCPTUBE_OIDC_SCOPES` | Requested scopes (default `openid profile email`) |
| `MCPTUBE_OIDC_REDIRECT_PATH` | Dashboard OIDC callback path (default `/auth/callback`) |
| `MCPTUBE_OIDC_MCP_REDIRECT_PATH` | MCP OAuth callback path (default `/auth/mcp/callback`) |
| `MCPTUBE_AUTH_SESSION_SECRET` | Optional MCP OAuth token signing secret (defaults to OIDC client secret) |

Authentication settings are validated at startup and fail closed: partially configured OIDC settings or OIDC without `MCPTUBE_PUBLIC_URL` abort startup instead of running unprotected. `GET /api/auth/status` reports safe, secret-free status.

**Bootstrap and rollback:** before exposing an auth-enabled instance, create the first admin with `mcptube auth create-user <name>` or register it immediately, then disable registration if desired. `auth.db` contains credentials, sessions, identity links and token hashes; back it up separately and restrict file permissions. To roll back, set `MCPTUBE_AUTH_ENABLED=false` and restart; accounts remain in `auth.db` for later re-enabling.

---

## 🧩 Wiki Page Types

When you ingest a video, mcptube-vision builds four types of wiki pages:

| Page Type | Created From | Update Policy |
|-----------|-------------|---------------|
| **Video** | Each ingested video | Write-once (immutable) |
| **Entity** | People, companies, tools mentioned | Append-only (new references added) |
| **Topic** | Broad themes (e.g., "Machine Learning") | Synthesis rewritten, per-video contributions immutable |
| **Concept** | Specific ideas (e.g., "Scaling Laws") | Synthesis rewritten, per-video contributions immutable |

**Principle:** Raw source content (what was said/shown in each video) is never modified. Only synthesis summaries evolve as new videos are added. Version history is maintained for all changes.

---

## 🔍 How Search Works (Hybrid Retrieval)

mcptube combines keyword retrieval with optional local semantic search:

1. **SQLite FTS5** — keyword search narrows thousands of wiki pages to a handful of candidates (milliseconds, zero LLM cost)
2. **Local embeddings (optional)** — EmbeddingGemma 2 text embeddings stored in SQLite add semantic recall for paraphrases, synonyms, Spanish, and other languages. When enabled and current, results are fused with FTS5 ranks using Reciprocal Rank Fusion (RRF).
3. **LLM Agent** — reads candidates + wiki table of contents, reasons about relevance, synthesizes an answer

Search modes are configurable with `--mode keyword|semantic|hybrid` on CLI search commands and the optional `mode` argument on `wiki_search`. Keyword search remains the default and fallback whenever embeddings are disabled, unavailable, or stale. A cross-encoder reranker is intentionally not included in the baseline (the existing LLM agent already reasons over candidates); image/video/audio embeddings are a possible future opt-in extension.

---

## 👁️ Vision Pipeline

When you ingest a video without `--text-only`, mcptube-vision:

1. Extracts key frames using **ffmpeg scene-change detection** (`select='gt(scene,0.4)'`)
2. Sends frames to a **vision-capable LLM** (GPT-4o, Claude, Gemini) for description
3. Combines frame descriptions with transcript in the knowledge extraction pass

This captures visual content (slides, code, diagrams, demos) that transcripts alone miss.

---

## 🔌 MCP Client Setup

mcptube exposes 25+ MCP tools via two transports:

| Transport | How it works | Used by |
|-----------|-------------|---------|
| **Streamable HTTP** (`/mcp`) | Client connects to a running mcptube server | VS Code, Claude Code, Cursor, Windsurf, Codex, Gemini CLI |
| **stdio** | MCP client spawns `mcptube` as a child process | Claude Desktop |

> ℹ️ The MCP server is currently available for **local use only**. You must run `mcptube serve` locally or let the client spawn it.

---

### VS Code + GitHub Copilot ✅ Tested

Open `Cmd+Shift+P` → **MCP: Open User Configuration** and add:

```json
{
  "servers": {
    "mcptube": {
      "url": "http://127.0.0.1:9093/mcp"
    }
  }
}
```

Then start the server in a terminal:

```bash
mcptube serve
```

---

### Claude Code ✅ Tested

```bash
claude mcp add mcptube --transport http http://127.0.0.1:9093/mcp
```

Then start the server in a separate terminal:

```bash
mcptube serve
```

---

### Claude Desktop

Edit `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or `%APPDATA%\Claude\claude_desktop_config.json` (Windows):

**If installed via `pipx` (recommended):**

```json
{
  "mcpServers": {
    "mcptube": {
      "command": "mcptube",
      "args": ["serve", "--stdio"]
    }
  }
}
```

**If installed in a virtual environment:**

```json
{
  "mcpServers": {
    "mcptube": {
      "command": "/full/path/to/.venv/bin/mcptube",
      "args": ["serve", "--stdio"]
    }
  }
}
```

No separate server needed — Claude Desktop spawns the process automatically.

---

### Cursor

Create or edit `~/.cursor/mcp.json` (global) or `.cursor/mcp.json` (project-scoped):

```json
{
  "mcpServers": {
    "mcptube": {
      "url": "http://127.0.0.1:9093/mcp"
    }
  }
}
```

Then start the server:

```bash
mcptube serve
```

---

### Windsurf

Edit `~/.codeium/windsurf/mcp_config.json`:

```json
{
  "mcpServers": {
    "mcptube": {
      "serverUrl": "http://127.0.0.1:9093/mcp"
    }
  }
}
```

Then start the server:

```bash
mcptube serve
```

---

### OpenAI Codex

Edit `~/.codex/config.toml`:

```toml
[mcp_servers.mcptube]
url = "http://127.0.0.1:9093/mcp"
```

Then start the server:

```bash
mcptube serve
```

---

### Gemini CLI

Edit `~/.gemini/settings.json`:

```json
{
  "mcpServers": {
    "mcptube": {
      "httpUrl": "http://127.0.0.1:9093/mcp"
    }
  }
}
```

Then start the server:

```bash
mcptube serve
```

---

### Verify Connection

Once connected, ask your MCP client:

> use mcptube. list all videos in my library

It should call the `list_videos` tool and return results.


### MCP Tools

| Tool | Description |
|------|-------------|
| `add_video` | Ingest video + build wiki |
| `list_videos` | List library |
| `remove_video` | Remove video + clean wiki |
| `wiki_list` | Browse wiki pages |
| `wiki_show` | Read a wiki page |
| `wiki_search` | Full-text search |
| `wiki_toc` | Table of contents |
| `wiki_ask` | Agentic Q&A |
| `wiki_history` | Version history |
| `get_frame` | Extract frame (inline image) |
| `get_frame_by_query` | Frame by transcript match |
| `classify_video` | Get metadata for classification |
| `generate_report` | Get data for single-video report |
| `generate_report_from_query` | Get data for cross-video report |
| `synthesize` | Get data for theme synthesis |
| `discover_videos` | Search YouTube |
| `ask_video` | Single-video Q&A data |
| `ask_videos` | Multi-video Q&A data |

---

## ⚙️ Configuration

All settings can be overridden via environment variables prefixed with `MCPTUBE_`:

| Setting | Default | Env Var |
|---------|---------|---------|
| Data directory | `~/.mcptube` | `MCPTUBE_DATA_DIR` |
| Server host | `127.0.0.1` | `MCPTUBE_HOST` |
| Server port | `9093` | `MCPTUBE_PORT` |
| Default LLM model | `gpt-4o` | `MCPTUBE_DEFAULT_MODEL` |
| LLM API base URL | provider default | `MCPTUBE_LLM_API_BASE` |
| Command Code model | `deepseek/deepseek-v4.1-flash` | `MCPTUBE_COMMANDCODE_MODEL` |
| LLM session ID | generated UUID | `MCPTUBE_LLM_SESSION_ID` |
| Embeddings enabled | `false` | `MCPTUBE_EMBEDDING_ENABLED` |
| Embedding model | `google/embeddinggemma-2` | `MCPTUBE_EMBEDDING_MODEL` |
| Model revision | `main` | `MCPTUBE_EMBEDDING_REVISION` |
| Embedding dimensions | `256` | `MCPTUBE_EMBEDDING_DIMENSIONS` (128/256/512/768) |
| Embedding backend | `onnx` | `MCPTUBE_EMBEDDING_BACKEND` |
| Model cache dir | `<data_dir>/models` | `MCPTUBE_EMBEDDING_CACHE_DIR` |

### Optional Local Embeddings (Semantic + Hybrid Search)

Embeddings are disabled by default and require the optional extra:

```bash
pip install "mcptube[embeddings]"   # or: pip install -e ".[embeddings]"
export MCPTUBE_EMBEDDING_ENABLED=true
mcptube reindex-embeddings          # build the index for existing wiki pages
```

- **Model**: EmbeddingGemma 2 text encoder (270M parameters, 100+ languages, Apache 2.0) running locally through ONNX Runtime on CPU. Weights download lazily on first use and are cached in `MCPTUBE_EMBEDDING_CACHE_DIR` (inside the persistent data dir), never bundled in the package or Docker image.
- **Storage**: chunks and float32 vectors live in `embeddings.db` (SQLite) with page/video/timestamp metadata and model identity/dimensions. No vector database server is needed for this single-user workload.
- **Modes**: search defaults to `hybrid` when embeddings are enabled and the index matches the active model, otherwise `keyword`. Use `mcptube search "<query>" --mode keyword|semantic|hybrid` or `mcptube wiki search ...`; MCP `wiki_search` accepts the same optional `mode`, plus `page_type`/`tag` filters. Explicit `semantic` fails with an actionable message if embeddings are disabled or the index is stale; `hybrid` falls back to keyword.
- **Updates**: new or updated wiki pages are indexed automatically; deleting a page removes its chunks. After changing the model, revision, or dimensions, run `mcptube reindex-embeddings` (the reindex is transactional and keeps the previous index if embedding fails).
- **Precision**: the adapter enforces FP32-compatible output and rejects non-finite vectors; do not use FP16 model files with EmbeddingGemma 2.

Docker images include the optional embedding dependencies by default (model weights still download lazily at runtime into the persisted data volume). Build with `INSTALL_EMBEDDINGS=false` only if you need a smaller image without embedding support:

```bash
docker compose build --pull --no-cache
docker compose up -d
```

Set `MCPTUBE_EMBEDDING_ENABLED=true` in `.env` to activate semantic/hybrid search inside the container (or `false` to disable it without rebuilding).

### YouTube Cookies (Optional)

Some YouTube videos require cookies (sign-in/bot checks, age restrictions, private or members-only content). Create a Netscape-format `cookies.txt` in the project root and fill it from your browser session.

- **Local runs**: `./cookies.txt` (or `<data_dir>/cookies.txt`) is used automatically when non-empty; override with `MCPTUBE_YTDLP_COOKIES=/path/to/cookies.txt`.
- **Docker**: mount the file at `/home/mcptube/.mcptube/cookies.txt` inside the persistent data dir (the image defaults `MCPTUBE_YTDLP_COOKIES=/home/mcptube/.mcptube/cookies.txt`). Read-only mounts are supported:

```bash
# docker compose: uncomment this volume in docker-compose.yaml
# - ./cookies.txt:/home/mcptube/.mcptube/cookies.txt:ro

docker run --rm \
  -p 127.0.0.1:9093:9093 \
  -v mcptube-data:/home/mcptube/.mcptube \
  -v "$(pwd)/cookies.txt:/home/mcptube/.mcptube/cookies.txt:ro" \
  mcptube-mcptube
```

An empty or missing cookies file is ignored, so it never breaks yt-dlp.

### BYOK API Keys

Set one or more to enable LLM features:

```bash
export ANTHROPIC_API_KEY="sk-ant-..."
export OPENAI_API_KEY="sk-..."
export GOOGLE_API_KEY="AI..."
```

Auto-detection priority: Command Code → Anthropic → OpenAI → Google.

### Command Code Provider API (GOAT / Pro / Max)

MCPTube can use the [Command Code Provider API](https://commandcode.ai/docs/provider), which exposes OpenAI-compatible endpoints and requires a GOAT, Pro, or Max plan. Put the key in `.env` at the project root (MCPTube loads `.env` automatically for local CLI/server runs; Docker Compose injects it via `env_file`):

```bash
COMMANDCODE_API_KEY=your_command_code_api_key
```

Defaults when `COMMANDCODE_API_KEY` is set:

- **Base URL**: `https://api.commandcode.ai/provider/v1` (override with `MCPTUBE_LLM_API_BASE`)
- **Model**: `deepseek/deepseek-v4.1-flash` (override with `MCPTUBE_COMMANDCODE_MODEL`)
- **Session header**: MCPTube sends `CommandCode-Session-Id` automatically for session affinity (override with `MCPTUBE_LLM_SESSION_ID`)

Every LLM call (chat, classification, wiki extraction, vision frame descriptions) is routed through the same resolved provider configuration.

---

## 📁 Data Layout

```
~/.mcptube/
├── mcptube.db          # Video metadata (SQLite)
├── wiki.db             # FTS5 search index (SQLite)
├── embeddings.db       # Optional local embedding index (SQLite)
├── models/             # Optional cached embedding model weights
├── wiki/
│   ├── video/          # Video pages (JSON)
│   ├── entity/         # Entity pages (JSON)
│   ├── topic/          # Topic pages (JSON)
│   ├── concept/        # Concept pages (JSON)
│   └── _history/       # Version history
└── frames/
    ├── <id>_<ts>.jpg   # Single extracted frames
    └── <id>_scenes/    # Scene-change frames + metadata
```

---

## 🧪 Development

```bash
git clone https://github.com/0xchamin/mcptube.git
cd mcptube
git checkout vision
python3.12 -m venv venv
source venv/bin/activate
pip install -e ".[dev]"
pytest
```

For embedding tests and development, install the optional extra: `pip install -e ".[dev,embeddings]"`. Unit tests use a deterministic in-memory backend and do not download model weights.

---

## 🗺️ Roadmap

- [x] Wiki knowledge engine (entities, topics, concepts)
- [x] Scene-change frame extraction + vision analysis
- [x] Hybrid retrieval (FTS5 + agentic)
- [x] CLI + MCP server
- [ ] Playlist/series support
- [ ] Web app with early access sign-up
- [ ] Token-based payment integration

---

## 📄 License

MIT — see [LICENSE](LICENSE) for details.
