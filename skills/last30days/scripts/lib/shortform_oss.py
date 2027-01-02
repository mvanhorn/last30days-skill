"""TikTok / Instagram keyless-ish fallback: web discovery + yt-dlp extract.

ScrapeCreators owns keyword search. When that key is missing or 402s, this
module finds public post URLs via the already-configured web backends, then
extracts metadata with yt-dlp (already on PATH for YouTube).

Discovery never uses Google ``site:`` — Serper's free tier 400s that pattern.
Discovery asks each web backend for recent results (see ``_freshness_on``).
Post dates are decoded from TikTok ids and Instagram shortcodes so stale URLs
are dropped before any yt-dlp call; yt-dlp's own timestamp is the final
filter. Out-of-window posts are never kept: an empty window returns zero.

ponytail: no hashtag/user listing for IG (yt-dlp extractors are broken);
TikTok ``@user`` listing still works and is used for ``creators=``.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

from . import dates, http, log, subproc, web_search_keyless, youtube_yt
from .relevance import RELEVANCE_FLOOR
from .relevance import token_overlap_relevance as _compute_relevance

_TT_RE = re.compile(
    r"https?://(?:www\.)?tiktok\.com/@([\w.\-]+)/video/(\d+)", re.I
)
_IG_RE = re.compile(
    r"https?://(?:www\.)?instagram\.com/(?:reel|p|reels)/([\w\-]+)", re.I
)
_HASHTAG_RE = re.compile(r"#(\w+)")

_DEPTH_URLS = {"quick": 8, "default": 12, "deep": 20}
_ENRICH_TIMEOUT = 180
_ENRICH_BATCH = 1
_ENRICH_WORKERS = 4

_DEPTH_CREATORS = {"quick": (3, 5), "default": (5, 8), "deep": (8, 12)}
_CREATOR_LIST_FACTOR = 3

FRESHNESS_ENV = "LAST30DAYS_SHORTFORM_FRESHNESS"

EXPANSION_ENV = "LAST30DAYS_SHORTFORM_CREATOR_EXPANSION"

# Instagram media ids carry milliseconds since this epoch in their top bits.
_IG_EPOCH_MS = 1314220021721
_IG_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_MIN_ID_TS = datetime(2016, 1, 1, tzinfo=timezone.utc).timestamp()


def _stopped(deadline: float | None, cancel: threading.Event | None) -> bool:
    """True once the run is cancelled or past its shared monotonic deadline."""
    if cancel is not None and cancel.is_set():
        return True
    return deadline is not None and time.monotonic() >= deadline


def _bounded_timeout(base: float, deadline: float | None) -> float:
    """Per-call timeout, never longer than the deadline's remaining time."""
    if deadline is None:
        return base
    return max(1.0, min(base, deadline - time.monotonic()))


_RELATIVE_FRESHNESS_SLACK_DAYS = 2
_RELATIVE_FRESHNESS_MAX_DAYS = 31


def _window_is_current(from_date: str | None, to_date: str | None) -> bool:
    """True when "past month" from today covers the whole window."""
    if not to_date:
        return True
    today = datetime.now(timezone.utc).date()
    try:
        end = date.fromisoformat(to_date)
        start = date.fromisoformat(from_date) if from_date else end
    except ValueError:
        return True
    if end < today - timedelta(days=_RELATIVE_FRESHNESS_SLACK_DAYS):
        return False
    return (today - start).days <= _RELATIVE_FRESHNESS_MAX_DAYS


def _freshness_on(backend: str, config: Dict[str, Any] | None = None) -> bool:
    """True when discovery should ask ``backend`` for recent results."""
    raw = (config or {}).get(FRESHNESS_ENV) or os.environ.get(FRESHNESS_ENV) or "on"
    value = str(raw).strip().lower()
    if value in ("on", "1", "true", "yes"):
        return True
    if value in ("off", "0", "false", "no"):
        return False
    return backend in {part.strip() for part in value.split(",")}


def _switch_on(name: str, config: Dict[str, Any] | None = None) -> bool:
    raw = (config or {}).get(name) or os.environ.get(name) or "on"
    return str(raw).strip().lower() not in ("off", "0", "false", "no")


def _expansion_on(config: Dict[str, Any] | None = None) -> bool:
    """True unless creator expansion is switched off."""
    return _switch_on(EXPANSION_ENV, config)


def post_timestamp_from_url(kind: str, url: str) -> Optional[float]:
    """Unix seconds decoded from a post URL's id, or None when undecodable.

    TikTok: the video id's top 32 bits are the upload time in seconds.
    Instagram: the shortcode is a base64 media id whose top bits
    (``id >> 23``) are milliseconds since ``_IG_EPOCH_MS``.
    """
    if kind == "tiktok":
        m = _TT_RE.search(url or "")
        if not m:
            return None
        ts = float(int(m.group(2)) >> 32)
    elif kind == "instagram":
        m = _IG_RE.search(url or "")
        code = m.group(1) if m else ""
        if not code or len(code) > 11:
            return None
        media_id = 0
        for ch in code:
            idx = _IG_ALPHABET.find(ch)
            if idx < 0:
                return None
            media_id = media_id * 64 + idx
        ts = ((media_id >> 23) + _IG_EPOCH_MS) / 1000.0
    else:
        return None
    if ts < _MIN_ID_TS or ts > time.time() + 2 * 86400:
        return None
    return ts


def post_date_from_url(kind: str, url: str) -> Optional[str]:
    """UTC ``YYYY-MM-DD`` decoded from a post URL's id, or None."""
    ts = post_timestamp_from_url(kind, url)
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def _outside_window(kind: str, url: str, from_date: str, to_date: str) -> bool:
    """True only when the id decodes to a date clearly outside the window.

    One day of slack on each side covers timezone and post-vs-upload skew;
    yt-dlp's timestamp applies the exact window after hydration.
    """
    day = post_date_from_url(kind, url)
    if day is None:
        return False
    d = date.fromisoformat(day)
    return (d < date.fromisoformat(from_date) - timedelta(days=1)
            or d > date.fromisoformat(to_date) + timedelta(days=1))


def _log(kind: str, msg: str) -> None:
    log.source_log("TikTok" if kind == "tiktok" else "Instagram", msg, tty_only=False)


def normalize_post_url(kind: str, url: str) -> Optional[str]:
    """Canonicalize a TikTok video / IG reel URL, or None if not a post."""
    if not url:
        return None
    url = unquote(url.split("#")[0].split("?")[0]).replace("%40", "@")
    if kind == "tiktok":
        m = _TT_RE.search(url)
        if not m:
            return None
        return f"https://www.tiktok.com/@{m.group(1)}/video/{m.group(2)}"
    m = _IG_RE.search(url)
    if not m:
        return None
    return f"https://www.instagram.com/reel/{m.group(1)}/"


def discovery_query(kind: str, topic: str) -> str:
    """Plain-language query. Do not add ``site:`` — Serper free accounts reject it."""
    topic = (topic or "").strip()
    if kind == "tiktok":
        return f"{topic} tiktok video"
    return f"{topic} instagram reel"


def _collect(kind: str, raw_urls, dest: List[str], limit: int) -> bool:
    for raw in raw_urls:
        n = normalize_post_url(kind, raw or "")
        if n and n not in dest:
            dest.append(n)
            if len(dest) >= limit:
                return True
    return False


def _serper_links(
    query: str, api_key: str, count: int, deadline: float | None = None,
    fresh: bool = False, cancel: threading.Event | None = None,
) -> List[str]:
    body: Dict[str, Any] = {"q": query, "num": min(20, max(count, 10))}
    if fresh:
        body["tbs"] = "qdr:m"
    data = http.request(
        "POST",
        "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key},
        json_data=body,
        timeout=_bounded_timeout(15.0, deadline),
        deadline_monotonic=deadline, cancel=cancel,
        retries=1,
    )
    return [r.get("link", "") for r in (data.get("organic") or []) if isinstance(r, dict)]


def _exa_links(
    query: str, api_key: str, domain: str, count: int, deadline: float | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    cancel: threading.Event | None = None,
) -> List[str]:
    body: Dict[str, Any] = {
        "query": query,
        "numResults": count,
        "includeDomains": [domain],
        "contents": {"text": False},
    }
    if start_date:
        body["startPublishedDate"] = f"{start_date}T00:00:00.000Z"
    if end_date:
        body["endPublishedDate"] = f"{end_date}T23:59:59.999Z"
    data = http.request(
        "POST",
        "https://api.exa.ai/search",
        headers={"x-api-key": api_key},
        json_data=body,
        timeout=_bounded_timeout(20.0, deadline),
        deadline_monotonic=deadline, cancel=cancel,
        retries=1,
    )
    return [r.get("url", "") for r in (data.get("results") or []) if isinstance(r, dict)]


def _brave_links(
    query: str, api_key: str, count: int, fresh: bool = False,
    deadline: float | None = None, cancel: threading.Event | None = None,
) -> List[str]:
    from . import grounding

    # Wide date window for the result filter: social cards often lack
    # page_age and would otherwise drop. ``fresh`` only shapes the request.
    items, _art = grounding.brave_search(
        query, ("1970-01-01", "2099-12-31"), api_key, count=count,
        freshness="pm" if fresh else None,
        deadline_monotonic=deadline, cancel=cancel,
    )
    return [i.get("url", "") for i in items]


def discover_urls(
    kind: str,
    query: str,
    config: Dict[str, Any],
    count: int,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> Tuple[List[str], str]:
    """Return (post_urls, backend_name). Never raises; stops at deadline/cancel.

    ``from_date``/``to_date`` bound Exa's published-date filter. The relative
    "past month" filters (SearXNG, Serper, Brave) count back from today, so
    they are sent only when the window ends about today and spans at most a
    month; a historical (``--as-of``) or longer window relies on the id-date
    filter instead.
    """
    urls: List[str] = []
    current = _window_is_current(from_date, to_date)

    def relative(backend: str) -> bool:
        return current and _freshness_on(backend, config)

    used = "none"
    q = discovery_query(kind, query)

    from . import env
    selected = env.web_backend(config)
    if selected != "auto":
        if selected == "none" or _stopped(deadline, cancel):
            return [], "none"
        try:
            if selected == "serper":
                links = _serper_links(
                    q, config["SERPER_API_KEY"], count, deadline=deadline,
                    fresh=relative("serper"), cancel=cancel,
                )
            elif selected == "exa":
                links = _exa_links(
                    q, config["EXA_API_KEY"], f"{kind}.com", count,
                    deadline=deadline,
                    start_date=from_date if _freshness_on("exa", config) else None,
                    end_date=None if current or not _freshness_on("exa", config) else to_date,
                    cancel=cancel,
                )
            elif selected == "brave":
                links = _brave_links(
                    q, config["BRAVE_API_KEY"], count,
                    fresh=relative("brave"), deadline=deadline, cancel=cancel,
                )
            elif selected in ("parallel", "parallel-mcp"):
                from . import grounding, parallel_mcp, proxy
                window = (
                    (from_date or "1970-01-01", to_date or "2099-12-31")
                    if _freshness_on(selected, config)
                    else ("1970-01-01", "2099-12-31")
                )
                if selected == "parallel":
                    items, _ = grounding.parallel_search(
                        q, window, config["PARALLEL_API_KEY"], count=count,
                        deadline_monotonic=deadline, cancel=cancel,
                    )
                else:
                    items, _ = parallel_mcp.search(
                        q, window, proxy.real_key(config.get("PARALLEL_API_KEY")),
                        count=count, deadline_monotonic=deadline, cancel=cancel,
                    )
                links = [item.get("url", "") for item in items]
            elif selected == "keyless":
                items, _ = web_search_keyless.keyless_search(
                    q, ("1970-01-01", "2099-12-31"), config, count,
                    deadline_monotonic=deadline, cancel=cancel,
                )
                links = [item.get("url", "") for item in items]
            else:
                raise ValueError(f"unsupported short-form web backend: {selected}")
            _collect(kind, links, urls, count)
        except Exception as e:
            _log(kind, f"{selected} discovery error: {e}")
        return urls[:count], selected if urls else "none"

    searxng = (config.get("LAST30DAYS_SEARXNG_URL") or "").strip()
    if searxng and not _stopped(deadline, cancel):
        try:
            items = web_search_keyless._search_searxng(
                q, count, searxng,
                time_range="month" if relative("searxng") else None,
                deadline_monotonic=deadline,
            )
            if _collect(kind, (i.get("url", "") for i in items), urls, count):
                return urls, "searxng"
            if urls:
                used = "searxng"
        except Exception as e:
            _log(kind, f"SearXNG discovery error: {e}")

    # Serper/Exa/Brave are paid rungs here, not the first choice: Serper's
    # free tier rejects ``site:`` filters, Exa returns 0 Instagram posts, and
    # Brave HTML 429s under load. They run only when the rungs above returned
    # nothing.

    if not urls and not _stopped(deadline, cancel) and config.get("SERPER_API_KEY"):
        try:
            if _collect(
                kind,
                _serper_links(
                    q, config["SERPER_API_KEY"], count, deadline=deadline,
                    fresh=relative("serper"), cancel=cancel,
                ),
                urls,
                count,
            ):
                return urls, "serper"
            if urls:
                used = "serper"
        except Exception as e:
            _log(kind, f"Serper discovery error: {e}")

    if not urls and not _stopped(deadline, cancel) and kind == "tiktok" and config.get("EXA_API_KEY"):
        try:
            if _collect(
                kind,
                _exa_links(
                    q, config["EXA_API_KEY"], "tiktok.com", count, deadline=deadline,
                    start_date=from_date if _freshness_on("exa", config) else None,
                    end_date=None if current or not _freshness_on("exa", config) else to_date,
                    cancel=cancel,
                ),
                urls,
                count,
            ):
                return urls, "exa"
            if urls:
                used = "exa"
        except Exception as e:
            _log(kind, f"Exa discovery error: {e}")

    if not urls and not _stopped(deadline, cancel) and config.get("BRAVE_API_KEY"):
        try:
            if _collect(
                kind,
                _brave_links(
                    q, config["BRAVE_API_KEY"], count,
                    fresh=relative("brave"), deadline=deadline, cancel=cancel,
                ),
                urls,
                count,
            ):
                return urls, "brave"
            if urls:
                used = "brave"
        except Exception as e:
            _log(kind, f"Brave discovery error: {e}")

    if not urls and not _stopped(deadline, cancel):
        from . import shortform_envelope
        from .env import keyless_web_allowed

        if keyless_web_allowed(config) and shortform_envelope.from_config(config) is None:
            try:
                items, art = web_search_keyless.keyless_search(
                    q, ("1970-01-01", "2099-12-31"), config, count,
                    deadline_monotonic=deadline, cancel=cancel,
                )
                _collect(kind, (i.get("url", "") for i in items), urls, count)
                if urls and used == "none":
                    used = art.get("keyless_backend") or "keyless"
            except Exception as e:
                _log(kind, f"Keyless discovery error: {e}")

    return urls[:count], used if urls else "none"


def _creator_is_topic(topic: str, handle: str) -> bool:
    """True when the account is the topic itself (@sabrinacarpenter for
    "Sabrina Carpenter"): its own captions rarely name it, so its posts are
    on-topic by authorship."""
    key = re.sub(r"[^a-z0-9]", "", (topic or "").lower())
    name = re.sub(r"[^a-z0-9]", "", (handle or "").lstrip("@").lower())
    return len(key) >= 4 and key in name


def creator_urls(
    kind: str,
    handle: str,
    count: int,
    deadline: float | None = None,
    *,
    cancel: threading.Event | None = None,
    topic: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> List[str]:
    """Most-viewed recent TikTok posts for ``@handle``. IG user listing is
    broken, so Instagram is skipped.

    Lists the newest ``3 * count`` entries (id, title and view count, one JSON
    object per line; one listing call). With a window, ids that decode outside
    it are dropped; with ``topic``, titles below the shared relevance floor are
    dropped. The ``count`` survivors with the most views are returned, so a
    creator's month is represented by what people actually watched. All of
    this runs before hydration.
    """
    if kind != "tiktok" or not handle or _stopped(deadline, cancel):
        return []
    handle = handle.lstrip("@").strip()
    if not handle:
        return []
    cmd = [
        "yt-dlp",
        "--ignore-config",
        "--no-warnings",
        "--flat-playlist",
        "--playlist-end",
        str(count * _CREATOR_LIST_FACTOR),
        "--print",
        "%(.{id,title,view_count})j",
        f"https://www.tiktok.com/@{handle}",
    ]
    cmd = youtube_yt.wrap_ytdlp_cmd(cmd)
    try:
        result = subproc.run_with_timeout(
            cmd, timeout=_bounded_timeout(60.0, deadline),
            deadline_monotonic=deadline, cancel=cancel,
        )
    except (subproc.SubprocTimeout, FileNotFoundError, OSError) as e:
        _log(kind, f"creator list @{handle} failed: {e}")
        return []
    out: List[Tuple[int, str]] = []
    for line in (result.stdout or "").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        vid = str(entry.get("id") or "")
        if not vid.isdigit():
            continue
        url = f"https://www.tiktok.com/@{handle}/video/{vid}"
        if from_date and to_date and _outside_window(kind, url, from_date, to_date):
            continue
        title = str(entry.get("title") or "")
        if (topic and not _creator_is_topic(topic, handle)
                and _compute_relevance(topic, title) < RELEVANCE_FLOOR):
            continue
        views = entry.get("view_count")
        out.append((views if isinstance(views, int) else -1, url))
    out.sort(key=lambda pair: pair[0], reverse=True)
    return [url for _views, url in out[:count]]


def _post_id(kind: str, url: str) -> str:
    """The platform id in a post URL (TikTok video id, Instagram shortcode)."""
    m = (_TT_RE if kind == "tiktok" else _IG_RE).search(url or "")
    if not m:
        return ""
    return m.group(2) if kind == "tiktok" else m.group(1)


def _item_from_ytdlp(kind: str, raw: Dict[str, Any], core_topic: str) -> Optional[Dict[str, Any]]:
    video_id = str(raw.get("id") or "")
    if not video_id:
        return None
    author = raw.get("uploader") or raw.get("channel") or raw.get("creator") or ""
    text = (raw.get("description") or raw.get("title") or "").strip()
    ts = raw.get("timestamp")
    date_str = dates.timestamp_to_date(ts) if ts else None
    hashtags = _HASHTAG_RE.findall(text)
    engagement = {
        "views": raw.get("view_count"),
        "likes": raw.get("like_count"),
        "comments": raw.get("comment_count"),
    }
    if kind == "tiktok":
        url = (
            normalize_post_url(kind, raw.get("webpage_url") or "")
            or (f"https://www.tiktok.com/@{author}/video/{video_id}" if author else "")
        )
        label = "TikTok"
        engagement["shares"] = raw.get("repost_count")
    else:
        url = normalize_post_url(kind, raw.get("webpage_url") or "") or (
            f"https://www.instagram.com/reel/{video_id}/"
        )
        label = "Instagram"
    if not url:
        return None
    snippet = text
    words = snippet.split()
    if len(words) > 500:
        snippet = " ".join(words[:500]) + "..."
    return {
        "video_id": video_id,
        "text": text,
        "url": url,
        "author_name": author,
        "date": date_str,
        "engagement": engagement,
        "hashtags": hashtags,
        "duration": raw.get("duration"),
        "relevance": (1.0 if _creator_is_topic(core_topic, author)
                      else _compute_relevance(core_topic, text, hashtags)),
        "why_relevant": f"{label}: {text[:60]}" if text else f"{label}: {core_topic}",
        "caption_snippet": snippet,
        "_oss_backend": "yt-dlp",
    }


def _enrich_batch(
    kind: str,
    urls: List[str],
    deadline: float | None,
    cancel: threading.Event | None,
) -> str:
    """One yt-dlp --dump-json run over ``urls``; stdout, or "" on failure."""
    if _stopped(deadline, cancel):
        return ""
    cmd = [
        "yt-dlp",
        "--ignore-config",
        "--skip-download",
        "--ignore-errors",
        "--no-warnings",
        "--dump-json",
        "--socket-timeout",
        "25",
        "-a",
        "-",
    ]
    cmd = youtube_yt.wrap_ytdlp_cmd(cmd)
    budget = _bounded_timeout(_ENRICH_TIMEOUT, deadline)
    try:
        result = subproc.run_with_timeout(
            cmd, timeout=budget, input_text="\n".join(urls) + "\n",
            deadline_monotonic=deadline, cancel=cancel,
        )
    except subproc.SubprocTimeout:
        _log(kind, f"yt-dlp enrich batch of {len(urls)} timed out ({budget:.0f}s)")
        return ""
    except (FileNotFoundError, OSError) as e:
        _log(kind, f"yt-dlp enrich failed: {e}")
        return ""
    return result.stdout or ""


# --- Optional DataForTok hydration (DATAFORTOK_API_KEY) ---------------------
# Optional DataForTok hydration for TikTok post URLs in the keyless lane.
#
# When ``DATAFORTOK_API_KEY`` is set, ``shortform_oss.enrich_urls`` reads each
# discovered TikTok video URL through DataForTok's video endpoint
# (``POST /v1/tiktok/video?wait=true``) before trying yt-dlp, so a TikTok that
# blocks yt-dlp's extractor still yields views, likes, comments, shares,
# caption and post date. URLs DataForTok does not answer for go on to yt-dlp
# as before. Discovery (finding the URLs) is unchanged.
#
# DataForTok API docs: https://datafortok.com/docs
#
# Behavior:
# - One request per URL, a few at a time, each bounded by the run's deadline.
# - ``Idempotency-Key`` is derived from the video id for repeat requests.
# - A deleted or private video comes back as a succeeded job with
#   ``unavailable.reason`` and no results; it is logged and skipped.
# - ``402`` (no credits, or the key's spending cap reached) and ``401`` stop
#   all further DataForTok calls for the run; the remaining URLs go to yt-dlp.
# - The key is sent only in the ``Authorization`` header to
#   ``api.datafortok.com`` and is never logged.

_DFT_API_BASE = "https://api.datafortok.com"
_DFT_VIDEO_PATH = "/v1/tiktok/video"
# Server-side wait for a job to finish, in seconds (the API allows 1-60).
_DFT_SYNC_WAIT_SECONDS = 25
_DFT_WORKERS = 4
_DFT_STOP_STATUSES = frozenset({401, 402, 403})


def _dft_log(msg: str) -> None:
    log.source_log("TikTok", f"DataForTok: {msg}", tty_only=False)


def dft_api_key(config: Optional[Dict[str, Any]]) -> str:
    """The configured DataForTok key, or '' when the hydration is off."""
    return str((config or {}).get("DATAFORTOK_API_KEY") or "").strip()


def _dft_headers(key: str, video_id: str) -> Dict[str, str]:
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if video_id:
        headers["Idempotency-Key"] = f"last30days-tiktok-video-{video_id}"
    return headers


def dft_to_ytdlp_shape(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map one DataForTok video result onto the yt-dlp ``--dump-json`` keys
    that ``shortform_oss._item_from_ytdlp`` reads, so both backends share one
    normalizer."""
    video_id = str(result.get("id") or "")
    if not video_id:
        return None
    author = result.get("author") if isinstance(result.get("author"), dict) else {}
    stats = result.get("stats")
    if stats is None:
        stats = {}
    if not isinstance(stats, dict):
        return None
    metrics = (stats.get("plays"), stats.get("likes"), stats.get("comments"),
               stats.get("shares"), result.get("durationSeconds"))
    for value in metrics:
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (float, int)) or value < 0 or not math.isfinite(value):
            return None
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


def _dft_fetch_one(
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
            f"{_DFT_API_BASE}{_DFT_VIDEO_PATH}",
            {"url": url},
            headers=_dft_headers(key, video_id),
            params={"wait": "true", "timeout": _DFT_SYNC_WAIT_SECONDS},
            timeout=_DFT_SYNC_WAIT_SECONDS + 10,
            retries=1,
            deadline_monotonic=deadline,
            cancel=cancel,
        )
    except http.DeadlineExceeded:
        return None
    except http.HTTPError as e:
        if e.status_code in _DFT_STOP_STATUSES:
            stop.set()
            _dft_log(f"HTTP {e.status_code}; no more DataForTok calls this run")
        else:
            _dft_log(f"request failed: HTTP {e.status_code}")
        return None
    except Exception as e:  # never let a provider error end the lane
        _dft_log(f"request failed: {type(e).__name__}")
        return None
    if not isinstance(job, dict):
        return None
    if job.get("status") != "succeeded":
        # 202 (still running after the wait) or a failed job: failed jobs are
        # not charged; a still-running one is left for yt-dlp.
        return None
    unavailable = job.get("unavailable")
    if isinstance(unavailable, dict) and unavailable.get("reason"):
        _dft_log(f"unavailable: {url}")
        return None
    results = job.get("results") or []
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        return None
    raw = dft_to_ytdlp_shape(results[0])
    if not raw or raw["id"] != video_id or not raw["timestamp"]:
        return None
    return raw


def dft_hydrate(
    pairs: List[Tuple[str, str]],
    key: str,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
    *,
    stop: threading.Event | None = None,
    core_topic: str | None = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Read ``(url, video_id)`` pairs through DataForTok.

    With a topic, normalize each reply before removing its URL from fallback.
    Otherwise return yt-dlp-shaped dicts and the missed URLs.
    """
    if not key or not pairs:
        return [], [url for url, _vid in pairs]
    if stop is None:
        stop = threading.Event()
    if stop.is_set():
        return [], [url for url, _vid in pairs]
    workers = min(_DFT_WORKERS, len(pairs))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            http.submit_with_context(pool, _dft_fetch_one, url, vid, key, stop, deadline, cancel)
            for url, vid in pairs
        ]
        items: List[Dict[str, Any]] = []
        missed: List[str] = []
        for (url, vid), future in zip(pairs, futures):
            try:
                item = future.result()
                if item and core_topic is not None:
                    item = _item_from_ytdlp("tiktok", item, core_topic)
                    if item and item["date"] and _post_id("tiktok", item["url"]) == vid:
                        item["_oss_backend"] = "datafortok"
                        items.append(item)
                        continue
                elif item:
                    items.append(item)
                    continue
            except Exception as exc:
                _dft_log(f"unusable video reply: {type(exc).__name__}")
            missed.append(url)
    _dft_log(f"read {len(items)}/{len(pairs)} posts")
    return items, missed


def _enrich_datafortok(
    kind: str,
    urls: List[str],
    core_topic: str,
    config: Dict[str, Any] | None,
    deadline: float | None,
    cancel: threading.Event | None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """TikTok URLs through DataForTok when DATAFORTOK_API_KEY is set.

    Returns the items read and the URLs left for yt-dlp. With no key (or
    for Instagram) every URL is left for yt-dlp and nothing is called.
    """
    key = dft_api_key(config)
    if kind != "tiktok" or not key or not urls or config is None:
        return [], urls
    pairs = [(u, _post_id(kind, u)) for u in urls]
    if deadline is not None:
        now = time.monotonic()
        deadline = now + (deadline - now) / 2
    return dft_hydrate(
        pairs, key, deadline=deadline, cancel=cancel, core_topic=core_topic,
        stop=config.setdefault("_datafortok_stop", threading.Event()),
    )



# --- Optional FetchGrid hydration (FETCHGRID_API_KEY) -----------------------
# Optional FetchGrid hydration for Instagram Reel/post URLs in the keyless lane.
#
# When ``FETCHGRID_API_KEY`` is set, ``shortform_oss.enrich_urls`` reads each
# discovered Instagram post/Reel shortcode through FetchGrid's synchronous post
# endpoint (``POST /v1/instagram/post``) before trying yt-dlp, recovering plays,
# likes, comments, caption and post date when Instagram gates local yt-dlp
# extraction behind login. Any URL FetchGrid does not answer for falls back to
# yt-dlp. Discovery (finding the URLs) and TikTok are unchanged.
#
# FetchGrid API docs: https://api.fetchgrid.cc/docs

_FG_API_BASE = "https://api.fetchgrid.cc"
_FG_POST_PATH = "/v1/instagram/post"
_FG_TIMEOUT_SECONDS = 25
_FG_WORKERS = 4
_FG_MAX_READS_PER_RUN = 10
_FG_STOP_STATUSES = frozenset({401, 402, 403})
_FG_BUDGET_LOCK = threading.Lock()


def _fg_log(msg: str) -> None:
    log.source_log("Instagram", f"FetchGrid: {msg}", tty_only=False)


def fg_api_key(config: Optional[Dict[str, Any]]) -> str:
    """The configured FetchGrid key, or '' when the hydration is off."""
    return str((config or {}).get("FETCHGRID_API_KEY") or "").strip()


def _fg_headers(key: str, shortcode: str) -> Dict[str, str]:
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if shortcode:
        headers["Idempotency-Key"] = f"last30days-instagram-post-{shortcode}"
    return headers


def fg_to_ytdlp_shape(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map one FetchGrid ``/v1/instagram/post`` payload onto yt-dlp keys."""
    if not isinstance(payload, dict):
        return None
    if payload.get("ok") is False:
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    post = data.get("post") if isinstance(data.get("post"), dict) else data
    if not isinstance(post, dict):
        return None
    code = post.get("code") or post.get("shortcode") or ""
    if not isinstance(code, str) or not code.strip():
        return None
    code = code.strip()

    owner = post.get("owner") if isinstance(post.get("owner"), dict) else {}
    username = post.get("username") or post.get("ownerUsername") or owner.get("username") or ""
    if not isinstance(username, str):
        return None

    cap = post.get("caption")
    if isinstance(cap, dict):
        desc = cap.get("text")
        if desc is None:
            desc = ""
        elif not isinstance(desc, str):
            return None
    elif isinstance(cap, str):
        desc = cap
    elif cap is None:
        desc = ""
    else:
        return None

    views = post.get("play_count") if post.get("play_count") is not None else post.get("view_count")
    if views is None:
        views = post.get("playCount")
    likes = post.get("like_count") if post.get("like_count") is not None else post.get("likeCount")
    comments = post.get("comment_count") if post.get("comment_count") is not None else post.get("commentCount")
    duration = post.get("duration") if post.get("duration") is not None else post.get("video_duration")

    for value in (views, likes, comments, duration):
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (float, int)) or value < 0 or not math.isfinite(value):
            return None

    raw_ts = post.get("created_at") if post.get("created_at") is not None else post.get("taken_at")
    if raw_ts is None:
        raw_ts = post.get("takenAt")
    ts: Optional[float] = None
    if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) and math.isfinite(raw_ts) and raw_ts > 0:
        ts = float(raw_ts)
    elif isinstance(raw_ts, str) and raw_ts.strip():
        parsed_dt = dates.parse_date(raw_ts.strip())
        if parsed_dt is not None:
            ts = parsed_dt.timestamp()

    raw_url = post.get("url")
    if raw_url is not None and not isinstance(raw_url, str):
        return None

    return {
        "id": code,
        "uploader": username,
        "description": desc,
        "timestamp": ts,
        "view_count": views,
        "like_count": likes,
        "comment_count": comments,
        "duration": duration,
        "webpage_url": raw_url or f"https://www.instagram.com/reel/{code}/",
    }


def _fg_fetch_one(
    url: str,
    shortcode: str,
    key: str,
    stop: threading.Event,
    deadline: float | None,
    cancel: threading.Event | None,
) -> Optional[Dict[str, Any]]:
    """One Instagram post read. Returns a yt-dlp-shaped dict, or None (miss)."""
    if not shortcode or stop.is_set() or (cancel is not None and cancel.is_set()):
        return None
    if deadline is not None and time.monotonic() >= deadline:
        return None
    try:
        reply = http.post(
            f"{_FG_API_BASE}{_FG_POST_PATH}",
            {"shortcode": shortcode},
            headers=_fg_headers(key, shortcode),
            timeout=_bounded_timeout(_FG_TIMEOUT_SECONDS, deadline),
            retries=1,
            deadline_monotonic=deadline,
            cancel=cancel,
        )
    except http.DeadlineExceeded:
        return None
    except http.HTTPError as e:
        if e.status_code in _FG_STOP_STATUSES:
            stop.set()
            _fg_log(f"HTTP {e.status_code}; no more FetchGrid calls this run")
        else:
            _fg_log(f"request failed: HTTP {e.status_code}")
        return None
    except Exception as e:
        _fg_log(f"request failed: {type(e).__name__}")
        return None
    raw = fg_to_ytdlp_shape(reply)
    if not raw or raw["id"] != shortcode or not raw["timestamp"]:
        return None
    return raw


def fg_hydrate(
    pairs: List[Tuple[str, str]],
    key: str,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
    *,
    stop: threading.Event | None = None,
    core_topic: str | None = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Read ``(url, shortcode)`` pairs through FetchGrid."""
    if not key or not pairs:
        return [], [url for url, _code in pairs]
    if stop is None:
        stop = threading.Event()
    if stop.is_set():
        return [], [url for url, _code in pairs]
    workers = min(_FG_WORKERS, len(pairs))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            http.submit_with_context(pool, _fg_fetch_one, url, code, key, stop, deadline, cancel)
            for url, code in pairs
        ]
        items: List[Dict[str, Any]] = []
        missed: List[str] = []
        for (url, code), future in zip(pairs, futures):
            try:
                item = future.result()
                if item and core_topic is not None:
                    item = _item_from_ytdlp("instagram", item, core_topic)
                    if item and item["date"] and _post_id("instagram", item["url"]) == code:
                        item["_oss_backend"] = "fetchgrid"
                        items.append(item)
                        continue
                elif item:
                    items.append(item)
                    continue
            except Exception as exc:
                _fg_log(f"unusable post reply: {type(exc).__name__}")
            missed.append(url)
    _fg_log(f"read {len(items)}/{len(pairs)} posts")
    return items, missed


def _enrich_fetchgrid(
    kind: str,
    urls: List[str],
    core_topic: str,
    config: Dict[str, Any] | None,
    deadline: float | None,
    cancel: threading.Event | None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Instagram URLs through FetchGrid when FETCHGRID_API_KEY is set.

    Reserves up to ``_FG_MAX_READS_PER_RUN`` candidate reads per run from a
    thread-safe counter on ``config`` and leaves any unreserved or missed URLs
    for yt-dlp in their original order.
    """
    key = fg_api_key(config)
    if kind != "instagram" or not key or not urls or config is None:
        return [], urls
    with _FG_BUDGET_LOCK:
        stop = config.setdefault("_fetchgrid_stop", threading.Event())
        if stop.is_set():
            return [], urls
        used = int(config.get("_fetchgrid_reads_used", 0))
        remaining = max(0, _FG_MAX_READS_PER_RUN - used)
        if remaining <= 0:
            return [], urls
        selected_pairs: List[Tuple[str, str]] = []
        selected_urls: set[str] = set()
        for u in urls:
            if len(selected_pairs) >= remaining:
                break
            code = _post_id(kind, u)
            if code and u not in selected_urls:
                selected_pairs.append((u, code))
                selected_urls.add(u)
        if not selected_pairs:
            return [], urls
        config["_fetchgrid_reads_used"] = used + len(selected_pairs)

    if deadline is not None:
        now = time.monotonic()
        deadline = now + (deadline - now) / 2
    items, missed = fg_hydrate(
        selected_pairs, key, deadline=deadline, cancel=cancel,
        core_topic=core_topic, stop=stop,
    )
    missed_set = set(missed)
    leftover = [u for u in urls if u not in selected_urls or u in missed_set]
    return items, leftover


def enrich_urls(
    kind: str,
    urls: List[str],
    core_topic: str,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
    config: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    """yt-dlp --dump-json over a URL list. Never raises; stops at deadline/cancel.

    Each URL runs in its own yt-dlp, a few at a time, so a timeout or cancel
    loses only the posts still running: posts already read are kept. With
    DATAFORTOK_API_KEY in ``config``, TikTok URLs are read through DataForTok
    first and only the ones it misses go to yt-dlp.
    """
    if not urls or _stopped(deadline, cancel):
        return []
    dft_items, urls = _enrich_datafortok(kind, urls, core_topic, config, deadline, cancel)
    fg_items, urls = _enrich_fetchgrid(kind, urls, core_topic, config, deadline, cancel)
    seeded_items = dft_items + fg_items
    if not urls or _stopped(deadline, cancel):
        return seeded_items
    if not youtube_yt.is_ytdlp_installed():
        _log(kind, "yt-dlp not installed; skip OSS enrich")
        return seeded_items
    batches = [urls[i:i + _ENRICH_BATCH] for i in range(0, len(urls), _ENRICH_BATCH)]
    if len(batches) == 1:
        outputs = [_enrich_batch(kind, batches[0], deadline, cancel)]
    else:
        workers = min(_ENRICH_WORKERS, len(batches))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                http.submit_with_context(pool, _enrich_batch, kind, b, deadline, cancel)
                for b in batches
            ]
            outputs = [f.result() for f in futures]
    items: List[Dict[str, Any]] = list(seeded_items)
    seen: set[str] = {item["video_id"] for item in seeded_items}
    for output in outputs:
        for line in output.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError:
                continue
            item = _item_from_ytdlp(kind, raw, core_topic)
            if not item:
                continue
            vid = item["video_id"]
            if vid in seen:
                continue
            seen.add(vid)
            items.append(item)
    _log(kind, f"yt-dlp enriched {len(items) - len(seeded_items)}/{len(urls)} posts")
    return items


def search(
    kind: str,
    topic: str,
    from_date: str,
    to_date: str,
    depth: str,
    config: Dict[str, Any],
    creators: Optional[List[str]] = None,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> Dict[str, Any]:
    """Discover + enrich. Returns the same ``{items, error}`` shape as SC search.

    Honors the run's shared monotonic deadline and cancellation event: each
    phase checks both before starting, and per-call timeouts are bounded by
    the remaining time, so a cancelled run does not keep a 180s yt-dlp
    extraction alive past exit.
    """
    if kind not in ("tiktok", "instagram"):
        return {"items": [], "error": f"unsupported kind {kind!r}"}
    if not youtube_yt.is_ytdlp_installed():
        return {"items": [], "error": "yt-dlp not installed"}
    if _stopped(deadline, cancel):
        return {"items": [], "error": "research deadline passed before OSS fallback"}

    cap = _DEPTH_URLS.get(depth, _DEPTH_URLS["default"])
    window = {"from_date": from_date, "to_date": to_date}
    urls: List[str] = []
    explicit = [h.lstrip("@").strip().lower() for h in (creators or []) if h]

    from . import shortform_envelope
    host_env = shortform_envelope.from_config(config)
    host_posts = host_env.posts(kind) if host_env else []
    host_creators = host_env.creators(kind) if host_env else []
    host_urls: set[str] = set()
    host_stale = [u for u in host_posts if _outside_window(kind, u, from_date, to_date)]
    if host_stale:
        _log(kind, f"host URLs: dropped {len(host_stale)} dated outside "
                   f"{from_date}..{to_date} before extraction")
    for u in host_posts:
        if u not in host_stale and u not in urls:
            urls.append(u)
            host_urls.add(u)
    limit = cap + min(len(urls), cap)

    if kind == "tiktok" and creators:
        per = max(3, cap // max(len(creators), 1))
        for handle in creators:
            if _stopped(deadline, cancel):
                return {"items": [], "error": "research deadline passed before OSS discovery"}
            for u in creator_urls(kind, handle, per, deadline=deadline, cancel=cancel, **window):
                if u not in urls:
                    urls.append(u)

    found, backend = discover_urls(
        kind, topic, config, cap, deadline=deadline, cancel=cancel,
        from_date=from_date, to_date=to_date,
    )
    stale = [u for u in found if _outside_window(kind, u, from_date, to_date)]
    if stale:
        _log(kind, f"OSS dropped {len(stale)} discovered posts dated outside "
                   f"{from_date}..{to_date} before extraction")
    stale += host_stale
    for u in found:
        if u not in urls and u not in stale:
            urls.append(u)

    if kind == "tiktok":
        max_creators, per_creator = _DEPTH_CREATORS.get(depth, _DEPTH_CREATORS["default"])
        leads: List[Tuple[str, bool]] = [(h, True) for h in host_creators]
        if _expansion_on(config):
            for u in [*host_posts, *found]:
                m = _TT_RE.search(u)
                if m:
                    leads.append((m.group(1), False))
        handles: List[Tuple[str, bool]] = []
        for h, from_host in leads:
            if h.lower() not in explicit and h.lower() not in {x.lower() for x, _ in handles}:
                handles.append((h, from_host))
        for handle, from_host in handles[:max_creators]:
            if _stopped(deadline, cancel) or len(urls) >= limit:
                break
            for u in creator_urls(
                kind, handle, per_creator, deadline=deadline, cancel=cancel, topic=topic, **window,
            ):
                if u not in urls:
                    urls.append(u)
                    if from_host:
                        host_urls.add(u)

    urls = urls[:limit]
    source = f"{backend}+host" if host_urls and backend != "none" else ("host" if host_urls else backend)
    _log(kind, f"OSS discovery via {source}: {len(urls)} urls (depth={depth})")
    if not urls:
        if stale:
            return {"items": [], "error": "oss discovery found only posts outside the date window"}
        from .env import keyless_web_allowed
        if host_env is None and backend == "none" and not keyless_web_allowed(config):
            return {"items": [], "error": "oss discovery empty (the host passed no --shortform-urls)"}
        return {"items": [], "error": "oss discovery empty"}

    items = enrich_urls(kind, urls, topic, deadline=deadline, cancel=cancel, config=config)
    if not items:
        return {"items": [], "error": "yt-dlp extracted 0 posts"}

    in_range = [i for i in items if i.get("date") and from_date <= i["date"] <= to_date]
    dropped = len(items) - len(in_range)
    if dropped:
        _log(kind, f"OSS dropped {dropped} posts outside date range or undated")
    if not in_range:
        return {"items": [], "error": f"no posts in date range ({len(items)} extracted, "
                                      f"none dated {from_date}..{to_date})"}
    items = in_range

    if host_urls:
        host_ids = {_post_id(kind, u) for u in host_urls}
        kept: List[Dict[str, Any]] = []
        off_topic = 0
        for item in items:
            if _post_id(kind, item.get("url") or "") in host_ids or str(item.get("video_id")) in host_ids:
                if (item.get("relevance") or 0) < RELEVANCE_FLOOR:
                    off_topic += 1
                    continue
                item["_host_found"] = True
            kept.append(item)
        _log(kind, f"host URLs: kept {sum(1 for i in kept if i.get('_host_found'))} "
                   f"after hydration (off-topic {off_topic})")
        items = kept
        if not items:
            return {"items": [], "error": "host URLs and discovery kept 0 on-topic posts"}

    items.sort(key=lambda x: x.get("engagement", {}).get("views") or 0, reverse=True)
    return {"items": items, "backend": backend}


def credits_exhausted(error: Optional[str]) -> bool:
    """True when ScrapeCreators (or similar) refused the call for quota."""
    if not error:
        return False
    text = str(error).lower()
    return "402" in text or "payment required" in text or "out of credits" in text


if __name__ == "__main__":
    from pathlib import Path
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    tt = normalize_post_url(
        "tiktok", "https://www.tiktok.com/%40pris.cesa/video/7692631242264595743?foo=1"
    )
    assert tt == "https://www.tiktok.com/@pris.cesa/video/7692631242264595743", tt
    ig = normalize_post_url("instagram", "https://www.instagram.com/reel/Dem0getP8Js/")
    assert ig == "https://www.instagram.com/reel/Dem0getP8Js/", ig
    assert normalize_post_url("tiktok", "https://www.tiktok.com/discover/foo") is None
    item = _item_from_ytdlp(
        "tiktok",
        {
            "id": "1",
            "uploader": "u",
            "timestamp": 1728000000,
            "view_count": 10,
            "like_count": 2,
            "comment_count": 1,
            "description": "hello #cozy",
            "webpage_url": "https://www.tiktok.com/@u/video/1",
        },
        "cozy",
    )
    assert item and item["engagement"]["likes"] == 2 and item["date"]
    assert credits_exhausted("HTTPError: HTTP 402: Payment Required")
    assert not credits_exhausted(None)
    assert discovery_query("instagram", "cozy game") == "cozy game instagram reel"
    print("ok")
