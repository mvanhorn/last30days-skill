"""Optional Social Fetch client for public social search.

Social Fetch (https://www.socialfetch.dev) exposes one REST API and one hosted
MCP server for public, read-only social data. This module is a fallback for
lanes whose native backend is unavailable: with ``SOCIALFETCH_API_KEY`` set,
TikTok, Instagram, LinkedIn, YouTube, and X can run without ScrapeCreators,
treg, yt-dlp, or an X backend. Existing providers and their defaults still
win; this client is only consulted when the native backend cannot serve the
lane.

Every request uses ``GET https://api.socialfetch.dev/v1/...`` or ``/v2/...``
with the key in an ``x-api-key`` header and reads the shared ``{data, meta}``
envelope. A failed lookup is reported as a normal source error, never as an
exception, so one missing Social Fetch lane cannot fail the whole run.
"""

from __future__ import annotations

import datetime
import os
import threading
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from . import auth_safety, http, log, providers, relevance

API_BASE = "https://api.socialfetch.dev"
KEY_VAR = "SOCIALFETCH_API_KEY"
BASE_URL_VAR = "SOCIALFETCH_BASE_URL"
API_KEY_VAR = KEY_VAR
DEFAULT_API_BASE = API_BASE
DEFAULT_BASE_URL = API_BASE

ATTEMPT_TIMEOUT_SECONDS = 30.0

_DEPTH_LIMITS = {"quick": 10, "default": 20, "deep": 40}


def _log(msg: str) -> None:
    log.source_log("socialfetch", msg, tty_only=False)


def is_available(config: Dict[str, Any]) -> bool:
    """True when a Social Fetch key is configured."""
    return bool(str(config.get(KEY_VAR) or "").strip())


def base_url(config: Optional[Dict[str, Any]] = None) -> str:
    """Resolve the API origin, refusing a cleartext remote override."""
    raw = ""
    if config:
        raw = str(config.get(BASE_URL_VAR) or "").strip()
    if not raw:
        raw = str(os.environ.get(BASE_URL_VAR) or "").strip()
    if not raw:
        return API_BASE
    if providers.allowed_base_url_override(raw):
        return raw.rstrip("/")
    _log(f"ignoring {BASE_URL_VAR}: endpoint overrides must use https://")
    return API_BASE


def _request(
    path: str,
    params: Dict[str, Any],
    config: Dict[str, Any],
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    token, key_error = auth_safety.normalize_header_token(config.get(KEY_VAR))
    if key_error or not token:
        raise http.HTTPError(key_error or "SOCIALFETCH_API_KEY is not configured", 401, "")
    return http.get(
        f"{base_url(config)}{path}",
        params={k: v for k, v in params.items() if v is not None},
        headers={"x-api-key": token, "Accept": "application/json"},
        timeout=ATTEMPT_TIMEOUT_SECONDS,
        retries=1,
        deadline_monotonic=deadline,
        cancel=cancel,
    )


def _fetch(
    path: str,
    params: Dict[str, Any],
    config: Dict[str, Any],
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> tuple[Optional[Dict[str, Any]], str]:
    try:
        payload = _request(path, params, config, deadline=deadline, cancel=cancel)
    except http.DeadlineExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 - provider failure becomes a source error
        detail = auth_safety.scrub_secrets(f"{type(exc).__name__}: {exc}", [str(config.get(KEY_VAR) or "")])
        _log(f"{path}: {detail}")
        return None, detail
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return None, "unexpected Social Fetch response shape"
    return data, ""


def _iso_date(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    text = value.strip()
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return text[:10] if len(text) >= 10 else ""


def _in_window(value: Any, from_date: str, to_date: str) -> bool:
    day = _iso_date(value)
    if not day:
        return True
    return from_date <= day <= to_date


def _int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _optional_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    return _int(value)


def _relevance(query: str, text: str) -> float:
    try:
        return relevance.token_overlap_relevance(query, text)
    except Exception:
        return 0.7


def _depth_limit(depth: str) -> int:
    return _DEPTH_LIMITS.get(depth, _DEPTH_LIMITS["default"])


def _lookback_days(from_date: str) -> int:
    """Days from the requested window start to today, for relative filters.

    Social Fetch's date filters are anchored at the current date, not at the
    requested window's end. Using the window length alone requests, say,
    ``this_week`` for a week that ended a year ago, which returns current
    posts that the exact client-side window check then drops. The lookback
    lets each filter cover the requested start date (and therefore the whole
    window) or, when no relative option reaches it, be omitted so the
    provider searches all time.
    """
    try:
        start = datetime.date.fromisoformat(from_date)
    except ValueError:
        return 0
    return max(0, (datetime.date.today() - start).days)


def _reddit_timeframe(from_date: str, to_date: str) -> str:
    days = _lookback_days(from_date)
    if days <= 1:
        return "day"
    if days <= 7:
        return "week"
    if days <= 31:
        return "month"
    if days <= 366:
        return "year"
    return "all"


def _linkedin_date_posted(from_date: str, to_date: str) -> Optional[str]:
    days = _lookback_days(from_date)
    if days <= 1:
        return "last-day"
    if days <= 7:
        return "last-week"
    if days <= 31:
        return "last-month"
    if days <= 366:
        return "last-year"
    return None


def _youtube_upload_date(from_date: str, to_date: str) -> Optional[str]:
    days = _lookback_days(from_date)
    if days <= 1:
        return "today"
    if days <= 7:
        return "this_week"
    if days <= 31:
        return "this_month"
    if days <= 366:
        return "this_year"
    return None


def _tiktok_date_posted(from_date: str, to_date: str) -> Optional[str]:
    days = _lookback_days(from_date)
    if days <= 31:
        return "this-month"
    if days <= 183:
        return "last-6-months"
    return None


def search_reddit(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    config: Optional[Dict[str, Any]] = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Search Reddit posts through Social Fetch."""
    config = config or {}
    data, error = _fetch(
        "/v1/reddit/search",
        {
            "query": topic,
            "sortBy": "relevance",
            "timeframe": _reddit_timeframe(from_date, to_date),
        },
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"items": [], "error": error}
    items: List[Dict[str, Any]] = []
    for idx, post in enumerate(data.get("posts") or []):
        if not isinstance(post, dict):
            continue
        if not _in_window(post.get("createdAt"), from_date, to_date):
            continue
        title = str(post.get("title") or "").strip()
        body = str(post.get("bodyText") or "").strip()
        url = str(post.get("url") or "").strip()
        if not url and post.get("permalink"):
            url = f"https://www.reddit.com{post['permalink']}"
        if not title and not body:
            continue
        items.append({
            "id": f"R{idx + 1}",
            "reddit_id": str(post.get("id") or ""),
            "title": title,
            "url": url,
            "subreddit": str(post.get("subreddit") or ""),
            "date": _iso_date(post.get("createdAt")),
            "engagement": {
                "score": _int(post.get("score")),
                "num_comments": _int(post.get("commentCount")),
                "upvote_ratio": post.get("upvoteRatio"),
            },
            "relevance": _relevance(topic, f"{title} {body}"),
            "why_relevant": "Reddit search via Social Fetch",
            "selftext": body[:500],
        })
    return {"items": items}


def reddit_comments(
    post_url: str,
    config: Optional[Dict[str, Any]] = None,
    *,
    limit: int = 5,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Read a Reddit thread's top-level comments through Social Fetch."""
    config = config or {}
    data, error = _fetch(
        "/v1/reddit/posts/comments",
        {"url": post_url},
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"comments": [], "error": error}
    comments: List[Dict[str, Any]] = []
    for comment in data.get("comments") or []:
        if not isinstance(comment, dict):
            continue
        text = str(comment.get("text") or "").strip()
        if not text:
            continue
        comments.append({
            "author": str(comment.get("author") or ""),
            "text": text,
            "score": _int(comment.get("score")),
            "date": _iso_date(comment.get("createdAt")),
            "url": str(comment.get("url") or ""),
        })
    comments.sort(key=lambda item: item.get("score") or 0, reverse=True)
    return {"comments": comments[: max(1, limit)]}


def search_x(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    config: Optional[Dict[str, Any]] = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Search X posts through Social Fetch."""
    config = config or {}
    data, error = _fetch(
        "/v1/twitter/search",
        {
            "query": topic,
            "section": "latest",
            "limit": min(20, _depth_limit(depth)),
        },
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"items": [], "error": error}
    items: List[Dict[str, Any]] = []
    for idx, tweet in enumerate(data.get("tweets") or []):
        if not isinstance(tweet, dict):
            continue
        if not _in_window(tweet.get("createdAt"), from_date, to_date):
            continue
        text = str(tweet.get("text") or "").strip()
        if not text:
            continue
        author = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
        metrics = tweet.get("metrics") if isinstance(tweet.get("metrics"), dict) else {}
        items.append({
            "id": f"X{idx + 1}",
            "text": text[:500],
            "url": str(tweet.get("url") or ""),
            "author_handle": str(author.get("handle") or author.get("username") or "").lstrip("@"),
            "date": _iso_date(tweet.get("createdAt")),
            "engagement": {
                "likes": _optional_int(metrics.get("likes")),
                "reposts": _optional_int(metrics.get("retweets") or metrics.get("reposts")),
                "replies": _optional_int(metrics.get("replies")),
                "quotes": _optional_int(metrics.get("quotes")),
            },
            "why_relevant": "X search via Social Fetch",
            "relevance": _relevance(topic, text),
        })
    return {"items": items}


def search_youtube(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    config: Optional[Dict[str, Any]] = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Search YouTube videos through Social Fetch."""
    config = config or {}
    data, error = _fetch(
        "/v1/youtube/search",
        {
            "query": topic,
            "type": "videos",
            "uploadDate": _youtube_upload_date(from_date, to_date),
            "sortBy": "relevance",
        },
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"items": [], "error": error}
    items: List[Dict[str, Any]] = []
    for video in (
        list(data.get("videos") or [])
        + list(data.get("shorts") or [])
        + list(data.get("liveStreams") or [])
    ):
        if not isinstance(video, dict):
            continue
        if not _in_window(video.get("publishedAt"), from_date, to_date):
            continue
        video_id = str(video.get("id") or "")
        title = str(video.get("title") or "").strip()
        if not video_id or not title:
            continue
        channel = video.get("channel") if isinstance(video.get("channel"), dict) else {}
        description = str(video.get("description") or "").strip()
        items.append({
            "video_id": video_id,
            "title": title,
            "url": str(video.get("url") or f"https://www.youtube.com/watch?v={video_id}"),
            "channel_name": str(channel.get("name") or channel.get("handle") or ""),
            "date": _iso_date(video.get("publishedAt")),
            "engagement": {
                "views": _int(video.get("viewCount")),
                "likes": _int(video.get("likeCount")),
                "comments": _int(video.get("commentCount")),
            },
            "duration": video.get("durationSeconds"),
            "relevance": _relevance(topic, f"{title} {description}"),
            "why_relevant": f"YouTube: {title[:60]}",
            "description": description[:500],
        })
    items.sort(key=lambda item: item.get("engagement", {}).get("views") or 0, reverse=True)
    return {"items": items[:_depth_limit(depth)]}


def youtube_transcript(
    video_url: str,
    config: Optional[Dict[str, Any]] = None,
    *,
    language: Optional[str] = None,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Read a YouTube transcript through Social Fetch."""
    config = config or {}
    data, error = _fetch(
        "/v1/youtube/videos/transcript",
        {"url": video_url, "language": language},
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"transcript": "", "error": error}
    transcript = data.get("transcript")
    if not isinstance(transcript, dict):
        return {"transcript": "", "lookupStatus": data.get("lookupStatus")}
    return {
        "transcript": str(transcript.get("plainText") or ""),
        "language": str(transcript.get("languageCode") or ""),
        "lookupStatus": data.get("lookupStatus"),
    }


def search_tiktok(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    config: Optional[Dict[str, Any]] = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Search TikTok videos through Social Fetch."""
    config = config or {}
    data, error = _fetch(
        "/v1/tiktok/search",
        {
            "query": topic,
            "sortBy": "relevance",
            "datePosted": _tiktok_date_posted(from_date, to_date),
        },
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"items": [], "error": error}
    items: List[Dict[str, Any]] = []
    for video in data.get("videos") or []:
        if not isinstance(video, dict):
            continue
        if not _in_window(video.get("createdAt"), from_date, to_date):
            continue
        video_id = str(video.get("id") or "")
        text = str(video.get("caption") or "").strip()
        if not video_id:
            continue
        stats = video.get("stats") if isinstance(video.get("stats"), dict) else {}
        details = video.get("details") if isinstance(video.get("details"), dict) else {}
        author = details.get("author") if isinstance(details.get("author"), dict) else {}
        author_name = str(author.get("uniqueId") or author.get("unique_id") or "")
        url = str(video.get("url") or "")
        if not url and author_name:
            url = f"https://www.tiktok.com/@{author_name}/video/{video_id}"
        items.append({
            "video_id": video_id,
            "text": text,
            "url": url,
            "author_name": author_name,
            "date": _iso_date(video.get("createdAt")),
            "engagement": {
                "views": _optional_int(stats.get("views")),
                "likes": _int(stats.get("likes")),
                "comments": _int(stats.get("comments")),
                "shares": _int(stats.get("shares")),
            },
            "hashtags": [],
            "duration": _optional_int(video.get("durationMs")),
            "relevance": _relevance(topic, text),
            "why_relevant": f"TikTok: {text[:60]}" if text else f"TikTok: {topic}",
            "caption_snippet": "",
        })
    items.sort(key=lambda item: item.get("engagement", {}).get("views") or 0, reverse=True)
    return {"items": items[:_depth_limit(depth)]}


def tiktok_transcript(
    video_url: str,
    config: Optional[Dict[str, Any]] = None,
    *,
    language: Optional[str] = None,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Read a TikTok transcript through Social Fetch."""
    config = config or {}
    data, error = _fetch(
        "/v1/tiktok/videos/transcript",
        {"url": video_url, "language": language},
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"transcript": "", "error": error}
    transcript = data.get("transcript")
    if not isinstance(transcript, dict):
        return {"transcript": "", "lookupStatus": data.get("lookupStatus")}
    return {
        "transcript": str(transcript.get("content") or ""),
        "format": str(transcript.get("format") or ""),
        "lookupStatus": data.get("lookupStatus"),
    }


def search_instagram(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    config: Optional[Dict[str, Any]] = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Search Instagram Reels through Social Fetch."""
    config = config or {}
    data, error = _fetch(
        "/v2/instagram/reels/search",
        {"query": topic},
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"items": [], "error": error}
    items: List[Dict[str, Any]] = []
    for media in data.get("media") or []:
        if not isinstance(media, dict):
            continue
        if not _in_window(media.get("createdAt"), from_date, to_date):
            continue
        video_id = str(media.get("id") or "")
        text = str(media.get("caption") or "").strip()
        if not video_id:
            continue
        owner = media.get("owner") if isinstance(media.get("owner"), dict) else {}
        metrics = media.get("metrics") if isinstance(media.get("metrics"), dict) else {}
        items.append({
            "video_id": video_id,
            "text": text,
            "url": str(media.get("url") or ""),
            "author_name": str(owner.get("handle") or ""),
            "date": _iso_date(media.get("createdAt")),
            "engagement": {
                "views": _optional_int(metrics.get("playCount")),
                "likes": _int(metrics.get("likeCount")),
                "comments": _int(metrics.get("commentCount")),
            },
            "hashtags": [],
            "duration": media.get("durationSec"),
            "relevance": _relevance(topic, text),
            "why_relevant": f"Instagram: {text[:60]}" if text else f"Instagram: {topic}",
            "caption_snippet": "",
        })
    items.sort(key=lambda item: item.get("engagement", {}).get("likes") or 0, reverse=True)
    return {"items": items[:_depth_limit(depth)]}


def search_linkedin(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    config: Optional[Dict[str, Any]] = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Search LinkedIn posts through Social Fetch.

    Posts are returned in the shape ``linkedin.parse_linkedin_response`` reads.
    """
    config = config or {}
    data, error = _fetch(
        "/v1/linkedin/posts/search",
        {"query": topic, "datePosted": _linkedin_date_posted(from_date, to_date)},
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"posts": [], "error": error}
    posts: List[Dict[str, Any]] = []
    for post in data.get("posts") or []:
        if not isinstance(post, dict):
            continue
        if not _in_window(post.get("publishedAt"), from_date, to_date):
            continue
        text = str(post.get("text") or "").strip()
        if not text:
            continue
        author = post.get("author") if isinstance(post.get("author"), dict) else {}
        metrics = post.get("metrics") if isinstance(post.get("metrics"), dict) else {}
        posts.append({
            "id": str(post.get("id") or ""),
            "description": text,
            "url": str(post.get("url") or ""),
            "author": {
                "name": str(author.get("name") or ""),
                "url": str(author.get("profileUrl") or ""),
            },
            "datePublished": str(post.get("publishedAt") or ""),
            "likes": _int(metrics.get("reactions")),
            "comments": _int(metrics.get("comments")),
        })
    return {"posts": posts[:_depth_limit(depth)]}


def instagram_lookup(
    handle: str,
    config: Optional[Dict[str, Any]] = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Read one Instagram profile through Social Fetch."""
    config = config or {}
    clean = str(handle or "").strip().lstrip("@")
    if not clean:
        return {"profile": None, "error": "empty Instagram handle"}
    data, error = _fetch(
        f"/v2/instagram/profiles/{quote(clean, safe='')}",
        {},
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"profile": None, "error": error}
    profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
    return {"profile": profile, "lookupStatus": data.get("lookupStatus")}


def linkedin_lookup(
    profile_url: str,
    config: Optional[Dict[str, Any]] = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Read one LinkedIn profile through Social Fetch."""
    config = config or {}
    url = str(profile_url or "").strip()
    if not url:
        return {"profile": None, "error": "empty LinkedIn profile URL"}
    data, error = _fetch(
        "/v2/linkedin/profiles",
        {"url": url},
        config,
        deadline=deadline,
        cancel=cancel,
    )
    if data is None:
        return {"profile": None, "error": error}
    profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
    return {"profile": profile, "lookupStatus": data.get("lookupStatus")}


search_twitter = search_x
reddit_search = search_reddit
fetch_reddit_comments = reddit_comments
search_youtube_videos = search_youtube
search_tiktok_videos = search_tiktok
search_instagram_reels = search_instagram
search_linkedin_posts = search_linkedin
fetch_youtube_transcript = youtube_transcript
fetch_tiktok_transcript = tiktok_transcript
instagram_profile = instagram_lookup
linkedin_profile = linkedin_lookup
