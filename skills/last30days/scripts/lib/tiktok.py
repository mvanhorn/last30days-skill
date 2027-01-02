"""TikTok search via ScrapeCreators API for /last30days.

Uses ScrapeCreators REST API to search TikTok by keyword, extract engagement
metrics (views, likes, comments, shares), and fetch video transcripts.

Requires SCRAPECREATORS_API_KEY in config. 100 free API calls, then PAYG.
API docs: https://scrapecreators.com/docs

When the key is missing or ScrapeCreators returns 402, search_and_enrich
falls back to web discovery + yt-dlp (lib.shortform_oss).
"""

import math
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Set

from . import dates, http, log
from .captions import limit_words, prepare_shortform_captions, transcript_text
from .normalize import select_text_comments

SCRAPECREATORS_BASE = "https://api.scrapecreators.com/v1/tiktok"


def _sc_base() -> str:
    if SCRAPECREATORS_BASE != "https://api.scrapecreators.com/v1/tiktok":
        return SCRAPECREATORS_BASE
    from . import env
    return f"{env.get_scrapecreators_base_url()}/v1/tiktok"


def _sc_root() -> str:
    from . import env
    return env.get_scrapecreators_base_url()

DEPTH_CONFIG = {
    "quick":   {"results_per_page": 10, "max_captions": 3},
    "default": {"results_per_page": 20, "max_captions": 5},
    "deep":    {"results_per_page": 40, "max_captions": 8},
}

CAPTION_MAX_WORDS = 500

BUDGET_ERROR = "TikTok timed out: research budget exhausted or cancelled"

from .query import infer_query_intent
from .relevance import token_overlap_relevance as _compute_relevance


def _check_budget(deadline: float | None, cancel: threading.Event | None) -> None:
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        raise http.DeadlineExceeded()


def _extract_core_subject(topic: str) -> str:
    """Extract core subject from verbose query for TikTok search."""
    from .query import VIRAL_NOISE, extract_core_subject
    return extract_core_subject(topic, noise=VIRAL_NOISE)


def expand_tiktok_queries(topic: str, depth: str) -> List[str]:
    """Generate multiple TikTok search queries from a topic.

    Mirrors reddit.py's expand_reddit_queries() pattern:
    1. Extract core subject (strip noise words)
    2. Include original topic if different from core
    3. Add intent-specific OR-joined content-type variants
    4. Cap by depth: 1 for quick, 2 for default, 3 for deep

    Returns 1-3 query strings depending on depth.
    """
    core = _extract_core_subject(topic)
    queries = [core]

    original_clean = topic.strip().rstrip('?!.')
    if core.lower() != original_clean.lower() and len(original_clean.split()) <= 8:
        queries.append(original_clean)

    qtype = infer_query_intent(topic)

    if qtype in ("breaking_news", "opinion"):
        queries.append(f"{core} edit OR reaction OR trend")
    elif qtype == "product":
        queries.append(f"{core} review OR haul OR unboxing")
    elif qtype == "comparison":
        queries.append(f"{core} vs OR compared OR which is better")
    elif qtype == "how_to":
        queries.append(f"{core} tutorial OR hack OR tip")
    else:
        queries.append(f"{core} edit OR reaction OR trend")

    if depth == "deep":
        queries.append(f"{core} viral OR fyp OR trending")

    caps = {"quick": 1, "default": 2, "deep": 3}
    cap = caps.get(depth, 2)
    return queries[:cap]


def _log(msg: str):
    log.source_log("TikTok", msg, tty_only=False)


def _parse_date(item: Dict[str, Any]) -> Optional[str]:
    """Parse date from ScrapeCreators TikTok item to YYYY-MM-DD."""
    ts = item.get("create_time")
    if ts:
        try:
            return dates.timestamp_to_date(int(ts))
        except (ValueError, TypeError):
            pass
    return None


def _opt_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _parse_items(raw_items: List[Dict[str, Any]], core_topic: str) -> List[Dict[str, Any]]:
    """Parse raw TikTok items into normalized dicts."""
    items = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        video_id = str(raw.get("aweme_id", ""))
        text = str(raw.get("desc") or "")

        stats = raw.get("statistics") if isinstance(raw.get("statistics"), dict) else {}
        play_count = _opt_int(stats.get("play_count"))
        digg_count = _opt_int(stats.get("digg_count"))
        comment_count = _opt_int(stats.get("comment_count"))
        share_count = _opt_int(stats.get("share_count"))

        author_raw = raw.get("author")
        if isinstance(author_raw, dict):
            author_name = str(author_raw.get("unique_id") or "")
        elif isinstance(author_raw, str):
            author_name = author_raw
        else:
            author_name = ""

        share_url = str(raw.get("share_url") or "")
        raw_extra = raw.get("text_extra")
        text_extra = raw_extra if isinstance(raw_extra, list) else []
        hashtag_names = [t.get("hashtag_name", "") for t in text_extra
                         if isinstance(t, dict) and t.get("hashtag_name")]

        video_raw = raw.get("video")
        duration = video_raw.get("duration") if isinstance(video_raw, dict) else None

        date_str = _parse_date(raw)

        relevance = _compute_relevance(core_topic, text, hashtag_names)

        url = share_url.split("?")[0] if share_url else ""
        if not url and author_name and video_id:
            url = f"https://www.tiktok.com/@{author_name}/video/{video_id}"

        items.append({
            "video_id": video_id,
            "text": text,
            "url": url,
            "author_name": author_name,
            "date": date_str,
            "engagement": {
                "views": play_count,
                "likes": digg_count,
                "comments": comment_count,
                "shares": share_count,
            },
            "hashtags": hashtag_names,
            "duration": duration,
            "relevance": relevance,
            "why_relevant": f"TikTok: {text[:60]}" if text else f"TikTok: {core_topic}",
            "caption_snippet": "",
        })
    return items


def _hashtag_search(
    hashtag: str,
    token: str,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> List[Dict[str, Any]]:
    """Search TikTok by hashtag via ScrapeCreators.

    Args:
        hashtag: Hashtag name (without #)
        token: ScrapeCreators API key

    Returns:
        List of raw TikTok item dicts (aweme_info format).
    """
    _check_budget(deadline, cancel)
    _log(f"Hashtag search: #{hashtag}")
    try:
        data = http.get(
            f"{_sc_base()}/search/hashtag",
            params={"hashtag": hashtag},
            headers=http.scrapecreators_headers(token),
            timeout=30,
            retries=2,
            deadline_monotonic=deadline,
            cancel=cancel,
        )
    except http.DeadlineExceeded:
        raise
    except Exception as e:
        _log(f"Hashtag search error for #{hashtag}: {e}")
        return []

    if not isinstance(data, dict):
        return []
    raw_items = data.get("aweme_list") or data.get("data") or []
    if not isinstance(raw_items, list):
        return []
    _log(f"  -> {len(raw_items)} results for #{hashtag}")
    return raw_items


def _profile_videos(
    handle: str,
    token: str,
    count: int = 10,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> List[Dict[str, Any]]:
    """Fetch a TikTok creator's recent videos via ScrapeCreators.

    Args:
        handle: TikTok username (without @)
        token: ScrapeCreators API key
        count: Max videos to return

    Returns:
        List of raw TikTok item dicts (aweme_info format).
    """
    _check_budget(deadline, cancel)
    _log(f"Profile videos: @{handle}")
    profile_url = f"{_sc_root()}/v3/tiktok/profile/videos"
    try:
        data = http.get(
            profile_url,
            params={"handle": handle, "sort_by": "latest"},
            headers=http.scrapecreators_headers(token),
            timeout=30,
            retries=2,
            deadline_monotonic=deadline,
            cancel=cancel,
        )
    except http.DeadlineExceeded:
        raise
    except Exception as e:
        _log(f"Profile videos error for @{handle}: {e}")
        return []

    if not isinstance(data, dict):
        return []
    raw_items = data.get("aweme_list") or data.get("data") or []
    if not isinstance(raw_items, list):
        return []
    _log(f"  -> {len(raw_items)} videos from @{handle}")
    return raw_items[:count]


def search_tiktok(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: str = None,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> Dict[str, Any]:
    """Search TikTok via ScrapeCreators API.

    Args:
        topic: Search topic
        from_date: Start date (YYYY-MM-DD)
        to_date: End date (YYYY-MM-DD)
        depth: 'quick', 'default', or 'deep'
        token: ScrapeCreators API key

    Returns:
        Dict with 'items' list and optional 'error'.
    """
    if not token:
        return {"items": [], "error": "No SCRAPECREATORS_API_KEY configured"}

    _check_budget(deadline, cancel)
    config = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    core_topic = _extract_core_subject(topic)

    _log(f"Searching TikTok for '{core_topic}' (depth={depth}, count={config['results_per_page']})")

    try:
        data = http.get(
            f"{_sc_base()}/search/keyword",
            params={"query": core_topic, "sort_by": "relevance"},
            headers=http.scrapecreators_headers(token),
            timeout=30,
            retries=2,
            deadline_monotonic=deadline,
            cancel=cancel,
        )
    except http.DeadlineExceeded:
        raise
    except Exception as e:
        _log(f"ScrapeCreators error: {e}")
        return {"items": [], "error": f"{type(e).__name__}: {e}"}

    if not isinstance(data, dict):
        return {"items": [], "error": "TikTok returned unexpected non-object response"}
    raw_entries = data.get("search_item_list") or data.get("data") or []
    if not isinstance(raw_entries, list):
        raw_entries = []
    raw_items = []
    for entry in raw_entries:
        if isinstance(entry, dict):
            info = entry.get("aweme_info", entry)
            if isinstance(info, dict):
                raw_items.append(info)

    raw_items = raw_items[:config["results_per_page"]]

    items = _parse_items(raw_items, core_topic)

    in_range = [i for i in items if i["date"] and from_date <= i["date"] <= to_date]
    out_of_range = len(items) - len(in_range)
    if in_range:
        items = in_range
        if out_of_range:
            _log(f"Filtered {out_of_range} videos outside date range")
    else:
        items = _filter_by_window(items, from_date, to_date, "keyword search")

    items.sort(key=lambda x: x.get("engagement", {}).get("views") or 0, reverse=True)

    _log(f"Found {len(items)} TikTok videos")
    return {"items": items}


def fetch_captions(
    video_items: List[Dict[str, Any]],
    token: str,
    depth: str = "default",
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> Dict[str, str]:
    """Fetch transcripts for top N TikTok videos via ScrapeCreators.

    Strategy:
    1. Use the 'text' field (video description) as baseline caption
    2. For top N, call /video/transcript for spoken-word captions

    Args:
        video_items: Items from search_tiktok()
        token: ScrapeCreators API key
        depth: Depth level for caption limit

    Returns:
        Dict mapping video_id -> caption text (truncated to 500 words).
        Captions are also attached to items as they arrive, even if a later
        request raises DeadlineExceeded.
    """
    config = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    max_captions = config["max_captions"]

    if not video_items or not token:
        return {}

    top_items = video_items[:max_captions]
    _log(f"Enriching captions for {len(top_items)} videos")

    captions, pending = prepare_shortform_captions(top_items, CAPTION_MAX_WORDS)
    work_items = [item for item in pending if item.get("url")]
    stop = threading.Event()

    def _fetch_one_caption(vid: str, url: str) -> str:
        if stop.is_set():
            raise http.DeadlineExceeded()
        _check_budget(deadline, cancel)
        try:
            with http.capture_failures() as _tf:
                data = http.get(
                    f"{_sc_base()}/video/transcript",
                    params={"url": url},
                    headers=http.scrapecreators_headers(token),
                    timeout=15,
                    retries=1,
                    deadline_monotonic=deadline,
                    cancel=cancel,
                )
            if not isinstance(data, dict):
                return ""
            transcript = transcript_text(data.get("transcript")) or transcript_text(
                data.get("transcript_with_timestamp")
            )
            if transcript:
                return limit_words(transcript, CAPTION_MAX_WORDS)
        except http.DeadlineExceeded:
            stop.set()
            raise
        except Exception as e:
            _log(f"Transcript fetch failed for {vid}: {e}")
        return ""

    if work_items:
        _check_budget(deadline, cancel)
        from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

        timed_out = False
        executor = ThreadPoolExecutor(max_workers=min(4, len(work_items)))
        try:
            futures = {
                http.submit_with_context(
                    executor, _fetch_one_caption, item["video_id"], item.get("url", ""),
                ): item
                for item in work_items
            }
            pending_futures = set(futures)
            while pending_futures:
                _check_budget(deadline, cancel)
                remaining = (
                    0.05
                    if deadline is None
                    else max(0.0, min(0.05, deadline - time.monotonic()))
                )
                done, pending_futures = wait(
                    pending_futures, timeout=remaining, return_when=FIRST_COMPLETED,
                )
                deadline_hit = False
                for future in done:
                    item = futures[future]
                    try:
                        transcript = future.result()
                    except http.DeadlineExceeded:
                        deadline_hit = True
                        stop.set()
                        continue
                    if transcript:
                        captions[item["video_id"]] = transcript
                        item["caption_snippet"] = transcript
                        item["caption_is_transcript"] = True
                if deadline_hit:
                    timed_out = True
                    raise http.DeadlineExceeded()
                _check_budget(deadline, cancel)
        except http.DeadlineExceeded:
            timed_out = True
            stop.set()
            raise
        finally:
            executor.shutdown(wait=not timed_out, cancel_futures=timed_out)

    got = sum(1 for v in captions.values() if v)
    _log(f"Got captions for {got}/{len(top_items)} videos")
    return captions


def _filter_by_window(
    items: List[Dict[str, Any]], from_date: str, to_date: str, source: str,
) -> List[Dict[str, Any]]:
    kept = [item for item in items if not item["date"] or from_date <= item["date"] <= to_date]
    dropped = len(items) - len(kept)
    if dropped:
        _log(f"Filtered {dropped} videos outside date range for {source}")
    return kept


def search_and_enrich(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: str = None,
    hashtags: List[str] | None = None,
    creators: List[str] | None = None,
    config: Dict[str, Any] | None = None,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> Dict[str, Any]:
    """Full TikTok search: find videos, then fetch captions for top results.

    Uses expand_tiktok_queries() to generate multiple search queries,
    runs ScrapeCreators for each, and merges/deduplicates results by video ID.
    Falls back to web discovery + yt-dlp when the key is missing or 402s.

    Args:
        topic: Search topic (raw topic, not planner's narrowed query)
        from_date: Start date (YYYY-MM-DD)
        to_date: End date (YYYY-MM-DD)
        depth: 'quick', 'default', or 'deep'
        token: ScrapeCreators API key
        hashtags: Optional list of TikTok hashtags to search (without #)
        creators: Optional list of TikTok creator handles to fetch videos from
        config: Optional env config (discovery keys for the OSS fallback)
        deadline: Shared monotonic deadline for search and enrichment
        cancel: Optional research cancellation event

    Returns:
        Dict with 'items' list. Each item has a 'caption_snippet' field.
    """
    from . import shortform_oss

    core_topic = _extract_core_subject(topic)
    seen_ids: Set[str] = set()
    items: List[Dict[str, Any]] = []
    last_error = None

    try:
        if hashtags and token:
            for hashtag in hashtags:
                raw_items = _hashtag_search(hashtag, token, deadline=deadline, cancel=cancel)
                parsed = _parse_items(raw_items, core_topic)
                for item in _filter_by_window(parsed, from_date, to_date, f"#{hashtag}"):
                    vid = item.get("video_id", "")
                    if vid and vid not in seen_ids:
                        seen_ids.add(vid)
                        items.append(item)

        if creators and token:
            for creator in creators:
                raw_items = _profile_videos(creator, token, deadline=deadline, cancel=cancel)
                parsed = _parse_items(raw_items, core_topic)
                for item in _filter_by_window(parsed, from_date, to_date, f"@{creator}"):
                    vid = item.get("video_id", "")
                    if vid and vid not in seen_ids:
                        seen_ids.add(vid)
                        items.append(item)

        if token:
            queries = expand_tiktok_queries(topic, depth)
            for q in queries:
                search_result = search_tiktok(
                    q, from_date, to_date, depth, token, deadline=deadline, cancel=cancel,
                )
                if search_result.get("error"):
                    last_error = search_result["error"]
                for item in search_result.get("items", []):
                    vid = item.get("video_id", "")
                    if vid and vid not in seen_ids:
                        seen_ids.add(vid)
                        items.append(item)
    except http.DeadlineExceeded:
        last_error = BUDGET_ERROR

    items.sort(key=lambda x: x.get("engagement", {}).get("views") or 0, reverse=True)

    from_oss = False
    if not items and (not token or shortform_oss.credits_exhausted(last_error)):
        cfg = config
        if cfg is None:
            from . import env as envmod
            cfg = envmod.get_config()
        oss = shortform_oss.search(
            "tiktok", topic, from_date, to_date, depth, cfg, creators=creators,
            deadline=deadline, cancel=cancel,
        )
        items = oss.get("items") or []
        from_oss = bool(items)
        if from_oss:
            last_error = None
        elif not last_error:
            last_error = oss.get("error")

    if not items:
        return {"items": [], "error": last_error}

    if not from_oss and last_error != BUDGET_ERROR:
        try:
            fetch_captions(items, token, depth, deadline=deadline, cancel=cancel)
        except http.DeadlineExceeded:
            last_error = BUDGET_ERROR

    return {"items": items, "error": last_error}


def parse_tiktok_response(response: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse TikTok search response to normalized format.

    Returns:
        List of item dicts ready for normalization.
    """
    if not isinstance(response, dict):
        return []
    items = response.get("items")
    return items if isinstance(items, list) else []


def _tiktok_total_engagement(item: Dict[str, Any]) -> int:
    """Total engagement for ranking which posts deserve comment enrichment."""
    eng = item.get("engagement", {})
    return (eng.get("views", 0) or 0) + (eng.get("likes", 0) or 0) + (eng.get("comments", 0) or 0)


def enrich_with_comments(
    items: List[Dict[str, Any]],
    token: str,
    max_posts: int = 3,
    max_comments: int = 5,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
    public: bool = False,
) -> List[Dict[str, Any]]:
    """Enrich top TikTok posts with comment data from ScrapeCreators.

    With ``public=True`` the comments come from TikTok's public web comment
    endpoint instead: free, no key, same comment shape.

    For the top N posts by engagement, fetches comments via the SC API
    and attaches them as a ``top_comments`` field on each item. Mirrors
    youtube_yt.enrich_with_comments.

    Args:
        items: TikTok items from search_tiktok()
        token: ScrapeCreators API key
        max_posts: How many posts to enrich with comments
        max_comments: Max comments to keep per post

    Returns:
        Items list (mutated in place) with top_comments added to enriched items.
        Raises DeadlineExceeded on a budget stop; collected comments remain attached.
    """
    if not items or max_posts <= 0 or not (token or public):
        return items
    fetch = _fetch_public_comments if public else _fetch_post_comments

    _check_budget(deadline, cancel)
    ranked = sorted(items, key=_tiktok_total_engagement, reverse=True)
    top_items = ranked[:max_posts]
    _log(f"Enriching comments for {len(top_items)} TikTok posts")

    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout, as_completed

    def _enrich_one(post_url: str, creator: str) -> List[Dict[str, Any]]:
        if not post_url:
            return []
        try:
            return fetch(
                post_url, token, max_comments, deadline=deadline, cancel=cancel,
                creator=creator,
            ) or []
        except http.DeadlineExceeded:
            raise
        except Exception as exc:
            _log(f"Comment enrichment failed for {post_url}: {exc}")
        return []

    enriched_count = 0
    executor = ThreadPoolExecutor(max_workers=min(4, len(top_items)))
    timed_out = False
    try:
        futures = {
            http.submit_with_context(
                executor, _enrich_one, item.get("url", ""), str(item.get("author_name") or ""),
            ): item
            for item in top_items
        }
        wait_timeout = max(0.0, deadline - time.monotonic()) if deadline is not None else None
        for future in as_completed(futures, timeout=wait_timeout):
            comments = future.result()
            _check_budget(deadline, cancel)
            if comments:
                futures[future]["top_comments"] = comments
                enriched_count += 1
    except FuturesTimeout as exc:
        timed_out = True
        raise http.DeadlineExceeded() from exc
    except http.DeadlineExceeded:
        timed_out = True
        raise
    finally:
        executor.shutdown(wait=not timed_out, cancel_futures=timed_out)

    _log(f"Enriched {enriched_count}/{len(top_items)} posts with comments")
    return items


def _fetch_post_comments(
    post_url: str,
    token: str,
    max_comments: int = 5,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
    creator: str = "",
) -> List[Dict[str, Any]]:
    """Fetch comments for a single TikTok post via ScrapeCreators.

    SC endpoint: GET /v1/tiktok/video/comments?url=<video_url>
    Response shape: { comments: [{text, user.nickname, digg_count, create_time, ...}], cursor, total }

    Args:
        post_url: Canonical TikTok post URL (share_url form works)
        token: ScrapeCreators API key
        max_comments: Maximum comments to return

    Returns:
        List of comment dicts with author, text, digg_count (likes), date.
        Empty list on provider errors; DeadlineExceeded propagates to the lane.
    """
    _check_budget(deadline, cancel)
    try:
        data = http.get(
            f"{_sc_base()}/video/comments",
            params={"url": post_url, "trim": "true"},
            headers=http.scrapecreators_headers(token),
            timeout=30,
            retries=2,
            deadline_monotonic=deadline,
            cancel=cancel,
        )
    except http.DeadlineExceeded:
        raise
    except Exception as exc:
        _log(f"Comment fetch error for {post_url}: {exc}")
        return []

    raw_comments = (data.get("comments") or data.get("data")) if isinstance(data, dict) else None
    return _normalize_comments(raw_comments, max_comments, creator)


_PUBLIC_COMMENTS_URL = "https://www.tiktok.com/api/comment/list/"
_POST_ID_RE = re.compile(r"/(?:video|photo)/(\d{8,})")


def _fetch_public_comments(
    post_url: str,
    _token: str = "",
    max_comments: int = 5,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
    creator: str = "",
) -> List[Dict[str, Any]]:
    """Top comments for one post from TikTok's public web endpoint, no key.

    Same shape as ``_fetch_post_comments``. Empty list on any provider error;
    DeadlineExceeded propagates to the lane.
    """
    m = _POST_ID_RE.search(post_url or "")
    if not m:
        return []
    _check_budget(deadline, cancel)
    try:
        with http.capture_failures():
            data = http.get(
                _PUBLIC_COMMENTS_URL,
                params={"aweme_id": m.group(1), "count": 20, "cursor": 0, "aid": 1988},
                headers={"User-Agent": http.BROWSER_USER_AGENT, "Referer": "https://www.tiktok.com/"},
                timeout=10,
                retries=1,
                deadline_monotonic=deadline,
                cancel=cancel,
            )
    except http.DeadlineExceeded:
        raise
    except Exception as exc:
        _log(f"Public comment fetch error for {post_url}: {exc}")
        return []
    raw_comments = data.get("comments") if isinstance(data, dict) else None
    return _normalize_comments(raw_comments, max_comments, creator)


def _normalize_comments(
    raw_comments: object, max_comments: int, creator: str,
) -> List[Dict[str, Any]]:
    """TikTok comment payloads (ScrapeCreators or the public endpoint, same
    field names) to the ``top_comments`` shape, most liked first."""
    out: List[Dict[str, Any]] = []
    for c, text in select_text_comments(raw_comments, max_comments, like_key="digg_count"):
        user = c.get("user") if isinstance(c.get("user"), dict) else {}
        author = user.get("unique_id") or user.get("nickname") or ""
        create_time = c.get("create_time")
        date_str = ""
        if create_time:
            try:
                date_str = dates.timestamp_to_date(int(create_time)) or ""
            except (ValueError, TypeError):
                date_str = ""
        out.append({
            "author": author,
            "text": text[:400],
            "digg_count": c.get("digg_count", 0) or 0,
            "date": date_str,
        })
        handle = str(user.get("unique_id") or "").strip().lstrip("@").lower()
        owner = str(creator or "").strip().lstrip("@").lower()
        if handle and owner:
            out[-1]["is_uploader"] = handle == owner
    return out
