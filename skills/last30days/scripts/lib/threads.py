"""Threads keyword search via ScrapeCreators API for /last30days.

Uses ScrapeCreators REST API to search Threads by keyword, extracting
engagement metrics (likes, replies) from short text posts.

Requires SCRAPECREATORS_API_KEY in config. Opt-in source via INCLUDE_SOURCES.
API docs: https://scrapecreators.com/docs
"""

import math
from typing import Any, Dict, List, Optional

from . import auth_safety, dates, http, log
from .relevance import token_overlap_relevance as _compute_relevance

SCRAPECREATORS_BASE = "https://api.scrapecreators.com/v1/threads"


def _sc_base() -> str:
    if SCRAPECREATORS_BASE != "https://api.scrapecreators.com/v1/threads":
        return SCRAPECREATORS_BASE
    from . import env
    return f"{env.get_scrapecreators_base_url()}/v1/threads"

DEPTH_CONFIG = {
    "quick":   {"results": 10},
    "default": {"results": 20},
    "deep":    {"results": 40},
}


def _log(msg: str):
    log.source_log("Threads", msg, tty_only=False)


def _extract_core_subject(topic: str) -> str:
    """Extract core subject from verbose query for Threads search.

    The ScrapeCreators Threads keyword endpoint only returns hits for short
    (1-2 word) queries; 3+ words or leaked boolean operators (the planner
    emits "A OR B") return zero. Strip boolean operators and cap to the two
    most salient words.
    """
    from .query import SOCIAL_NOISE, extract_core_subject
    core = extract_core_subject(topic, noise=SOCIAL_NOISE, max_words=2)
    return " ".join(core.rstrip("?!.").split()[:2])



def _parse_date(item: Dict[str, Any]) -> Optional[str]:
    """Parse date from Threads item to YYYY-MM-DD.

    Tries common timestamp fields in order: taken_at and create_time
    (unix timestamps in Meta APIs), then created_at, published_at, and
    date (ISO 8601 strings). dates.parse_date() handles both.
    """
    for key in ("taken_at", "create_time", "created_at", "published_at", "date"):
        val = item.get(key)
        if val is None:
            continue
        dt = dates.parse_date(str(val))
        if dt:
            return dt.strftime("%Y-%m-%d")
    return None


def _count(*values: Any) -> int:
    """Use the first valid count, including an explicit zero."""
    for value in values:
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, float) and not value.is_integer():
            continue
        try:
            count = int(value)
        except (ValueError, TypeError, OverflowError):
            continue
        if 0 <= count <= 2**63 - 1:
            return count
    return 0


def _parse_items(raw_items: List[Dict[str, Any]], core_topic: str) -> List[Dict[str, Any]]:
    """Parse raw Threads items into normalized dicts."""
    items = []
    for i, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            continue
        post_id = str(
            raw.get("id")
            or raw.get("pk")
            or raw.get("code")
            or f"TH{i + 1}"
        )
        text = raw.get("text") or raw.get("caption") or raw.get("content") or ""
        if isinstance(text, dict):
            text = text.get("text", "")

        user = raw.get("user") or raw.get("author") or {}
        if isinstance(user, dict):
            handle = user.get("username") or user.get("handle") or ""
            display_name = user.get("full_name") or user.get("displayName") or handle
        elif isinstance(user, str):
            handle = user
            display_name = user
        else:
            handle = ""
            display_name = ""

        info = raw.get("text_post_app_info")
        if not isinstance(info, dict):
            info = {}
        likes = _count(raw.get("like_count"), raw.get("likes"))
        replies = _count(raw.get("reply_count"), raw.get("replies"), info.get("direct_reply_count"))
        reposts = _count(raw.get("repost_count"), raw.get("reposts"), info.get("repost_count"))
        quotes = _count(raw.get("quote_count"), raw.get("quotes"), info.get("quote_count"))

        date_str = _parse_date(raw)

        code = raw.get("code") or raw.get("shortcode") or ""
        url = raw.get("url") or raw.get("share_url") or ""
        if not url and code:
            url = f"https://www.threads.net/post/{code}"
        elif not url and handle and post_id:
            url = f"https://www.threads.net/@{handle}/post/{post_id}"

        rank_score = max(0.3, 1.0 - (i * 0.02))
        engagement_boost = min(0.2, math.log1p(likes + reposts) / 40)
        text_relevance = _compute_relevance(core_topic, text)
        relevance = min(1.0, text_relevance * 0.5 + rank_score * 0.3 + engagement_boost + 0.1)

        items.append({
            "id": post_id,
            "handle": handle,
            "display_name": display_name,
            "text": text,
            "url": url,
            "date": date_str,
            "engagement": {
                "likes": likes,
                "replies": replies,
                "reposts": reposts,
                "quotes": quotes,
            },
            "relevance": round(relevance, 2),
            "why_relevant": f"Threads: @{handle}: {text[:60]}" if text else f"Threads: {handle}",
        })
    return items


def search_threads(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: str = None,
) -> Dict[str, Any]:
    """Search Threads via ScrapeCreators API.

    Args:
        topic: Search topic
        from_date: Start date (YYYY-MM-DD)
        to_date: End date (YYYY-MM-DD)
        depth: 'quick', 'default', or 'deep'
        token: ScrapeCreators API key

    Returns:
        Dict with 'items' list and optional 'error'.
    """
    raw_token = token
    clean_token, token_err = auth_safety.normalize_header_token(raw_token)
    if token_err:
        _log(f"ScrapeCreators error: {token_err}")
        return {"items": [], "error": token_err}
    if not clean_token:
        return {"items": [], "error": "No SCRAPECREATORS_API_KEY configured"}

    config = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    core_topic = _extract_core_subject(topic)

    _log(f"Searching for '{core_topic}' (depth={depth}, limit={config['results']})")

    try:
        data = http.get(
            f"{_sc_base()}/search",
            params={"query": core_topic},
            headers=http.scrapecreators_headers(clean_token),
            timeout=30,
            retries=2,
        )
    except Exception as e:
        safe_err = auth_safety.scrub_secrets(str(e), (raw_token, clean_token))
        _log(f"ScrapeCreators error: {type(e).__name__}: {safe_err}")
        return {"items": [], "error": f"{type(e).__name__}: {safe_err}"}

    raw_items = (
        data.get("items")
        or data.get("data")
        or data.get("threads")
        or data.get("posts")
        or data.get("search_results")
        or []
    )

    raw_items = raw_items[:config["results"]]

    items = _parse_items(raw_items, core_topic)

    in_range = [i for i in items if i["date"] and from_date <= i["date"] <= to_date]
    out_of_range = len(items) - len(in_range)
    if in_range:
        items = in_range
        if out_of_range:
            _log(f"Filtered {out_of_range} posts outside date range")
    else:
        _log(f"No posts within date range, keeping all {len(items)}")

    items.sort(key=lambda x: x["engagement"]["likes"], reverse=True)

    _log(f"Found {len(items)} Threads posts")
    return {"items": items}


def parse_threads_response(response: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse Threads search response to normalized format.

    Returns:
        List of item dicts ready for normalization.
    """
    return response.get("items", [])
