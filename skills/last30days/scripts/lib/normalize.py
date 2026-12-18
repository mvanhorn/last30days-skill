"""Normalization of source-specific payloads into the v3 generic item model."""

from __future__ import annotations

import math
import re
from typing import Any
from urllib.parse import urlparse

from . import dates, reddit_enrich, schema, x_envelope


def _matched_date_in_window(
    date_str: str,
    from_date: str | None,
    to_date: str | None,
) -> bool:
    text = str(date_str or "").strip()
    if not text:
        return False
    if not from_date and not to_date:
        return True
    iso = dates.iso_day(text)
    if not iso:
        return False
    start = dates.iso_day(from_date) if from_date else None
    end = dates.iso_day(to_date) if to_date else None
    if start and iso < start:
        return False
    if end and iso > end:
        return False
    return True


def filter_by_date_range(
    items: list[schema.SourceItem],
    from_date: str,
    to_date: str,
    require_date: bool = False,
) -> list[schema.SourceItem]:
    """Keep only items within the requested window."""
    filtered: list[schema.SourceItem] = []
    for item in items:
        if not item.published_at:
            basis = item.metadata.get("date_window_basis") if item.source == "grounding" else None
            if (
                not require_date
                or basis == "server_bounds"
                or basis == "server_start_current"
                or basis == "keyless_current"
            ):
                filtered.append(item)
            continue
        published_day = dates.iso_day(item.published_at)
        if published_day is None or not from_date <= published_day <= to_date:
            # A Reddit comment-search hit stays when the comment it matched is
            # in the window, even on an older thread (the thread date is kept).
            matched = str((item.metadata or {}).get("matched_comment_date") or "")
            if not _matched_date_in_window(matched, from_date, to_date):
                continue
        filtered.append(item)
    return filtered


def normalize_source_items(
    source: str,
    items: list[dict[str, Any]],
    from_date: str,
    to_date: str,
    freshness_mode: str = "balanced_recent",
) -> list[schema.SourceItem]:
    """Normalize raw source items, filter by date range, with evergreen fallback for how_to queries."""
    source = source.lower()
    normalizers = {
        "reddit": _normalize_reddit,
        "x": _normalize_x,
        "youtube": _normalize_youtube,
        "podcasts": _normalize_podcasts,
        "tiktok": lambda s, i, idx, fd, td: _normalize_shortform_video(
            s, i, idx, fd, td, "TK", "TikTok post"
        ),
        "instagram": lambda s, i, idx, fd, td: _normalize_shortform_video(
            s, i, idx, fd, td, "IG", "Instagram reel"
        ),
        "hackernews": _normalize_hackernews,
        "devto": _normalize_devto,
        "v2ex": _normalize_v2ex,
        "juejin": _normalize_juejin,
        "stocktwits": _normalize_stocktwits,
        "dripstack": _normalize_dripstack,
        "bluesky": lambda s, i, idx, fd, td: _normalize_microblog(
            s, i, idx, fd, td, "BS", "Bluesky post"
        ),
        "truthsocial": lambda s, i, idx, fd, td: _normalize_microblog(
            s, i, idx, fd, td, "TS", "Truth Social post"
        ),
        "threads": lambda s, i, idx, fd, td: _normalize_microblog(
            s, i, idx, fd, td, "TH", "Threads post"
        ),
        "telegram": lambda s, i, idx, fd, td: _normalize_microblog(
            s, i, idx, fd, td, "TG", "Telegram post"
        ),
        "xquik": _normalize_x,
        "pinterest": _normalize_pinterest,
        "polymarket": _normalize_polymarket,
        "digg": _normalize_digg,
        "arxiv": _normalize_arxiv,
        "techmeme": _normalize_techmeme,
        "news_rss": _normalize_news_rss,
        "trustpilot": _normalize_trustpilot,
        "amazon": _normalize_amazon,
        "meta_ads": _normalize_meta_ads,
        "grounding": _normalize_grounding,
        "xiaohongshu": _normalize_grounding,
        "bilibili": _normalize_grounding,
        "douyin": _normalize_grounding,
        "weibo": _normalize_grounding,
        "zhihu": _normalize_grounding,
        "github": _normalize_github,
        "perplexity": _normalize_grounding,
        "jobs": _normalize_jobs,
        "linkedin": _normalize_linkedin,
        "linkedin_profile": _normalize_linkedin_profile,
    }
    normalizer = normalizers.get(source)
    if normalizer is None:
        raise ValueError(f"Unsupported source: {source}")
    normalized = [
        normalizer(source, item, index, from_date, to_date)
        for index, item in enumerate(items)
    ]
    if source == "arxiv":
        # The adapter owns arXiv's 365-day recency contract. Applying the
        # report window again here drops relevant papers the adapter accepted.
        return normalized
    if source == "jobs":
        # A careers board is a snapshot of CURRENTLY OPEN roles. An open posting
        # is current evidence regardless of when it was posted, so date-windowing
        # it drops still-open roles (the "Founding Research Scientist, Human
        # Simulation" miss: 26 open roles filtered to 3 by a 30-day window).
        # Keep the full board; recency is annotated, not used to drop.
        return normalized
    require_date = source == "grounding"
    filtered = filter_by_date_range(
        normalized, from_date, to_date, require_date=require_date
    )
    if filtered:
        return filtered
    # For evergreen_ok, YouTube search keeps out-of-window videos when fewer
    # than 3 are recent, then pays for transcripts. A second hard date filter
    # here dropped those transcribed items to zero (#1043). Keep
    # transcript-backed retrieved items instead of paying for transcripts that
    # never appear in the brief. Metadata-only / caption-failed videos are not
    # that rescue. Recent modes (strict_recent / balanced_recent) get no
    # rescue: years-old videos on a recent topic are noise, not evidence.
    if freshness_mode == "evergreen_ok" and source in ("youtube", "podcasts") and normalized:
        pool = (
            [item for item in normalized if not item.published_at or item.published_at <= to_date]
            if source == "podcasts"
            else normalized
        )
        transcribed = [
            item for item in pool if str(item.snippet or "").strip()
        ]
        if transcribed:
            if require_date:
                dated = [item for item in transcribed if item.published_at]
                return dated or transcribed
            return transcribed
    if freshness_mode == "evergreen_ok" and source in ("youtube", "podcasts"):
        pool = (
            [item for item in normalized if not item.published_at or item.published_at <= to_date]
            if source == "podcasts"
            else normalized
        )
        if require_date:
            return [item for item in pool if item.published_at]
        return pool
    if source == "podcasts" and normalized:
        # Anchored person runs may supply explicit evergreen Long fallback episodes
        # already bounded to upload_date <= to_date by the adapter.
        fallback = [
            item for item in normalized
            if (item.metadata or {}).get("evergreen_fallback") is True
            and (not item.published_at or item.published_at <= to_date)
        ]
        if fallback:
            return fallback
    return filtered


def _comment_score(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def select_text_comments(
    rows: object,
    limit: int,
    *,
    like_key: str | None = None,
    text_keys: tuple[str, ...] = ("text",),
) -> list[tuple[dict[str, Any], str]]:
    """Select nonblank replies in provider order, or by descending likes with stable ties."""
    if not isinstance(rows, list) or limit <= 0:
        return []
    selected = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in text_keys:
            text = row.get(key)
            if isinstance(text, str) and (text := text.strip()):
                selected.append((row, text))
                break
        if like_key is None and len(selected) == limit:
            return selected
    if like_key is not None:
        selected.sort(key=lambda entry: _comment_score(entry[0].get(like_key)), reverse=True)
    return selected[:limit]


def _remap_comments(
    raw: list[Any],
    score_keys: tuple[str, ...],
    excerpt_keys: tuple[str, ...],
    *,
    preserve_absent_score: bool = False,
) -> list[dict[str, Any]]:
    """Normalize comments from any source into the shared Reddit-compatible shape.

    Downstream code (signals._top_comment_score, render._top_comments_list,
    entity_extract, rerank) all expect `score` and `excerpt`. This helper maps
    per-source field names (YT: likes/text, TikTok: digg_count/text) onto that
    shape while preserving author/date/url passthrough.

    Sources that distinguish an absent vote from a measured zero can opt into
    preserving the absent value as ``None``.
    """
    out: list[dict[str, Any]] = []
    for raw_c in raw:
        if not isinstance(raw_c, dict):
            continue
        score = _first_present(
            raw_c,
            score_keys,
            default=None if preserve_absent_score else 0,
        )
        excerpt = _first_present(raw_c, excerpt_keys, default="")
        if score is None and preserve_absent_score:
            normalized_score = None
        else:
            normalized_score = _comment_score(score)
        entry: dict[str, Any] = {
            "score": normalized_score,
            "excerpt": str(excerpt or "")[:400],
            "author": str(raw_c.get("author") or ""),
            "date": str(raw_c.get("date") or ""),
        }
        if raw_c.get("url"):
            entry["url"] = str(raw_c["url"])
        # Whether the item's own author wrote the comment, where the source
        # said so. A comment stored without the key is unknown.
        if isinstance(raw_c.get("is_uploader"), bool):
            entry["is_uploader"] = raw_c["is_uploader"]
        out.append(entry)
    return out


def _first_present(d: dict[str, Any], keys: tuple[str, ...], default: Any) -> Any:
    for key in keys:
        if key in d and d[key] not in (None, ""):
            return d[key]
    return default


def _join_comment_excerpts(
    top_comments: list[Any],
    key: str,
    limit: int = 3,
) -> str:
    """Space-join the `key` field from the first `limit` dict-shaped comments."""
    return " ".join(
        str(comment.get(key) or "").strip()
        for comment in top_comments[:limit]
        if isinstance(comment, dict)
    )


def _domain_from_url(url: str) -> str | None:
    if not url:
        return None
    domain = urlparse(url).netloc.strip().lower()
    return domain or None


def _date_confidence(
    item: dict[str, Any], from_date: str, to_date: str, default: str = "low"
) -> str:
    if item.get("date_confidence"):
        return str(item["date_confidence"])
    date_value = item.get("date")
    if not date_value:
        return default
    return dates.get_date_confidence(str(date_value), from_date, to_date)


def _source_item(
    *,
    item_id: str,
    source: str,
    title: str,
    body: str,
    url: str,
    published_at: str | None,
    date_confidence: str,
    relevance_hint: float,
    why_relevant: str,
    author: str | None = None,
    container: str | None = None,
    engagement: dict[str, float | int] | None = None,
    snippet: str = "",
    metadata: dict[str, Any] | None = None,
) -> schema.SourceItem:
    return schema.SourceItem(
        item_id=item_id,
        source=source,
        title=title.strip() or body.strip()[:160] or item_id,
        body=body.strip(),
        url=url.strip(),
        author=(author or "").strip() or None,
        container=(container or "").strip() or None,
        published_at=published_at,
        date_confidence=date_confidence,
        engagement=engagement or {},
        relevance_hint=max(0.0, min(1.0, float(relevance_hint or 0.0))),
        why_relevant=why_relevant.strip(),
        snippet=snippet.strip(),
        metadata=metadata or {},
    )


def _normalize_stocktwits(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    meta = item.get("metadata") or {}
    return _source_item(
        item_id=str(item.get("id") or f"ST{index + 1}"),
        source=source,
        title=str(item.get("title") or ""),
        body=str(item.get("snippet") or ""),
        url=str(item.get("url") or ""),
        author=str(item.get("author") or "") or None,
        container=str(meta.get("symbol") or "") or None,
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.7),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=str(item.get("snippet") or "")[:400],
        metadata=meta,  # carries sentiment + symbol-level bull/bear aggregate
    )


def _normalize_dripstack(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for DripStack newsletter search results.

    DripStack returns article metadata from paid financial newsletters.
    No engagement signal — ranking relies on DripStack's own relevanceScore
    (0-100, normalized to 0-1) plus recency. The publication name serves as
    author/attribution (e.g. "SemiAnalysis", "Bloomberg").
    """
    meta = item.get("metadata") or {}
    return _source_item(
        item_id=str(item.get("id") or f"DS{index + 1}"),
        source=source,
        title=str(item.get("title") or ""),
        body=str(item.get("body") or "")
        or str(item.get("snippet") or "")
        or str(item.get("title") or ""),
        url=str(item.get("url") or ""),
        author=str(item.get("author") or "") or None,
        container=str(meta.get("publication_slug") or "") or None,
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement={},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=str(item.get("snippet") or "")[:400],
        metadata={
            **meta,
            "publication_slug": meta.get("publication_slug"),
        },
    )


def _normalize_reddit(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    item = reddit_enrich.comments_through(item, to_date)
    top_comments = item.get("top_comments") or []
    comment_text = _join_comment_excerpts(top_comments, "excerpt")
    post_author = str(item.get("author") or "").strip()
    if post_author.lower().removeprefix("/").removeprefix("u/") in ("", "[deleted]", "[removed]"):
        post_author = ""
    body = "\n".join(
        part
        for part in [
            str(item.get("title") or "").strip(),
            str(item.get("selftext") or "").strip(),
            comment_text,
        ]
        if part
    )
    return _source_item(
        item_id=str(item.get("id") or f"R{index + 1}"),
        source=source,
        title=str(item.get("title") or ""),
        body=body,
        url=str(item.get("url") or ""),
        author=None,
        container=str(item.get("subreddit") or ""),
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=comment_text or str(item.get("selftext") or "")[:400],
        metadata={
            "top_comments": top_comments,
            "comment_insights": item.get("comment_insights") or [],
            # Preserve the OP username for post-normalization comment enrichment
            # while keeping SourceItem.author = None on Reddit items.
            **({"post_author": post_author} if post_author else {}),
            # Where the score and the comments came from (reddit_refs labels),
            # so a merge keeps the live score and render can say "score pending".
            **{
                key: item[key]
                for key in ("engagement_source", "comments_source")
                if item.get(key)
            },
            # The comment a logged-in comment search matched: its date keeps
            # an older thread in the window, and render labels it. Never attach
            # a reply outside the requested [from_date, to_date] window (e.g.,
            # post-cutoff replies in an --as-of run).
            **(
                {
                    "matched_comment_date": str(item["matched_comment"]["date"]).strip(),
                    "matched_comment_url": item["matched_comment"].get("url") or "",
                }
                if isinstance(item.get("matched_comment"), dict)
                and _matched_date_in_window(
                    str(item["matched_comment"].get("date") or ""), from_date, to_date,
                )
                else {}
            ),
        },
    )


def _normalize_x(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    # X returns post text HTML-escaped ("Tom &amp; Jerry"). Use x_envelope's
    # guarded unescape + control-char stripping + markup defanging so oversized
    # numeric entities cannot crash normalization and encoded tokens cannot
    # bypass sanitization.
    text = x_envelope._clean_text(str(item.get("text") or "")).strip()
    mentioned = item.get("mentioned_handles") or []
    return _source_item(
        item_id=str(item.get("id") or f"X{index + 1}"),
        source=source,
        title=text[:140] or f"X post {index + 1}",
        body=text,
        url=str(item.get("url") or ""),
        author=str(item.get("author_handle") or "").lstrip("@"),
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        metadata={"mentioned_handles": list(mentioned)} if mentioned else {},
    )


def _normalize_jobs(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    description = str(item.get("description") or item.get("snippet") or "").strip()
    title = str(item.get("title") or "").strip()
    department = str(item.get("department") or "").strip()
    location = str(item.get("location") or "").strip()
    # The body keeps the reader's paragraph breaks (``description_blocks``) so
    # Hiring Signals can split company text from role text even when an HTML
    # paragraph has no ending punctuation; the snippet stays the flat text.
    blocks = str(item.get("description_blocks") or "").strip()
    body = "\n".join(
        part for part in [title, department, location, blocks or description] if part
    )
    provider = str(item.get("provider") or "").strip()
    return _source_item(
        item_id=str(item.get("id") or f"J{index + 1}"),
        source=source,
        title=title or f"Job posting {index + 1}",
        body=body,
        url=str(item.get("url") or ""),
        author=provider or None,
        container=department or None,
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date),
        engagement={"open_roles": 1},
        relevance_hint=item.get("relevance", 0.65),
        why_relevant=str(item.get("why_relevant") or "Public job posting"),
        snippet=description[:500],
        metadata={
            "provider": provider,
            "department": department,
            "departments": item.get("departments")
            or ([department] if department else []),
            "location": location,
            "offices": item.get("offices") or [],
            "board_token": item.get("board_token") or "",
            "source_url": item.get("source_url") or "",
            "source_domain": item.get("source_domain")
            or _domain_from_url(str(item.get("url") or ""))
            or "",
        },
    )


def _normalize_youtube(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    raw_transcript = item.get("transcript_snippet")
    transcript = raw_transcript.strip() if isinstance(raw_transcript, str) else ""
    description = str(item.get("description") or "").strip()
    title = str(item.get("title") or "").strip()
    highlights = item.get("transcript_highlights") or []
    metadata: dict[str, Any] = {}
    if transcript:
        metadata["transcript_snippet"] = transcript
    if highlights:
        metadata["transcript_highlights"] = highlights
    if item.get("captions_disabled"):
        # Surfaced for quality_nudge: uploader disabled captions, so this
        # video should be subtracted from the degraded-transcript-ratio
        # denominator (it was never going to produce a transcript).
        metadata["captions_disabled"] = True
    metadata["top_comments"] = _remap_comments(
        item.get("top_comments") or [],
        score_keys=("score", "likes"),
        excerpt_keys=("excerpt", "text"),
    )
    return _source_item(
        item_id=str(item.get("video_id") or item.get("id") or f"YT{index + 1}"),
        source=source,
        title=title,
        body="\n".join(part for part in [title, description, transcript] if part),
        url=str(item.get("url") or ""),
        author=str(item.get("channel_name") or ""),
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=transcript,
        metadata=metadata,
    )


def _normalize_podcasts(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    transcript = str(item.get("transcript_snippet") or "").strip()
    description = str(item.get("description") or "").strip()
    title = str(item.get("title") or "").strip()
    video_id = str(item.get("video_id") or item.get("id") or "").strip()
    canonical_url = (
        f"https://www.youtube.com/watch?v={video_id}"
        if video_id and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", video_id)
        else str(item.get("url") or "")
    )
    chapters = [ch for ch in (item.get("chapters") or []) if isinstance(ch, dict)]
    chapter_titles = " ".join(str(ch.get("title") or "").strip() for ch in chapters if ch.get("title"))
    ts_highlights = [h for h in (item.get("timestamped_highlights") or []) if isinstance(h, dict)]
    plain_highlights = [
        str(h) for h in (item.get("transcript_highlights") or []) if isinstance(h, str) and h.strip()
    ]
    if not plain_highlights and ts_highlights:
        plain_highlights = [
            str(h.get("text") or "").strip()
            for h in ts_highlights
            if h.get("text") and not h.get("chapter_only")
        ]

    snippet_text = str(item.get("snippet") or "").strip()
    if not snippet_text and ts_highlights:
        top = ts_highlights[0]
        ts_lbl = str(top.get("timestamp") or "").strip()
        ch_lbl = str(top.get("chapter") or "").strip()
        prefix = f"[{ts_lbl}{f' - {ch_lbl}' if ch_lbl else ''}] " if ts_lbl else ""
        snippet_text = f"{prefix}{top.get('text') or ''}".strip()
    if not snippet_text:
        snippet_text = transcript[:400] or description[:400]

    # Never store duration in engagement (keeps headline engagement strictly on views).
    raw_eng = item.get("engagement") or {}
    engagement = {
        k: v for k, v in raw_eng.items()
        if k in ("views", "likes", "comments") and isinstance(v, (int, float)) and not isinstance(v, bool)
    }

    metadata: dict[str, Any] = {}
    if video_id:
        metadata["video_id"] = video_id
    duration = item.get("duration") or item.get("duration_seconds")
    if isinstance(duration, (int, float)) and duration > 0:
        metadata["duration_seconds"] = int(duration)
    if chapters:
        metadata["chapters"] = chapters
    if plain_highlights:
        metadata["transcript_highlights"] = plain_highlights
    if ts_highlights:
        metadata["timestamped_highlights"] = ts_highlights
    if transcript:
        metadata["transcript_snippet"] = transcript
    if item.get("has_transcript"):
        metadata["has_transcript"] = True
    if item.get("evergreen_fallback"):
        metadata["evergreen_fallback"] = True
    metadata["top_comments"] = _remap_comments(
        item.get("top_comments") or [],
        score_keys=("score", "likes"),
        excerpt_keys=("excerpt", "text"),
    )

    body = "\n".join(
        part for part in [title, chapter_titles, snippet_text, description, transcript] if part
    )
    return _source_item(
        item_id=video_id or f"POD{index + 1}",
        source=source,
        title=title,
        body=body,
        url=canonical_url,
        author=str(item.get("channel_name") or ""),
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=engagement,
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=snippet_text,
        metadata=metadata,
    )


def _normalize_shortform_video(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
    id_prefix: str,
    default_title: str,
) -> schema.SourceItem:
    """Shared normalizer for TikTok and Instagram (identical structure)."""
    caption = str(item.get("caption_snippet") or "").strip()
    text = str(item.get("text") or "").strip()
    media = {}
    kind = item.get("instagram_media_type")
    if source == "instagram" and kind in ("photo", "carousel", "video", "reel"):
        default_title = f"Instagram {kind}"
        media["instagram_media_type"] = kind
        if kind == "carousel" and item.get("carousel_media_count"):
            media["carousel_media_count"] = item["carousel_media_count"]
    return _source_item(
        item_id=str(item.get("id") or f"{id_prefix}{index + 1}"),
        source=source,
        title=text[:140] or caption[:140] or f"{default_title} {index + 1}",
        body="\n".join(part for part in [text, caption] if part),
        url=str(item.get("url") or ""),
        author=str(item.get("author_name") or ""),
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=caption,
        metadata={
            **media,
            "hashtags": item.get("hashtags") or [],
            # True only when the snippet is a spoken-word transcript, not the
            # written description fetch_captions starts from.
            "spoken_caption": bool(item.get("caption_is_transcript")),
            # Found by the host's own web search (--shortform-urls); the
            # footer names that lane.
            "host_search": bool(item.get("_host_found")),
            "top_comments": _remap_comments(
                item.get("top_comments") or [],
                # Instagram comments use comment_like_count as the vote field
                # (ScrapeCreators /v2/instagram/post/comments); digg_count/likes
                # kept for shape compatibility.
                score_keys=("score", "comment_like_count", "digg_count", "likes"),
                excerpt_keys=("excerpt", "text"),
            ),
        },
    )


def _normalize_pinterest(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for Pinterest pins (visual content with descriptions).

    Saves are the primary engagement signal, analogous to likes/upvotes.
    """
    description = str(item.get("description") or "").strip()
    return _source_item(
        item_id=str(item.get("pin_id") or item.get("id") or f"PI{index + 1}"),
        source=source,
        title=description[:140] or f"Pinterest pin {index + 1}",
        body=description,
        url=str(item.get("url") or ""),
        author=str(item.get("author") or ""),
        container=str(item.get("board") or ""),
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="low"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=description[:400],
    )


def _normalize_devto(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    top_comments = _remap_comments(
        item.get("top_comments") or [],
        score_keys=("replies",),
        excerpt_keys=("text", "excerpt"),
        preserve_absent_score=True,
    )
    comment_text = _join_comment_excerpts(top_comments, "excerpt")
    title = str(item.get("title") or "").strip()
    description = str(item.get("text") or "").strip()
    body = "\n".join(part for part in [title, description, comment_text] if part)
    return _source_item(
        item_id=str(item.get("id") or f"DEV{index + 1}"),
        source=source,
        title=title or f"dev.to article {index + 1}",
        body=body,
        url=str(item.get("url") or ""),
        author=str(item.get("author") or ""),
        container="dev.to",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=description or comment_text,
        metadata={**(item.get("metadata") or {}), "top_comments": top_comments},
    )


def _normalize_juejin(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    top_comments = _remap_comments(
        item.get("top_comments") or [],
        score_keys=("score", "likes"),
        excerpt_keys=("text", "excerpt"),
    )
    comment_text = _join_comment_excerpts(top_comments, "excerpt")
    title = str(item.get("title") or "").strip()
    description = str(item.get("text") or "").strip()
    body = "\n".join(part for part in [title, description, comment_text] if part)
    return _source_item(
        item_id=str(item.get("id") or f"JJ{index + 1}"),
        source=source,
        title=title or f"Juejin article {index + 1}",
        body=body,
        url=str(item.get("url") or ""),
        author=str(item.get("author") or ""),
        container="Juejin",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="low"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=description or comment_text,
        metadata={**(item.get("metadata") or {}), "top_comments": top_comments},
    )


def _normalize_v2ex(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    top_comments = _remap_comments(
        item.get("top_comments") or [],
        score_keys=("score",),
        excerpt_keys=("text", "excerpt"),
        preserve_absent_score=True,
    )
    comment_text = _join_comment_excerpts(top_comments, "excerpt")
    title = str(item.get("title") or "").strip()
    content = str(item.get("text") or "").strip()
    body = "\n".join(part for part in [title, content, comment_text] if part)
    return _source_item(
        item_id=str(item.get("id") or f"V2EX{index + 1}"),
        source=source,
        title=title or f"V2EX topic {index + 1}",
        body=body,
        url=str(item.get("url") or ""),
        author=str(item.get("author") or ""),
        container="V2EX",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=content or comment_text,
        metadata={**(item.get("metadata") or {}), "top_comments": top_comments},
    )


def _normalize_hackernews(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    # HN comments arrive as {author, text, points}; downstream code keys on
    # score/excerpt, so remap here exactly as the YouTube and TikTok normalisers
    # do. Without this the per-source floor in render._top_comments_list reads a
    # `score` that is never present and rejects every HN comment.
    top_comments = _remap_comments(
        item.get("top_comments") or [],
        score_keys=("points", "score"),
        excerpt_keys=("text", "excerpt"),
        preserve_absent_score=True,
    )
    comment_text = _join_comment_excerpts(top_comments, "excerpt")
    title = str(item.get("title") or "").strip()
    body = "\n".join(
        part
        for part in [title, str(item.get("text") or "").strip(), comment_text]
        if part
    )
    return _source_item(
        item_id=str(item.get("id") or f"HN{index + 1}"),
        source=source,
        title=title or f"HN story {index + 1}",
        body=body,
        url=str(item.get("url") or item.get("hn_url") or ""),
        author=str(item.get("author") or ""),
        container="Hacker News",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=comment_text,
        metadata={
            "hn_url": item.get("hn_url"),
            "top_comments": top_comments,
            "comment_insights": item.get("comment_insights") or [],
        },
    )


def _normalize_microblog(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
    id_prefix: str,
    default_title: str,
) -> schema.SourceItem:
    """Shared normalizer for Bluesky and Truth Social (identical structure)."""
    text = str(item.get("text") or "").strip()
    return _source_item(
        item_id=str(item.get("id") or f"{id_prefix}{index + 1}"),
        source=source,
        title=text[:140] or f"{default_title} {index + 1}",
        body=text,
        url=str(item.get("url") or ""),
        author=str(item.get("handle") or item.get("author_handle") or "").lstrip("@"),
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        metadata={"display_name": item.get("display_name")},
    )


def _normalize_digg(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for Digg clusters.

    Each cluster is one item. The TLDR carries the most useful body for
    rerank and synthesis. Top-ranked X posts attached at search time are
    passed through under metadata['posts'] so render can emit them as
    inline 'via Digg' quotes. A story from the all-topic search also
    carries its UUID, topic and canonical URL in metadata; the UUID is
    what story-scoped CLI commands take.
    """
    title = str(item.get("title") or "").strip()
    tldr = str(item.get("tldr") or "").strip()
    body = "\n\n".join(part for part in [title, tldr] if part)
    posts = item.get("posts") or []
    if not isinstance(posts, list):
        posts = []
    cluster_url_id = str(item.get("id") or f"DG{index + 1}")
    metadata = {
        "clusterUrlId": cluster_url_id,
        "tldr": tldr,
        "rank": (item.get("engagement") or {}).get("rank"),
        "uniqueAuthors": (item.get("engagement") or {}).get("uniqueAuthors"),
        "postCount": (item.get("engagement") or {}).get("postCount"),
        "firstPostAge": item.get("first_post_age"),
        "posts": posts,
    }
    if item.get("cluster_id"):
        metadata["clusterId"] = item["cluster_id"]
        metadata["topic"] = item.get("topic") or ""
        metadata["url"] = item.get("url")
    return _source_item(
        item_id=cluster_url_id,
        source=source,
        title=title or f"Digg cluster {index + 1}",
        body=body,
        url=str(item.get("url") or f"https://digg.com/ai/{cluster_url_id}"),
        author="",
        container="Digg",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=tldr[:400],
        metadata=metadata,
    )


def _normalize_arxiv(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for arXiv papers.

    The abstract (summary) is the body that feeds rerank and synthesis. arXiv
    has no engagement signal, so engagement is empty and ranking leans on
    relevance and recency.
    """
    title = str(item.get("title") or "").strip()
    summary = str(item.get("summary") or "").strip()
    body = "\n\n".join(part for part in [title, summary] if part)
    authors = item.get("authors") or []
    if not isinstance(authors, list):
        authors = []
    paper_id = str(item.get("id") or f"AX{index + 1}")
    return _source_item(
        item_id=paper_id,
        source=source,
        title=title or f"arXiv paper {index + 1}",
        body=body,
        url=str(item.get("url") or ""),
        author=str(item.get("author") or "") or None,
        container="arXiv",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement={},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=summary[:400],
        metadata={
            "authors": authors,
            "summary": summary,
        },
    )


def _normalize_techmeme(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for Techmeme headlines.

    The headline is both title and body (Techmeme carries no abstract). The
    publication is the container/author. No engagement signal in the search
    shape, so ranking leans on relevance and recency.
    """
    title = str(item.get("title") or "").strip()
    source_name = str(item.get("source_name") or "").strip()
    return _source_item(
        item_id=str(item.get("id") or f"TM{index + 1}"),
        source=source,
        title=title or f"Techmeme headline {index + 1}",
        body=title,
        url=str(item.get("url") or ""),
        author=source_name or None,
        container=source_name or "Techmeme",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="low"),
        engagement={},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=title[:400],
        metadata={
            "publication": source_name,
        },
    )


def _normalize_news_rss(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for mainstream news & OPML RSS stories (news-rss-pp-cli).

    Uses the headline as title and the article summary (or truncated newsletter
    body) as body/snippet. Publisher sits in author/container, and multi-outlet
    corroboration count + outlets travel in metadata.
    """
    title = str(item.get("title") or "").strip()
    summary = str(item.get("summary") or "").strip()
    publisher = str(item.get("publisher") or "").strip()
    domain = str(item.get("publisher_domain") or "").strip()
    body = summary if summary and summary != title else title
    raw_cluster = item.get("cluster_count")
    try:
        cluster_count = max(1, int(raw_cluster)) if raw_cluster is not None else 1
    except (TypeError, ValueError):
        cluster_count = 1
    metadata: dict[str, Any] = {
        "publication": publisher,
        "publisher_domain": domain,
        "cluster_count": cluster_count,
        "rss_source": str(item.get("rss_source") or ""),
    }
    outlets = item.get("cluster_outlets")
    if isinstance(outlets, list) and outlets:
        metadata["cluster_outlets"] = [str(o) for o in outlets if str(o).strip()]
    return _source_item(
        item_id=str(item.get("id") or f"NR{index + 1}"),
        source=source,
        title=title or f"News RSS story {index + 1}",
        body=body,
        url=str(item.get("url") or ""),
        author=publisher or domain or None,
        container=publisher or domain or "News RSS",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="low"),
        engagement={},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=(summary or title)[:400],
        metadata=metadata,
    )


def _normalize_meta_ads(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for Meta Ad Library creatives.

    One item per distinct creative launched inside the window. Identity is the
    Ad Library permalink, never the landing URL: many creatives for one product
    share a landing page, and fusion merges by normalized URL, so keying on the
    landing page would collapse a whole campaign into one candidate and lose
    every transcript but the first.

    Grounding-exempt on the Amazon precedent. Ad copy is written to sell, not
    to name the brand -- "Stop making boring drinks" never repeats the topic --
    and the advertiser page was already resolved by name before any of these
    were created, so they are on-entity by construction.
    """
    body = str(item.get("text") or "").strip()
    transcript = str(item.get("transcript") or "").strip()
    advertiser = str(item.get("advertiser") or "").strip()
    cta = str(item.get("cta") or "").strip()
    landing = str(item.get("landing_url") or "").strip()
    placements = [str(p) for p in (item.get("placements") or [])]
    promo = str(item.get("promo_code") or "").strip()

    # The spoken script is usually the sharper version of the pitch, so it
    # leads the evidence snippet when present.
    snippet_parts = [part for part in [body, transcript] if part]
    # The adapter deliberately keeps creatives that launched inside the window
    # and have since ended -- a one-week promo push is exactly the signal this
    # source exists for -- so the wording has to follow the stored state rather
    # than calling every creative active.
    running = bool(item.get("is_active"))
    ended_on = str(item.get("ended_on") or "").strip()
    if running:
        state_word = "Running paid creative"
    elif ended_on:
        state_word = f"Paid creative that ran until {ended_on}"
    else:
        state_word = "Paid creative that has since ended"
    default_why = f"{state_word} from {advertiser}" if advertiser else state_word
    context = " │ ".join(
        part
        for part in [
            cta or "",
            f"code {promo}" if promo else "",
            landing,
        ]
        if part
    )
    return _source_item(
        item_id=str(item.get("id") or f"MA{index + 1}"),
        source=source,
        title=str(item.get("title") or "").strip() or body[:140] or f"Meta ad {index + 1}",
        body=body,
        url=str(item.get("url") or "").strip(),
        author=advertiser,
        container="Meta Ad Library",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement={"variants": int(item.get("variants") or 1)},
        relevance_hint=0.8,
        why_relevant=str(item.get("why_relevant") or "") or default_why,
        snippet=" ".join(snippet_parts)[:400],
        metadata={
            "grounding_exempt": True,
            "advertiser": advertiser,
            "page_id": str(item.get("page_id") or ""),
            "is_active": bool(item.get("is_active")),
            "ended_on": item.get("ended_on"),
            "display_format": str(item.get("display_format") or ""),
            "placements": placements,
            "cta": cta,
            "landing_url": landing,
            "promo_code": promo,
            "variants": int(item.get("variants") or 1),
            "has_video": bool(item.get("has_video")),
            "transcript_snippet": transcript[:400],
            "ad_context": context,
        },
    )


def _normalize_trustpilot(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for Trustpilot company sentiment.

    One item per company. The AI summary (already balanced positive/negative)
    is the body. TrustScore and review count are engagement and metadata.
    """
    title = str(item.get("title") or "").strip()
    name = str(item.get("name") or "").strip()
    summary = str(item.get("summary") or "").strip()
    body = "\n\n".join(part for part in [title, summary] if part)
    return _source_item(
        item_id=str(item.get("id") or f"TP{index + 1}"),
        source=source,
        title=title
        or (f"{name} on Trustpilot" if name else f"Trustpilot reviews {index + 1}"),
        body=body,
        url=str(item.get("url") or ""),
        author=name or None,
        container="Trustpilot",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="low"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.6),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=summary[:400],
        metadata={
            "name": name,
            "trustScore": item.get("trustScore"),
            "reviewCount": item.get("reviewCount"),
            "aiSummary": summary,
        },
    )


def _normalize_amazon(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for Amazon product-and-review signals.

    One item per product. The aggregate rating is current-state evidence, so
    the item is stamped with today's date on the Trustpilot precedent -- a
    live 4.4-star average is a fact about now, not about whenever the
    product launched.

    Reviews arrive already in the shared score/excerpt comment shape (built
    in the amazon adapter, deliberately not routed through _remap_comments,
    which would strip the rating/date/verified keys this source needs), so
    they pass straight through to metadata.
    """
    name = str(item.get("name") or "").strip()
    brand = str(item.get("brand") or "").strip()
    top_comments = item.get("top_comments") or []
    comment_text = _join_comment_excerpts(top_comments, "excerpt")
    rating = item.get("product_rating") if item.get("product_rating") is not None else item.get("rating")
    ratings_total = item.get("product_rating_count") or item.get("num_ratings") or 0

    headline = " ".join(
        part for part in [
            f"{rating}/5" if rating is not None else "",
            f"({ratings_total:,} ratings)" if ratings_total else "",
        ] if part
    )
    # The brand rides in its own field and is usually absent from the name,
    # so prepend it -- unless the name already leads with it, which would
    # otherwise read "Weber Weber Spirit E-325".
    if brand and not name.lower().startswith(brand.lower()):
        product_label = f"{brand} {name}".strip()
    else:
        product_label = name or brand
    title = " - ".join(part for part in [product_label, headline] if part)
    body = "\n".join(part for part in [title, comment_text] if part)

    return _source_item(
        item_id=str(item.get("asin") or f"AMZ{index + 1}"),
        source=source,
        title=title or f"Amazon product {index + 1}",
        body=body,
        url=str(item.get("url") or ""),
        # No author: a listing is buyer reviews, not a post by the brand.
        # Setting the brand here made a "Ninja" listing first-party evidence
        # for a Ninja topic (rerank credit and floor, the fusion author cap,
        # the prune exemption). The brand stays in the title and metadata.
        author=None,
        container="Amazon",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="low"),
        engagement=item.get("engagement") or {"ratings": ratings_total},
        relevance_hint=item.get("relevance", 0.6),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=comment_text[:400],
        metadata={
            "asin": str(item.get("asin") or ""),
            "name": name,
            "short_name": item.get("short_name") or "",
            "brand": brand,
            "rating": item.get("rating"),
            "num_ratings": item.get("num_ratings") or 0,
            "price": item.get("price"),
            "currency": item.get("currency") or "",
            "badge": item.get("badge") or "",
            # Recorded, never used as a filter: the flag's distribution
            # swings with keyword phrasing, so filtering can blank the lane.
            "sponsored": bool(item.get("sponsored")),
            "top_comments": top_comments,
            # The review lane already fired for this product set (search
            # time), so finalize must not pull again.
            "reviews_attempted": bool(item.get("reviews_attempted")),
            "product_rating": item.get("product_rating"),
            "product_rating_count": item.get("product_rating_count") or 0,
            "star_distribution": item.get("star_distribution") or {},
            # Relevant by construction: the adapter already gated products
            # against the model-supplied keyword, and review text rarely
            # names the product (KTD8).
            "grounding_exempt": True,
            # Set only when the caller supplied the Amazon keyword; the
            # person-identity gate trusts these listings (see
            # entity_extract.matches_person_identity).
            "amazon_keyword_explicit": bool(item.get("keyword_explicit")),
        },
    )


def _normalize_polymarket(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    title = str(item.get("title") or "").strip()
    question = str(item.get("question") or "").strip()
    matched = item.get("matched_market") if isinstance(item.get("matched_market"), dict) else None
    matched_question = str((matched or {}).get("question") or "").strip()
    engagement = {
        "volume": item.get("volume1mo") or item.get("volume24hr") or 0,
        "liquidity": item.get("liquidity") or 0,
    }
    return _source_item(
        item_id=str(item.get("event_id") or item.get("id") or f"PM{index + 1}"),
        source=source,
        title=title or question or f"Polymarket event {index + 1}",
        body="\n".join(
            part
            for part in dict.fromkeys(
                [title, question, matched_question, str(item.get("price_movement") or "")]
            )
            if part
        ),
        url=str(item.get("url") or ""),
        author=None,
        container="Polymarket",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=engagement,
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=str(item.get("price_movement") or ""),
        metadata={
            "event_id": item.get("event_id"),
            "question": question,
            "end_date": item.get("end_date"),
            "outcome_prices": item.get("outcome_prices") or [],
            **(
                {"outcome_market_ids": item["outcome_market_ids"]}
                if item.get("outcome_market_ids")
                else {}
            ),
            **(
                {"lead_market_id": item["lead_market_id"]}
                if item.get("lead_market_id")
                else {}
            ),
            "outcomes_remaining": item.get("outcomes_remaining"),
            # The market and price that stand for the event in the footer.
            **({"headline": item["headline"]} if item.get("headline") else {}),
            # What the compact output's one-line odds summary is built from.
            **({"odds": item["odds"]} if item.get("odds") else {}),
            # The subject's own market and the selection rule's verdict on it;
            # render orders the Markets block and footer by them.
            **(
                {
                    "matched_market": matched,
                    "selection_score": item.get("selection_score"),
                    "selection_tier": item.get("selection_tier"),
                }
                if matched else {}
            ),
        },
    )


def _normalize_github(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    title = str(item.get("title") or "").strip()
    snippet_text = str(item.get("snippet") or "").strip()
    top_comments = item.get("metadata", {}).get("top_comments") or []
    comment_text = _join_comment_excerpts(top_comments, "excerpt")
    body = "\n".join(part for part in [title, snippet_text, comment_text] if part)
    metadata = item.get("metadata") or {}
    return _source_item(
        item_id=str(item.get("id") or f"GH{index + 1}"),
        source=source,
        title=title or f"GitHub item {index + 1}",
        body=body,
        url=str(item.get("url") or ""),
        author=str(item.get("author") or ""),
        container=str(item.get("container") or ""),
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=comment_text or snippet_text[:400],
        metadata={
            "top_comments": top_comments,
            "labels": metadata.get("labels") or [],
            "state": metadata.get("state", ""),
            "is_pr": metadata.get("is_pr", False),
            "date_is_snapshot": bool(metadata.get("date_is_snapshot")),
            **{key: metadata[key] for key in ("repo_counts_observed_at", "repo_counts_observed_on") if metadata.get(key)},
            **{key: metadata[key] for key in ("repo_description", "github_search_outcome", "github_review", "github_merge_actor")
               if key in metadata},
            **({"github_search_body": snippet_text[:400]} if "github_search_outcome" in metadata else {}),
        },
    )


def _normalize_grounding(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    title = str(item.get("title") or "").strip()
    snippet = str(item.get("snippet") or "").strip()
    if not snippet:
        snippet = str(item.get("text") or "").strip()
    url = str(item.get("url") or "").strip()
    raw_meta = item.get("metadata")
    metadata = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    raw_comments = item.get("top_comments")
    if not isinstance(raw_comments, list) or not raw_comments:
        meta_comments = metadata.get("top_comments")
        raw_comments = meta_comments if isinstance(meta_comments, list) else []
    top_comments = [dict(c) if isinstance(c, dict) else c for c in raw_comments]
    if top_comments:
        metadata["top_comments"] = top_comments
    comment_text = _join_comment_excerpts(top_comments, "excerpt").strip() if top_comments else ""
    enriched_via = item.get("enriched_via")
    if enriched_via:
        metadata["enriched_via"] = enriched_via
    reddit_thread_score = item.get("reddit_thread_score")
    if (
        isinstance(reddit_thread_score, (int, float))
        and not isinstance(reddit_thread_score, bool)
        and math.isfinite(reddit_thread_score)
    ):
        metadata["reddit_thread_score"] = reddit_thread_score
    reddit_subreddit = str(item.get("reddit_subreddit") or "").strip().removeprefix("r/")
    if reddit_subreddit:
        metadata["reddit_subreddit"] = reddit_subreddit
    author = str(item.get("author") or "").strip() or None
    return _source_item(
        item_id=str(item.get("id") or f"W{index + 1}"),
        source=source,
        title=title or _domain_from_url(url) or f"Web result {index + 1}",
        body="\n".join(part for part in [title, snippet, comment_text] if part),
        url=url,
        author=author,
        container=str(item.get("source_domain") or _domain_from_url(url) or ""),
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date),
        engagement=dict(item.get("engagement") or {}),
        relevance_hint=item.get("relevance", 0.5),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=snippet,
        metadata=metadata,
    )


def _normalize_linkedin(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for LinkedIn posts and articles via ScrapeCreators.

    A LinkedIn article (Pulse long-form, under a /pulse/ URL) is treated as
    high signal: it ranks above ordinary posts. Detection is belt-and-suspenders
    — honor the parser's `is_article` flag, and re-derive from the URL so an
    article still ranks high even if the flag wasn't set upstream.
    """
    text = str(item.get("text") or "").strip()
    author = str(item.get("author") or "").strip()
    url = str(item.get("url") or "").strip()
    is_article = bool(item.get("is_article")) or "/pulse/" in url.lower()
    kind = "article" if is_article else "post"
    default_relevance = 0.9 if is_article else 0.5
    return _source_item(
        item_id=str(item.get("id") or f"LI{index + 1}"),
        source=source,
        title=text[:140] or f"LinkedIn {kind} {index + 1}",
        body=text,
        url=url,
        author=author,
        container="LinkedIn Article" if is_article else "LinkedIn",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="medium"),
        engagement=item.get("engagement") or {},
        relevance_hint=item.get("relevance", default_relevance),
        why_relevant=str(item.get("why_relevant") or ""),
        snippet=text[:200],
        metadata={"author_display": author, "is_article": is_article},
    )


def _normalize_linkedin_profile(
    source: str,
    item: dict[str, Any],
    index: int,
    from_date: str,
    to_date: str,
) -> schema.SourceItem:
    """Normalizer for a person run's own LinkedIn posts.

    The posts come from the person's anchored profile, so each carries the
    identity-anchor marker. A reshare is titled as one, so every surface that
    prints the title says the person reshared it rather than wrote it.
    """
    text = str(item.get("text") or "").strip()
    author = str(item.get("author") or "").strip()
    is_reshare = bool(item.get("is_reshare"))
    title = text[:140] or f"LinkedIn post {index + 1}"
    if is_reshare:
        title = f"Reshared: {title}"
    return _source_item(
        item_id=str(item.get("id") or f"LP{index + 1}"),
        source=source,
        title=title,
        body=text,
        url=str(item.get("url") or ""),
        author=author,
        container="LinkedIn",
        published_at=item.get("date"),
        date_confidence=_date_confidence(item, from_date, to_date, default="high"),
        engagement=item.get("engagement") or {},
        relevance_hint=0.8,
        why_relevant="The person's own LinkedIn post",
        snippet=text[:200],
        metadata={"author_display": author, "identity_anchor": True, "is_reshare": is_reshare},
    )
