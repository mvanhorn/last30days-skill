"""Reusable local scoring signals for v3 pipeline stages."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping

from datetime import datetime, timezone

from . import cjk, dates, reddit_refs, relevance, rust_accel, schema

SOURCE_QUALITY = {
    "xiaohongshu": 0.7,
    "hackernews": 0.8,
    "devto": 0.78,
    "v2ex": 0.72,
    "juejin": 0.75,
    "youtube": 0.85,
    "podcasts": 0.88,
    "digg": 0.85,
    "arxiv": 0.9,
    # Official statistics and central-bank releases, cited to the publisher.
    "fxmacrodata": 0.9,
    "techmeme": 0.85,
    "trendshift": 0.7,
    "news_rss": 0.55,
    "trustpilot": 0.78,
    "amazon": 0.8,
    "meta_ads": 0.72,
    "reddit": 0.6,
    "x": 0.68,
    "bluesky": 0.66,
    "truthsocial": 0.6,
    "polymarket": 0.5,
    "instagram": 0.58,
    "tiktok": 0.58,
    "jobs": 0.72,
    "corpus": 0.75,
    # New Chinese platforms:
    "bilibili": 0.7,
    "douyin": 0.58,
    "weibo": 0.55,
    "zhihu": 0.68,
}


def source_quality(source: str) -> float:
    return SOURCE_QUALITY.get(source, 0.6)


_YOUTUBE_HIGH_VIEW_THRESHOLD = 100_000
_YOUTUBE_HIGH_VIEW_RELEVANCE_FLOOR = 0.3
_PRE_GATED_RELEVANCE_FLOOR = 0.8
_SNAPSHOT_MIDPOINT_FRESHNESS = 50


def local_relevance(
    item: schema.SourceItem,
    ranking_query: "str | relevance.PreparedQuery",
) -> float:
    text = "\n".join(
        part
        for part in [item.title, item.body, item.snippet]
        if part
    )
    hashtags = item.metadata.get("hashtags") if isinstance(item.metadata, dict) else None
    score = relevance.token_overlap_relevance(ranking_query, text, hashtags=hashtags)

    if item.source == "youtube" and (item.engagement.get("views") or 0) > _YOUTUBE_HIGH_VIEW_THRESHOLD:
        score = max(score, _YOUTUBE_HIGH_VIEW_RELEVANCE_FLOOR)

    labels = item.metadata.get("labels", []) if isinstance(item.metadata, dict) else []
    if "project-mode" in labels:
        score = max(score, _PRE_GATED_RELEVANCE_FLOOR)

    if isinstance(item.metadata, dict) and item.metadata.get("grounding_exempt"):
        score = max(score, _PRE_GATED_RELEVANCE_FLOOR)

    return score


def freshness(
    item: schema.SourceItem,
    freshness_mode: str = "balanced_recent",
    *,
    reference_date: str | None = None,
    max_days: int = 30,
) -> int:
    if isinstance(item.metadata, dict) and item.metadata.get("date_is_snapshot"):
        return _SNAPSHOT_MIDPOINT_FRESHNESS
    score = dates.recency_score(
        item.published_at,
        max_days=max_days,
        reference_date=reference_date,
    )
    if freshness_mode == "strict_recent":
        return int(score)
    if freshness_mode == "evergreen_ok":
        return int((score * 0.6) + 40)
    return int((score * 0.8) + 10)


def log1p_safe(value: float | int | None) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(numeric) or numeric <= 0:
        return 0.0
    return math.log1p(numeric)


def _top_comment_score(item: schema.SourceItem) -> float:
    if not isinstance(item.metadata, dict):
        return 0.0
    comments = item.metadata.get("top_comments")
    if not isinstance(comments, (list, tuple)) or not comments or not isinstance(comments[0], dict):
        return 0.0
    return log1p_safe(comments[0].get("score"))


_VOTE_LOG_REFERENCE: dict[str, float] = {
    "reddit":     7.6,
    "hackernews": 6.2,
    "devto":      3.0,   # ~log1p(20) direct replies; the API has no comment likes
    "youtube":    10.3,
    "podcasts":   10.3,
    "tiktok":     10.3,
    "instagram":  9.2,
    "x":          9.2,
    "bluesky":    9.2,
}
_VOTE_LOG_REFERENCE_DEFAULT = 7.6


def normalized_comment_vote(source: str, score: "float | int | None") -> float:
    """Normalize a single comment's vote count to [0,1] within its platform.

    Same per-platform reference as ``top_comment_vote_signal`` so a 22k-like
    TikTok comment and a 600-upvote Reddit comment rank on a comparable scale.
    Used to rank the cross-candidate Top Community Comments block.
    """
    base = log1p_safe(score)
    if base <= 0.0:
        return 0.0
    ref = _VOTE_LOG_REFERENCE.get(source, _VOTE_LOG_REFERENCE_DEFAULT)
    return max(0.0, min(1.0, base / ref))


def top_comment_vote_signal(candidate: schema.Candidate) -> float:
    """Strength of a candidate's most-upvoted top comment, as [0,1].

    Normalized *within the candidate's platform* (see ``_VOTE_LOG_REFERENCE``)
    so a 22k-like TikTok comment and a 600-upvote Reddit comment land on a
    comparable scale rather than letting raw counts dominate. Returns 0.0 when
    no top comment carries votes. Used by the fun judge to amplify (never
    drive) crowd-certified comments.
    """
    best_log = 0.0
    for item in candidate.source_items:
        if not isinstance(item.metadata, dict):
            continue
        comments = item.metadata.get("top_comments")
        if not isinstance(comments, (list, tuple)):
            continue
        for comment in comments[:3]:
            if isinstance(comment, dict):
                best_log = max(best_log, log1p_safe(comment.get("score")))
    if best_log <= 0.0:
        return 0.0
    ref = _VOTE_LOG_REFERENCE.get(candidate.source, _VOTE_LOG_REFERENCE_DEFAULT)
    return max(0.0, min(1.0, best_log / ref))


ENGAGEMENT_WEIGHTS: dict[str, list[tuple[str, float]]] = {
    "x":                [("likes", 0.55), ("reposts", 0.25), ("replies", 0.15), ("quotes", 0.05)],
    "threads":          [("likes", 0.55), ("reposts", 0.25), ("replies", 0.15), ("quotes", 0.05)],
    "instagram":        [("views", 0.50), ("likes", 0.30), ("comments", 0.20)],
    "hackernews":       [("points", 0.55), ("comments", 0.45)],
    "devto":            [("reactions", 0.60), ("comments", 0.40)],
    "v2ex":             [("replies", 1.0)],
    "juejin":           [("likes", 0.40), ("comments", 0.25), ("saves", 0.15), ("views", 0.20)],
    "github":           [("reactions", 0.60), ("comments", 0.40)],
    "bluesky":          [("likes", 0.40), ("reposts", 0.30), ("replies", 0.20), ("quotes", 0.10)],
    "truthsocial":      [("likes", 0.45), ("reposts", 0.30), ("replies", 0.25)],
    "pinterest":        [("saves", 0.70), ("comments", 0.30)],
    "linkedin":         [("likes", 0.55), ("comments", 0.30), ("reposts", 0.15)],
    "linkedin_profile": [("likes", 0.55), ("comments", 0.30), ("shares", 0.15)],
    "xiaohongshu":      [("likes", 0.50), ("favorites", 0.30), ("comments", 0.20)],
    "polymarket":       [("volume", 0.60), ("liquidity", 0.40)],
    "digg":             [("digg_score", 0.50), ("postCount", 0.30), ("uniqueAuthors", 0.20)],
    "trustpilot":       [("reviews", 1.0)],
    "amazon":           [("ratings", 1.0)],
    "meta_ads":         [("variants", 1.0)],
    # Bilibili: likes, comments, views, favorites
    "bilibili":         [("likes", 0.40), ("comments", 0.30), ("views", 0.20), ("favorites", 0.10)],
    # Douyin/TikTok: likes, comments, views
    "douyin":           [("likes", 0.45), ("comments", 0.25), ("views", 0.30)],
    # Weibo: likes, comments, views
    "weibo":            [("likes", 0.40), ("comments", 0.30), ("views", 0.30)],
    # Zhihu: likes, comments, views, favorites
    "zhihu":            [("likes", 0.40), ("comments", 0.30), ("views", 0.20), ("favorites", 0.10)],
}


def _weighted_engagement(item: schema.SourceItem, weights: list[tuple[str, float]]) -> float | None:
    values = [(log1p_safe(item.engagement.get(field)), weight) for field, weight in weights]
    if not any(v for v, _ in values):
        return None
    return sum(v * w for v, w in values)


_DIGG_COUNT_WEIGHTS: list[tuple[str, float]] = [("postCount", 0.60), ("uniqueAuthors", 0.40)]

_GITHUB_VELOCITY_WEIGHTS: list[tuple[str, float]] = [("merged_prs", 0.70), ("total_prs", 0.30)]


def _digg_engagement(item: schema.SourceItem) -> float | None:
    if log1p_safe(item.engagement.get("digg_score")) > 0:
        return _weighted_engagement(item, ENGAGEMENT_WEIGHTS["digg"])
    return _weighted_engagement(item, _DIGG_COUNT_WEIGHTS)


def _github_engagement(item: schema.SourceItem) -> float | None:
    labels = item.metadata.get("labels", []) if isinstance(item.metadata, dict) else []
    eng = item.engagement or {}
    if "velocity" in labels or "merged_prs" in eng or "total_prs" in eng:
        return _weighted_engagement(item, _GITHUB_VELOCITY_WEIGHTS)
    return _weighted_engagement(item, ENGAGEMENT_WEIGHTS["github"])


def _reddit_engagement(item: schema.SourceItem) -> float | None:
    score = log1p_safe(item.engagement.get("score"))
    comments = log1p_safe(item.engagement.get("num_comments"))
    ratio = float(item.engagement.get("upvote_ratio") or 0.0)
    top_comment = _top_comment_score(item)
    if not any([score, comments, ratio, top_comment]):
        return None
    return (0.50 * score) + (0.35 * comments) + (0.05 * (ratio * 10.0)) + (0.10 * top_comment)


def _youtube_engagement(item: schema.SourceItem) -> float | None:
    views = log1p_safe(item.engagement.get("views"))
    likes = log1p_safe(item.engagement.get("likes"))
    comments = log1p_safe(item.engagement.get("comments"))
    top_comment = _top_comment_score(item)
    if not any([views, likes, comments, top_comment]):
        return None
    return (0.45 * views) + (0.32 * likes) + (0.13 * comments) + (0.10 * top_comment)


def _tiktok_engagement(item: schema.SourceItem) -> float | None:
    views = log1p_safe(item.engagement.get("views"))
    likes = log1p_safe(item.engagement.get("likes"))
    comments = log1p_safe(item.engagement.get("comments"))
    top_comment = _top_comment_score(item)
    if not any([views, likes, comments, top_comment]):
        return None
    return (0.45 * views) + (0.27 * likes) + (0.18 * comments) + (0.10 * top_comment)


def _instagram_engagement(item: schema.SourceItem) -> float | None:
    views = log1p_safe(item.engagement.get("views"))
    likes = log1p_safe(item.engagement.get("likes"))
    comments = log1p_safe(item.engagement.get("comments"))
    top_comment = _top_comment_score(item)
    if not any([views, likes, comments, top_comment]):
        return None
    return (0.45 * views) + (0.27 * likes) + (0.18 * comments) + (0.10 * top_comment)


def _generic_engagement(item: schema.SourceItem) -> float | None:
    if not item.engagement:
        return None
    pos = [logged for v in item.engagement.values() if (logged := log1p_safe(v)) > 0]
    if not pos:
        return None
    peak = max(pos)
    return peak + 0.1 * (sum(pos) - peak)


def engagement_raw(item: schema.SourceItem) -> float | None:
    if item.source == "reddit":
        return _reddit_engagement(item)
    if item.source in ("youtube", "podcasts"):
        return _youtube_engagement(item)
    if item.source == "tiktok":
        return _tiktok_engagement(item)
    if item.source == "instagram":
        return _instagram_engagement(item)
    if item.source == "trendshift":
        return None  # Rank is a discovery signal, not engagement.
    if item.source == "digg":
        return _digg_engagement(item)
    if item.source == "github":
        return _github_engagement(item)
    weights = ENGAGEMENT_WEIGHTS.get(item.source)
    if weights:
        return _weighted_engagement(item, weights)
    return _generic_engagement(item)


_ENGAGEMENT_LOG_REFERENCE: dict[str, float] = {
    **_VOTE_LOG_REFERENCE,
    "truthsocial": 9.2,
    "threads":     9.2,
    "xiaohongshu": 9.2,
    "v2ex":        5.0,
    "juejin":      3.3,
    "pinterest":   9.2,
    "linkedin":    7.6,
    "linkedin_profile": 7.6,
    "github":      9.2,
    "polymarket": 15.2,
    "digg":        4.5,
    "trustpilot": 11.5,
    "amazon":     11.5,
    "bilibili":   12.0,
    "douyin":     13.0,
    "weibo":      13.0,
    "zhihu":      12.0,
}

_NO_ENGAGEMENT_SCORE_SOURCES = frozenset({
    "jobs", "meta_ads", "grounding", "perplexity", "stocktwits", "telegram",
    "arxiv", "techmeme", "news_rss", "dripstack", "trendshift", "fxmacrodata", "corpus",
})


_VIEW_ENGAGEMENT_SOURCES = frozenset({"youtube", "podcasts", "tiktok", "instagram"})
_VIEW_ENGAGEMENT_LOG_FLOOR = 2.1
_VIEW_ENGAGEMENT_LOG_REFERENCE = 11.5


def is_repo_snapshot(item: schema.SourceItem) -> bool:
    """True for a GitHub repo card (project mode, person-mode repo items).

    Their engagement is lifetime stars and the open-issue count, a snapshot
    of the repo's whole history rather than an audience response inside the
    window. Issues and PRs carry reactions/comments, never stars.
    """
    repo_page = schema.github_repository_page(item)
    if repo_page is not None:
        return repo_page
    return "stars" in (item.engagement or {})


def engagement_score(item: schema.SourceItem) -> int | None:
    """Engagement on an absolute 0-100 scale, comparable across streams.

    ``engagement_raw`` is a weighted mean of log1p counts, so dividing it by
    the source's log reference (``_ENGAGEMENT_LOG_REFERENCE``, in that
    source's own units) places a 250-upvote Reddit thread near 50 and a 3-like
    X post near 8 no matter what else shares their stream. The per-stream
    min-max rescale this replaces mapped every stream's best item to 100 and
    a lone item to 50, so the score said nothing about actual engagement.
    View-weighted sources (YouTube, TikTok, Instagram) use the view scale
    (``_VIEW_ENGAGEMENT_LOG_FLOOR`` to ``_VIEW_ENGAGEMENT_LOG_REFERENCE``)
    instead of their vote reference. Sources without a comparable audience
    signal, and GitHub repo snapshots (lifetime stars), return None.
    """
    if item.source in _NO_ENGAGEMENT_SCORE_SOURCES or is_repo_snapshot(item):
        return None
    ref = _ENGAGEMENT_LOG_REFERENCE.get(item.source)
    if ref is None:
        return None
    raw = engagement_raw(item)
    if raw is None:
        return None
    if item.source in _VIEW_ENGAGEMENT_SOURCES:
        floor = _VIEW_ENGAGEMENT_LOG_FLOOR
        fraction = (raw - floor) / (_VIEW_ENGAGEMENT_LOG_REFERENCE - floor)
    else:
        fraction = raw / ref
    return int(round(100.0 * max(0.0, min(1.0, fraction))))


def normalize(values: list[float | None]) -> list[int | None]:
    valid = [value for value in values if value is not None]
    if not valid:
        return [None for _ in values]
    low = min(valid)
    high = max(valid)
    if math.isclose(low, high):
        return [50 if value is not None else None for value in values]
    return [
        None
        if value is None
        else int(((value - low) / (high - low)) * 100)
        for value in values
    ]


def _finite_number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return numeric if math.isfinite(numeric) else None


def _item_to_rust_signal(item: schema.SourceItem) -> dict[str, object]:
    meta = item.metadata if isinstance(item.metadata, dict) else {}
    eng = item.engagement if isinstance(item.engagement, dict) else {}
    clean_eng: dict[str, float] = {}
    for k, v in eng.items():
        num = _finite_number(v)
        if num is not None:
            clean_eng[str(k)] = num
    top_comment_score: float | None = None
    comments = meta.get("top_comments")
    if isinstance(comments, (list, tuple)) and comments and isinstance(comments[0], dict):
        top_comment_score = _finite_number(comments[0].get("score"))
    raw_hashtags = meta.get("hashtags")
    hashtags = [str(h) for h in raw_hashtags] if isinstance(raw_hashtags, (list, tuple)) else []
    raw_labels = meta.get("labels")
    labels = [str(lbl) for lbl in raw_labels] if isinstance(raw_labels, (list, tuple)) else []
    return {
        "source": item.source,
        "title": item.title or "",
        "body": item.body or "",
        "snippet": item.snippet or "",
        "published_at": dates.iso_day(item.published_at),
        "date_kind": "snapshot" if meta.get("date_is_snapshot") else "event",
        "hashtags": hashtags,
        "labels": labels,
        "grounding": "exempt" if meta.get("grounding_exempt") else "standard",
        "github_kind": "pull_request" if meta.get("is_pr") else "standard",
        "engagement": clean_eng,
        "has_stars_key": "stars" in eng,
        "is_repo_snapshot": is_repo_snapshot(item),
        "top_comment_score": top_comment_score,
    }


def annotate_stream(
    items: list[schema.SourceItem],
    ranking_query: "str | relevance.PreparedQuery",
    freshness_mode: str,
    reference_date: str | None = None,
    max_days: int = 30,
) -> list[schema.SourceItem]:
    """Attach local scoring metadata and return items sorted by local_rank_score."""
    mode = rust_accel.engine_mode()
    if (mode == "rust" and items) or (mode == "auto" and len(items) >= 256):
        raw_query = ranking_query.raw if isinstance(ranking_query, relevance.PreparedQuery) else ranking_query
        jieba_active = cjk._jieba is not None
        has_jieba_cjk = jieba_active and (
            cjk.has_cjk(raw_query)
            or any(
                cjk.has_cjk(part)
                for it in items
                for part in (
                    it.title or "",
                    it.body or "",
                    it.snippet or "",
                    *(str(tag) for tag in ((it.metadata or {}).get("hashtags") or [])),
                )
            )
        )
        if not has_jieba_cjk:
            ref_date = reference_date or datetime.now(timezone.utc).date().isoformat()
            rust_mode = (
                freshness_mode
                if freshness_mode in {"strict_recent", "evergreen_ok", "balanced_recent"}
                else "balanced_recent"
            )
            payload_items = [_item_to_rust_signal(item) for item in items]
            annotated = rust_accel.annotate_stream(
                payload_items, raw_query, rust_mode, ref_date, int(max_days)
            )
            if annotated is not None:
                ordered: list[schema.SourceItem] = []
                for entry in annotated:
                    item = items[entry["index"]]
                    item.local_relevance = float(entry["local_relevance"])
                    item.freshness = int(entry["freshness"])
                    eng_val = entry["engagement_score"]
                    item.engagement_score = int(eng_val) if eng_val is not None else None
                    item.source_quality = float(entry["source_quality"])
                    item.local_rank_score = float(entry["local_rank_score"])
                    ordered.append(item)
                return ordered

    prepared_query = ranking_query if isinstance(ranking_query, relevance.PreparedQuery) else relevance.PreparedQuery(ranking_query)
    for item in items:
        eng_score = engagement_score(item)
        item.local_relevance = local_relevance(item, prepared_query)
        item.freshness = freshness(
            item,
            freshness_mode,
            reference_date=reference_date,
            max_days=max_days,
        )
        item.engagement_score = eng_score
        item.source_quality = source_quality(item.source)
        item.local_rank_score = (
            0.65 * item.local_relevance
            + 0.25 * (item.freshness / 100.0)
            + 0.10 * ((eng_score or 0) / 100.0)
        )
    return sorted(items, key=lambda item: item.local_rank_score or 0, reverse=True)


_SOCIAL_SOURCES = {"reddit", "x", "tiktok", "instagram", "bluesky", "truthsocial"}

_VIDEO_ENGAGEMENT_FLOOR_SOURCES = {"tiktok", "instagram"}
_VIDEO_ENGAGEMENT_FLOOR_VIEWS = 1000


def _reported_views(item: schema.SourceItem) -> float | None:
    """Return finite numeric view count when reported, or None when absent/unreported."""
    if not item.engagement or "views" not in item.engagement:
        return None
    raw = item.engagement.get("views")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        numeric = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return numeric if math.isfinite(numeric) else None


def _passes_engagement_floor(item: schema.SourceItem) -> bool:
    """Check whether a TikTok/Instagram item meets the minimum view floor.

    Items from sources not in _VIDEO_ENGAGEMENT_FLOOR_SOURCES always pass.
    Items with no reported view count (``views`` missing or ``None``) also pass
    so reels/videos whose upstream omitted play counts are not silently dropped;
    reported numeric counts (including measured ``0``) must clear the floor.
    Empty-batch protection is handled by ``prune_low_relevance``'s cascaded
    ``filtered or rel_filtered or items`` fallback rather than a per-source bypass.
    """
    if item.source not in _VIDEO_ENGAGEMENT_FLOOR_SOURCES:
        return True
    views = _reported_views(item)
    if views is None:
        return True
    return views >= _VIDEO_ENGAGEMENT_FLOOR_VIEWS


def prune_low_relevance(
    items: list[schema.SourceItem],
    minimum: float = 0.15,
    first_party_handles: Iterable[str] | None = None,
    first_party_by_source: Mapping[str, Iterable[str]] | None = None,
    passing_only: bool = False,
) -> list[schema.SourceItem]:
    """Drop weak lexical matches when stronger evidence exists.

    ``passing_only`` returns just the items that pass, with no keep-all rescue
    when none does: the count a caller needs to ask "how much of this batch is
    on topic".

    Social-source items with genuinely zero engagement get a stricter
    threshold because zero engagement on a social platform is a strong noise
    signal.

    TikTok and Instagram items with fewer than 1000 views are pruned
    (falling back to relevance-passing items when none meets the view floor,
    or all items when none passes relevance, if ``passing_only`` is False).

    ``first_party_handles`` names accounts this run is explicitly searching
    (the subject of the topic). Their own posts are exempt from the floor: a
    post almost never contains its own author's name, so lexical relevance
    scores it at or near zero no matter how on-topic it is. Without the
    exemption a mixed batch loses them silently, because the ``filtered or
    items`` rescue below only fires when *every* item fails.

    ``first_party_by_source`` scopes exemptions to one platform each (e.g.
    ``--ig-creators`` names Instagram accounts). A creator flag must not
    exempt a same-name account on a *different* platform: username reuse
    across platforms is common, and an unrelated account would otherwise
    bypass the relevance and engagement floors.

    A Polymarket item carrying ``matched_market`` passed the entity matcher
    at parse and is exempt the same way; ``polymarket.filter_items_against_topic``
    is its topic bar.
    """
    first_party = {
        h.strip().lstrip("@").lower()
        for h in (first_party_handles or ())
        if h and h.strip()
    }
    scoped_first_party = {
        source: {
            h.strip().lstrip("@").lower()
            for h in handles
            if h and h.strip()
        }
        for source, handles in (first_party_by_source or {}).items()
    }

    def _is_first_party(item: schema.SourceItem) -> bool:
        if not item.author:
            return False
        author = item.author.strip().lstrip("@").lower()
        if author in first_party:
            return True
        return author in scoped_first_party.get(item.source, frozenset())

    def passes_relevance(item: schema.SourceItem) -> bool:
        if item.source == "youtube" and item.snippet:
            return True
        if _is_first_party(item):
            return True
        if item.source == "polymarket" and item.metadata.get("matched_market"):
            return True
        rel = item.local_relevance if item.local_relevance is not None else 0.0
        if rel < minimum:
            return False
        if (
            item.source in _SOCIAL_SOURCES
            and not engagement_raw(item)
            and not reddit_refs.score_pending(item.metadata)
        ):
            if rel < minimum * 1.5:
                return False
        return True

    rel_filtered = [item for item in items if passes_relevance(item)]
    filtered = [
        item for item in rel_filtered
        if _is_first_party(item) or _passes_engagement_floor(item)
    ]
    if passing_only:
        return filtered
    return filtered or rel_filtered or items
