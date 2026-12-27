"""CLI interface — thin wrapper over McpTubeService and FastMCP server."""

import logging

import typer
from pathlib import Path

from mcptube.config import settings
from mcptube.embeddings import EmbeddingError
from mcptube.ingestion.frames import FrameExtractionError
from mcptube.ingestion.youtube import ExtractionError
from mcptube.llm import LLMClient, LLMError
from mcptube.service import (
    AmbiguousVideoError,
    McpTubeService,
    VideoAlreadyExistsError,
    VideoNotFoundError,
)
from mcptube.storage.sqlite import SQLiteVideoRepository
from mcptube.wiki.engine import WikiEngine
from mcptube.wiki.models import WikiPageType
from mcptube.wiki.storage import FileWikiRepository


app = typer.Typer(
    name="mcptube",
    help="Convert any YouTube video into an AI-queryable knowledge base.",
    no_args_is_help=True,
)

wiki_app = typer.Typer(
    name="wiki",
    help="Browse and search the wiki knowledge base.",
    no_args_is_help=True,
)
app.add_typer(wiki_app, name="wiki")

auth_app = typer.Typer(
    name="auth",
    help="Manage local accounts and personal access tokens.",
    no_args_is_help=True,
)
app.add_typer(auth_app, name="auth")


def _auth_service():
    from mcptube.auth import AuthService

    return AuthService(settings)


@auth_app.command("create-user")
def auth_create_user(
    username: str = typer.Argument(..., help="Local username."),
    display_name: str | None = typer.Option(None, "--display-name", help="Display name."),
    email: str | None = typer.Option(None, "--email", help="Optional email address."),
) -> None:
    """Create a local user account with an interactive password prompt."""
    from mcptube.auth_store import AuthError

    password = typer.prompt("Password", hide_input=True, confirmation_prompt=True)
    try:
        user = _auth_service().create_user(
            username,
            password,
            display_name=display_name,
            email=email,
        )
    except (AuthError, ValueError) as exc:
        typer.echo(f"❌ {exc}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"✅ Created user: {user.username} (id {user.id})")


@auth_app.command("set-password")
def auth_set_password(
    username: str = typer.Argument(..., help="Local username."),
) -> None:
    """Reset a local user's password and revoke their sessions and tokens."""
    from mcptube.auth_store import AuthError

    password = typer.prompt("New password", hide_input=True, confirmation_prompt=True)
    try:
        user = _auth_service().set_password(username, password)
    except (AuthError, ValueError) as exc:
        typer.echo(f"❌ {exc}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"✅ Password updated for {user.username}; existing sessions revoked")


@auth_app.command("list-users")
def auth_list_users() -> None:
    """List local user accounts."""
    users = _auth_service().store.list_users()
    if not users:
        typer.echo("No local users. Create one with 'mcptube auth create-user <username>'.")
        return
    for user in users:
        status = "active" if user.is_active else "disabled"
        role = "admin" if user.is_admin else "member"
        label = f" ({user.display_name})" if user.display_name else ""
        typer.echo(f"  {user.id:>4}  {user.username}{label}  [{status}, {role}]")


@auth_app.command("disable-user")
def auth_disable_user(username: str = typer.Argument(..., help="Local username.")) -> None:
    """Disable a local user and revoke their sessions and tokens."""
    from mcptube.auth_store import AuthError

    try:
        user = _auth_service().set_active(username, False)
    except AuthError as exc:
        typer.echo(f"❌ {exc}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"✅ Disabled user: {user.username}")


@auth_app.command("enable-user")
def auth_enable_user(username: str = typer.Argument(..., help="Local username.")) -> None:
    """Re-enable a disabled local user."""
    from mcptube.auth_store import AuthError

    try:
        user = _auth_service().set_active(username, True)
    except AuthError as exc:
        typer.echo(f"❌ {exc}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"✅ Enabled user: {user.username}")


@auth_app.command("set-registration")
def auth_set_registration(
    state: str = typer.Argument(..., help="Registration state: on or off."),
) -> None:
    """Enable or disable local self-registration of new users."""
    normalized = state.strip().lower()
    if normalized not in {"on", "off", "true", "false", "1", "0"}:
        typer.echo("❌ State must be on or off.", err=True)
        raise typer.Exit(code=1)
    enabled = normalized in {"on", "true", "1"}
    _auth_service().store.set_registration_enabled(enabled)
    typer.echo(f"✅ Local registration {'enabled' if enabled else 'disabled'}")


@auth_app.command("set-local-login")
def auth_set_local_login(
    state: str = typer.Argument(..., help="Local sign-in state: on or off."),
) -> None:
    """Enable or disable local username/password sign-in."""
    normalized = state.strip().lower()
    if normalized not in {"on", "off", "true", "false", "1", "0"}:
        typer.echo("❌ State must be on or off.", err=True)
        raise typer.Exit(code=1)
    enabled = normalized in {"on", "true", "1"}
    _auth_service().store.set_setting("local_login_enabled", "1" if enabled else "0")
    typer.echo(f"✅ Local username/password sign-in {'enabled' if enabled else 'disabled'}")


@auth_app.command("create-token")
def auth_create_token(
    username: str = typer.Argument(..., help="Local username."),
    name: str = typer.Option("CLI token", "--name", help="Label for the token."),
    expires_in_days: int | None = typer.Option(
        None, "--expires-in-days", help="Optional expiry in days."
    ),
) -> None:
    """Create a personal access token and print the raw value once."""
    from mcptube.auth_store import AuthError

    service = _auth_service()
    user = service.store.get_user_by_username(username)
    if user is None:
        typer.echo(f"❌ User not found: {username}", err=True)
        raise typer.Exit(code=1)
    try:
        raw_token, token = service.create_token(
            user.id, name, expires_in_days=expires_in_days
        )
    except (AuthError, ValueError) as exc:
        typer.echo(f"❌ {exc}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"✅ Personal access token created for {user.username} ({token.name})")
    typer.echo("   Store it now; it will not be shown again:")
    typer.echo(f"   {raw_token}")


def _get_service() -> McpTubeService:
    """Create a service instance with default dependencies."""
    settings.ensure_dirs()
    llm = LLMClient()
    wiki_repo = FileWikiRepository()
    wiki_engine = WikiEngine(repo=wiki_repo, llm=llm)
    return McpTubeService(
        repository=SQLiteVideoRepository(),
        wiki_engine=wiki_engine,
        llm_client=llm,
    )


def _resolve_or_exit(svc: McpTubeService, query: str):
    """Resolve a video from human-friendly input or exit with error."""
    try:
        return svc.resolve_video(query)
    except VideoNotFoundError as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)
    except AmbiguousVideoError as e:
        typer.echo(f"⚠️  {e}", err=True)
        raise typer.Exit(code=1)


# --- Library Management ---


@app.command()
def add(
    url: str = typer.Argument(..., help="YouTube video URL to ingest."),
    text_only: bool = typer.Option(False, "--text-only", help="Skip vision frame analysis."),
) -> None:
    """Ingest a YouTube video into the library and build wiki pages."""
    svc = _get_service()
    try:
        video = svc.add_video(url, text_only=text_only)
        typer.echo(f"✅ Added: {video.title}")
        typer.echo(f"   ID:       {video.video_id}")
        typer.echo(f"   Channel:  {video.channel}")
        typer.echo(f"   Duration: {video.duration:.0f}s")
        typer.echo(f"   Segments: {len(video.transcript)}")
        if video.tags:
            typer.echo(f"   Tags:     {', '.join(video.tags)}")
        tier = "text-only" if text_only else "full analysis"
        typer.echo(f"   Wiki:     ✅ (processed: {tier})")
    except VideoAlreadyExistsError as e:
        typer.echo(f"⚠️  {e}", err=True)
        raise typer.Exit(code=1)
    except ExtractionError as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)


@app.command(name="list")
def list_videos() -> None:
    """List all videos in the library."""
    svc = _get_service()
    videos = svc.list_videos()
    if not videos:
        typer.echo("Library is empty. Use 'mcptube add <url>' to add a video.")
        return
    for i, v in enumerate(videos, 1):
        tags = f" [{', '.join(v.tags)}]" if v.tags else ""
        typer.echo(f"  {i}. {v.video_id}  {v.duration:>6.0f}s  {v.channel:<20s}  {v.title}{tags}")


@app.command()
def info(query: str = typer.Argument(..., help="Video ID, index number, or search text.")) -> None:
    """Show full details for a video."""
    svc = _get_service()
    video = _resolve_or_exit(svc, query)
    typer.echo(f"Title:       {video.title}")
    typer.echo(f"Channel:     {video.channel}")
    typer.echo(f"Duration:    {video.duration:.0f}s")
    typer.echo(f"URL:         {video.url}")
    typer.echo(f"Thumbnail:   {video.thumbnail_url}")
    typer.echo(f"Tags:        {', '.join(video.tags) or '(none)'}")
    typer.echo(f"Chapters:    {len(video.chapters)}")
    typer.echo(f"Segments:    {len(video.transcript)}")
    typer.echo(f"Added:       {video.added_at}")
    if video.chapters:
        typer.echo("\nChapters:")
        for ch in video.chapters:
            typer.echo(f"  [{ch.start:>7.1f}s] {ch.title}")


@app.command()
def remove(query: str = typer.Argument(..., help="Video ID, index number, or search text.")) -> None:
    """Remove a video from the library and wiki."""
    svc = _get_service()
    video = _resolve_or_exit(svc, query)
    svc.remove_video(video.video_id)
    typer.echo(f"🗑️  Removed: {video.title} ({video.video_id})")


# --- Search ---


@app.command()
def search(
    query: str = typer.Argument(..., help="Natural language search query."),
    limit: int = typer.Option(10, "--limit", "-n", help="Maximum results."),
    mode: str | None = typer.Option(
        None, "--mode", help="Search mode: keyword, semantic, or hybrid."
    ),
    page_type: str | None = typer.Option(
        None, "--type", "-t", help="Filter by type: video, entity, topic, concept."
    ),
    tag: str | None = typer.Option(None, "--tag", help="Filter by tag."),
) -> None:
    """Search the wiki knowledge base."""
    svc = _get_service()
    try:
        pt = WikiPageType(page_type) if page_type else None
        results = svc.wiki_search(
            query,
            limit=limit,
            mode=mode,
            page_type=pt,
            tag=tag,
        )
    except (ValueError, EmbeddingError) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)
    if not results:
        typer.echo("No results found.")
        return
    for i, page in enumerate(results, 1):
        tags = f" [{', '.join(page.tags)}]" if page.tags else ""
        typer.echo(f"  {i}. [{page.page_type.value}] {page.title} ({page.slug}){tags}")


@app.command()
def ask(
    question: str = typer.Argument(..., help="Question to ask about your video library."),
) -> None:
    """Ask a question — answered via agentic wiki retrieval."""
    svc = _get_service()
    try:
        typer.echo("🤔 Thinking...")
        answer = svc.wiki_ask(question)
        typer.echo(f"\n{answer}")
    except RuntimeError as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)


# --- Frames ---


@app.command()
def frame(
    query: str = typer.Argument(..., help="Video ID, index number, or search text."),
    timestamp: float = typer.Argument(..., help="Timestamp in seconds to extract frame at."),
) -> None:
    """Extract a frame from a video at a specific timestamp."""
    svc = _get_service()
    video = _resolve_or_exit(svc, query)
    try:
        path = svc.get_frame(video.video_id, timestamp)
        typer.echo(f"🖼️  Frame extracted: {path}")
    except FrameExtractionError as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)


@app.command()
def frame_query(
    query: str = typer.Argument(..., help="Video ID, index number, or search text."),
    search_query: str = typer.Argument(..., help="Natural language description of the moment to capture."),
) -> None:
    """Extract a frame by searching the transcript for the best matching moment."""
    svc = _get_service()
    video = _resolve_or_exit(svc, query)
    try:
        result = svc.get_frame_by_query(video.video_id, search_query)
        mins, secs = divmod(int(result["start"]), 60)
        typer.echo(f"🖼️  Frame extracted: {result['path']}")
        typer.echo(f"   Timestamp: [{mins:02d}:{secs:02d}]")
        typer.echo(f"   Matched:   {result['text']}")
    except (FrameExtractionError, RuntimeError) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)


# --- Analysis & Reports ---


@app.command()
def classify(
    query: str = typer.Argument(..., help="Video ID, index number, or search text."),
) -> None:
    """Classify or re-classify a video using LLM."""
    svc = _get_service()
    video = _resolve_or_exit(svc, query)
    try:
        tags = svc.classify_video(video.video_id)
        typer.echo(f"🏷️  Tags for: {video.title}")
        typer.echo(f"   {', '.join(tags)}")
    except RuntimeError as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)


@app.command()
def report(
    query: str = typer.Argument(..., help="Video ID, index number, or search text."),
    focus: str | None = typer.Option(None, "--focus", "-f", help="Focus query to guide the report."),
    fmt: str = typer.Option("markdown", "--format", help="Output format: markdown or html."),
    output: str | None = typer.Option(None, "--output", "-o", help="Save report to file."),
) -> None:
    """Generate an illustrated report for a single video."""
    svc = _get_service()
    video = _resolve_or_exit(svc, query)
    try:
        typer.echo(f"📝 Generating report for: {video.title}...")
        rpt, rendered = svc.generate_report(video.video_id, query=focus, fmt=fmt)
        if output:
            Path(output).write_text(rendered, encoding="utf-8")
            typer.echo(f"✅ Report saved: {output}")
        else:
            typer.echo(rendered)
    except (RuntimeError, Exception) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)


@app.command()
def report_query(
    query: str = typer.Argument(..., help="Topic or question for the cross-video report."),
    tags: list[str] | None = typer.Option(None, "--tag", "-t", help="Filter by tag (repeatable)."),
    fmt: str = typer.Option("markdown", "--format", help="Output format: markdown or html."),
    output: str | None = typer.Option(None, "--output", "-o", help="Save report to file."),
) -> None:
    """Generate an illustrated report across matching library videos."""
    svc = _get_service()
    try:
        typer.echo(f"📝 Generating cross-video report for: {query}...")
        rpt, rendered = svc.generate_report_from_query(query, tags=tags, fmt=fmt)
        if output:
            Path(output).write_text(rendered, encoding="utf-8")
            typer.echo(f"✅ Report saved: {output}")
        else:
            typer.echo(rendered)
    except (RuntimeError, Exception) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)


@app.command()
def discover(
    topic: str = typer.Argument(..., help="Topic to search YouTube for."),
) -> None:
    """Discover YouTube videos on a topic — filtered and clustered."""
    svc = _get_service()
    try:
        typer.echo(f"🔍 Searching YouTube for: {topic}...")
        result = svc.discover_videos(topic)
        if not result.clusters:
            typer.echo("No relevant videos found.")
            return
        typer.echo(f"Found {result.total_found} results, clustered:\n")
        for cluster_name, videos in result.clusters.items():
            typer.echo(f"  📁 {cluster_name}")
            for v in videos:
                mins, secs = divmod(int(v.duration), 60)
                typer.echo(f"     • {v.title} ({v.channel}, {mins}:{secs:02d})")
                typer.echo(f"       {v.url}")
            typer.echo("")
    except RuntimeError as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)


@app.command()
def synthesize_cmd(
    topic: str = typer.Argument(..., help="Focus topic for cross-video synthesis."),
    videos: list[str] = typer.Option(..., "--video", "-v", help="Video IDs to synthesize (repeatable)."),
    fmt: str = typer.Option("markdown", "--format", help="Output format: markdown or html."),
    output: str | None = typer.Option(None, "--output", "-o", help="Save report to file."),
) -> None:
    """Cross-reference themes across multiple library videos."""
    svc = _get_service()
    try:
        typer.echo(f"🔗 Synthesizing {len(videos)} videos on: {topic}...")
        rpt, rendered = svc.synthesize(videos, topic, fmt=fmt)
        if output:
            Path(output).write_text(rendered, encoding="utf-8")
            typer.echo(f"✅ Synthesis saved: {output}")
        else:
            typer.echo(rendered)
    except (VideoNotFoundError, RuntimeError) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)


# --- Wiki subcommands ---


@wiki_app.command(name="list")
def wiki_list(
    page_type: str | None = typer.Option(None, "--type", "-t", help="Filter by type: video, entity, topic, concept."),
    tag: str | None = typer.Option(None, "--tag", help="Filter by tag."),
) -> None:
    """Browse all wiki pages."""
    svc = _get_service()
    pt = WikiPageType(page_type) if page_type else None
    pages = svc.wiki_list(page_type=pt, tag=tag)
    if not pages:
        typer.echo("Wiki is empty. Add videos to build the knowledge base.")
        return
    for i, page in enumerate(pages, 1):
        tags = f" [{', '.join(page.tags)}]" if page.tags else ""
        typer.echo(f"  {i}. [{page.page_type.value:<8s}] {page.title} ({page.slug}){tags}")


@wiki_app.command(name="show")
def wiki_show(
    slug: str = typer.Argument(..., help="Wiki page slug to display."),
) -> None:
    """Read a specific wiki page."""
    svc = _get_service()
    page = svc.wiki_show(slug)
    if page is None:
        typer.echo(f"❌ Wiki page not found: {slug}", err=True)
        raise typer.Exit(code=1)

    from mcptube.wiki.models import ConceptPage, EntityPage, TopicPage, VideoPage

    typer.echo(f"📄 {page.title}")
    typer.echo(f"   Type: {page.page_type.value}")
    typer.echo(f"   Slug: {page.slug}")
    if page.tags:
        typer.echo(f"   Tags: {', '.join(page.tags)}")
    if page.related_pages:
        typer.echo(f"   Related: {', '.join(page.related_pages)}")
    typer.echo(f"   Updated: {page.updated_at}")
    typer.echo("")

    if isinstance(page, VideoPage):
        typer.echo(f"Video ID: {page.video_id}")
        typer.echo(f"Channel:  {page.channel}")
        typer.echo(f"Duration: {page.duration:.0f}s")
        typer.echo(f"Tier:     {page.processing_tier}")
        typer.echo(f"\nSummary:\n{page.summary}")
        if page.key_timestamps:
            typer.echo("\nKey Timestamps:")
            for ts, desc in page.key_timestamps.items():
                typer.echo(f"  [{ts}] {desc}")
        if page.key_frames:
            typer.echo("\nKey Frames:")
            for f in page.key_frames:
                typer.echo(f"  {f.filename} ({f.timestamp:.1f}s): {f.description}")

    elif isinstance(page, EntityPage):
        typer.echo(f"Category: {page.category.value}")
        typer.echo(f"\nOverview:\n{page.overview}")
        if page.video_references:
            typer.echo("\nVideo References:")
            for ref in page.video_references:
                typer.echo(f"\n  From: {ref.title} ({ref.video_id})")
                typer.echo(f"  {ref.content}")

    elif isinstance(page, (TopicPage, ConceptPage)):
        typer.echo(f"\nSynthesis:\n{page.synthesis}")
        if page.contributions:
            typer.echo("\nPer-Video Contributions:")
            for c in page.contributions:
                typer.echo(f"\n  From: {c.title} ({c.video_id})")
                typer.echo(f"  {c.content}")


@wiki_app.command(name="search")
def wiki_search(
    query: str = typer.Argument(..., help="Search query."),
    limit: int = typer.Option(10, "--limit", "-n", help="Maximum results."),
    mode: str | None = typer.Option(
        None, "--mode", help="Search mode: keyword, semantic, or hybrid."
    ),
    page_type: str | None = typer.Option(
        None, "--type", "-t", help="Filter by type: video, entity, topic, concept."
    ),
    tag: str | None = typer.Option(None, "--tag", help="Filter by tag."),
) -> None:
    """Search wiki pages via keyword, semantic, or hybrid search."""
    svc = _get_service()
    try:
        pt = WikiPageType(page_type) if page_type else None
        results = svc.wiki_search(
            query,
            limit=limit,
            mode=mode,
            page_type=pt,
            tag=tag,
        )
    except (ValueError, EmbeddingError) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)
    if not results:
        typer.echo("No results found.")
        return
    for i, page in enumerate(results, 1):
        tags = f" [{', '.join(page.tags)}]" if page.tags else ""
        typer.echo(f"  {i}. [{page.page_type.value:<8s}] {page.title} ({page.slug}){tags}")


@app.command(name="reindex-embeddings")
def reindex_embeddings() -> None:
    """Rebuild the local embedding index for all wiki pages."""
    svc = _get_service()
    try:
        stats = svc.reindex_embeddings()
        typer.echo(
            f"✅ Reindexed {stats['pages']} pages, {stats['chunks']} chunks"
        )
    except (RuntimeError, EmbeddingError) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)


@wiki_app.command(name="toc")
def wiki_toc() -> None:
    """Display the wiki table of contents."""
    svc = _get_service()
    typer.echo(svc.wiki_toc())


@wiki_app.command(name="history")
def wiki_history(
    slug: str = typer.Argument(..., help="Wiki page slug."),
) -> None:
    """Show version history for a wiki page."""
    svc = _get_service()
    versions = svc.wiki_history(slug)
    if not versions:
        typer.echo(f"No history found for: {slug}")
        return
    typer.echo(f"📜 Version history for: {slug}")
    for i, v in enumerate(versions, 1):
        typer.echo(f"  {i}. {v.updated_at}")


@wiki_app.command(name="translate")
def wiki_translate(
    slug: str | None = typer.Option(None, "--page", "-p", help="Translate a single page by slug."),
    limit: int | None = typer.Option(None, "--limit", "-n", min=1, help="Maximum pages."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Only show what is pending."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation."),
) -> None:
    """Translate existing wiki pages into MCPTUBE_LANGUAGE."""
    svc = _get_service()
    try:
        plan = svc.plan_wiki_translation(slug=slug, limit=limit)
        if not plan.pages:
            typer.echo(f"✅ Nothing to translate: the wiki is already in {settings.language}.")
            return
        typer.echo(
            f"🌐 {len(plan.pages)} pages to translate into {settings.language}: "
            f"about {plan.characters:,} characters in {plan.requests} LLM requests."
        )
        typer.echo(
            "⚠️  This uses your LLM provider and may cost money. Rough estimate: "
            f"{plan.tokens[0]:,} to {plan.tokens[1]:,} tokens and {plan.minutes[0]} to "
            f"{plan.minutes[1]} minutes, depending on the model."
        )
        if dry_run:
            return
        if not yes:
            typer.confirm("Continue?", abort=True)

        done = 0

        def show_progress(page) -> None:
            nonlocal done
            done += 1
            typer.echo(f"  [{done}/{len(plan.pages)}] {page.title} ({page.slug})")

        result = svc.translate_wiki(plan, on_page=show_progress)
    except (LLMError, RuntimeError, ValueError) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"✅ Translated {len(result.translated)} pages")
    if result.failed:
        typer.echo(
            f"⚠️  {len(result.failed)} pages not translated; run the command again to retry: "
            + ", ".join(result.failed),
            err=True,
        )
        raise typer.Exit(code=1)


@wiki_app.command(name="export")
def wiki_export(
    fmt: str = typer.Option("markdown", "--format", help="Export format: markdown, html, or pdf."),
    output: str = typer.Option("wiki_export", "--output", "-o", help="Output file or directory."),
    slug: str | None = typer.Option(None, "--page", "-p", help="Export a single page by slug."),
) -> None:
    """Export wiki pages."""
    svc = _get_service()

    if slug:
        page = svc.wiki_show(slug)
        if page is None:
            typer.echo(f"❌ Wiki page not found: {slug}", err=True)
            raise typer.Exit(code=1)
        pages = [page]
    else:
        pages = svc.wiki_list()

    if not pages:
        typer.echo("Wiki is empty — nothing to export.")
        return

    if fmt == "markdown":
        _export_markdown(pages, output)
    elif fmt == "html":
        _export_html(pages, output)
    else:
        typer.echo(f"❌ Unsupported format: {fmt}. Use markdown or html.", err=True)
        raise typer.Exit(code=1)


def _export_markdown(pages, output_dir: str) -> None:
    """Export wiki pages as markdown files."""
    from mcptube.wiki.models import ConceptPage, EntityPage, TopicPage, VideoPage

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    for page in pages:
        lines = [f"# {page.title}", ""]
        lines.append(f"**Type:** {page.page_type.value}")
        if page.tags:
            lines.append(f"**Tags:** {', '.join(page.tags)}")
        if page.related_pages:
            lines.append(f"**Related:** {', '.join(page.related_pages)}")
        lines.append("")

        if isinstance(page, VideoPage):
            lines.append(f"**Video:** {page.video_id} by {page.channel}")
            lines.append(f"**Duration:** {page.duration:.0f}s")
            lines.append(f"\n## Summary\n{page.summary}")
            if page.key_timestamps:
                lines.append("\n## Key Timestamps")
                for ts, desc in page.key_timestamps.items():
                    lines.append(f"- [{ts}] {desc}")

        elif isinstance(page, EntityPage):
            lines.append(f"**Category:** {page.category.value}")
            lines.append(f"\n## Overview\n{page.overview}")
            if page.video_references:
                lines.append("\n## Video References")
                for ref in page.video_references:
                    lines.append(f"\n### From: {ref.title} ({ref.video_id})")
                    lines.append(ref.content)

        elif isinstance(page, (TopicPage, ConceptPage)):
            lines.append(f"\n## Synthesis\n{page.synthesis}")
            if page.contributions:
                lines.append("\n## Per-Video Contributions")
                for c in page.contributions:
                    lines.append(f"\n### From: {c.title} ({c.video_id})")
                    lines.append(c.content)

        filepath = out / f"{page.slug}.md"
        filepath.write_text("\n".join(lines), encoding="utf-8")

    typer.echo(f"✅ Exported {len(pages)} pages to: {out}/")


def _export_html(pages, output_file: str) -> None:
    """Export wiki pages as a single HTML file."""
    from mcptube.wiki.models import ConceptPage, EntityPage, TopicPage, VideoPage

    sections = []
    for page in pages:
        content = f"<h2>{page.title} <small>({page.page_type.value})</small></h2>"
        if page.tags:
            content += f"<p><strong>Tags:</strong> {', '.join(page.tags)}</p>"

        if isinstance(page, VideoPage):
            content += f"<p><strong>Video:</strong> {page.video_id} by {page.channel}</p>"
            content += f"<p>{page.summary}</p>"

        elif isinstance(page, EntityPage):
            content += f"<p><strong>Category:</strong> {page.category.value}</p>"
            content += f"<p>{page.overview}</p>"

        elif isinstance(page, (TopicPage, ConceptPage)):
            content += f"<p>{page.synthesis}</p>"
            for c in page.contributions:
                content += f"<h3>From: {c.title}</h3><p>{c.content}</p>"

        sections.append(f"<section>{content}</section>")

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>mcptube Wiki Export</title>
<style>
    body {{ font-family: system-ui, sans-serif; max-width: 900px; margin: 2rem auto; padding: 0 1rem; line-height: 1.6; }}
    h1 {{ border-bottom: 2px solid #333; padding-bottom: 0.5rem; }}
    h2 {{ color: #2c5282; margin-top: 2rem; }}
    small {{ color: #888; font-weight: normal; }}
    section {{ border-bottom: 1px solid #eee; padding-bottom: 1rem; }}
</style>
</head>
<body>
<h1>mcptube Wiki</h1>
{"".join(sections)}
</body>
</html>"""

    out = Path(output_file)
    if not out.suffix:
        out = out.with_suffix(".html")
    out.write_text(html, encoding="utf-8")
    typer.echo(f"✅ Exported {len(pages)} pages to: {out}")


# --- Server ---


@app.command()
def serve(
    stdio: bool = typer.Option(False, "--stdio", help="Use stdio transport instead of HTTP."),
    host: str = typer.Option(settings.host, "--host", help="Host to bind to."),
    port: int = typer.Option(settings.port, "--port", help="Port to bind to."),
    reload: bool = typer.Option(False, "--reload", help="Enable hot-reload for development."),
) -> None:
    """Start the mcptube MCP server."""
    from mcptube.auth import validate_auth_config
    from mcptube.mcp_auth import configure_server_auth
    from mcptube.server import mcp

    try:
        validate_auth_config(settings)
        configure_server_auth(mcp, settings)
    except (RuntimeError, ValueError) as e:
        typer.echo(f"❌ {e}", err=True)
        raise typer.Exit(code=1)

    # Background work (adding videos, translating) is only visible through the log.
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("mcptube").setLevel(logging.INFO)

    if stdio:
        typer.echo("Starting mcptube MCP server (stdio)...", err=True)
        mcp.run(transport="stdio")
    else:
        typer.echo(f"Starting mcptube MCP server on http://{host}:{port}/mcp")
        mcp.run(transport="streamable-http", host=host, port=port)
