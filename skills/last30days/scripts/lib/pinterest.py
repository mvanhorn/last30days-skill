"""Pinterest search via ScrapeCreators API for /last30days.

Uses ScrapeCreators REST API to search Pinterest by keyword, extract
engagement metrics (saves, comments), and return pin descriptions.

Requires SCRAPECREATORS_API_KEY in config. 100 free API calls, then PAYG.
API docs: https://scrapecreators.com/docs
"""

from datetime import timezone
from email.utils import parsedate_to_datetime
import math
import threading
import time
from typing import Any, Dict, List, Optional

from . import auth_safety, dates, http, log

SCRAPECREATORS_BASE = "https://api.scrapecreators.com/v1/pinterest"


def _sc_base() -> str:
    if SCRAPECREATORS_BASE != "https://api.scrapecreators.com/v1/pinterest":
        return SCRAPECREATORS_BASE
    from . import env
    return f"{env.get_scrapecreators_base_url()}/v1/pinterest"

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


def _created_day(value: Any) -> Optional[str]:
    """Read a pin's UTC day, including Pinterest's RFC 2822 timestamps."""
    published = dates.parse_date(value)
    if published:
        return published.date().isoformat()
    if not isinstance(value, str):
        return None
    try:
        published = parsedate_to_datetime(value)
        if published.tzinfo is not None:
            published = published.astimezone(timezone.utc)
        return published.date().isoformat()
    except (ValueError, TypeError, OverflowError):
        return None


def _to_int(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, float) and not math.isfinite(val):
        return 0
    try:
        return int(val)
    except (TypeError, ValueError, OverflowError):
        return 0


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

        save_count = _to_int(raw.get("save_count") or raw.get("saves") or raw.get("repin_count") or 0)
        comment_count = _to_int(raw.get("comment_count") or raw.get("comments") or 0)

        pinner = raw.get("pinner") or raw.get("creator") or raw.get("user") or {}
        if isinstance(pinner, dict):
            author_name = pinner.get("username") or pinner.get("full_name") or ""
        elif isinstance(pinner, str):
            author_name = pinner
        else:
            author_name = ""

        url = raw.get("link") or raw.get("url") or ""
        if not url and pin_id:
            url = f"https://www.pinterest.com/pin/{pin_id}/"

        board = raw.get("board") or {}
        board_name = board.get("name", "") if isinstance(board, dict) else ""

        relevance = _compute_relevance(core_topic, description, [])

        items.append({
            "pin_id": pin_id,
            "date": _created_day(raw.get("created_at")),
            "description": description,
            "url": url,
            "author": author_name,
            "board": board_name,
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
    if not isinstance(response, dict):
        return []
    items = response.get("items")
    return items if isinstance(items, list) else []


def search_pinterest(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: str = None,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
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
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return {"items": [], "error": "Pinterest search cancelled or deadline exceeded"}

    config = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    core_topic = _extract_core_subject(topic)

    _log(f"Searching Pinterest for '{core_topic}' (depth={depth}, count={config['results_per_page']})")

    req_kwargs: Dict[str, Any] = {
        "params": {"query": core_topic},
        "headers": http.scrapecreators_headers(clean_token),
        "timeout": 30,
        "retries": 2,
    }
    if deadline is not None:
        req_kwargs["deadline_monotonic"] = deadline
    if cancel is not None:
        req_kwargs["cancel"] = cancel

    try:
        data = http.get(f"{_sc_base()}/search", **req_kwargs)
    except Exception as e:
        safe_err = auth_safety.scrub_secrets(str(e), (raw_token, clean_token))
        _log(f"ScrapeCreators error: {type(e).__name__}: {safe_err}")
        return {"items": [], "error": f"{type(e).__name__}: {safe_err}"}

    if not isinstance(data, dict):
        return {"items": [], "error": "Pinterest returned unexpected non-object response"}
    raw_items = data.get("pins") or data.get("results") or data.get("data") or data.get("items") or []
    if not isinstance(raw_items, list):
        raw_items = []

    items = [
        item for item in _parse_items(raw_items, core_topic)
        if item["date"] is None or from_date <= item["date"] <= to_date
    ][:config["results_per_page"]]

    items.sort(key=lambda x: x["engagement"]["saves"], reverse=True)

    _log(f"Found {len(items)} Pinterest pins")
    return {"items": items}
