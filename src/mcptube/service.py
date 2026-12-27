"""Core business logic for mcptube-vision."""

import logging
from collections.abc import Callable, Sequence
from pathlib import Path

from mcptube.chat_store import ChatStore
from mcptube.config import settings
from mcptube.ingestion.frames import FrameExtractor
from mcptube.ingestion.queue import IngestionQueue
from mcptube.ingestion.youtube import YouTubeExtractor
from mcptube.llm import LLMClient, LLMError
from mcptube.models import Video
from mcptube.report import Report, ReportBuilder
from mcptube.report_store import ReportStore
from mcptube.discovery import DiscoveredVideo, DiscoveryResult, VideoDiscovery
from mcptube.storage.repository import VideoRepository
from mcptube.wiki.engine import WikiEngine
from mcptube.wiki.models import VideoPage, WikiPageBase, WikiPageType

from mcptube.wiki.translator import TranslationJob, TranslationPlan, TranslationResult

from mcptube.ingestion.scene_frames import SceneFrameError, SceneFrameExtractor
from mcptube.ingestion.vision import VisionDescriber


logger = logging.getLogger(__name__)


class VideoNotFoundError(Exception):
    """Raised when a requested video is not in the library."""


class VideoAlreadyExistsError(Exception):
    """Raised when attempting to add a video that is already in the library."""


class AmbiguousVideoError(Exception):
    """Raised when a query matches multiple videos and cannot be disambiguated."""


class McpTubeService:
    """Core service layer — single orchestration point for all mcptube operations.

    Both the CLI and MCP server are thin wrappers over this class.
    Dependencies are injected via constructor for testability and
    backend swappability (DIP).
    """

    def __init__(
        self,
        repository: VideoRepository,
        extractor: YouTubeExtractor | None = None,
        wiki_engine: WikiEngine | None = None,
        frame_extractor: FrameExtractor | None = None,
        llm_client: LLMClient | None = None,
        scene_extractor: SceneFrameExtractor | None = None,
        vision_describer: VisionDescriber | None = None,
        report_store: ReportStore | None = None,
    ) -> None:
        self._repo = repository
        self._extractor = extractor or YouTubeExtractor()
        self._wiki = wiki_engine
        self._frame_extractor = frame_extractor or FrameExtractor()
        self._llm = llm_client or LLMClient()
        self._report_builder: ReportBuilder | None = None
        self._discovery: VideoDiscovery | None = None
        self._scene_extractor = scene_extractor or SceneFrameExtractor()
        self._vision_describer = vision_describer or VisionDescriber(self._llm)
        self.translation_job = TranslationJob()
        self.ingestion_queue = IngestionQueue(self._add_queued_video)
        self.chats = ChatStore(settings.data_dir / "chats.db")
        self._report_store = report_store or ReportStore(settings.data_dir / "reports")

        if self._llm.available:
            self._discovery = VideoDiscovery(llm=self._llm)
            self._report_builder = ReportBuilder(
                llm=self._llm,
                frame_extractor=self._frame_extractor,
            )

        settings.ensure_dirs()

    # --- Video ingestion ---

    def add_video(
        self,
        url: str,
        text_only: bool = False,
        on_progress: Callable[..., None] | None = None,
    ) -> Video:
        """Ingest a YouTube video into the library and wiki.

        Extracts metadata and transcript, persists to storage,
        and builds wiki pages from the content.

        Args:
            url: YouTube video URL in any standard format.
            text_only: If True, skip vision frame analysis.
            on_progress: Called with the stage, the units done, the total and the title.

        Returns:
            The ingested Video model.

        Raises:
            ExtractionError: If video extraction fails.
            VideoAlreadyExistsError: If the video is already in the library.
        """
        video_id = YouTubeExtractor.parse_video_id(url)

        if self._repo.exists(video_id):
            raise VideoAlreadyExistsError(
                f"Video already in library: {video_id}. "
                "Use remove_video() first to re-ingest."
            )

        def progress(stage: str, done: int = 0, total: int = 0, title: str | None = None) -> None:
            if on_progress:
                on_progress(stage, done, total, title)

        logger.info("Ingesting video: %s", url)
        progress("transcript")
        video = self._extractor.extract(url)
        progress("transcript", title=video.title)
        self._repo.save(video)

        # Auto-classify if LLM is available
        if self._llm and self._llm.available:
            try:
                video.tags = self._llm.classify(video.title, video.description, video.channel)
                self._repo.save(video)
                logger.info("Auto-classified: %s", video.tags)
            except LLMError as e:
                logger.warning("Auto-classification failed: %s", e)

        # Build wiki pages
        # Vision pipeline + wiki ingest
        if self._wiki and self._llm and self._llm.available:
            try:
                frame_descriptions = None
                if not text_only:
                    try:
                        progress("frames")
                        frames = self._scene_extractor.extract_scene_frames(video.video_id)
                        progress("vision", 0, len(frames))
                        frame_descriptions = self._vision_describer.describe_frames(
                            frames,
                            on_progress=lambda done, total: progress("vision", done, total),
                        )
                        logger.info("Vision: described %d frames", len(frame_descriptions))
                    except (SceneFrameError, LLMError) as e:
                        logger.warning("Vision pipeline failed, continuing text-only: %s", e)

                progress("wiki")
                stats = self._wiki.ingest_video(video, frame_descriptions=frame_descriptions, text_only=text_only)
                logger.info("Wiki ingest: %s", stats)
            except LLMError as e:
                logger.warning("Wiki ingest failed: %s", e)


        logger.info("Video added: %s — %s", video.video_id, video.title)
        return video

    def _add_queued_video(
        self, url: str, text_only: bool, on_progress: Callable[..., None]
    ) -> str | None:
        """Add a video from the queue, returning a warning if its wiki could not be built."""
        video = self.add_video(url, text_only=text_only, on_progress=on_progress)
        if self._wiki and self._wiki.get_page(f"video-{video.video_id}"):
            return None
        reason = "see the server log" if self._llm.available else "no LLM provider is configured"
        return (
            f"The video was saved, but its wiki pages could not be built: {reason}. "
            "Remove it and add it again to retry."
        )

    # --- Video management ---

    def list_videos(self) -> list[Video]:
        """List all videos in the library (metadata only, no transcripts)."""
        return self._repo.list_all()

    def get_info(self, video_id: str) -> Video:
        """Get full video information including transcript.

        Raises:
            VideoNotFoundError: If the video is not in the library.
        """
        video = self._repo.get(video_id)
        if video is None:
            raise VideoNotFoundError(f"Video not found: {video_id}")
        return video

    def remove_video(self, video_id: str) -> None:
        """Remove a video from the library and wiki.

        Raises:
            VideoNotFoundError: If the video is not in the library.
        """
        if not self._repo.exists(video_id):
            raise VideoNotFoundError(f"Video not found: {video_id}")
        self._repo.delete(video_id)

        # Clean wiki references
        if self._wiki:
            self._wiki.remove_video(video_id)

        logger.info("Video removed: %s", video_id)

    # --- Wiki operations ---

    def wiki_search(
        self,
        query: str,
        limit: int = 10,
        mode: str | None = None,
        page_type: WikiPageType | None = None,
        tag: str | None = None,
    ) -> list[WikiPageBase]:
        """Search wiki pages using keyword, semantic, or hybrid retrieval.

        Args:
            query: Search query.
            limit: Maximum results.
            mode: Optional search mode: keyword, semantic, or hybrid.
            page_type: Optional page type filter.
            tag: Optional tag filter.

        Returns:
            List of matching wiki pages.

        Raises:
            RuntimeError: If wiki engine is not configured.
        """
        if not self._wiki:
            raise RuntimeError("Wiki search requires a wiki engine.")
        return self._wiki.search(
            query,
            limit=limit,
            mode=mode,
            page_type=page_type,
            tag=tag,
        )

    def wiki_ask_candidates(
        self, question: str, previous_question: str = "", context_slugs: Sequence[str] = ()
    ) -> list[WikiPageBase]:
        """Find the wiki pages to answer a question from."""
        if not self._wiki:
            raise RuntimeError("Wiki Q&A requires a wiki engine.")
        return self._wiki.ask_candidates(question, previous_question, context_slugs)

    def wiki_ask_with_title(
        self, question: str, candidates: list[WikiPageBase] | None = None
    ) -> tuple[str | None, str]:
        """Answer the first question of a conversation and suggest a short title for it."""
        if not self._wiki:
            raise RuntimeError("Wiki Q&A requires a wiki engine.")
        return self._wiki.ask_with_title(question, candidates)

    def wiki_ask(
        self,
        question: str,
        history: Sequence[tuple[str, str]] = (),
        candidates: list[WikiPageBase] | None = None,
    ) -> str:
        """Ask a question — agentic hybrid retrieval over wiki.

        Args:
            question: User's question.
            history: Earlier (role, text) messages of the conversation.
            candidates: Pages to answer from; searched when omitted.

        Returns:
            Answer in Markdown.

        Raises:
            RuntimeError: If wiki engine is not configured.
        """
        if not self._wiki:
            raise RuntimeError("Wiki Q&A requires a wiki engine.")
        return self._wiki.ask(question, history=history, candidates=candidates)

    def wiki_list(
        self,
        page_type: WikiPageType | None = None,
        tag: str | None = None,
    ) -> list[WikiPageBase]:
        """List wiki pages with optional filtering.

        Args:
            page_type: Filter by page type.
            tag: Filter by tag.

        Returns:
            List of wiki pages.

        Raises:
            RuntimeError: If wiki engine is not configured.
        """
        if not self._wiki:
            raise RuntimeError("Wiki requires a wiki engine.")
        return self._wiki.list_pages(page_type=page_type, tag=tag)

    def wiki_show(self, slug: str) -> WikiPageBase | None:
        """Get a specific wiki page by slug.

        Args:
            slug: Page slug identifier.

        Returns:
            Wiki page or None.

        Raises:
            RuntimeError: If wiki engine is not configured.
        """
        if not self._wiki:
            raise RuntimeError("Wiki requires a wiki engine.")
        return self._wiki.get_page(slug)

    def wiki_toc(self) -> str:
        """Get the wiki table of contents.

        Returns:
            Formatted TOC string.

        Raises:
            RuntimeError: If wiki engine is not configured.
        """
        if not self._wiki:
            raise RuntimeError("Wiki requires a wiki engine.")
        return self._wiki.get_toc()

    def wiki_history(self, slug: str) -> list[WikiPageBase]:
        """Get version history for a wiki page.

        Args:
            slug: Page slug identifier.

        Returns:
            List of previous versions.

        Raises:
            RuntimeError: If wiki engine is not configured.
        """
        if not self._wiki:
            raise RuntimeError("Wiki requires a wiki engine.")
        return self._wiki.get_page_history(slug)

    # --- Search (backward compatible — now uses wiki) ---

    def search(
        self,
        query: str,
        video_id: str | None = None,
        limit: int = 10,
        mode: str | None = None,
        page_type: WikiPageType | None = None,
        tag: str | None = None,
    ) -> list[WikiPageBase]:
        """Search across the knowledge base.

        Uses wiki hybrid/keyword/semantic search. For video-scoped search,
        falls back to returning the video page.

        Args:
            query: Natural language search query.
            video_id: If provided, scope search to a single video.
            limit: Maximum number of results.
            mode: Optional keyword, semantic, or hybrid mode.
            page_type: Optional page type filter.
            tag: Optional tag filter.

        Returns:
            List of matching wiki pages.
        """
        if not self._wiki:
            raise RuntimeError("Search requires a wiki engine.")

        if video_id:
            # Scoped search — get the video page and search its content
            page = self._wiki.get_page(f"video-{video_id}")
            if page is None:
                return []
            if page_type is not None and page.page_type != page_type:
                return []
            if tag is not None and tag not in page.tags:
                return []
            return [page]

        return self._wiki.search(
            query,
            limit=limit,
            mode=mode,
            page_type=page_type,
            tag=tag,
        )


    @property
    def llm_available(self) -> bool:
        """Whether an LLM provider is configured for this service."""
        return bool(self._llm and self._llm.available)

    def resolve_search_mode(self, mode: str | None) -> str:
        """Return the effective search mode for the configured wiki engine."""
        if not self._wiki:
            return "keyword"
        return self._wiki.resolve_search_mode(mode)

    # --- Embeddings / index status ---

    def embedding_stats(self) -> dict:
        """Return configuration, index coverage, and storage statistics."""
        indexer = self._wiki.embedding_indexer if self._wiki else None
        store = indexer.store if indexer is not None else None
        wiki_pages = len(self.wiki_list()) if self._wiki else 0
        chunks = store.count_chunks() if store is not None else 0
        indexed_pages = store.count_pages() if store is not None else 0
        chunks_by_type = store.count_chunks_by_page_type() if store is not None else {}
        chunks_by_video = store.count_chunks_by_video() if store is not None else {}
        stale = bool(indexer.is_index_stale()) if indexer is not None else False

        if not settings.embedding_enabled:
            status = "disabled"
        elif indexer is None:
            status = "unavailable"
        elif stale:
            status = "stale"
        elif wiki_pages == 0:
            status = "empty"
        else:
            status = "healthy"

        metadata = store.get_metadata() if store is not None else None
        cache_dir = settings.embedding_cache_dir or (settings.data_dir / "models")
        storage_paths = {
            "embeddings.db": settings.embedding_db_path,
            "wiki.db": settings.data_dir / "wiki.db",
            "mcptube.db": settings.db_path,
        }
        storage = []
        for name, path in storage_paths.items():
            storage.append({
                "name": name,
                "size_bytes": path.stat().st_size if path.is_file() else 0,
                "path": str(path),
            })

        return {
            "enabled": settings.embedding_enabled,
            "available": indexer is not None,
            "status": status,
            "stale": stale,
            "model": metadata.model if metadata else settings.embedding_model,
            "revision": metadata.revision if metadata else settings.embedding_revision,
            "dimensions": metadata.dimensions if metadata else settings.embedding_dimensions,
            "configured_model": settings.embedding_model,
            "configured_revision": settings.embedding_revision,
            "configured_dimensions": settings.embedding_dimensions,
            "backend": settings.embedding_backend,
            "cache_dir": str(cache_dir),
            "cache_bytes": _directory_size(cache_dir),
            "chunks": chunks,
            "indexed_pages": indexed_pages,
            "wiki_pages": wiki_pages,
            "chunks_by_page_type": chunks_by_type,
            "chunks_by_video": chunks_by_video,
            "storage": storage,
        }

    # --- Reports ---

    @property
    def report_store(self) -> ReportStore:
        return self._report_store

    def list_reports(self) -> list[dict]:
        """List persisted generated reports."""
        return self._report_store.list_reports()

    def get_report(self, report_id: str) -> dict | None:
        """Return a persisted report by ID."""
        return self._report_store.get_report(report_id)

    def delete_report(self, report_id: str) -> bool:
        """Delete a persisted report by ID."""
        return self._report_store.delete_report(report_id)

    # --- Discovery ---

    def search_youtube_videos(self, topic: str) -> list[DiscoveredVideo]:
        """Search YouTube for a topic without LLM clustering."""
        discovery = self._discovery or VideoDiscovery(llm=self._llm)
        return discovery.search(topic)

    def plan_wiki_translation(
        self, slug: str | None = None, limit: int | None = None
    ) -> TranslationPlan:
        """Find wiki pages not yet in the configured language."""
        if not self._wiki:
            raise RuntimeError("Wiki requires a wiki engine.")
        return self._wiki.translator.plan(slug=slug, limit=limit)

    def translate_wiki(
        self,
        plan: TranslationPlan,
        on_page: Callable[[WikiPageBase], None] | None = None,
    ) -> TranslationResult:
        """Translate the planned wiki pages, keeping library tags in step."""
        if not self._wiki:
            raise RuntimeError("Wiki requires a wiki engine.")

        def page_done(page: WikiPageBase) -> None:
            if isinstance(page, VideoPage) and (video := self._repo.get(page.video_id)):
                video.tags = list(page.tags)
                self._repo.save(video)
            if on_page:
                on_page(page)

        return self._wiki.translator.translate(plan, on_page=page_done)

    def reindex_embeddings(self) -> dict[str, int]:
        """Rebuild the embedding index for all wiki pages.

        Raises:
            RuntimeError: If wiki engine is not configured.
        """
        if not self._wiki:
            raise RuntimeError("Reindexing embeddings requires a wiki engine.")
        return self._wiki.reindex_embeddings()

    # --- Frames ---

    def get_frame(self, video_id: str, timestamp: float) -> Path:
        """Extract a frame at a specific timestamp.

        Raises:
            VideoNotFoundError: If the video is not in the library.
            FrameExtractionError: If frame extraction fails.
        """
        if not self._repo.exists(video_id):
            raise VideoNotFoundError(f"Video not found: {video_id}")
        return self._frame_extractor.extract_frame(video_id, timestamp)

    def get_frame_by_query(self, video_id: str, query: str) -> dict:
        """Search transcript and extract a frame at the best matching moment.

        Uses wiki search to find the relevant moment, then extracts the frame.

        Raises:
            VideoNotFoundError: If the video is not in the library.
            FrameExtractionError: If frame extraction fails.
        """
        if not self._repo.exists(video_id):
            raise VideoNotFoundError(f"Video not found: {video_id}")

        # Get full video with transcript to find best timestamp
        video = self.get_info(video_id)
        if not video.transcript:
            raise RuntimeError(f"No transcript available for: {video_id}")

        # Simple keyword match over transcript segments
        query_lower = query.lower()
        best_seg = None
        best_score = -1

        for seg in video.transcript:
            text_lower = seg.text.lower()
            score = sum(1 for word in query_lower.split() if word in text_lower)
            if score > best_score:
                best_score = score
                best_seg = seg

        if best_seg is None:
            raise VideoNotFoundError(f"No transcript match for query: {query}")

        frame_path = self._frame_extractor.extract_frame(video_id, best_seg.start)
        return {
            "path": frame_path,
            "start": best_seg.start,
            "end": best_seg.end,
            "text": best_seg.text,
            "score": best_score,
        }

    # --- Classification ---

    def classify_video(self, video_id: str) -> list[str]:
        """Classify or re-classify a video using LLM.

        Raises:
            VideoNotFoundError: If the video is not in the library.
            LLMError: If classification fails.
        """
        video = self.get_info(video_id)
        if not self._llm or not self._llm.available:
            raise RuntimeError("Classification requires an LLM. Set an API key.")
        tags = self._llm.classify(video.title, video.description, video.channel)
        video.tags = tags
        self._repo.save(video)
        return tags

    # --- Reports ---

    def generate_report(
        self, video_id: str, query: str | None = None, fmt: str = "markdown"
    ) -> tuple[Report, str]:
        """Generate an illustrated report for a single video.

        Raises:
            VideoNotFoundError: If video not in library.
            RuntimeError: If no LLM configured.
        """
        if not self._report_builder:
            raise RuntimeError("Report generation requires an LLM. Set an API key.")
        video = self.get_info(video_id)
        report = self._report_builder.generate_single(video, query=query)
        rendered = (
            self._report_builder.to_html(report)
            if fmt == "html"
            else self._report_builder.to_markdown(report)
        )
        return report, rendered

    def generate_report_from_query(
        self, query: str, tags: list[str] | None = None, fmt: str = "markdown"
    ) -> tuple[Report, str]:
        """Generate an illustrated report across matching library videos.

        Raises:
            RuntimeError: If no LLM or wiki configured.
        """
        if not self._report_builder:
            raise RuntimeError("Report generation requires an LLM. Set an API key.")
        if not self._wiki:
            raise RuntimeError("Query-based reports require a wiki engine.")

        # Find relevant videos via wiki search
        pages = self._wiki.search(query, limit=20)
        video_ids = []
        for page in pages:
            if isinstance(page, VideoPage):
                video_ids.append(page.video_id)
            elif hasattr(page, "contributions"):
                for c in page.contributions:
                    if c.video_id not in video_ids:
                        video_ids.append(c.video_id)
            elif hasattr(page, "video_references"):
                for r in page.video_references:
                    if r.video_id not in video_ids:
                        video_ids.append(r.video_id)


        # Collect key frames from wiki VideoPages
        wiki_frames = {}
        for vid in video_ids:
            page = self._wiki.get_page(f"video-{vid}")
            if isinstance(page, VideoPage) and page.key_frames:
                wiki_frames[vid] = page.key_frames


        if not video_ids:
            raise VideoNotFoundError(f"No matching content for: {query}")

        videos = [self.get_info(vid) for vid in video_ids]
        report = self._report_builder.generate_multi(videos, query)
        rendered = (
            self._report_builder.to_html(report)
            if fmt == "html"
            else self._report_builder.to_markdown(report)
        )
        return report, rendered

    # --- Discovery ---

    def discover_videos(self, topic: str) -> DiscoveryResult:
        """Search YouTube for videos on a topic, filter, and cluster.

        Raises:
            RuntimeError: If no LLM configured.
        """
        if not self._discovery:
            raise RuntimeError("Discovery requires an LLM. Set an API key.")
        return self._discovery.discover(topic)

    # --- Synthesis ---

    def synthesize(
        self, video_ids: list[str], topic: str, fmt: str = "markdown"
    ) -> tuple[Report, str]:
        """Cross-reference themes across multiple videos.

        Raises:
            VideoNotFoundError: If any video not found.
            RuntimeError: If no LLM configured.
        """
        if not self._report_builder:
            raise RuntimeError("Synthesis requires an LLM. Set an API key.")
        videos = [self.get_info(vid) for vid in video_ids]
        report = self._report_builder.generate_multi(videos, topic)
        rendered = (
            self._report_builder.to_html(report)
            if fmt == "html"
            else self._report_builder.to_markdown(report)
        )
        return report, rendered

    # --- Q&A ---

    def ask_video(self, video_id: str, question: str) -> str:
        """Ask a question about a single video.

        Raises:
            VideoNotFoundError: If video not in library.
            RuntimeError: If no LLM configured.
        """
        if not self._llm or not self._llm.available:
            raise RuntimeError("Asking questions requires an LLM. Set an API key.")
        video = self.get_info(video_id)
        transcript_text = self._format_transcript(video)
        return self._llm.answer_question(question, [{
            "video_id": video.video_id,
            "title": video.title,
            "channel": video.channel,
            "transcript_text": transcript_text,
        }])

    def ask_videos(self, video_ids: list[str], question: str) -> str:
        """Ask a question across multiple videos.

        Raises:
            VideoNotFoundError: If any video not found.
            RuntimeError: If no LLM configured.
        """
        if not self._llm or not self._llm.available:
            raise RuntimeError("Asking questions requires an LLM. Set an API key.")
        transcripts = []
        for vid in video_ids:
            video = self.get_info(vid)
            transcripts.append({
                "video_id": video.video_id,
                "title": video.title,
                "channel": video.channel,
                "transcript_text": self._format_transcript(video),
            })
        return self._llm.answer_question(question, transcripts)

    # --- Resolution ---

    def resolve_video(self, query: str) -> Video:
        """Smart video resolver — tiered resolution strategy.

        Tier 1: Exact video ID match
        Tier 2: Numeric index from list
        Tier 3: Exact case-insensitive substring match on title/channel

        Raises:
            VideoNotFoundError: If no video can be resolved.
            AmbiguousVideoError: If multiple videos match.
        """
        # Tier 1: Exact video ID
        video = self._repo.get(query)
        if video is not None:
            return video

        # Tier 2: Numeric index
        if query.isdigit():
            videos = self._repo.list_all()
            idx = int(query) - 1
            if 0 <= idx < len(videos):
                return self._repo.get(videos[idx].video_id)
            raise VideoNotFoundError(
                f"Index {query} out of range. Library has {len(videos)} video(s)."
            )

        # Tier 3: Substring match
        videos = self._repo.list_all()
        q = query.lower()
        matches = [v for v in videos if q in v.title.lower() or q in v.channel.lower()]

        if len(matches) == 1:
            return self._repo.get(matches[0].video_id)
        if len(matches) > 1:
            raise AmbiguousVideoError(
                f"Multiple videos match '{query}':\n"
                + "\n".join(f"  {i+1}. {v.title}" for i, v in enumerate(matches))
            )

        raise VideoNotFoundError(f"No video matching: {query}")

    @staticmethod
    def _format_transcript(video) -> str:
        """Format transcript segments with timestamps."""
        lines = []
        for seg in video.transcript:
            mins, secs = divmod(int(seg.start), 60)
            lines.append(f"[{mins:02d}:{secs:02d}] {seg.text}")
        return "\n".join(lines)


def _directory_size(path: Path) -> int:
    """Return total size of files under a directory, ignoring missing paths."""
    try:
        if not path.is_dir():
            return 0
        return sum(
            item.stat().st_size
            for item in path.rglob("*")
            if item.is_file()
        )
    except OSError:
        return 0
