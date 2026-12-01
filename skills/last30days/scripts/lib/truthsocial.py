"""Truth Social search via Mastodon-compatible API (requires bearer token).

Uses truthsocial.com/api/v2/search endpoint.
Requires TRUTHSOCIAL_TOKEN env var (bearer token from browser dev tools).
"""

import html
import math
import re
import sys
from typing import Any, Dict, List, Optional

from . import auth_safety, http, log

TRUTHSOCIAL_SEARCH_URL = "https://truthsocial.com/api/v2/search"

DEPTH_CONFIG = {
    "quick": 15,
    "default": 30,
    "deep": 60,
}


def _log(msg: str):
    log.source_log("TruthSocial", msg, tty_only=False)


def _strip_html(content: str) -> str:
    """Strip HTML tags from Truth Social post content and decode entities.

    Paragraph breaks become newlines like ``<br>`` does. Entities are decoded
    after the tags are removed, so escaped markup in the post text stays text.
    """
    text = re.sub(r'<br\s*/?>|</p>\s*<p[^>]*>', '\n', content)
    text = re.sub(r'<[^>]+>', '', text)
    return html.unescape(text).strip()


def _extract_core_subject(topic: str) -> str:
    """Extract core subject from verbose query for Truth Social search."""
    from .query import SOCIAL_NOISE, extract_core_subject
    return extract_core_subject(topic, noise=SOCIAL_NOISE)


def _parse_date(status: Dict[str, Any]) -> Optional[str]:
    """Parse date from Mastodon status to YYYY-MM-DD.

    Mastodon uses ISO 8601 format in created_at field.
    """
    val = status.get("created_at")
    if val and isinstance(val, str) and len(val) >= 10:
        return val[:10]
    return None


def search_truthsocial(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Search Truth Social via Mastodon-compatible API.

    Args:
        topic: Search topic
        from_date: Start date (YYYY-MM-DD)
        to_date: End date (YYYY-MM-DD)
        depth: 'quick', 'default', or 'deep'
        config: Config dict with TRUTHSOCIAL_TOKEN

    Returns:
        Dict with 'statuses' list from Mastodon API response.
    """
    config = config or {}
    raw_token = config.get("TRUTHSOCIAL_TOKEN", "")
    token, token_err = auth_safety.normalize_header_token(raw_token)
    if token_err:
        _log(f"Search failed: {token_err}")
        return {"statuses": [], "error": token_err}
    if not token:
        return {"statuses": [], "error": "Truth Social token not configured"}

    count = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    core_topic = _extract_core_subject(topic)

    _log(f"Searching for '{core_topic}' (depth={depth}, limit={count})")

    from urllib.parse import urlencode
    params = {
        "q": core_topic,
        "type": "statuses",
        "limit": str(min(count, 40)),
    }
    url = f"{TRUTHSOCIAL_SEARCH_URL}?{urlencode(params)}"

    try:
        response = http.request(
            "GET", url,
            headers={
                "Authorization": f"Bearer {token}",
                # Cloudflare 403s the skill's default User-Agent regardless of token validity (#909).
                # Reuse http.BROWSER_USER_AGENT, as the keyless Reddit path does.
                "User-Agent": http.BROWSER_USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": "https://truthsocial.com/",
            },
            timeout=30,
        )
    except http.HTTPError as e:
        if e.status_code == 401:
            _log("Token expired")
            return {"statuses": [], "error": "Truth Social token expired"}
        elif e.status_code == 403:
            _log("Access denied (Cloudflare)")
            return {"statuses": [], "error": "Truth Social access denied (Cloudflare)"}
        elif e.status_code == 429:
            _log("Rate limited")
            return {"statuses": [], "error": "Truth Social rate limited"}
        else:
            safe_err = auth_safety.scrub_secrets(str(e), (raw_token, token))
            _log(f"Search failed: {safe_err}")
            return {"statuses": [], "error": f"Truth Social search failed: {e.status_code}"}
    except Exception as e:
        safe_err = auth_safety.scrub_secrets(str(e), (raw_token, token))
        _log(f"Search failed: {type(e).__name__}: {safe_err}")
        return {"statuses": [], "error": f"{type(e).__name__}: {safe_err}"}

    statuses = response.get("statuses") if isinstance(response, dict) else None
    if not isinstance(statuses, list):
        return {"statuses": [], "error": "Truth Social returned an unexpected response"}
    _log(f"Found {len(statuses)} posts")
    return response


def _counter(value: Any) -> int:
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return 0
    try:
        count = int(value)
    except (ValueError, OverflowError):
        return 0
    return count if 0 <= count < 2**63 else 0


def parse_truthsocial_response(response: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse Mastodon API response into normalized item dicts.

    Returns:
        List of item dicts ready for normalization.
    """
    statuses = response.get("statuses") if isinstance(response, dict) else None
    if not isinstance(statuses, list):
        return []
    items = []

    for i, status in enumerate(statuses):
        if not isinstance(status, dict):
            continue
        content_html = status.get("content")
        if content_html is not None and not isinstance(content_html, str):
            continue
        text = _strip_html(content_html or "")

        account = status.get("account")
        if not isinstance(account, dict):
            account = {}
        handle = next(
            (account[key] for key in ("acct", "username")
             if isinstance(account.get(key), str) and account[key]),
            "",
        )
        name = account.get("display_name")
        display_name = name if isinstance(name, str) and name else handle

        url = status.get("url")
        if not isinstance(url, str):
            url = ""

        likes = _counter(status.get("favourites_count"))
        reposts = _counter(status.get("reblogs_count"))
        replies = _counter(status.get("replies_count"))

        date_str = _parse_date(status)

        # Relevance: position-based (search results are ranked by relevance)
        rank_score = max(0.3, 1.0 - (i * 0.02))
        engagement_boost = min(0.2, math.log1p(likes + reposts) / 40)
        relevance = min(1.0, rank_score * 0.7 + engagement_boost + 0.1)

        items.append({
            "handle": handle,
            "display_name": display_name,
            "text": text,
            "url": url,
            "date": date_str,
            "engagement": {
                "likes": likes,
                "reposts": reposts,
                "replies": replies,
            },
            "relevance": round(relevance, 2),
            "why_relevant": f"Truth Social: @{handle}: {text[:60]}" if text else f"Truth Social: {handle}",
        })

    return items
