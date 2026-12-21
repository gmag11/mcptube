"""Rank fusion helpers for hybrid retrieval."""

from collections.abc import Sequence

from mcptube.wiki.models import WikiPageBase

RRF_K = 60
HYBRID_CANDIDATE_POOL = 4


def reciprocal_rank_fusion(
    keyword_pages: Sequence[WikiPageBase],
    semantic_pages: Sequence[WikiPageBase],
    *,
    limit: int = 10,
    k: int = RRF_K,
) -> list[WikiPageBase]:
    """Fuse two ranked page lists using Reciprocal Rank Fusion.

    Pages are deduplicated by slug and sorted by descending fused score,
    breaking ties deterministically by slug.
    """
    scores: dict[str, float] = {}
    pages_by_slug: dict[str, WikiPageBase] = {}

    for ranked_pages in (keyword_pages, semantic_pages):
        seen: set[str] = set()
        rank = 0
        for page in ranked_pages:
            if page.slug in seen:
                continue
            seen.add(page.slug)
            rank += 1
            scores[page.slug] = scores.get(page.slug, 0.0) + 1.0 / (k + rank)
            pages_by_slug.setdefault(page.slug, page)

    ordered = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    return [pages_by_slug[slug] for slug, _ in ordered[:limit]]