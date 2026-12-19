"""Optional DataForTok hydration for TikTok post URLs in the keyless lane.

When ``DATAFORTOK_API_KEY`` is set, ``shortform_oss.enrich_urls`` reads each
discovered TikTok video URL through DataForTok's video endpoint
(``POST /v1/tiktok/video?wait=true``) before trying yt-dlp, so a TikTok that
blocks yt-dlp's extractor still yields views, likes, comments, shares,
caption and post date. URLs DataForTok does not answer for go on to yt-dlp
as before. Discovery (finding the URLs) is unchanged.

DataForTok API docs: https://datafortok.com/docs

Behavior:
- One request per URL, a few at a time, each bounded by the run's deadline.
- ``Idempotency-Key`` is derived from the video id, so a repeat of the same
  video within 24 hours returns the first job instead of a new charge.
- A deleted or private video comes back as a succeeded job with
  ``unavailable.reason`` and no results; it is logged and skipped.
- ``402`` (no credits, or the key's spending cap reached) and ``401`` stop
  all further DataForTok calls for the run; the remaining URLs go to yt-dlp.
- The key is sent only in the ``Authorization`` header to
  ``api.datafortok.com`` and is never logged.
"""

from __future__ import annotations

import concurrent.futures
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import dates, http, log

API_BASE = "https://api.datafortok.com"
VIDEO_PATH = "/v1/tiktok/video"
# Server-side wait for a job to finish, in seconds (the API allows 1-60).
_SYNC_WAIT_SECONDS = 25
_WORKERS = 4
_STOP_STATUSES = frozenset({401, 402, 403})


def _log(msg: str) -> None:
    log.source_log("TikTok", f"DataForTok: {msg}", tty_only=False)


def api_key(config: Optional[Dict[str, Any]]) -> str:
    """The configured DataForTok key, or '' when the hydration is off."""
    return str((config or {}).get("DATAFORTOK_API_KEY") or "").strip()


def _headers(key: str, video_id: str) -> Dict[str, str]:
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if video_id:
        headers["Idempotency-Key"] = f"last30days-tiktok-video-{video_id}"
    return headers


def to_ytdlp_shape(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map one DataForTok video result onto the yt-dlp ``--dump-json`` keys
    that ``shortform_oss._item_from_ytdlp`` reads, so both backends share one
    normalizer."""
    video_id = str(result.get("id") or "")
    if not video_id:
        return None
    author = result.get("author") if isinstance(result.get("author"), dict) else {}
    stats = result.get("stats") if isinstance(result.get("stats"), dict) else {}
    created = dates.parse_date(str(result.get("createdAt") or ""))
    return {
        "id": video_id,
        "uploader": author.get("username") or "",
        "description": result.get("description") or "",
        "timestamp": created.timestamp() if created else None,
        "view_count": stats.get("plays"),
        "like_count": stats.get("likes"),
        "comment_count": stats.get("comments"),
        "repost_count": stats.get("shares"),
        "duration": result.get("durationSeconds"),
        "webpage_url": result.get("url") or "",
    }


def _fetch_one(
    url: str,
    video_id: str,
    key: str,
    stop: threading.Event,
    deadline: float | None,
    cancel: threading.Event | None,
) -> Optional[Dict[str, Any]]:
    """One video job. Returns a yt-dlp-shaped dict, or None (miss)."""
    if stop.is_set() or (cancel is not None and cancel.is_set()):
        return None
    if deadline is not None and time.monotonic() >= deadline:
        return None
    try:
        job = http.post(
            f"{API_BASE}{VIDEO_PATH}",
            {"url": url},
            headers=_headers(key, video_id),
            params={"wait": "true", "timeout": _SYNC_WAIT_SECONDS},
            timeout=_SYNC_WAIT_SECONDS + 10,
            retries=1,
            deadline_monotonic=deadline,
            cancel=cancel,
        )
    except http.DeadlineExceeded:
        return None
    except http.HTTPError as e:
        if e.status_code in _STOP_STATUSES:
            stop.set()
            _log(f"HTTP {e.status_code}; no more DataForTok calls this run")
        else:
            _log(f"request failed: {e}")
        return None
    except Exception as e:  # never let a provider error end the lane
        _log(f"request failed: {type(e).__name__}")
        return None
    if not isinstance(job, dict):
        return None
    if job.get("status") != "succeeded":
        # 202 (still running after the wait) or a failed job: failed jobs are
        # not charged; a still-running one is left for yt-dlp.
        return None
    unavailable = job.get("unavailable")
    if isinstance(unavailable, dict) and unavailable.get("reason"):
        _log(f"{unavailable.get('reason')}: {url}")
        return None
    results = job.get("results") or []
    if not results or not isinstance(results[0], dict):
        return None
    return to_ytdlp_shape(results[0])


def hydrate(
    pairs: List[Tuple[str, str]],
    key: str,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Read ``(url, video_id)`` pairs through DataForTok.

    Returns ``(raw_items, missed_urls)``: yt-dlp-shaped dicts for the posts
    read, and the URLs to hand to the next extractor. Never raises.
    """
    if not key or not pairs:
        return [], [url for url, _vid in pairs]
    stop = threading.Event()
    workers = min(_WORKERS, len(pairs))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            http.submit_with_context(pool, _fetch_one, url, vid, key, stop, deadline, cancel)
            for url, vid in pairs
        ]
        outputs = [f.result() for f in futures]
    raw_items: List[Dict[str, Any]] = []
    missed: List[str] = []
    for (url, _vid), raw in zip(pairs, outputs):
        if raw:
            raw_items.append(raw)
        else:
            missed.append(url)
    _log(f"read {len(raw_items)}/{len(pairs)} posts")
    return raw_items, missed
