# 🎬 MCPTube

**YouTube video knowledge engine — transcripts, vision, persistent wiki, web dashboard and MCP server.**

[![Release](https://img.shields.io/github/v/tag/gmag11/mcptube?label=release)](https://github.com/gmag11/mcptube/tags)
[![Docker image](https://img.shields.io/badge/ghcr.io-gmag11%2Fmcptube-blue)](https://github.com/gmag11/mcptube/pkgs/container/mcptube)
[![Python 3.12 | 3.13](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

MCPTube transforms YouTube videos into a persistent, structured knowledge base using both transcripts and visual frame analysis. Built on the [Karpathy LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) pattern: knowledge compounds with every video you add. Use it from the CLI, from a web dashboard, or from any MCP client.

![MCPTube dashboard: overview with library stats, recent wiki pages and search pipeline status](docs/screenshots/overview.png)

> **About this repository:** this is a fork of [0xchamin/mcptube](https://github.com/0xchamin/mcptube) ("mcptube-vision"). It adds the web dashboard and JSON API, authentication (local accounts, OIDC and MCP OAuth), optional local embeddings with hybrid search, the Command Code provider, YouTube cookies support, and Docker images. The [`mcptube` package on PyPI](https://pypi.org/project/mcptube/) is the upstream project and **does not include these features**; install from this repository or use the Docker image.

---

## 🧠 How It Works

Traditional video tools re-discover knowledge from scratch on every query. MCPTube is different:

```
           mcptube v0.1                       MCPTube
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

| | v0.1 (Video Search Engine) | Now (Video Knowledge Engine) |
|---|---|---|
| **On ingest** | Chunk transcript, embed in vector DB | LLM watches + reads, writes wiki pages |
| **On query** | Find similar chunks | Agent reasons over compiled knowledge |
| **Frames** | Timestamp or keyword extraction | Scene-change detection + vision model |
| **Cross-video** | Re-search all chunks each time | Connections already in the wiki |
| **Over time** | Library of isolated videos | Compounding knowledge base |

---

## 🏗️ Technical Architecture

MCPTube is built around a core insight: **video knowledge should compound, not be re-discovered**. Every architectural decision flows from this principle.

### System Overview

```mermaid
flowchart TD
    YT[YouTube URL] --> EXT[YouTubeExtractor\ntranscript + metadata]
    EXT --> FRAMES[SceneFrameExtractor\nffmpeg scene-change detection]
    FRAMES --> VISION[VisionDescriber\nLLM vision model]
    VISION --> WIKI_EXT[KnowledgeExtractor\nLLM knowledge extraction]
    EXT --> WIKI_EXT
    WIKI_EXT --> WIKI_ENG[WikiEngine\nmerge + update]
    WIKI_ENG --> FILE[FileWikiRepository\nJSON pages on disk]
    WIKI_ENG --> FTS[SQLite FTS5\nkeyword index]
    WIKI_ENG -.optional.-> EMB[Local embeddings\nsemantic index]
    FILE --> AGENT[Ask Agent\nretrieval → LLM reasoning]
    FTS --> AGENT
    EMB -.-> AGENT
    FILE --> UI[CLI / Web Dashboard / MCP Server]
    FTS --> UI
    EMB -.-> UI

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
        EMB
    end

    subgraph Retrieval
        AGENT
    end
```
The system overview shows three distinct subsystems connected by a unidirectional data flow. The **Ingestion Pipeline** (left) transforms a raw YouTube URL into structured knowledge through four stages: transcript extraction, scene-change frame detection, vision-model description, and LLM-powered knowledge extraction. Each stage enriches the signal — raw video becomes text, text becomes typed knowledge objects.

The **Knowledge Store** (center) is the persistent layer. The WikiEngine applies merge semantics — deciding whether to create new pages or append to existing ones — then writes JSON files to disk and updates the FTS5 search index and, when enabled, the embedding index. These stores serve different access patterns: files for full-page reads and exports, FTS5 for fast keyword retrieval, and embeddings for semantic recall.

The **Retrieval** layer (right) combines these stores. The Ask Agent first narrows via keyword or hybrid search, then loads full pages from disk, and finally reasons over candidates with structural awareness from the wiki TOC. The CLI, web dashboard and MCP server sit alongside as presentation layers over the same service.

---

### Ingestion Flow

```mermaid
sequenceDiagram
    participant User
    participant CLI
    participant YouTubeExtractor
    participant SceneFrameExtractor
    participant VisionDescriber
    participant KnowledgeExtractor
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

    CLI->>KnowledgeExtractor: extract knowledge\n(transcript + frame descriptions)
    KnowledgeExtractor-->>CLI: entities, topics, concepts, video page

    CLI->>WikiEngine: merge into wiki
    WikiEngine->>FileRepo: write/update JSON pages\n(append entities, rewrite synthesis)
    WikiEngine->>FTS5: update search index
    FileRepo-->>WikiEngine: ✅
    FTS5-->>WikiEngine: ✅
    WikiEngine-->>CLI: wiki processed
    CLI-->>User: ✅ Added + Wiki: full_analysis
```

The ingestion flow is a **write-once pipeline** — LLM-heavy at ingest time, but never repeated for the same video. It needs an LLM provider: without one, the video and its transcript are saved but no wiki pages are built (see [LLM providers](#llm-providers-byok)). This is the key cost tradeoff: invest tokens upfront to build compiled knowledge, so retrieval is cheap.

The sequence shows two critical branching points. First, after transcript extraction, the pipeline forks into vision processing (scene frames → LLM vision descriptions) and feeds both streams into the KnowledgeExtractor. This dual-signal approach means the LLM sees both what was *said* and what was *shown* — critical for content like coding tutorials or slide-based lectures where the transcript alone misses visual information.

Second, the WikiEngine merge step is where knowledge compounding happens. Rather than blindly writing new pages, it checks for existing entities, topics, and concepts — appending new video contributions to existing pages and rewriting synthesis summaries. This is why ingesting video #10 makes the wiki smarter about videos #1–9 too: shared concepts get richer synthesis with each new source.

The final FTS5 index update runs synchronously after the file write, ensuring search consistency. There is no eventual-consistency window — once `add_video` returns, all new knowledge is immediately searchable.

If the vision step fails, ingestion continues with the transcript only.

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

    CLI->>FTS5: keyword search (sanitized query),<br/>fused with embeddings when enabled
    FTS5-->>CLI: candidate page slugs (ranked)

    CLI->>FileRepo: load candidate pages (JSON)
    FileRepo-->>CLI: wiki pages (entities, topics, concepts)

    CLI->>FileRepo: load wiki TOC
    FileRepo-->>CLI: table of contents (all page titles + types)

    CLI->>Agent: candidates + TOC + question
    Agent-->>CLI: reasoned answer with source citations

    CLI-->>User: answer + (source-slug) citations
```

The retrieval flow is deliberately **two-stage** to balance cost and intelligence. The first stage — FTS5 keyword search, plus local embeddings when enabled — runs entirely locally with zero LLM tokens, narrowing thousands of wiki pages to a ranked handful in milliseconds. Query sanitization strips special characters (e.g. `?`, `!`) that would break FTS5 syntax, ensuring robustness for natural-language questions.

The second stage loads two types of context for the agent: the **candidate pages** (full detail — summaries, contributions, entity references) and the **wiki TOC** (a compact structural map of all knowledge). The TOC is critical — it gives the agent awareness of what it *doesn't* know. Without it, the agent would hallucinate answers from weak matches. With it, the agent can reason: "The wiki has pages on RLHF and scaling laws, but nothing on quantum computing — so I should say I don't have that information."

From the CLI and the dashboard (BYOK), the agent is an LLM call that synthesizes the final answer with source citations. In MCP server mode (passthrough), this stage returns the raw candidates and TOC to the client — letting the client's own model (Copilot, Claude, Gemini) do the reasoning. This dual-mode design means MCP queries and reports need no API key on the server. Building the wiki in `add_video` is the exception: it runs on the server and needs a configured provider.

---

### Subsystem Breakdown

#### 1. Ingestion Pipeline

**YouTubeExtractor** gets metadata, chapters and the transcript through `yt-dlp`. It uses captions in the video's **original language**, preferring uploaded subtitles over automatic captions and never falling back to machine-translated tracks. Transcripts keep YouTube's own timed segments.

**SceneFrameExtractor** uses ffmpeg's perceptual scene-change filter (`select='gt(scene,{threshold})'`) rather than fixed-interval sampling. This is deliberate: fixed intervals waste tokens on static frames (slides held for 30s), while scene-change detection captures *transitions* — the moments of highest information density. The scene threshold is `0.4`, with at most 50 frames per video.

**VisionDescriber** sends detected frames to a vision-capable LLM (auto-detected from the configured provider, see [LLM providers](#llm-providers-byok)). Frame descriptions are plain prose, not structured JSON, to maximise the LLM's descriptive latitude.

**Why this matters:** A transcript of a coding tutorial misses the code on screen. Scene-change vision capture recovers that signal without the token cost of dense fixed-interval sampling.

---

#### 2. WikiEngine — The Novel Core ⭐

Inspired by the [Karpathy LLM Wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f), this is the most architecturally distinctive component.

**KnowledgeExtractor** takes the combined transcript + frame descriptions and prompts an LLM to extract four typed knowledge objects:

| Type | Semantics | Update Policy |
|------|-----------|---------------|
| `video` | Immutable per-video summary + timestamps | Write-once |
| `entity` | People, tools, companies | References are append-only; overview rewritten as sources accumulate |
| `topic` | Broad themes (e.g. "Scaling Laws") | Synthesis rewritten; per-video contributions immutable |
| `concept` | Specific ideas (e.g. "RLHF") | Synthesis rewritten; per-video contributions immutable |

**WikiEngine** handles merge semantics — when a new video references an existing entity or concept, it integrates the new evidence without destroying prior contributions. This is a **CRDT-like append model** for knowledge, not a vector store replacement index.

**Why this matters:** Vector stores are retrieval indexes — they don't synthesize. Two videos about "attention mechanisms" produce two isolated chunks. The WikiEngine merges them into a single `concept-attention-mechanisms` page with a synthesis that evolves as evidence accumulates. Knowledge compounds.

Version history is maintained for all non-immutable pages: the previous version is snapshotted before every rewrite. Removing a video removes its contributions, and pages left without any source are deleted together with their history.

---

#### 3. Storage Layer

**FileWikiRepository** stores wiki pages as JSON on disk, one file per page. Chosen over a document DB deliberately:
- Human-readable and git-diffable
- Trivially exportable to markdown/HTML
- Schema evolution without migrations

**SQLite FTS5** maintains a parallel search index over page titles, tags, and content as the zero-config, deterministic baseline. An optional local embedding layer (EmbeddingGemma 2 text encoder) stores vectors in SQLite (`embeddings.db`) and adds semantic recall for paraphrases and multilingual queries, fused with FTS5 via Reciprocal Rank Fusion.

**Why not ChromaDB/Pinecone?** MCPTube targets personal or small-team libraries and wiki pages are already compiled knowledge rather than raw chunks; a separate vector database server adds operational and dependency overhead without a benefit at this scale. SQLite storage keeps backups, volumes, and reset behavior simple, and keyword search still works if embeddings are disabled or unavailable.

---

#### 4. Hybrid Retrieval Agent ⭐

The `ask` command uses a deliberate two-stage pattern:

1. **Candidate retrieval** — FTS5 keyword search (milliseconds, zero LLM cost), optionally fused with local semantic candidates from the embedding index (RRF)
2. **LLM agent** — receives candidates + the wiki table of contents, reasons about relevance, synthesizes a grounded answer with source citations

**Why this matters over RAG:** Standard RAG retrieves chunks and generates. The agent here retrieves *compiled knowledge pages* and *reasons*. The wiki TOC gives the agent structural awareness of what knowledge exists — enabling it to correctly say "I don't have information about X" rather than hallucinating from weak chunk matches.

---

#### 5. MCP Server

Exposes the library, wiki, frames, reports and discovery as tools consumable by any MCP-compatible client. Report and synthesis tools use a **passthrough pattern** — returning structured data for the client's own LLM to analyse, rather than making a second LLM call server-side. This avoids double-billing and lets the client model apply its own reasoning style.

---

### Key Design Decisions

| Decision | Alternative Considered | Reason |
|----------|----------------------|--------|
| Scene-change frame extraction | Fixed-interval sampling | Higher signal/token ratio |
| Wiki knowledge model | Vector store chunks | Knowledge compounds; no re-discovery per query |
| FTS5 retrieval | Embedding similarity | Deterministic zero-cost baseline; optional local embeddings add semantic recall |
| SQLite embedding storage | ChromaDB/vector DB | Personal or small-team scale does not need a separate vector database |
| File-based wiki storage | SQLite/document DB | Human-readable, git-diffable, zero migrations |
| Append-only source contributions | Full rewrite | Source attribution preserved; full auditability |
| Passthrough MCP reports | Server-side LLM | Avoids double-billing; client model reasons |

---

## ✨ Features

| Feature | CLI | Web dashboard | MCP server |
|---------|:---:|:-------------:|:----------:|
| Add/remove YouTube videos | ✅ | ✅ | ✅ |
| Wiki knowledge base (auto-built, needs an LLM provider) | ✅ | ✅ | ✅ |
| Scene-change frame extraction + vision analysis | ✅ | ✅ | ✅ |
| Keyword search (FTS5) | ✅ | ✅ | ✅ |
| Semantic and hybrid search (optional local embeddings) | ✅ | ✅ | ✅ |
| Q&A over the wiki | ✅ (BYOK) | ✅ (BYOK) | ✅ (passthrough) |
| Browse wiki pages (entities, topics, concepts) | ✅ | ✅ | ✅ |
| Wiki version history | ✅ | ✅ | ✅ |
| Wiki export (markdown, HTML) | ✅ | — | — |
| Illustrated reports (single & cross-video) | ✅ (BYOK) | ✅ (BYOK) | ✅ (passthrough) |
| Cross-video synthesis | ✅ (BYOK) | ✅ (BYOK) | ✅ (passthrough) |
| YouTube discovery | ✅ (BYOK, clustered) | ✅ (clustered with an LLM) | ✅ |
| Text-only processing mode | ✅ | ✅ | ✅ |
| Authentication (local accounts, OIDC, access tokens) | — | ✅ | ✅ (HTTP) |

**BYOK** = Bring Your Own Key (Command Code, Anthropic, OpenAI, or Google)
**Passthrough** = The MCP client's own LLM does the analysis

---

## 📦 Installation

### Prerequisites

- **Python 3.12 or 3.13**
- **ffmpeg** — required for frame extraction ([install guide](https://ffmpeg.org/download.html))
- **Node.js, Deno, or Bun** — required by yt-dlp's JavaScript challenge solver for some YouTube videos (`yt-dlp-ejs` is installed as a Python dependency)

### Docker (recommended for a server)

See [Docker (server mode)](#docker-server-mode) below.

### pipx

```bash
pipx install --python python3.12 "git+https://github.com/gmag11/mcptube.git@main"
```

### pip

```bash
python3.12 -m venv venv
source venv/bin/activate
pip install "git+https://github.com/gmag11/mcptube.git@main"
```

> `pip install mcptube` installs the upstream package from PyPI, without the dashboard, authentication, embeddings or the other additions of this fork.

### Verify installation

```bash
mcptube --help
```

### Docker (server mode)

Published multi-architecture images bundle Python 3.12, ffmpeg, Deno (for yt-dlp JS challenges), `yt-dlp`, `yt-dlp-ejs` and the optional embedding dependencies.

**Run the published image** (create `.env` from [.env.example](.env.example) first):

```bash
docker run -d --name mcptube --restart unless-stopped \
  -p 127.0.0.1:9093:9093 \
  --env-file .env \
  -v mcptube-data:/home/mcptube/.mcptube \
  ghcr.io/gmag11/mcptube:latest
```

**Or build from source** with the included `docker-compose.yaml` and `setup-mcptube.sh` helper:

```bash
git clone -b main https://github.com/gmag11/mcptube.git
cd mcptube
cp .env.example .env    # optional: add your LLM API keys and settings
./setup-mcptube.sh
```

The MCP server is exposed at `http://127.0.0.1:9093/mcp` and the web dashboard at `http://127.0.0.1:9093/`. Everything persistent (library, wiki, reports, accounts and MCP OAuth sessions) lives in the `mcptube-data` volume. Configure your MCP client with the `/mcp` URL (see [MCP Client Setup](#-mcp-client-setup)).

- The port is bound to `127.0.0.1` because [authentication](#authentication) is disabled by default. Enable it before exposing the server to a network or a reverse proxy.
- Run CLI commands inside the container with `docker exec`, for example `docker exec -it mcptube mcptube auth create-user <username>`.
- `yt-dlp` is installed at image build time and does not update automatically. Pull a newer image, or rebuild without cache to pick up the latest version:

```bash
docker compose build --pull --no-cache && docker compose up -d
```

### Published image and CI

The GitHub Actions workflow `.github/workflows/docker-publish.yml` builds and publishes multi-architecture images (`linux/amd64` and `linux/arm64`) to GHCR (`ghcr.io/gmag11/mcptube`; forks publish to their own `ghcr.io/<owner>/<repo>`):

- **On tag push**: always builds and publishes the image.
- **Monthly** (first day of the month at 06:00 UTC): checks the latest `yt-dlp` version on PyPI and compares it with the `io.mcptube.yt-dlp.version` label of the published `latest` image, building only if they differ.
- **Manual**: can be triggered with `workflow_dispatch`.

Image tags:

- `<version>-<yt-dlp version>` — e.g. `0.4.2-2026.12.12`, using the Git tag version (without leading `v`) or the latest Git tag on scheduled runs, falling back to `pyproject.toml` when there are no tags.
- `<major>` and `<major>.<minor>` — e.g. `0` and `0.4`.
- `latest`.

All aliases are updated together on every build.

---

## 🚀 Quick Start

Set an API key for one of the [LLM providers](#llm-providers-byok) first: it is required to build the wiki and to answer questions. A video added without one is stored without wiki pages; remove it and add it again once the provider is configured.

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
| `mcptube info <query>` | Show video details (metadata, segment count, chapters) | `mcptube info 1` |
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
| `mcptube wiki search "<query>"` | Search wiki pages (same options as `mcptube search`) | `mcptube wiki search "attention"` |
| `mcptube wiki toc` | Table of contents (all pages, compact) | `mcptube wiki toc` |
| `mcptube wiki history <slug>` | Version history for a wiki page | `mcptube wiki history "topic-ml"` |
| `mcptube wiki translate` | Translate existing pages into `MCPTUBE_LANGUAGE` ([details](#content-language)) | `mcptube wiki translate --dry-run` |
| `mcptube wiki export` | Export all pages as markdown (default) | `mcptube wiki export -o wiki_export/` |
| `mcptube wiki export --format html` | Export all pages as single HTML file | `mcptube wiki export --format html -o wiki.html` |
| `mcptube wiki export --page <slug>` | Export a single page | `mcptube wiki export --page "entity-openai" -o openai.md` |

---

### Search & Ask

| Command | Description | Example |
|---------|-------------|---------|
| `mcptube search "<query>"` | Search wiki (hybrid by default when embeddings enabled) | `mcptube search "transformers"` |
| `mcptube search "<query>" --mode <mode>` | Force `keyword`, `semantic` or `hybrid` search | `mcptube search "transformers" --mode keyword` |
| `mcptube search "<query>" --type <type> --tag <tag> -n <limit>` | Filter by page type or tag, limit results (default 10) | `mcptube search "agents" --type concept -n 5` |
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

Account management commands (`mcptube auth ...`) are described in [Local accounts](#local-accounts).

---

## 🖥️ Web Dashboard

`mcptube serve` also serves a responsive dashboard at `http://<host>:<port>/` (MCP remains at `/mcp`). Every screen reads real data from the library:

| Hybrid search | Video library | Wiki page |
|:---:|:---:|:---:|
| [![Search results with page type and tag filters](docs/screenshots/search.png)](docs/screenshots/search.png) | [![Video library with transcript and embedding status](docs/screenshots/library.png)](docs/screenshots/library.png) | [![Topic page with synthesis and per-video contributions](docs/screenshots/wiki-page.png)](docs/screenshots/wiki-page.png) |

- **Overview** — real library counts, recent pages/videos, and search pipeline status.
- **Search** — hybrid, semantic or keyword search with page-type and tag filters.
- **Video Library** — filter/sort/paginate videos, add videos in the background with visible progress, remove videos, inspect transcripts and chapters, extract frames.
- **Wiki Pages** — browse/filter pages, inspect entities, topics, concepts and video notes, rebuild embeddings.
- **Ask Wiki** — grounded Q&A with cited sources and retrieval details (requires a configured LLM provider). Conversations are saved and can be reopened, continued or deleted; follow-up questions take the previous messages into account. With authentication enabled, each user only sees their own.
- **Embeddings & Index** — runtime status, per-type chunk distribution, configuration, storage sizes and reindex action.
- **Reports** — generate and persist single-video, cross-video and theme-synthesis reports in `<data_dir>/reports`.
- **Discovery** — search YouTube by topic and add results to the library.
- **Usage & Cost** — tokens (input, cached and output) and estimated cost of the LLM calls, per day, use and model (administrators only when authentication is enabled).
- **Settings** — content language and translation of the existing wiki.
- **Account** — password, personal access tokens, OIDC linking and, for administrators, sign-in settings (when authentication is enabled).

The JSON API is available under `/api/*` (for example `GET /api/overview`, `GET /api/search?q=...`, `POST /api/videos`, which waits until the video is ready unless the body includes `"background": true`; `GET /api/tasks` then reports its progress). `GET /api/health` is always public.

### Authentication

Authentication is **disabled by default** (`MCPTUBE_AUTH_ENABLED=false`). When enabled, the dashboard, `/api/*` and `/mcp` require authentication, except for the public health, status and sign-in routes. It applies to HTTP; the stdio transport runs as a local process and is not authenticated. All accounts share the same video library and wiki.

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
- **Personal access tokens**: create a token in **Account → Personal access tokens** (or via CLI). Use it as `Authorization: Bearer mcpt_pat_...` against `/mcp` (and `/api/*`). Tokens are shown once, stored hashed, can have an expiry, and can be revoked at any time. Disabling a user or resetting their password invalidates their tokens.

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

**Bootstrap and rollback:** before exposing an auth-enabled instance, create the first admin with `mcptube auth create-user <name>` or register it immediately, then disable registration if desired. `auth.db` contains credentials, sessions, identity links and token hashes; back it up separately. At startup MCPTube restricts `auth.db` and the stored MCP OAuth sessions to their owner (`600` files, `700` directories). To roll back, set `MCPTUBE_AUTH_ENABLED=false` and restart; accounts remain in `auth.db` for later re-enabling.

---

## 🧩 Wiki Page Types

When you ingest a video, MCPTube builds four types of wiki pages:

| Page Type | Created From | Update Policy |
|-----------|-------------|---------------|
| **Video** | Each ingested video | Write-once (immutable) |
| **Entity** | People, companies, tools mentioned | References append-only, overview rewritten |
| **Topic** | Broad themes (e.g., "Machine Learning") | Synthesis rewritten, per-video contributions immutable |
| **Concept** | Specific ideas (e.g., "Scaling Laws") | Synthesis rewritten, per-video contributions immutable |

**Principle:** Raw source content (what was said/shown in each video) is never modified. Only overviews and syntheses evolve as new videos are added. Version history is maintained for all changes.

---

## 🔍 How Search Works (Hybrid Retrieval)

MCPTube combines keyword retrieval with optional local semantic search:

1. **SQLite FTS5** — keyword search narrows thousands of wiki pages to a handful of candidates (milliseconds, zero LLM cost)
2. **Local embeddings (optional)** — EmbeddingGemma 2 text embeddings stored in SQLite add semantic recall for paraphrases, synonyms, Spanish, and other languages. When enabled and current, results are fused with FTS5 ranks using Reciprocal Rank Fusion (RRF).
3. **LLM Agent** — reads candidates + wiki table of contents, reasons about relevance, synthesizes an answer

Search modes are configurable with `--mode keyword|semantic|hybrid` on CLI search commands and the optional `mode` argument on `wiki_search`. Keyword search remains the default and fallback whenever embeddings are disabled, unavailable, or stale. A cross-encoder reranker is intentionally not included in the baseline (the existing LLM agent already reasons over candidates); image/video/audio embeddings are a possible future opt-in extension.

---

## 👁️ Vision Pipeline

When you ingest a video without `--text-only`, MCPTube:

1. Extracts key frames using **ffmpeg scene-change detection** (`select='gt(scene,0.4)'`)
2. Sends frames to a **vision-capable LLM** from the configured provider for description, in batches of 10
3. Combines frame descriptions with transcript in the knowledge extraction pass

This captures visual content (slides, code, diagrams, demos) that transcripts alone miss.

---

## 🔌 MCP Client Setup

MCPTube exposes 21 MCP tools via two transports:

| Transport | How it works | Used by |
|-----------|-------------|---------|
| **Streamable HTTP** (`/mcp`) | Client connects to a running MCPTube server | VS Code, Claude Code, Cursor, Windsurf, Codex, Gemini CLI |
| **stdio** | MCP client spawns `mcptube` as a child process | Claude Desktop |

The examples below use a local server without authentication. For a remote server, replace `http://127.0.0.1:9093` with your `MCPTUBE_PUBLIC_URL`.

**With authentication enabled**, clients that support MCP OAuth open the browser to sign in when OIDC is configured. Otherwise, send a personal access token in the `Authorization` header. For example, in Claude Code:

```bash
claude mcp add --transport http mcptube https://mcptube.example.com/mcp --header "Authorization: Bearer mcpt_pat_..."
```

See [MCP authentication](#mcp-authentication-oauth-and-bearer-token).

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

---

### MCP Tools

| Tool | Description |
|------|-------------|
| `add_video` | Ingest video + build wiki |
| `list_videos` | List library |
| `get_info` | Full video details, transcript and chapters |
| `remove_video` | Remove video + clean wiki |
| `wiki_list` | Browse wiki pages |
| `wiki_show` | Read a wiki page |
| `wiki_search` | Keyword, semantic or hybrid search |
| `wiki_toc` | Table of contents |
| `wiki_ask` | Get candidate pages and TOC for Q&A |
| `wiki_history` | Version history |
| `get_frame` | Extract frame (inline image) |
| `get_frame_by_query` | Frame by transcript match |
| `get_frame_data` | Frame as base64, to embed in reports |
| `classify_video` | Get metadata for classification |
| `save_tags` | Save classification tags for a video |
| `generate_report` | Get data for single-video report |
| `generate_report_from_query` | Get data for cross-video report |
| `synthesize` | Get data for theme synthesis |
| `discover_videos` | Search YouTube |
| `ask_video` | Single-video Q&A data |
| `ask_videos` | Multi-video Q&A data |

---

## ⚙️ Configuration

All settings can be overridden via environment variables prefixed with `MCPTUBE_`, or in a `.env` file in the working directory (see [.env.example](.env.example)). Authentication variables are listed in [their own reference](#configuration-reference):

| Setting | Default | Env Var |
|---------|---------|---------|
| Data directory | `~/.mcptube` | `MCPTUBE_DATA_DIR` |
| Extracted frames directory | `<data_dir>/frames` | `MCPTUBE_FRAMES_DIR` |
| Server host | `127.0.0.1` | `MCPTUBE_HOST` |
| Server port | `9093` | `MCPTUBE_PORT` |
| Language of generated content | chosen by the model (usually English) | `MCPTUBE_LANGUAGE` ([details](#content-language)) |
| Model for custom OpenAI-compatible endpoints | `gpt-4o` | `MCPTUBE_DEFAULT_MODEL` (used with `OPENAI_API_KEY` + `MCPTUBE_LLM_API_BASE`) |
| LLM API base URL | provider default | `MCPTUBE_LLM_API_BASE` |
| Command Code model | `deepseek/deepseek-v4.1-flash` | `MCPTUBE_COMMANDCODE_MODEL` |
| LLM session ID | generated UUID | `MCPTUBE_LLM_SESSION_ID` |
| LLM prices for the cost report | public list prices | `MCPTUBE_LLM_PRICE_INPUT`, `MCPTUBE_LLM_PRICE_CACHED_INPUT`, `MCPTUBE_LLM_PRICE_OUTPUT` ([details](#usage-and-cost)) |
| YouTube cookies file | `cookies.txt` lookup | `MCPTUBE_YTDLP_COOKIES` ([details](#youtube-cookies-optional)) |
| Embeddings enabled | `false` | `MCPTUBE_EMBEDDING_ENABLED` |
| Embedding model | `google/embeddinggemma-2` | `MCPTUBE_EMBEDDING_MODEL` |
| Model revision | `main` | `MCPTUBE_EMBEDDING_REVISION` |
| Embedding dimensions | `256` | `MCPTUBE_EMBEDDING_DIMENSIONS` (128/256/512/768) |
| Embedding backend | `onnx` | `MCPTUBE_EMBEDDING_BACKEND` |
| Model cache dir | `<data_dir>/models` | `MCPTUBE_EMBEDDING_CACHE_DIR` |

### Content Language

Set `MCPTUBE_LANGUAGE` to get all generated content in your language, whatever the language of the videos:

```bash
MCPTUBE_LANGUAGE=Spanish   # a language name or code: Spanish, español, es-ES...
```

It applies to wiki summaries, pages and tags, frame descriptions, answers, reports and discovery groups, and to the instructions MCP tools give to the client's model. Names of people, companies and products are kept, and so are video titles and transcripts. The CLI and dashboard interface remain in English.

Changing it does not translate existing content. When a new video contributes to an existing entity, topic or concept, that page's title and synthesis are rewritten in the new language, but the contributions of earlier videos keep theirs. To translate everything you already have, open **⚙ → Content language** in the dashboard and press **Translate existing wiki** (administrators only when authentication is enabled), or use the CLI:

```bash
mcptube wiki translate --dry-run   # show how many pages and LLM requests are pending
mcptube wiki translate             # asks for confirmation before using your LLM provider
```

> ⚠️ **Translating uses tokens from your LLM provider and may cost money.** Both ways show a rough estimate first. As a reference, a wiki of 450 pages (about 360,000 characters) can take from 180,000 to 725,000 tokens and from several minutes to an hour, depending on the model; reasoning models are at the upper end.

In Docker, run it as `docker exec -it mcptube mcptube wiki translate`. Only text not yet in the configured language is sent, and pages are saved as they are finished, so you can interrupt it and run it again. The previous version of each page is kept in its history. Use `--limit <n>` or `--page <slug>` to try it on a few pages first. Saved reports are not translated, and changing the spelling of the setting (`Spanish` to `es`) counts as a new language.

Page slugs stay in English so the same subject is not duplicated across languages.

### Optional Local Embeddings (Semantic + Hybrid Search)

Embeddings are disabled by default and require the optional extra:

```bash
pip install "mcptube[embeddings] @ git+https://github.com/gmag11/mcptube.git@main"
export MCPTUBE_EMBEDDING_ENABLED=true
mcptube reindex-embeddings          # build the index for existing wiki pages
```

- **Model**: EmbeddingGemma 2 text encoder (270M parameters, 100+ languages, Apache 2.0) running locally through ONNX Runtime on CPU. Weights download lazily on first use and are cached in `MCPTUBE_EMBEDDING_CACHE_DIR` (inside the persistent data dir), never bundled in the package or Docker image.
- **Storage**: chunks and float32 vectors live in `embeddings.db` (SQLite) with page/video/timestamp metadata and model identity/dimensions. No vector database server is needed at this scale.
- **Modes**: search defaults to `hybrid` when embeddings are enabled and the index matches the active model, otherwise `keyword`. Use `mcptube search "<query>" --mode keyword|semantic|hybrid` or `mcptube wiki search ...`; MCP `wiki_search` accepts the same optional `mode`, plus `page_type`/`tag` filters. Explicit `semantic` fails with an actionable message if embeddings are disabled or the index is stale; `hybrid` falls back to keyword.
- **Updates**: new or updated wiki pages are indexed automatically; deleting a page removes its chunks. After changing the model, revision, or dimensions, run `mcptube reindex-embeddings` (the reindex is transactional and keeps the previous index if embedding fails).
- **Precision**: the adapter enforces FP32-compatible output and rejects non-finite vectors; do not use FP16 model files with EmbeddingGemma 2.

Docker images include the optional embedding dependencies by default (model weights still download lazily at runtime into the persisted data volume). Build with `INSTALL_EMBEDDINGS=false` only if you need a smaller image without embedding support:

```bash
INSTALL_EMBEDDINGS=false docker compose build --pull --no-cache
docker compose up -d
```

Set `MCPTUBE_EMBEDDING_ENABLED=true` in `.env` to activate semantic/hybrid search inside the container (or `false` to disable it without rebuilding).

### YouTube Cookies (Optional)

Some YouTube videos require cookies (sign-in/bot checks, age restrictions, private or members-only content). Create a Netscape-format `cookies.txt` in the project root and fill it from your browser session.

- **Local runs**: `<data_dir>/cookies.txt` or, failing that, `./cookies.txt` is used automatically when non-empty; override with `MCPTUBE_YTDLP_COOKIES=/path/to/cookies.txt`.
- **Docker**: mount the file at `/home/mcptube/.mcptube/cookies.txt` inside the persistent data dir (the image defaults `MCPTUBE_YTDLP_COOKIES=/home/mcptube/.mcptube/cookies.txt`). Read-only mounts are supported:

```bash
# docker compose: uncomment this volume in docker-compose.yaml
# - ./cookies.txt:/home/mcptube/.mcptube/cookies.txt:ro

docker run --rm \
  -p 127.0.0.1:9093:9093 \
  -v mcptube-data:/home/mcptube/.mcptube \
  -v "$(pwd)/cookies.txt:/home/mcptube/.mcptube/cookies.txt:ro" \
  ghcr.io/gmag11/mcptube:latest
```

An empty or missing cookies file is ignored, so it never breaks yt-dlp.

### LLM Providers (BYOK)

An LLM provider is needed for wiki building, vision, classification, translation, and Q&A and reports from the CLI and dashboard. MCPTube calls it through [LiteLLM](https://docs.litellm.ai/), but it only recognises the four keys below, not every variable LiteLLM supports (`MISTRAL_API_KEY` alone, for example, has no effect). The first one set is used, in this order:

| Key | Model | Status |
|-----|-------|--------|
| `COMMANDCODE_API_KEY` | `deepseek/deepseek-v4.1-flash`, or `MCPTUBE_COMMANDCODE_MODEL` | Works, including vision ([details](#command-code-provider-api-goat--pro--max)) |
| `ANTHROPIC_API_KEY` | `claude-sonnet-4-20250514` (fixed) | Does not work: the model was retired in June 2026 |
| `OPENAI_API_KEY` | `gpt-4o`, or `MCPTUBE_DEFAULT_MODEL` together with `MCPTUBE_LLM_API_BASE` | Use it with `MCPTUBE_LLM_API_BASE` (see below); `gpt-4o` accepts fewer output tokens than wiki building requests |
| `GOOGLE_API_KEY` | `gemini-2.0-flash` (fixed) | Does not work: the model was shut down in June 2026 |

To use another provider, leave the keys above it in the table empty; otherwise they take precedence.

#### Other providers (OpenAI-compatible endpoints)

Any service or local server with an OpenAI-compatible API can be used with three variables, in `.env` or in the environment:

```bash
OPENAI_API_KEY=your_provider_key                      # the key of that provider, not necessarily OpenAI's
MCPTUBE_LLM_API_BASE=https://openrouter.ai/api/v1     # without /chat/completions
MCPTUBE_DEFAULT_MODEL=vendor/model-name               # exactly as the provider names it
```

| Provider | `MCPTUBE_LLM_API_BASE` |
|----------|------------------------|
| OpenAI | `https://api.openai.com/v1` |
| OpenRouter | `https://openrouter.ai/api/v1` |
| Groq | `https://api.groq.com/openai/v1` |
| Mistral | `https://api.mistral.ai/v1` |
| Ollama (local) | `http://localhost:11434/v1` |

LiteLLM's [list of supported providers](https://docs.litellm.ai/docs/providers) is a good place to find more. Only those with an OpenAI-compatible endpoint can be used this way; take the base URL and model names from the provider's own documentation.

- **Model requirements**: it must accept a whole video transcript as input, up to 32,768 output tokens, and the `temperature` parameter. Requests outside a model's limits are rejected by the provider.
- **Model names**: a leading `openai/` is removed before sending the name. If the provider's own name starts with it, write it twice (`openai/openai/gpt-oss-120b`).
- **Vision**: frame descriptions always request `gpt-4o` with this configuration, whatever `MCPTUBE_DEFAULT_MODEL` says. If the provider does not offer a model with that name, add videos with `--text-only` (or the equivalent option in the dashboard).
- **Local servers**: set any non-empty `OPENAI_API_KEY`. Ollama's default context may be too small for transcripts; raise it on the server, for example `OLLAMA_CONTEXT_LENGTH=64000`. From the MCPTube container, `localhost` is the container itself: use the address of the host or of the other container.

Restart MCPTube after changing these variables. To check the configuration, run `mcptube ask "What is in my library?"`.

### Usage and Cost

MCPTube records the tokens of every LLM call as reported through LiteLLM, whatever the provider or model, and shows them in the dashboard under **Usage & Cost**. If a provider reports none, they are estimated with LiteLLM's token counter. Calls made before this feature was added, and answers written by your MCP client's own model, are not included.

The cost of each call is taken from the first of these that is available:

1. The cost stated by the provider in its response.
2. The prices you configure, in USD per million tokens.
3. LiteLLM's public price list.

If none applies, only tokens are shown until you set the prices:

```bash
MCPTUBE_LLM_PRICE_INPUT=0.30
MCPTUBE_LLM_PRICE_CACHED_INPUT=0.006   # optional: the input price is used when unset
MCPTUBE_LLM_PRICE_OUTPUT=1.20
```

These figures are only an example; use the ones of your provider. Calls already recorded without a cost are priced too. The result is an estimate: the provider's bill may differ, for example with subscription plans.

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
├── mcptube.db          # Video metadata and transcripts (SQLite)
├── wiki.db             # FTS5 search index (SQLite)
├── embeddings.db       # Optional local embedding index (SQLite)
├── auth.db             # Accounts, sessions, tokens and OIDC links (when auth is used)
├── chats.db            # Ask Wiki conversations (SQLite)
├── usage.db            # Token usage of the LLM calls (SQLite)
├── cookies.txt         # Optional YouTube cookies
├── models/             # Optional cached embedding model weights
├── reports/            # Reports saved from the dashboard (JSON)
├── fastmcp/            # MCP OAuth sessions, encrypted (Docker image only)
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

Outside Docker, MCP OAuth sessions are stored in FastMCP's own data directory (`~/.local/share/fastmcp` on Linux) unless `FASTMCP_HOME` is set.

---

## 🧪 Development

```bash
git clone -b main https://github.com/gmag11/mcptube.git
cd mcptube
python3.12 -m venv venv
source venv/bin/activate
pip install -e ".[dev]"
pytest
```

Feature specifications live in [openspec/specs](openspec/specs/). For embedding tests and development, install the optional extra: `pip install -e ".[dev,embeddings]"`. Unit tests use a deterministic in-memory backend and do not download model weights.

---

## 🗺️ Roadmap

- [x] Wiki knowledge engine (entities, topics, concepts)
- [x] Scene-change frame extraction + vision analysis
- [x] Agentic Q&A over the wiki
- [x] CLI + MCP server
- [x] Hybrid search with optional local embeddings
- [x] Web dashboard and JSON API
- [x] Local, OIDC and MCP OAuth authentication
- [x] Multi-architecture Docker images
- [ ] Playlist/series support
- [ ] Web app with early access sign-up
- [ ] Token-based payment integration

---

## 📄 License

[MIT](https://opensource.org/licenses/MIT). Based on [mcptube](https://github.com/0xchamin/mcptube) by 0xchamin.
