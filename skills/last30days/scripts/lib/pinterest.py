"""Pinterest search via ScrapeCreators API for /last30days.

Uses ScrapeCreators REST API to search Pinterest by keyword, extract
engagement metrics (saves, comments), and return pin descriptions.

Requires SCRAPECREATORS_API_KEY in config. 100 free API calls, then PAYG.
API docs: https://scrapecreators.com/docs
"""

import email.utils
import re
import sys
from typing import Any, Dict, List, Optional, Set

from . import auth_safety, dates, http, log

SCRAPECREATORS_BASE = "https://api.scrapecreators.com/v1/pinterest"


def _sc_base() -> str:
    if SCRAPECREATORS_BASE != "https://api.scrapecreators.com/v1/pinterest":
        return SCRAPECREATORS_BASE
    from . import env
    return f"{env.get_scrapecreators_base_url()}/v1/pinterest"

# Depth configurations: how many results to fetch
DEPTH_CONFIG = {
    "quick":   {"results_per_page": 10},
    "default": {"results_per_page": 20},
    "deep":    {"results_per_page": 40},
}

from .relevance import token_overlap_relevance as _compute_relevance


def _extract_core_subject(topic: str) -> str:
    """Extract core subject from verbose query for Pinterest search."""
    from .query import VIRAL_NOISE, extract_core_subject
    return extract_core_subject(topic, noise=VIRAL_NOISE)


def _log(msg: str):
    log.source_log("Pinterest", msg, tty_only=False)


def _pin_date(raw: Dict[str, Any]) -> Optional[str]:
    """YYYY-MM-DD from a pin's created_at, or None when unreadable."""
    value = raw.get("created_at") or raw.get("created") or raw.get("taken_at")
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        # Epoch seconds only; 8-digit numbers are dates, not timestamps.
        if not 1_000_000_000 <= value < 10_000_000_000:
            return None
        return dates.timestamp_to_date(value)
    parsed = dates.parse_date(str(value))
    if parsed is None:
        try:
            parsed = email.utils.parsedate_to_datetime(str(value))
        except (TypeError, ValueError):
            return None
    return parsed.date().isoformat() if parsed else None


def _parse_items(raw_items: List[Dict[str, Any]], core_topic: str) -> List[Dict[str, Any]]:
    """Parse raw Pinterest items into normalized dicts.

    Pinterest pins are visual content with descriptions. Saves are the
    primary engagement signal (analogous to upvotes/likes on other platforms).
    """
    items = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue

        pin_id = str(raw.get("id", raw.get("pin_id", "")))
        description = str(raw.get("description") or raw.get("title") or "")

        # Engagement metrics - saves are the primary signal
        save_count = raw.get("save_count") or raw.get("saves") or raw.get("repin_count") or 0
        comment_count = raw.get("comment_count") or raw.get("comments") or 0

        # Author info
        pinner = raw.get("pinner") or raw.get("creator") or raw.get("user") or {}
        if isinstance(pinner, dict):
            author_name = pinner.get("username") or pinner.get("full_name") or ""
        elif isinstance(pinner, str):
            author_name = pinner
        else:
            author_name = ""

        # URL
        url = raw.get("link") or raw.get("url") or ""
        if not url and pin_id:
            url = f"https://www.pinterest.com/pin/{pin_id}/"

        # Board info (container for pins)
        board = raw.get("board") or {}
        board_name = board.get("name", "") if isinstance(board, dict) else ""

        # Compute relevance
        relevance = _compute_relevance(core_topic, description, [])

        items.append({
            "pin_id": pin_id,
            "description": description,
            "url": url,
            "author": author_name,
            "board": board_name,
            "date": _pin_date(raw),
            "engagement": {
                "saves": save_count,
                "comments": comment_count,
            },
            "relevance": relevance,
            "why_relevant": f"Pinterest: {description[:60]}" if description else f"Pinterest: {core_topic}",
        })
    return items


def parse_pinterest_response(response: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse Pinterest search response to normalized format.

    Returns:
        List of item dicts ready for normalization.
    """
    return response.get("items", [])


def search_pinterest(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: str = None,
) -> Dict[str, Any]:
    """Search Pinterest via ScrapeCreators API.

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

    _log(f"Searching Pinterest for '{core_topic}' (depth={depth}, count={config['results_per_page']})")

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

    # Extract items from response - try common SC response shapes
    raw_items = data.get("pins") or data.get("results") or data.get("data") or data.get("items") or []

    # Limit to configured count
    raw_items = raw_items[:config["results_per_page"]]

    # Parse items
    items = _parse_items(raw_items, core_topic)

    # Drop pins dated outside the window; undated pins stay (as elsewhere).
    if from_date or to_date:
        kept = []
        dropped = 0
        for item in items:
            day = item.get("date")
            if day and ((from_date and day < from_date) or (to_date and day > to_date)):
                dropped += 1
                continue
            kept.append(item)
        if dropped:
            _log(f"Filtered {dropped} pins outside date range")
        items = kept

    # Sort by saves descending (primary engagement signal)
    items.sort(key=lambda x: x["engagement"]["saves"], reverse=True)

    _log(f"Found {len(items)} Pinterest pins")
    return {"items": items}
