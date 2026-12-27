"""Starlette routes serving the mcptube dashboard and its JSON API."""

from __future__ import annotations

import json
import logging
import mimetypes
import secrets
import sqlite3
import time
from collections.abc import Callable
from functools import partial, wraps
from pathlib import Path
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response

from mcptube.auth import (
    AuthService,
    IdentityAlreadyLinkedError,
    IdentityLinkConflictError,
    InvalidPasswordError,
    RegistrationDisabledError,
    TooManyAttemptsError,
    apply_session_cookie,
    clear_session_cookie,
    get_auth_status,
    sanitize_next_path,
    validate_auth_config,
)
from mcptube.auth_store import (
    SESSION_COOKIE_NAME,
    UserExistsError,
    UserNotFoundError,
    token_public,
)
from mcptube.chat_store import LOCAL_OWNER
from mcptube.config import settings
from mcptube.embeddings import EmbeddingError
from mcptube.ingestion.frames import FrameExtractionError
from mcptube.ingestion.queue import AlreadyQueuedError
from mcptube.ingestion.youtube import ExtractionError, YouTubeExtractor
from mcptube.llm import LLMError
from mcptube.oidc import OIDCClient, OIDCError
from mcptube.service import (
    McpTubeService,
    VideoAlreadyExistsError,
    VideoNotFoundError,
)
from mcptube.usage import configured_prices, get_usage_store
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


def _auth_required_response(request: Request, mutating: bool = False) -> Response | None:
    """Enforce web/API auth when enabled; return an error response or None."""
    if not settings.auth_enabled:
        return None
    service = AuthService(settings)
    try:
        ctx = service.resolve_request(request)
    except Exception:
        logger.exception("Authentication backend error")
        return _error("Authentication service unavailable", 503, "auth_unavailable")
    if ctx is None:
        return JSONResponse(
            {"error": "Authentication required", "code": "unauthorized"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
    if mutating and not service.verify_csrf(request, ctx):
        return _error("Invalid CSRF token", 403, "csrf_failed")
    request.state.auth = ctx
    return None


def _protected(*, mutating: bool = False):
    """Decorate a custom route so it requires authentication when enabled."""

    def decorator(fn):
        @wraps(fn)
        async def wrapper(request: Request) -> Response:
            failure = _auth_required_response(request, mutating=mutating)
            if failure is not None:
                return failure
            return await fn(request)

        return wrapper

    return decorator


def _is_admin(request: Request) -> bool:
    """Everyone administers an instance without authentication."""
    return not settings.auth_enabled or request.state.auth.user.is_admin


def _chat_owner(request: Request) -> int:
    """Conversations are private to each account."""
    return request.state.auth.user.id if settings.auth_enabled else LOCAL_OWNER


async def _json_body(request: Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def _oidc_error_redirect(code: str, mode: str = "login") -> RedirectResponse:
    if mode == "link":
        return RedirectResponse(f"/?auth_error={code}#/account", status_code=302)
    return RedirectResponse(f"/?auth_error={code}", status_code=302)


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

    @mcp.custom_route("/api/auth/login", methods=["POST"], include_in_schema=False)
    async def api_auth_login(request: Request) -> Response:
        if not settings.auth_enabled:
            return _error("Authentication is disabled", 400, "auth_disabled")
        body = await _json_body(request)
        if body is None:
            return _error("Request body must be a JSON object")
        username = str(body.get("username", "")).strip()
        password = str(body.get("password", ""))
        if not username or not password:
            return _error("Invalid username or password", 401, "invalid_credentials")
        service = AuthService(settings)
        if not service.local_login_enabled():
            return _error(
                "Username and password sign-in is disabled",
                403,
                "local_login_disabled",
            )
        try:
            user = await run_in_threadpool(
                service.authenticate_local,
                username,
                password,
                client_key=service.client_key(request),
            )
        except TooManyAttemptsError as exc:
            return JSONResponse(
                {"error": str(exc), "code": "too_many_attempts"},
                status_code=429,
            )
        if user is None:
            return _error("Invalid username or password", 401, "invalid_credentials")
        raw_token = await run_in_threadpool(service.create_session, user)
        ctx = service.session_from_token(raw_token)
        assert ctx is not None
        response = JSONResponse({
            "user": service.user_payload(ctx),
            "csrf_token": ctx.csrf_token,
            "auth": get_auth_status(),
        })
        apply_session_cookie(response, settings, raw_token, request=request)
        return response

    @mcp.custom_route("/api/auth/register", methods=["POST"], include_in_schema=False)
    async def api_auth_register(request: Request) -> Response:
        if not settings.auth_enabled:
            return _error("Authentication is disabled", 400, "auth_disabled")
        service = AuthService(settings)
        if not service.registration_enabled():
            return _error("Registration of new users is disabled", 403, "registration_disabled")
        body = await _json_body(request)
        if body is None:
            return _error("Request body must be a JSON object")
        username = str(body.get("username", "")).strip()
        password = str(body.get("password", ""))
        display_name = str(body.get("display_name", "")).strip() or None
        email = str(body.get("email", "")).strip() or None
        if not username or not password:
            return _error("Username and password are required")
        try:
            user = await run_in_threadpool(
                service.register_user,
                username,
                password,
                display_name=display_name,
                email=email,
            )
        except RegistrationDisabledError as exc:
            return _error(str(exc), 403, "registration_disabled")
        except UserExistsError:
            return _error("Username is already taken", 409, "username_exists")
        except InvalidPasswordError as exc:
            return _error(str(exc), 400, "invalid_password")
        except ValueError as exc:
            return _error(str(exc), 400, "invalid_request")
        raw_token = await run_in_threadpool(service.create_session, user)
        ctx = service.session_from_token(raw_token)
        assert ctx is not None
        response = JSONResponse(
            {
                "user": service.user_payload(ctx),
                "csrf_token": ctx.csrf_token,
                "auth": get_auth_status(),
            },
            status_code=201,
        )
        apply_session_cookie(response, settings, raw_token, request=request)
        return response

    @mcp.custom_route("/api/auth/me", methods=["GET"], include_in_schema=False)
    @_protected()
    async def api_auth_me(request: Request) -> Response:
        if not settings.auth_enabled:
            return JSONResponse({"authenticated": False, "auth": get_auth_status()})
        service = AuthService(settings)
        ctx = request.state.auth
        return JSONResponse({
            "authenticated": True,
            "user": service.user_payload(ctx),
            "csrf_token": ctx.csrf_token,
            "auth": get_auth_status(),
        })

    @mcp.custom_route("/api/auth/logout", methods=["POST"], include_in_schema=False)
    @_protected(mutating=True)
    async def api_auth_logout(request: Request) -> Response:
        if not settings.auth_enabled:
            return JSONResponse({"status": "logged_out"})
        service = AuthService(settings)
        ctx = request.state.auth
        if ctx.kind == "session":
            raw_token = request.cookies.get(SESSION_COOKIE_NAME)
            await run_in_threadpool(service.logout, raw_token)
        response = JSONResponse({"status": "logged_out"})
        clear_session_cookie(response, settings, request)
        return response

    @mcp.custom_route("/api/auth/password", methods=["POST"], include_in_schema=False)
    @_protected(mutating=True)
    async def api_auth_change_password(request: Request) -> Response:
        if not settings.auth_enabled:
            return _error("Authentication is disabled", 400, "auth_disabled")
        body = await _json_body(request)
        if body is None:
            return _error("Request body must be a JSON object")
        current_password = str(body.get("current_password", ""))
        new_password = str(body.get("new_password", ""))
        if not current_password or not new_password:
            return _error("Current and new passwords are required")
        service = AuthService(settings)
        try:
            await run_in_threadpool(
                service.change_password,
                request.state.auth,
                current_password,
                new_password,
            )
        except InvalidPasswordError as exc:
            return _error(str(exc), 400, "invalid_password")
        except UserNotFoundError as exc:
            return _error(str(exc), 404, "not_found")
        return JSONResponse({"status": "password_changed"})

    @mcp.custom_route("/api/auth/tokens", methods=["GET"], include_in_schema=False)
    @_protected()
    async def api_auth_list_tokens(request: Request) -> Response:
        if not settings.auth_enabled:
            return JSONResponse({"items": []})
        service = AuthService(settings)
        tokens = await run_in_threadpool(service.list_tokens, request.state.auth.user.id)
        return JSONResponse({"items": [token_public(token) for token in tokens]})

    @mcp.custom_route("/api/auth/tokens", methods=["POST"], include_in_schema=False)
    @_protected(mutating=True)
    async def api_auth_create_token(request: Request) -> Response:
        if not settings.auth_enabled:
            return _error("Authentication is disabled", 400, "auth_disabled")
        body = await _json_body(request)
        if body is None:
            return _error("Request body must be a JSON object")
        name = str(body.get("name", "")).strip()
        expires_raw = body.get("expires_in_days")
        expires_in_days = None
        if expires_raw not in (None, ""):
            try:
                expires_in_days = int(expires_raw)
            except (TypeError, ValueError):
                return _error("expires_in_days must be an integer")
        service = AuthService(settings)
        try:
            raw_token, token = await run_in_threadpool(
                service.create_token,
                request.state.auth.user.id,
                name,
                expires_in_days=expires_in_days,
            )
        except (ValueError, RuntimeError) as exc:
            return _error(str(exc), 400, "invalid_token_request")
        return JSONResponse(
            {"token": raw_token, "api_token": token_public(token)},
            status_code=201,
        )

    @mcp.custom_route("/api/auth/tokens/{token_id}", methods=["DELETE"], include_in_schema=False)
    @_protected(mutating=True)
    async def api_auth_revoke_token(request: Request) -> Response:
        if not settings.auth_enabled:
            return _error("Authentication is disabled", 400, "auth_disabled")
        try:
            token_id = int(request.path_params["token_id"])
        except (KeyError, ValueError):
            return _error("Token not found", 404, "not_found")
        service = AuthService(settings)
        revoked = await run_in_threadpool(
            service.revoke_token, request.state.auth.user.id, token_id
        )
        if not revoked:
            return _error("Token not found", 404, "not_found")
        return JSONResponse({"status": "revoked", "id": token_id})

    @mcp.custom_route("/api/auth/oidc/unlink", methods=["POST"], include_in_schema=False)
    @_protected(mutating=True)
    async def api_auth_unlink_oidc(request: Request) -> Response:
        if not settings.auth_enabled or not settings.oidc_configured:
            return _error("OIDC is not configured", 400, "oidc_unavailable")
        client = OIDCClient(settings)
        service = AuthService(settings)
        result = await run_in_threadpool(
            service.unlink_oidc, request.state.auth, client.provider_key
        )
        return JSONResponse({
            "status": "unlinked",
            "unlinked": result["unlinked"],
            "auto_enabled_local_login": result["auto_enabled_local_login"],
            "local_enabled": service.local_login_enabled(),
            "auth": get_auth_status(),
        })

    @mcp.custom_route("/api/admin/registration", methods=["POST"], include_in_schema=False)
    @_protected(mutating=True)
    async def api_admin_registration(request: Request) -> Response:
        if not settings.auth_enabled:
            return _error("Authentication is disabled", 400, "auth_disabled")
        body = await _json_body(request)
        if body is None or not isinstance(body.get("enabled"), bool):
            return _error("Body must include boolean 'enabled'")
        service = AuthService(settings)
        try:
            enabled = await run_in_threadpool(
                service.set_registration_enabled,
                request.state.auth,
                body["enabled"],
            )
        except PermissionError as exc:
            return _error(str(exc), 403, "forbidden")
        return JSONResponse({
            "status": "updated",
            "registration_enabled": enabled,
            "auth": get_auth_status(),
        })

    @mcp.custom_route("/api/admin/local-login", methods=["POST"], include_in_schema=False)
    @_protected(mutating=True)
    async def api_admin_local_login(request: Request) -> Response:
        if not settings.auth_enabled:
            return _error("Authentication is disabled", 400, "auth_disabled")
        body = await _json_body(request)
        if body is None or not isinstance(body.get("enabled"), bool):
            return _error("Body must include boolean 'enabled'")
        service = AuthService(settings)
        try:
            enabled = await run_in_threadpool(
                service.set_local_login_enabled,
                request.state.auth,
                body["enabled"],
            )
        except PermissionError as exc:
            return _error(str(exc), 403, "forbidden")
        return JSONResponse({
            "status": "updated",
            "local_enabled": enabled,
            "auth": get_auth_status(),
        })

    @mcp.custom_route("/auth/oidc/login", methods=["GET"], include_in_schema=False)
    async def oidc_login_start(request: Request) -> Response:
        if not settings.auth_enabled or not settings.oidc_configured:
            return _error("OIDC login is not available", 400, "oidc_unavailable")
        try:
            validate_auth_config(settings)
        except (RuntimeError, ValueError) as exc:
            return _error(str(exc), 503, "auth_misconfigured")
        client = OIDCClient(settings)
        service = AuthService(settings)
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        next_path = sanitize_next_path(request.query_params.get("next"))
        try:
            authorization_url = await client.build_authorization_url(
                config=settings,
                state=state,
                nonce=nonce,
                code_verifier=verifier,
            )
        except OIDCError as exc:
            logger.warning("OIDC discovery failed: %s", exc)
            return _oidc_error_redirect("provider_unavailable")
        service.store.purge_expired_oidc_states()
        await run_in_threadpool(
            service.store.save_oidc_state,
            state=state,
            nonce=nonce,
            code_verifier=verifier,
            provider=client.provider_key,
            mode="login",
            link_user_id=None,
            next_path=next_path,
        )
        return RedirectResponse(authorization_url, status_code=302)

    @mcp.custom_route("/auth/oidc/link", methods=["GET"], include_in_schema=False)
    async def oidc_link_start(request: Request) -> Response:
        if not settings.auth_enabled:
            return _error("Authentication is disabled", 400, "auth_disabled")
        if not settings.oidc_configured:
            return _error("OIDC is not configured", 400, "oidc_unavailable")
        service = AuthService(settings)
        raw_session = request.cookies.get(SESSION_COOKIE_NAME)
        ctx = service.session_from_token(raw_session) if raw_session else None
        if ctx is None or ctx.kind != "session":
            return _oidc_error_redirect("login_required", "link")
        try:
            validate_auth_config(settings)
        except (RuntimeError, ValueError) as exc:
            return _error(str(exc), 503, "auth_misconfigured")
        client = OIDCClient(settings)
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        try:
            authorization_url = await client.build_authorization_url(
                config=settings,
                state=state,
                nonce=nonce,
                code_verifier=verifier,
            )
        except OIDCError as exc:
            logger.warning("OIDC discovery failed: %s", exc)
            return _oidc_error_redirect("provider_unavailable", "link")
        await run_in_threadpool(
            service.store.save_oidc_state,
            state=state,
            nonce=nonce,
            code_verifier=verifier,
            provider=client.provider_key,
            mode="link",
            link_user_id=ctx.user.id,
            next_path="/account",
        )
        return RedirectResponse(authorization_url, status_code=302)

    @mcp.custom_route(settings.oidc_redirect_path, methods=["GET"], include_in_schema=False)
    async def oidc_callback(request: Request) -> Response:
        if not settings.auth_enabled or not settings.oidc_configured:
            return _error("OIDC is not configured", 400, "oidc_unavailable")
        service = AuthService(settings)
        state = request.query_params.get("state", "")
        flow = await run_in_threadpool(service.store.consume_oidc_state, state)
        if flow is None:
            return _oidc_error_redirect("oidc_invalid_state")
        mode = flow.mode
        error = request.query_params.get("error")
        code = request.query_params.get("code", "")
        if error or not code:
            return _oidc_error_redirect("oidc_denied" if error else "oidc_failed", mode)
        client = OIDCClient(settings)
        if flow.provider != client.provider_key:
            return _oidc_error_redirect("oidc_invalid_state", mode)
        try:
            tokens = await client.exchange_code(
                config=settings,
                code=code,
                code_verifier=flow.code_verifier,
            )
            claims = await client.verify_id_token(
                str(tokens["id_token"]), expected_nonce=flow.nonce
            )
            identity = client.identity_from_claims(claims)
        except OIDCError as exc:
            logger.warning("OIDC callback failed: %s", exc)
            return _oidc_error_redirect("oidc_failed", mode)

        if mode == "login":
            user = await run_in_threadpool(
                service.store.get_linked_user, identity.provider, identity.subject
            )
            if user is None or not user.is_active:
                return _oidc_error_redirect("oidc_unlinked", mode)
            raw_token = await run_in_threadpool(service.create_session, user)
            response = RedirectResponse(sanitize_next_path(flow.next_path), status_code=302)
            apply_session_cookie(response, settings, raw_token, request=request)
            return response

        if mode == "link":
            raw_session = request.cookies.get(SESSION_COOKIE_NAME)
            current = service.session_from_token(raw_session) if raw_session else None
            if current is None or current.kind != "session":
                return _oidc_error_redirect("login_required", mode)
            if flow.link_user_id != current.user.id:
                return _oidc_error_redirect("login_required", mode)
            try:
                await run_in_threadpool(
                    service.store.link_oidc_identity,
                    current.user.id,
                    identity.provider,
                    identity.subject,
                    email=identity.email,
                    username=identity.username,
                )
            except IdentityAlreadyLinkedError:
                return _oidc_error_redirect("oidc_already_linked", mode)
            except IdentityLinkConflictError:
                return _oidc_error_redirect("oidc_conflict", mode)
            except UserNotFoundError:
                return _oidc_error_redirect("login_required", mode)
            return RedirectResponse("/?auth_notice=linked#/account", status_code=302)

        return _oidc_error_redirect("oidc_failed", mode)

    @mcp.custom_route("/api/overview", methods=["GET"], include_in_schema=False)
    @_protected()
    async def api_overview(request: Request) -> Response:
        try:
            service = get_service()
            payload = await run_in_threadpool(_overview_payload, service)
            return JSONResponse(payload)
        except Exception as exc:  # pragma: no cover - defensive API guard
            logger.exception("Overview request failed")
            return _error(f"Could not load overview: {exc}", 500)

    @mcp.custom_route("/api/videos", methods=["GET"], include_in_schema=False)
    @_protected()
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
    @_protected(mutating=True)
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
        if body.get("background") is True:
            try:
                video_id = YouTubeExtractor.parse_video_id(url)
                try:
                    await run_in_threadpool(service.get_info, video_id)
                except VideoNotFoundError:
                    return JSONResponse(
                        {"job": service.ingestion_queue.add(url, text_only)}, status_code=202
                    )
                return _error(f"Video already in library: {video_id}", 409, "already_exists")
            except AlreadyQueuedError as exc:
                return _error(str(exc), 409, "already_queued")
            except ExtractionError as exc:
                return _error(str(exc), 422, "extraction_failed")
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

    @mcp.custom_route("/api/tasks", methods=["GET"], include_in_schema=False)
    @_protected()
    async def api_tasks(request: Request) -> Response:
        service = get_service()
        return JSONResponse({
            "videos": service.ingestion_queue.list(),
            "translation": service.translation_job.state,
        })

    @mcp.custom_route("/api/videos/{video_id}", methods=["GET"], include_in_schema=False)
    @_protected()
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
    @_protected(mutating=True)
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
    @_protected()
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
    @_protected()
    async def api_wiki(request: Request) -> Response:
        try:
            service = get_service()
            payload = await run_in_threadpool(_wiki_payload, service)
            return JSONResponse(payload)
        except Exception as exc:  # pragma: no cover
            logger.exception("Wiki list request failed")
            return _error(f"Could not load wiki: {exc}", 500)

    @mcp.custom_route("/api/wiki/reindex", methods=["POST"], include_in_schema=False)
    @_protected(mutating=True)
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

    @mcp.custom_route("/api/wiki/translation", methods=["GET"], include_in_schema=False)
    @_protected()
    async def api_wiki_translation(request: Request) -> Response:
        service = get_service()
        job = service.translation_job.state
        pending = None
        if settings.language and job["status"] != "running":
            plan = await run_in_threadpool(service.plan_wiki_translation)
            pending = {
                "pages": len(plan.pages),
                "requests": plan.requests,
                "characters": plan.characters,
                "tokens": plan.tokens,
                "minutes": plan.minutes,
            }
        return JSONResponse({
            "language": settings.language,
            "llm_available": service.llm_available,
            "allowed": _is_admin(request),
            "job": job,
            "pending": pending,
        })

    @mcp.custom_route("/api/wiki/translation", methods=["POST"], include_in_schema=False)
    @_protected(mutating=True)
    async def api_wiki_translate(request: Request) -> Response:
        if not _is_admin(request):
            return _error("Administrator privileges are required.", 403, "forbidden")
        service = get_service()
        if not service.llm_available:
            return _error("Translating the wiki requires an LLM provider.", 400, "llm_unavailable")
        if service.translation_job.running:
            return _error("A translation is already running.", 409, "translation_running")
        try:
            plan = await run_in_threadpool(service.plan_wiki_translation)
        except ValueError as exc:
            return _error(str(exc), 400, "language_not_set")
        if not service.translation_job.start(plan, service.translate_wiki):
            return _error("A translation is already running.", 409, "translation_running")
        return JSONResponse({"job": service.translation_job.state}, status_code=202)

    @mcp.custom_route("/api/wiki/{slug}", methods=["GET"], include_in_schema=False)
    @_protected()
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
    @_protected()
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
    @_protected(mutating=True)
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
        chat_id = body.get("chat_id") or None
        if chat_id is not None and not isinstance(chat_id, str):
            return _error("'chat_id' must be a string")
        service = get_service()
        owner_id = _chat_owner(request)
        messages: list[dict[str, Any]] = []
        if chat_id:
            chat = await run_in_threadpool(service.chats.get, chat_id, owner_id)
            if chat is None:
                return _error("Conversation not found", 404, "not_found")
            messages = chat["messages"]

        def run_ask():
            started = time.perf_counter()
            sources = service.wiki_ask_candidates(
                question,
                previous_question=messages[-2]["text"] if messages else "",
                context_slugs=[item["slug"] for item in messages[-1]["sources"]]
                if messages
                else [],
            )
            title = None
            if messages:
                answer = service.wiki_ask(
                    question,
                    history=[(message["role"], message["text"]) for message in messages],
                    candidates=sources,
                )
            else:
                title, answer = service.wiki_ask_with_title(question, sources)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return title, answer, [_page_summary(page) for page in sources], elapsed_ms

        try:
            title, answer, sources, elapsed_ms = await run_in_threadpool(run_ask)
        except (RuntimeError, LLMError) as exc:
            return _error(str(exc), 503, "llm_unavailable")
        except EmbeddingError as exc:
            return _error(str(exc), 400, "search_failed")
        except Exception as exc:  # pragma: no cover
            logger.exception("Ask request failed")
            return _error(f"Could not answer question: {exc}", 500)
        embeddings = await run_in_threadpool(service.embedding_stats)
        stats = {
            "mode": await run_in_threadpool(service.resolve_search_mode, None),
            "pages_searched": embeddings["wiki_pages"],
            "chunks": embeddings["chunks"],
            "model": embeddings["model"],
            "dimensions": embeddings["dimensions"],
            "latency_ms": elapsed_ms,
        }
        try:
            saved = await run_in_threadpool(
                partial(
                    service.chats.add_exchange,
                    owner_id,
                    question,
                    answer,
                    chat_id=chat_id,
                    title=title,
                    sources=sources,
                    stats=stats,
                )
            )
        except (sqlite3.Error, OSError):
            # The answer has already been paid for: return it even if it cannot be saved.
            logger.exception("Could not save the conversation")
            saved = None
        return JSONResponse({
            "question": question,
            "answer": answer,
            "sources": sources,
            "stats": stats,
            "chat": saved,
        })

    @mcp.custom_route("/api/chats", methods=["GET"], include_in_schema=False)
    @_protected()
    async def api_chats(request: Request) -> Response:
        service = get_service()
        items = await run_in_threadpool(service.chats.list, _chat_owner(request))
        return JSONResponse({"items": items})

    @mcp.custom_route("/api/chats/{chat_id}", methods=["GET"], include_in_schema=False)
    @_protected()
    async def api_chat_detail(request: Request) -> Response:
        chat = await run_in_threadpool(
            get_service().chats.get, request.path_params["chat_id"], _chat_owner(request)
        )
        if chat is None:
            return _error("Conversation not found", 404, "not_found")
        return JSONResponse(chat)

    @mcp.custom_route("/api/chats/{chat_id}", methods=["DELETE"], include_in_schema=False)
    @_protected(mutating=True)
    async def api_chat_delete(request: Request) -> Response:
        chat_id = request.path_params["chat_id"]
        if not await run_in_threadpool(
            get_service().chats.delete, chat_id, _chat_owner(request)
        ):
            return _error("Conversation not found", 404, "not_found")
        return JSONResponse({"status": "deleted", "id": chat_id})

    @mcp.custom_route("/api/usage", methods=["GET"], include_in_schema=False)
    @_protected()
    async def api_usage(request: Request) -> Response:
        if not _is_admin(request):
            return _error("Administrator privileges are required.", 403, "forbidden")
        try:
            days = int(request.query_params.get("days", "30"))
            utc_offset = int(request.query_params.get("utc_offset", "0"))
        except ValueError:
            return _error("'days' and 'utc_offset' must be integers")
        if not 1 <= days <= 366 or abs(utc_offset) > 14 * 60:
            return _error("'days' or 'utc_offset' is out of range")
        report = await run_in_threadpool(get_usage_store().report, days, utc_offset)
        return JSONResponse({**report, "prices": configured_prices()})

    @mcp.custom_route("/api/embeddings", methods=["GET"], include_in_schema=False)
    @_protected()
    async def api_embeddings(request: Request) -> Response:
        service = get_service()
        try:
            payload = await run_in_threadpool(service.embedding_stats)
            return JSONResponse(payload)
        except Exception as exc:  # pragma: no cover
            logger.exception("Embeddings request failed")
            return _error(f"Could not load embeddings: {exc}", 500)

    @mcp.custom_route("/api/embeddings/reindex", methods=["POST"], include_in_schema=False)
    @_protected(mutating=True)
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
    @_protected()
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
    @_protected(mutating=True)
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
    @_protected()
    async def api_report_detail(request: Request) -> Response:
        report_id = request.path_params["report_id"]
        service = get_service()
        payload = await run_in_threadpool(service.get_report, report_id)
        if payload is None:
            return _error(f"Report not found: {report_id}", 404, "not_found")
        return JSONResponse(payload)

    @mcp.custom_route("/api/reports/{report_id}", methods=["DELETE"], include_in_schema=False)
    @_protected(mutating=True)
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
    @_protected()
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
    @_protected()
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
