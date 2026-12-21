"""Chunk wiki pages into bounded searchable pieces with provenance metadata."""

import re

from mcptube.embeddings.models import PageChunk
from mcptube.wiki.models import (
    ConceptPage,
    EntityPage,
    TopicPage,
    VideoPage,
    WikiPageBase,
)

MAX_CHUNK_CHARS = 2000
CHUNK_OVERLAP_CHARS = 200
MAX_TRANSCRIPT_LINE_RE = re.compile(r"^\[(\d+):(\d{2})(?::(\d{2}))?\]\s*(.*)$")


def parse_timestamp(value: str) -> float | None:
    """Parse a transcript timestamp such as ``[MM:SS]`` or ``HH:MM:SS``."""
    cleaned = value.strip().strip("[]")
    if not cleaned:
        return None
    parts = cleaned.split(":")
    if not 1 <= len(parts) <= 3:
        return None
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    seconds = 0
    for number in numbers:
        seconds = seconds * 60 + number
    return float(seconds)


def _split_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Split long text into overlapping, bounded chunks."""
    normalized = " ".join(text.split())
    if not normalized:
        return []
    if len(normalized) <= max_chars:
        return [normalized]

    chunks: list[str] = []
    start = 0
    while start < len(normalized):
        end = min(start + max_chars, len(normalized))
        if end < len(normalized):
            boundary = normalized.rfind(" ", start + max_chars // 2, end)
            if boundary > start:
                end = boundary
        piece = normalized[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(normalized):
            break
        start = max(end - CHUNK_OVERLAP_CHARS, start + 1)
    return chunks


def _timestamp_range(timestamps: list[str]) -> tuple[float | None, float | None]:
    parsed = [ts for ts in (parse_timestamp(value) for value in timestamps) if ts is not None]
    if not parsed:
        return None, None
    return min(parsed), max(parsed)


def _chunk_transcript(
    transcript: str,
    *,
    slug: str,
    page_type: str,
    title: str,
    tags: list[str],
    video_id: str | None,
    start_index: int,
) -> list[PageChunk]:
    """Chunk timestamped transcript lines into bounded pieces."""
    lines = [line.strip() for line in transcript.splitlines() if line.strip()]
    if not lines:
        return []

    entries: list[tuple[float | None, str]] = []
    for line in lines:
        match = MAX_TRANSCRIPT_LINE_RE.match(line)
        if match:
            hours, minutes, seconds = match.group(1), match.group(2), match.group(3)
            if seconds is not None:
                timestamp_str = f"{hours}:{minutes}:{seconds}"
            else:
                timestamp_str = f"{hours}:{minutes}"
            entries.append((parse_timestamp(timestamp_str), line))
        else:
            entries.append((None, line))

    groups: list[list[tuple[float | None, str]]] = []
    current: list[tuple[float | None, str]] = []
    current_len = 0
    for entry in entries:
        line_len = len(entry[1])
        if current and current_len + line_len + 1 > MAX_CHUNK_CHARS:
            groups.append(current)
            current = []
            current_len = 0
        current.append(entry)
        current_len += line_len + 1
    if current:
        groups.append(current)

    chunks: list[PageChunk] = []
    chunk_index = start_index
    for group in groups:
        timestamps = [ts for ts, _ in group if ts is not None]
        start = timestamps[0] if timestamps else None
        end = timestamps[-1] if timestamps else None
        text = "\n".join(line for _, line in group)
        for piece in _split_text(text):
            chunks.append(PageChunk(
                chunk_id=f"{slug}:{chunk_index}",
                slug=slug,
                page_type=page_type,
                title=title,
                text=piece,
                chunk_index=chunk_index,
                video_id=video_id,
                start=start,
                end=end,
                tags=list(tags),
            ))
            chunk_index += 1
    return chunks


def _append_text_chunks(
    chunks: list[PageChunk],
    text: str,
    *,
    slug: str,
    page_type: str,
    title: str,
    tags: list[str],
    video_id: str | None = None,
    start: float | None = None,
    end: float | None = None,
) -> None:
    for piece in _split_text(text):
        index = len(chunks)
        chunks.append(PageChunk(
            chunk_id=f"{slug}:{index}",
            slug=slug,
            page_type=page_type,
            title=title,
            text=piece,
            chunk_index=index,
            video_id=video_id,
            start=start,
            end=end,
            tags=list(tags),
        ))


def chunk_page(page: WikiPageBase) -> list[PageChunk]:
    """Chunk a wiki page for embedding while preserving provenance metadata."""
    slug = page.slug
    page_type = page.page_type.value
    title = page.title
    tags = list(page.tags)
    chunks: list[PageChunk] = []

    if isinstance(page, VideoPage):
        overview_parts = [page.summary] if page.summary else []
        for timestamp, description in page.key_timestamps.items():
            overview_parts.append(f"[{timestamp}] {description}")
        _append_text_chunks(
            chunks,
            "\n".join(overview_parts),
            slug=slug,
            page_type=page_type,
            title=title,
            tags=tags,
            video_id=page.video_id,
        )
        transcript_chunks = _chunk_transcript(
            page.transcript,
            slug=slug,
            page_type=page_type,
            title=title,
            tags=tags,
            video_id=page.video_id,
            start_index=len(chunks),
        )
        chunks.extend(transcript_chunks)
    elif isinstance(page, EntityPage):
        _append_text_chunks(
            chunks,
            page.overview,
            slug=slug,
            page_type=page_type,
            title=title,
            tags=tags,
        )
        for reference in page.video_references:
            start, end = _timestamp_range(reference.timestamps)
            _append_text_chunks(
                chunks,
                reference.content,
                slug=slug,
                page_type=page_type,
                title=title,
                tags=tags,
                video_id=reference.video_id,
                start=start,
                end=end,
            )
    elif isinstance(page, (TopicPage, ConceptPage)):
        _append_text_chunks(
            chunks,
            page.synthesis,
            slug=slug,
            page_type=page_type,
            title=title,
            tags=tags,
        )
        for contribution in page.contributions:
            start, end = _timestamp_range(contribution.timestamps)
            _append_text_chunks(
                chunks,
                contribution.content,
                slug=slug,
                page_type=page_type,
                title=title,
                tags=tags,
                video_id=contribution.video_id,
                start=start,
                end=end,
            )
    else:
        _append_text_chunks(
            chunks,
            title,
            slug=slug,
            page_type=page_type,
            title=title,
            tags=tags,
        )

    if not chunks:
        _append_text_chunks(
            chunks,
            title,
            slug=slug,
            page_type=page_type,
            title=title,
            tags=tags,
        )
    return chunks