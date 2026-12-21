"""Starlette routes serving the mcptube dashboard and its JSON API."""

from __future__ import annotations

import json
import logging
import mimetypes
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from mcptube.auth import get_auth_status
from mcptube.config import settings
from mcptube.embeddings import EmbeddingError
from mcptube.ingestion.frames import FrameExtractionError
from mcptube.ingestion.youtube import ExtractionError
from mcptube.llm import LLMError
from mcptube.service import (
    McpTubeService,
    VideoAlreadyExistsError,
    VideoNotFoundError,
)
from mcptube.wiki.models import (
    ConceptPage,
    EntityPage,
    TopicPage,
    VideoPage,
    WikiPageBase,
    WikiPageType,
)

logger = logging.getLogger(__name__)

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_PAGE_TYPES = {page_type.value for page_type in WikiPageType}


def _error(message: str, status_code: int = 400, code: str | None = None) -> JSONResponse:
    payload: dict[str, Any] = {"error": message}
    if code:
        payload["code"] = code
    return JSONResponse(payload, status_code=status_code)


def _page_text(page: WikiPageBase) -> str:
    if isinstance(page, VideoPage):
        return page.summary or ""
    if isinstance(page, EntityPage):
        return page.overview or ""
    if isinstance(page, (TopicPage, ConceptPage)):
        return page.synthesis or ""
    return ""


def _page_references(page: WikiPageBase) -> int:
    if isinstance(page, VideoPage):
        return len(page.related_pages)
    if isinstance(page, EntityPage):
        return len(page.video_references)
    if isinstance(page, (TopicPage, ConceptPage)):
        return len(page.contributions)
    return 0


def _page_summary(page: WikiPageBase, *, max_chars: int = 320) -> dict[str, Any]:
    text = _page_text(page)
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    data: dict[str, Any] = {
        "slug": page.slug,
        "page_type": page.page_type.value,
        "title": page.title,
        "tags": list(page.tags),
        "related_pages": list(page.related_pages),
        "created_at": page.created_at.isoformat(),
        "updated_at": page.updated_at.isoformat(),
        "summary": text,
        "references": _page_references(page),
    }
    if isinstance(page, VideoPage):
        data.update({
            "video_id": page.video_id,
            "channel": page.channel,
            "duration": page.duration,
            "processing_tier": page.processing_tier,
            "key_timestamps": list(page.key_timestamps.items()),
        })
    elif isinstance(page, EntityPage):
        data["category"] = page.category.value
    return data


def _page_detail(page: WikiPageBase) -> dict[str, Any]:
    data = _page_summary(page, max_chars=10000)
    data["summary"] = _page_text(page)
    if isinstance(page, VideoPage):
        data.update({
            "video_id": page.video_id,
            "channel": page.channel,
            "duration": page.duration,
            "processing_tier": page.processing_tier,
            "key_timestamps": page.key_timestamps,
            "key_frames": [frame.model_dump(mode="json") for frame in page.key_frames],
        })
    elif isinstance(page, EntityPage):
        data.update({
            "category": page.category.value,
            "overview": page.overview,
            "video_references": [
                ref.model_dump(mode="json") for ref in page.video_references
            ],
        })
    elif isinstance(page, (TopicPage, ConceptPage)):
        data.update({
            "synthesis": page.synthesis,
            "contributions": [
                contribution.model_dump(mode="json")
                for contribution in page.contributions
            ],
        })
    return data


def _video_summary(
    service: McpTubeService,
    video,
    *,
    chunks_by_video: dict[str, int],
) -> dict[str, Any]:
    try:
        transcript = service.get_info(video.video_id).transcript
        segments = len(transcript)
    except VideoNotFoundError:
        segments = 0
    return {
        "video_id": video.video_id,
        "title": video.title,
        "channel": video.channel,
        "duration": video.duration,
        "url": video.url,
        "thumbnail_url": video.thumbnail_url,
        "tags": list(video.tags),
        "added_at": video.added_at.isoformat() if video.added_at else None,
        "segments": segments,
        "has_transcript": segments > 0,
        "chunks": int(chunks_by_video.get(video.video_id, 0)),
        "wiki_slug": f"video-{video.video_id}",
    }


def _all_videos(service: McpTubeService, *, chunks_by_video: dict[str, int]) -> list[dict[str, Any]]:
    videos = service.list_videos()
    return [
        _video_summary(service, video, chunks_by_video=chunks_by_video)
        for video in videos
    ]


def _pipeline_status(embeddings: dict[str, Any]) -> list[dict[str, str]]:
    available = embeddings.get("available") and embeddings.get("status") == "healthy"
    model = embeddings.get("model") or settings.embedding_model
    dimensions = embeddings.get("dimensions") or settings.embedding_dimensions
    if available:
        semantic_state = "ready"
        hybrid_state = "active"
        hybrid_detail = "RRF fusion · keyword + semantic"
    elif embeddings.get("status") == "disabled":
        semantic_state = "unavailable"
        hybrid_state = "fallback"
        hybrid_detail = "Keyword fallback · enable embeddings"
    else:
        semantic_state = "unavailable"
        hybrid_state = "fallback"
        hybrid_detail = "Keyword fallback · semantic index unavailable"
    return [
        {
            "id": "hybrid",
            "label": "Hybrid retrieval",
            "status": hybrid_state,
            "detail": hybrid_detail,
        },
        {
            "id": "semantic",
            "label": "Semantic index",
            "status": semantic_state,
            "detail": f"{model} · {dimensions} dims" if available else "Embedding index not ready",
        },
        {
            "id": "keyword",
            "label": "Keyword index",
            "status": "ready",
            "detail": "SQLite FTS5 · wiki pages",
        },
    ]


def _overview_payload(service: McpTubeService) -> dict[str, Any]:
    embeddings = service.embedding_stats()
    videos = _all_videos(service, chunks_by_video=embeddings["chunks_by_video"])
    pages = service.wiki_list()
    counts = {page_type.value: 0 for page_type in WikiPageType}
    for page in pages:
        counts[page.page_type.value] = counts.get(page.page_type.value, 0) + 1
    recent_pages = sorted(pages, key=lambda page: page.updated_at, reverse=True)[:4]
    transcribed = sum(1 for video in videos if video["has_transcript"])
    coverage = round(100 * transcribed / len(videos)) if videos else 0
    reports = service.list_reports()
    last_indexed_at = pages[0].updated_at.isoformat() if pages else None
    if recent_pages:
        last_indexed_at = max(page.updated_at for page in pages).isoformat()
    return {
        "stats": {
            "videos": len(videos),
            "transcribed_videos": transcribed,
            "transcript_coverage": coverage,
            "wiki_pages": len(pages),
            "wiki_counts": {"all": len(pages), **counts},
            "chunks": embeddings["chunks"],
            "indexed_pages": embeddings["indexed_pages"],
            "reports": len(reports),
        },
        "recent_videos": videos[:4],
        "recent_wiki": [_page_summary(page, max_chars=180) for page in recent_pages],
        "embeddings": embeddings,
        "pipeline": _pipeline_status(embeddings),
        "last_indexed_at": last_indexed_at,
        "auth": get_auth_status(),
    }


def _wiki_payload(service: McpTubeService) -> dict[str, Any]:
    pages = service.wiki_list()
    counts = {page_type.value: 0 for page_type in WikiPageType}
    tag_counts: dict[str, int] = {}
    for page in pages:
        counts[page.page_type.value] = counts.get(page.page_type.value, 0) + 1
        for tag in page.tags:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    return {
        "pages": [_page_summary(page) for page in pages],
        "counts": {"all": len(pages), **counts},
        "tags": sorted(tag_counts),
        "tag_counts": tag_counts,
        "video_count": len(service.list_videos()),
    }


def _resolve_page_type(value: str | None) -> WikiPageType | None:
    if not value or value == "all":
        return None
    if value not in _PAGE_TYPES:
        raise ValueError(f"Unknown page type: {value}")
    return WikiPageType(value)


def register_web_routes(mcp, get_service: Callable[[], McpTubeService]) -> None:
    """Register the dashboard HTML, static assets, and JSON API on FastMCP."""

    # --- Static dashboard ---

    @mcp.custom_route("/", methods=["GET"], include_in_schema=False)
    async def dashboard_index(request: Request) -> Response:
        return FileResponse(_STATIC_DIR / "index.html", media_type="text/html; charset=utf-8")

    @mcp.custom_route("/static/{path:path}", methods=["GET"], include_in_schema=False)
    async def dashboard_static(request: Request) -> Response:
        relative = request.path_params.get("path", "")
        target = (_STATIC_DIR / relative).resolve()
        try:
            target.relative_to(_STATIC_DIR)
        except ValueError:
            return _error("Not found", 404)
        if not target.is_file():
            return _error("Not found", 404)
        media_type, _ = mimetypes.guess_type(target.name)
        return FileResponse(
            target,
            media_type=media_type or "application/octet-stream",
            headers={"Cache-Control": "no-cache"},
        )

    # --- API ---

    @mcp.custom_route("/api/health", methods=["GET"], include_in_schema=False)
    async def api_health(request: Request) -> Response:
        return JSONResponse({"status": "ok", "auth": get_auth_status()})

    @mcp.custom_route("/api/auth/status", methods=["GET"], include_in_schema=False)
    async def api_auth_status(request: Request) -> Response:
        return JSONResponse(get_auth_status())

    @mcp.custom_route("/api/overview", methods=["GET"], include_in_schema=False)
    async def api_overview(request: Request) -> Response:
        try:
            service = get_service()
            payload = await run_in_threadpool(_overview_payload, service)
            return JSONResponse(payload)
        except Exception as exc:  # pragma: no cover - defensive API guard
            logger.exception("Overview request failed")
            return _error(f"Could not load overview: {exc}", 500)

    @mcp.custom_route("/api/videos", methods=["GET"], include_in_schema=False)
    async def api_videos(request: Request) -> Response:
        try:
            service = get_service()
            def build():
                embeddings = service.embedding_stats()
                items = _all_videos(service, chunks_by_video=embeddings["chunks_by_video"])
                return {"items": items, "total": len(items)}
            payload = await run_in_threadpool(build)
            return JSONResponse(payload)
        except Exception as exc:  # pragma: no cover
            logger.exception("Video list request failed")
            return _error(f"Could not load videos: {exc}", 500)

    @mcp.custom_route("/api/videos", methods=["POST"], include_in_schema=False)
    async def api_add_video(request: Request) -> Response:
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return _error("Request body must be JSON")
        if not isinstance(body, dict):
            return _error("Request body must be a JSON object")
        url = str(body.get("url", "")).strip()
        if not url:
            return _error("A YouTube URL is required")
        text_only = bool(body.get("text_only", False))
        service = get_service()
        try:
            video = await run_in_threadpool(service.add_video, url, text_only=text_only)
        except VideoAlreadyExistsError as exc:
            return _error(str(exc), 409, "already_exists")
        except ExtractionError as exc:
            return _error(str(exc), 422, "extraction_failed")
        except (LLMError, RuntimeError) as exc:
            return _error(str(exc), 500, "processing_failed")
        except Exception as exc:  # pragma: no cover
            logger.exception("Video ingestion failed")
            return _error(f"Ingestion failed: {exc}", 500)
        embeddings = await run_in_threadpool(service.embedding_stats)
        summary = await run_in_threadpool(
            _video_summary,
            service,
            video,
            chunks_by_video=embeddings["chunks_by_video"],
        )
        return JSONResponse({"video": summary}, status_code=201)

    @mcp.custom_route("/api/videos/{video_id}", methods=["GET"], include_in_schema=False)
    async def api_video_detail(request: Request) -> Response:
        video_id = request.path_params["video_id"]
        service = get_service()
        try:
            def build():
                video = service.get_info(video_id)
                embeddings = service.embedding_stats()
                wiki_page = service.wiki_show(f"video-{video_id}")
                payload = video.model_dump(mode="json")
                payload["chunks"] = int(embeddings["chunks_by_video"].get(video_id, 0))
                payload["wiki"] = _page_summary(wiki_page) if wiki_page else None
                return payload
            return JSONResponse(await run_in_threadpool(build))
        except VideoNotFoundError as exc:
            return _error(str(exc), 404, "not_found")
        except Exception as exc:  # pragma: no cover
            logger.exception("Video detail request failed")
            return _error(f"Could not load video: {exc}", 500)

    @mcp.custom_route("/api/videos/{video_id}", methods=["DELETE"], include_in_schema=False)
    async def api_remove_video(request: Request) -> Response:
        video_id = request.path_params["video_id"]
        service = get_service()
        try:
            await run_in_threadpool(service.remove_video, video_id)
            return JSONResponse({"status": "removed", "video_id": video_id})
        except VideoNotFoundError as exc:
            return _error(str(exc), 404, "not_found")
        except Exception as exc:  # pragma: no cover
            logger.exception("Video removal failed")
            return _error(f"Could not remove video: {exc}", 500)

    @mcp.custom_route("/api/videos/{video_id}/frame", methods=["GET"], include_in_schema=False)
    async def api_video_frame(request: Request) -> Response:
        video_id = request.path_params["video_id"]
        raw_timestamp = request.query_params.get("timestamp", "")
        try:
            timestamp = float(raw_timestamp)
        except (TypeError, ValueError):
            return _error("A numeric timestamp is required")
        if timestamp < 0:
            return _error("Timestamp must be positive")
        service = get_service()
        try:
            path = await run_in_threadpool(service.get_frame, video_id, timestamp)
        except VideoNotFoundError as exc:
            return _error(str(exc), 404, "not_found")
        except (FrameExtractionError, RuntimeError, OSError, ValueError) as exc:
            return _error(f"Frame extraction failed: {exc}", 422, "frame_failed")
        return FileResponse(path, media_type="image/jpeg")

    @mcp.custom_route("/api/wiki", methods=["GET"], include_in_schema=False)
    async def api_wiki(request: Request) -> Response:
        try:
            service = get_service()
            payload = await run_in_threadpool(_wiki_payload, service)
            return JSONResponse(payload)
        except Exception as exc:  # pragma: no cover
            logger.exception("Wiki list request failed")
            return _error(f"Could not load wiki: {exc}", 500)

    @mcp.custom_route("/api/wiki/reindex", methods=["POST"], include_in_schema=False)
    async def api_wiki_reindex(request: Request) -> Response:
        service = get_service()
        try:
            stats = await run_in_threadpool(service.reindex_embeddings)
            embeddings = await run_in_threadpool(service.embedding_stats)
            return JSONResponse({"stats": stats, "embeddings": embeddings})
        except (RuntimeError, EmbeddingError) as exc:
            return _error(str(exc), 400, "embeddings_unavailable")
        except Exception as exc:  # pragma: no cover
            logger.exception("Embedding reindex failed")
            return _error(f"Reindex failed: {exc}", 500)

    @mcp.custom_route("/api/wiki/{slug}", methods=["GET"], include_in_schema=False)
    async def api_wiki_detail(request: Request) -> Response:
        slug = request.path_params["slug"]
        service = get_service()
        try:
            page = await run_in_threadpool(service.wiki_show, slug)
            if page is None:
                return _error(f"Wiki page not found: {slug}", 404, "not_found")
            history = await run_in_threadpool(service.wiki_history, slug)
            payload = _page_detail(page)
            payload["history"] = [
                {"title": version.title, "updated_at": version.updated_at.isoformat()}
                for version in history
            ]
            return JSONResponse(payload)
        except Exception as exc:  # pragma: no cover
            logger.exception("Wiki detail request failed")
            return _error(f"Could not load wiki page: {exc}", 500)

    @mcp.custom_route("/api/search", methods=["GET"], include_in_schema=False)
    async def api_search(request: Request) -> Response:
        query = request.query_params.get("q", "").strip()
        mode = request.query_params.get("mode") or None
        page_type_raw = request.query_params.get("page_type") or None
        tag = request.query_params.get("tag") or None
        limit_raw = request.query_params.get("limit", "20")
        try:
            limit = max(1, min(int(limit_raw), 100))
        except ValueError:
            return _error("limit must be an integer")
        try:
            page_type = _resolve_page_type(page_type_raw)
        except ValueError as exc:
            return _error(str(exc))
        service = get_service()
        try:
            if mode:
                resolved_mode = await run_in_threadpool(service.resolve_search_mode, mode)
            else:
                resolved_mode = await run_in_threadpool(service.resolve_search_mode, None)
        except ValueError as exc:
            return _error(str(exc))
        if not query:
            return JSONResponse({
                "query": "",
                "mode": resolved_mode,
                "results": [],
                "total": 0,
                "filter": {"page_type": page_type_raw or "all", "tag": tag or ""},
            })
        try:
            def search_pages():
                return service.wiki_search(
                    query,
                    limit=limit,
                    mode=mode,
                    page_type=page_type,
                    tag=tag,
                )
            pages = await run_in_threadpool(search_pages)
        except (ValueError, EmbeddingError, RuntimeError) as exc:
            return _error(str(exc), 400, "search_failed")
        except Exception as exc:  # pragma: no cover
            logger.exception("Search request failed")
            return _error(f"Search failed: {exc}", 500)
        return JSONResponse({
            "query": query,
            "mode": resolved_mode,
            "requested_mode": mode,
            "results": [_page_summary(page) for page in pages],
            "total": len(pages),
            "filter": {
                "page_type": page_type.value if page_type else "all",
                "tag": tag or "",
            },
        })

    @mcp.custom_route("/api/ask", methods=["POST"], include_in_schema=False)
    async def api_ask(request: Request) -> Response:
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return _error("Request body must be JSON")
        if not isinstance(body, dict):
            return _error("Request body must be a JSON object")
        question = str(body.get("question", "")).strip()
        if not question:
            return _error("A question is required")
        service = get_service()

        def run_ask():
            started = time.perf_counter()
            sources = service.wiki_search(question, limit=5)
            answer = service.wiki_ask(question)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return answer, sources, elapsed_ms

        try:
            answer, sources, elapsed_ms = await run_in_threadpool(run_ask)
        except (RuntimeError, LLMError) as exc:
            return _error(str(exc), 503, "llm_unavailable")
        except EmbeddingError as exc:
            return _error(str(exc), 400, "search_failed")
        except Exception as exc:  # pragma: no cover
            logger.exception("Ask request failed")
            return _error(f"Could not answer question: {exc}", 500)
        embeddings = await run_in_threadpool(service.embedding_stats)
        return JSONResponse({
            "question": question,
            "answer": answer,
            "sources": [_page_summary(page) for page in sources],
            "stats": {
                "mode": await run_in_threadpool(service.resolve_search_mode, None),
                "pages_searched": embeddings["wiki_pages"],
                "chunks": embeddings["chunks"],
                "model": embeddings["model"],
                "dimensions": embeddings["dimensions"],
                "latency_ms": elapsed_ms,
            },
        })

    @mcp.custom_route("/api/embeddings", methods=["GET"], include_in_schema=False)
    async def api_embeddings(request: Request) -> Response:
        service = get_service()
        try:
            payload = await run_in_threadpool(service.embedding_stats)
            return JSONResponse(payload)
        except Exception as exc:  # pragma: no cover
            logger.exception("Embeddings request failed")
            return _error(f"Could not load embeddings: {exc}", 500)

    @mcp.custom_route("/api/embeddings/reindex", methods=["POST"], include_in_schema=False)
    async def api_embeddings_reindex(request: Request) -> Response:
        service = get_service()
        try:
            stats = await run_in_threadpool(service.reindex_embeddings)
            embeddings = await run_in_threadpool(service.embedding_stats)
            return JSONResponse({"stats": stats, "embeddings": embeddings})
        except (RuntimeError, EmbeddingError) as exc:
            return _error(str(exc), 400, "embeddings_unavailable")
        except Exception as exc:  # pragma: no cover
            logger.exception("Reindex failed")
            return _error(f"Reindex failed: {exc}", 500)

    @mcp.custom_route("/api/reports", methods=["GET"], include_in_schema=False)
    async def api_reports(request: Request) -> Response:
        service = get_service()
        try:
            items = await run_in_threadpool(service.list_reports)
            counts = {"all": len(items), "single": 0, "cross-video": 0, "synthesis": 0}
            for item in items:
                kind = item.get("kind")
                if kind in counts:
                    counts[kind] += 1
            return JSONResponse({"items": items, "total": len(items), "counts": counts})
        except Exception as exc:  # pragma: no cover
            logger.exception("Reports list failed")
            return _error(f"Could not load reports: {exc}", 500)

    @mcp.custom_route("/api/reports", methods=["POST"], include_in_schema=False)
    async def api_create_report(request: Request) -> Response:
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return _error("Request body must be JSON")
        if not isinstance(body, dict):
            return _error("Request body must be a JSON object")
        kind = str(body.get("kind", "")).strip()
        if kind not in {"single", "cross-video", "synthesis"}:
            return _error("kind must be single, cross-video, or synthesis")
        service = get_service()

        def generate() -> dict[str, Any]:
            if kind == "single":
                video_id = str(body.get("video_id", "")).strip()
                if not video_id:
                    raise ValueError("A video is required for a single-video report")
                focus = str(body.get("query", "")).strip()
                report, _ = service.generate_report(video_id, query=focus or None)
                video = service.get_info(video_id)
                return {
                    "kind": kind,
                    "report": report,
                    "query": focus,
                    "source_video_ids": [video_id],
                    "tags": list(video.tags),
                }
            if kind == "cross-video":
                query = str(body.get("query", "")).strip()
                if not query:
                    raise ValueError("A focus query is required for a cross-video report")
                report, _ = service.generate_report_from_query(query)
                video_ids: list[str] = []
                for section in report.sections:
                    for frame in section.frames:
                        if frame.video_id and frame.video_id not in video_ids:
                            video_ids.append(frame.video_id)
                tags: list[str] = []
                for video_id in video_ids:
                    try:
                        for tag in service.get_info(video_id).tags:
                            if tag not in tags:
                                tags.append(tag)
                    except VideoNotFoundError:
                        continue
                return {
                    "kind": kind,
                    "report": report,
                    "query": query,
                    "source_video_ids": video_ids,
                    "tags": tags,
                }
            topic = str(body.get("query", "")).strip()
            raw_ids = body.get("video_ids", [])
            if not isinstance(raw_ids, list) or not raw_ids:
                raise ValueError("At least one video is required for a synthesis report")
            if not topic:
                raise ValueError("A topic is required for a synthesis report")
            video_ids = [str(item).strip() for item in raw_ids if str(item).strip()]
            if not video_ids:
                raise ValueError("At least one video is required for a synthesis report")
            report, _ = service.synthesize(video_ids, topic)
            tags: list[str] = []
            for video_id in video_ids:
                try:
                    for tag in service.get_info(video_id).tags:
                        if tag not in tags:
                            tags.append(tag)
                except VideoNotFoundError:
                    continue
            return {
                "kind": kind,
                "report": report,
                "query": topic,
                "source_video_ids": video_ids,
                "tags": tags,
            }

        try:
            generated = await run_in_threadpool(generate)
        except ValueError as exc:
            return _error(str(exc), 400)
        except VideoNotFoundError as exc:
            return _error(str(exc), 404, "not_found")
        except (RuntimeError, LLMError) as exc:
            return _error(str(exc), 503, "llm_unavailable")
        except Exception as exc:  # pragma: no cover
            logger.exception("Report generation failed")
            return _error(f"Report generation failed: {exc}", 500)

        try:
            saved = await run_in_threadpool(
                service.report_store.save,
                kind=generated["kind"],
                report=generated["report"],
                query=generated["query"],
                source_video_ids=generated["source_video_ids"],
                tags=generated["tags"],
            )
        except Exception as exc:  # pragma: no cover
            logger.exception("Saving report failed")
            return _error(f"Could not save report: {exc}", 500)
        return JSONResponse(saved, status_code=201)

    @mcp.custom_route("/api/reports/{report_id}", methods=["GET"], include_in_schema=False)
    async def api_report_detail(request: Request) -> Response:
        report_id = request.path_params["report_id"]
        service = get_service()
        payload = await run_in_threadpool(service.get_report, report_id)
        if payload is None:
            return _error(f"Report not found: {report_id}", 404, "not_found")
        return JSONResponse(payload)

    @mcp.custom_route("/api/reports/{report_id}", methods=["DELETE"], include_in_schema=False)
    async def api_delete_report(request: Request) -> Response:
        report_id = request.path_params["report_id"]
        service = get_service()
        removed = await run_in_threadpool(service.delete_report, report_id)
        if not removed:
            return _error(f"Report not found: {report_id}", 404, "not_found")
        return JSONResponse({"status": "deleted", "id": report_id})

    @mcp.custom_route(
        "/api/reports/{report_id}/frames/{section_index}/{frame_index}",
        methods=["GET"],
        include_in_schema=False,
    )
    async def api_report_frame(request: Request) -> Response:
        report_id = request.path_params["report_id"]
        try:
            section_index = int(request.path_params["section_index"])
            frame_index = int(request.path_params["frame_index"])
        except (KeyError, ValueError):
            return _error("Frame not found", 404, "not_found")
        service = get_service()
        payload = await run_in_threadpool(service.get_report, report_id)
        if payload is None:
            return _error("Report not found", 404, "not_found")
        try:
            sections = payload.get("report", {}).get("sections", [])
            frame = sections[section_index]["frames"][frame_index]
        except (IndexError, KeyError, TypeError):
            return _error("Frame not found", 404, "not_found")
        frame_path = frame.get("path")
        if frame_path and Path(frame_path).is_file():
            return FileResponse(frame_path, media_type="image/jpeg")
        video_id = frame.get("video_id")
        timestamp = frame.get("timestamp")
        if not video_id or timestamp is None:
            return _error("Frame not available", 404, "not_found")
        try:
            path = await run_in_threadpool(service.get_frame, str(video_id), float(timestamp))
        except (FrameExtractionError, VideoNotFoundError, RuntimeError, OSError, ValueError) as exc:
            return _error(f"Frame unavailable: {exc}", 404, "not_found")
        return FileResponse(path, media_type="image/jpeg")

    @mcp.custom_route("/api/discovery", methods=["GET"], include_in_schema=False)
    async def api_discovery(request: Request) -> Response:
        topic = request.query_params.get("topic", "").strip()
        if not topic:
            return _error("A topic is required")
        service = get_service()

        def run_discovery() -> dict[str, Any]:
            clustered = False
            results = []
            if service.llm_available:
                try:
                    discovery = service.discover_videos(topic)
                    clustered = True
                    for cluster_name, videos in discovery.clusters.items():
                        for video in videos:
                            results.append((cluster_name, video))
                    total_found = discovery.total_found
                except (RuntimeError, LLMError) as exc:
                    logger.warning("Clustered discovery failed, using raw results: %s", exc)
                    results = []
            if not clustered:
                raw = service.search_youtube_videos(topic)
                results = [("", video) for video in raw]
                total_found = len(raw)
            library_ids = {video.video_id for video in service.list_videos()}
            items = []
            for cluster_name, video in results:
                items.append({
                    "video_id": video.video_id,
                    "title": video.title,
                    "channel": video.channel,
                    "duration": video.duration,
                    "description": (video.description or "")[:240],
                    "thumbnail_url": video.thumbnail_url,
                    "url": video.url,
                    "cluster": cluster_name or getattr(video, "cluster", ""),
                    "in_library": video.video_id in library_ids,
                })
            return {
                "topic": topic,
                "clustered": clustered,
                "total_found": total_found,
                "results": items,
            }

        try:
            payload = await run_in_threadpool(run_discovery)
            return JSONResponse(payload)
        except Exception as exc:
            logger.exception("Discovery request failed")
            return _error(f"Discovery failed: {exc}", 502, "discovery_failed")
