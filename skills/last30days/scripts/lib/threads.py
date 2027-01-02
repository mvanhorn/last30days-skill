"""Threads keyword search for /last30days through a headless browser.

An existing ScrapeCreators key keeps the original search backend.
Without one, the browser path needs no key. The search runs
``lib/threads.py`` as a child process; that helper drives
Playwright against the public, logged-out ``threads.com/search`` page and
returns the posts the page renders. Running it out of process keeps
Playwright's event loop off the pipeline's worker threads, and lets the
research deadline kill a stuck browser through ``subproc``.

Interpreter, first match wins:
  1. ``LAST30DAYS_THREADS_PYTHON`` - a Python that has Playwright installed.
  2. The running interpreter, when it can import ``playwright``.
  3. ``uv run --with playwright`` - requires Chrome or Chromium on disk.

The browser is Playwright's Chromium (``python -m playwright install
chromium``) with an installed Google Chrome as the fallback.
``LAST30DAYS_THREADS_BROWSER=off`` turns the browser lane off. Opt-in via
INCLUDE_SOURCES=threads or ``--search threads``.

Optional official API: ``THREADS_ACCESS_TOKEN`` adds
Graph ``keyword_search`` results, and ``THREADS_APP_TOKEN`` reports a
matching US/JP trending topic (and its posts with advanced access). Either
lane alone is enough; with both, browser copies win on duplicates because
they carry the like/reply/repost counts the API does not return.
"""

from __future__ import annotations

import sys

# Run by path, Python puts this file's directory (lib/) first on sys.path,
# where lib/http.py would shadow the stdlib ``http`` package Playwright and
# urllib import. Drop that entry before any other import.
if __name__ == "__main__":
    import os as _os

    _here = _os.path.realpath(_os.path.dirname(_os.path.abspath(__file__)))
    sys.path[:] = [p for p in sys.path
                   if _os.path.realpath(_os.path.abspath(p or ".")) != _here]

import argparse
import os
import json
import re
import threading
import time
from typing import Any, Dict, Iterator, List
from urllib.parse import quote

import importlib.util
import math
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Tuple

if __name__ != "__main__":
    from . import auth_safety, dates, http, log, subproc
    from .relevance import token_overlap_relevance as _compute_relevance


SCRAPECREATORS_BASE = "https://api.scrapecreators.com/v1/threads"


def _sc_base() -> str:
    if SCRAPECREATORS_BASE != "https://api.scrapecreators.com/v1/threads":
        return SCRAPECREATORS_BASE
    from . import env
    return f"{env.get_scrapecreators_base_url()}/v1/threads"


BROWSER_ENV = "LAST30DAYS_THREADS_BROWSER"
PYTHON_ENV = "LAST30DAYS_THREADS_PYTHON"
# Run by path (it never imports lib), so it ships inside lib/ and every
# bundle that vendors lib/ (the MCP .mcpb) carries it.
HELPER = Path(__file__).resolve()
PLAYWRIGHT_REQ = "playwright>=1.49,<2"

# results: posts kept; modes: helper search tabs; timeout: helper budget (s).
DEPTH_CONFIG = {
    "quick":   {"results": 10, "modes": "recent", "timeout": 40, "scrolls": 0},
    "default": {"results": 20, "modes": "recent,top", "timeout": 60, "scrolls": 1},
    "deep":    {"results": 40, "modes": "recent,top", "timeout": 90, "scrolls": 2},
}
# Extra time on top of the helper budget for `uv run` to resolve Playwright
# (first run downloads it) and for the browser to start.
_LAUNCH_GRACE = 45
_CAPTURE_LIMIT_BYTES = 4 * 1024 * 1024
# Whole budget for the official API calls (search + trends), which run beside
# the browser.
_API_BUDGET = 25
_OFF_VALUES = {"0", "off", "false", "no", "disable", "disabled"}
# The child gets no API keys: only what Python, uv and Playwright need.
_CHILD_ENV_ALLOWLIST = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "TEMP", "TMP", "LANG",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LOCALAPPDATA", "APPDATA",
    "USERPROFILE", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
}
_CHILD_ENV_PREFIXES = ("LC_", "PLAYWRIGHT_", "UV_", "XDG_")


def _log(msg: str):
    log.source_log("Threads", msg, tty_only=False)


API_BASE = "https://graph.threads.net/v1.0"
USER_TOKEN_ENV = "THREADS_ACCESS_TOKEN"
APP_TOKEN_ENV = "THREADS_APP_TOKEN"
TRENDS_COUNTRY_ENV = "LAST30DAYS_THREADS_TRENDS_COUNTRY"
TREND_COUNTRIES = ("US", "JP")
POST_FIELDS = "id,shortcode,text,media_type,permalink,timestamp,username,is_quote_post,is_reply"
# keyword_search rejects `since` before this (2023-07-05, Threads' launch).
_MIN_SINCE = 1688540400
_TREND_ID_RE = re.compile(r"^[0-9]+$")
# A trend must share most of the topic's words to count as a match.
TREND_MATCH_FLOOR = 0.6
_TIMEOUT = 15
_CODE_RE = re.compile(r"/post/([A-Za-z0-9_-]+)")


def _token(config: Optional[Dict[str, Any]], name: str) -> Tuple[Optional[str], Optional[str]]:
    return auth_safety.normalize_header_token((config or {}).get(name))


def user_token_present(config: Optional[Dict[str, Any]]) -> bool:
    token, err = _token(config, USER_TOKEN_ENV)
    return bool(token) and not err


def app_token_present(config: Optional[Dict[str, Any]]) -> bool:
    token, err = _token(config, APP_TOKEN_ENV)
    return bool(token) and not err


def trends_country(config: Optional[Dict[str, Any]]) -> str:
    raw = str((config or {}).get(TRENDS_COUNTRY_ENV) or "US").strip().upper()
    return raw if raw in TREND_COUNTRIES else "US"


def _remaining(deadline: Optional[float]) -> float:
    if deadline is None:
        return float(_TIMEOUT)
    return deadline - time.monotonic()


def _get(
    path: str,
    params: Dict[str, Any],
    token: str,
    raw_token: Any,
    deadline: Optional[float],
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """One Graph GET. Returns the JSON body, or {"error": scrubbed message}."""
    if cancel is not None and cancel.is_set():
        return {"error": "research cancelled"}
    remaining = _remaining(deadline)
    if remaining < 2:
        return {"error": "research deadline reached"}
    req_kwargs: Dict[str, Any] = {
        "headers": {"Authorization": f"Bearer {token}"},
        "params": params,
        "timeout": min(_TIMEOUT, remaining),
        "retries": 1,
        "sensitive_url": True,
        "deadline_monotonic": deadline,
    }
    if cancel is not None:
        req_kwargs["cancel"] = cancel
    try:
        # Bearer header, not the access_token query parameter: the token
        # stays out of URLs (proxy logs, redirects, percent-encoded forms the
        # scrubber would not recognise).
        data = http.get(
            f"{API_BASE}/{path}",
            **req_kwargs,
        )
    except Exception as exc:  # http.HTTPError and transport failures alike
        detail = str(exc)
        body = getattr(exc, "body", None)
        if isinstance(body, str) and body:
            detail = f"{detail} {body[:300]}"
        safe = auth_safety.scrub_secrets(detail, (raw_token, token))
        return {"error": f"{type(exc).__name__}: {safe}"}
    if not isinstance(data, dict):
        return {"error": "non-object JSON response"}
    if data.get("error"):
        return {"error": auth_safety.scrub_secrets(str(data["error"]), (raw_token, token))}
    return data


def _to_web_shape(post: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map a Graph media object onto the web post shape lib/threads parses."""
    if not isinstance(post, dict):
        return None
    permalink = str(post.get("permalink") or "")
    match = _CODE_RE.search(permalink)
    taken_at = None
    stamp = str(post.get("timestamp") or "")
    if stamp:
        try:
            taken_at = int(datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S%z").timestamp())
        except ValueError:
            taken_at = None
    shaped = {
        "id": str(post.get("id") or ""),
        "code": str(post.get("shortcode") or (match.group(1) if match else "")),
        "caption": {"text": str(post.get("text") or "")},
        "user": {"username": str(post.get("username") or "")},
        "permalink": permalink,
        "taken_at": taken_at,
        "_via": "threads_api",
    }
    return shaped if (shaped["id"] or shaped["code"]) else None


def _utc_day_start(day: str) -> Optional[int]:
    try:
        parsed = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return int(parsed.timestamp())


def window_bounds(from_date: str, to_date: str,
                  now: Optional[float] = None) -> Tuple[Optional[int], Optional[int]]:
    """Unix ``since``/``until`` for a UTC ``YYYY-MM-DD`` window, inclusive.

    A date string would mean midnight, cutting off the window's last day, so
    ``until`` is the start of the day after ``to_date``. Graph requires
    ``since >= 1688540400``, ``until <= now`` and ``since < until``; a bound
    that cannot meet that is left out.
    """
    now = time.time() if now is None else now
    since = _utc_day_start(from_date)
    if since is not None:
        since = max(since, _MIN_SINCE)
    until = _utc_day_start(to_date)
    if until is not None:
        until += int(timedelta(days=1).total_seconds())
        if until > now or (since is not None and until <= since):
            until = None
    if since is not None and since >= now:
        since = None
    return since, until


def keyword_search(
    query: str,
    from_date: str,
    to_date: str,
    limit: int,
    config: Dict[str, Any],
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Return keyword posts and identify each failed search mode."""
    raw = (config or {}).get(USER_TOKEN_ENV)
    token, err = auth_safety.normalize_header_token(raw)
    if err:
        return {"posts": [], "error": err}
    if not token:
        return {"posts": [], "error": f"No {USER_TOKEN_ENV} configured"}
    posts: List[Dict[str, Any]] = []
    errors: List[str] = []
    since, until = window_bounds(from_date, to_date)
    for search_type in ("RECENT", "TOP"):
        if cancel is not None and cancel.is_set():
            errors.append(f"{search_type}: research cancelled")
            break
        params = {
            "q": query,
            "search_type": search_type,
            "fields": POST_FIELDS,
            "limit": max(1, min(100, int(limit))),
        }
        if since is not None:
            params["since"] = since
        if until is not None:
            params["until"] = until
        data = _get("keyword_search", params, token, raw, deadline, cancel)
        if data.get("error"):
            errors.append(f"{search_type}: {data['error']}")
            continue
        for post in data.get("data") or []:
            shaped = _to_web_shape(post)
            if shaped:
                posts.append(shaped)
    out: Dict[str, Any] = {"posts": posts}
    if errors:
        out["error"] = "; ".join(errors)
    _log(f"keyword_search '{query}': {len(posts)} posts")
    return out


def matching_trend(
    topic: str,
    config: Dict[str, Any],
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """The trending topic matching ``topic`` and its posts, when there is one.

    Returns {"trend": {...} or None, "posts": [...], "error"?: str}.
    """
    raw = (config or {}).get(APP_TOKEN_ENV)
    token, err = auth_safety.normalize_header_token(raw)
    if err:
        return {"trend": None, "posts": [], "error": err}
    if not token:
        return {"trend": None, "posts": []}
    country = trends_country(config)
    data = _get("trending_topics", {"country_code": country}, token, raw, deadline, cancel)
    if data.get("error"):
        return {"trend": None, "posts": [], "error": str(data["error"])}
    best, best_score = None, 0.0
    for trend in data.get("trends") or []:
        if not isinstance(trend, dict) or not _TREND_ID_RE.match(str(trend.get("trend_id") or "")):
            continue
        text = f"{trend.get('title') or ''} {trend.get('description') or ''}"
        score = _compute_relevance(topic, text)
        if score > best_score:
            best, best_score = trend, score
    if best is None or best_score < TREND_MATCH_FLOOR:
        return {"trend": None, "posts": []}
    trend = {
        "title": str(best.get("title") or ""),
        "description": str(best.get("description") or ""),
        "trend_id": str(best["trend_id"]),
        "country": country,
    }
    _log(f"topic is trending in {country}: {trend['title']}")
    posts_data = _get(
        f"{trend['trend_id']}/posts",
        {"trending_post_type": "top",
         "fields": "id,shortcode,text,media_type,permalink,timestamp,username"},
        token, raw, deadline, cancel,
    )
    posts = []
    if posts_data.get("error"):
        # Posts need advanced Trending Topics access; the trend still counts.
        _log("trend posts unavailable (needs advanced Trending Topics access)")
        return {"trend": trend, "posts": [], "partial_error": f"Trend posts: {posts_data['error']}"}
    else:
        for post in posts_data.get("data") or []:
            shaped = _to_web_shape(post)
            if shaped:
                shaped["_trend"] = trend["title"]
                posts.append(shaped)
    return {"trend": trend, "posts": posts}


def browser_enabled(config: Optional[Dict[str, Any]]) -> bool:
    """False when LAST30DAYS_THREADS_BROWSER is set to an off value."""
    raw = (config or {}).get(BROWSER_ENV)
    if raw is None:
        raw = os.environ.get(BROWSER_ENV)
    return str(raw or "").strip().lower() not in _OFF_VALUES


def _uv_path() -> Optional[str]:
    return shutil.which("uv")


def _find_browser() -> Optional[str]:
    """Return an executable the helper can launch directly.

    The helper tries Playwright’s Chromium, then system Chrome or Chromium. ``uv run --with playwright`` installs the
    Python package only, never a browser, so uv on PATH alone is not enough.
    """
    custom = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if custom == "0":
        spec = importlib.util.find_spec("playwright")
        custom = str(Path(spec.origin).parent / "driver/package/.local-browsers") if spec and spec.origin else ""
    home = Path.home()
    caches = [Path(custom)] if custom else [
        home / "Library" / "Caches" / "ms-playwright",
        home / ".cache" / "ms-playwright",
        Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local") / "ms-playwright",
    ]
    for cache in caches:
        try:
            for directory in sorted(cache.glob("chromium*-*"), reverse=True):
                for pattern in ("*/headless_shell", "*/chrome-headless-shell", "*/chrome",
                                "*/chrome.exe", "*/headless_shell.exe", "*/chrome-headless-shell.exe",
                                "*/*.app/Contents/MacOS/Chromium",
                                "*/*.app/Contents/MacOS/Google Chrome for Testing"):
                    for path in directory.glob(pattern):
                        if path.is_file() and os.access(path, os.X_OK):
                            return str(path)
        except OSError:
            continue
    chrome = [
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        home / "Applications" / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome",
        Path("/opt/google/chrome/chrome"),
    ]
    for root in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"),
                 os.environ.get("LOCALAPPDATA")):
        if root:
            chrome.append(Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe")
    for path in chrome:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        if executable := shutil.which(name):
            return executable
    return None


def browser_installed() -> bool:
    return bool(_find_browser())


def browser_command(config: Optional[Dict[str, Any]]) -> Optional[List[str]]:
    """Command prefix that runs the helper with Playwright, or None."""
    if (config or {}).get("SCRAPECREATORS_API_KEY") or not browser_enabled(config) or not HELPER.is_file() or not browser_installed():
        return None
    override = str((config or {}).get(PYTHON_ENV) or os.environ.get(PYTHON_ENV) or "").strip()
    if override:
        # A bare name resolves through PATH; a path must be an executable.
        resolved = shutil.which(override) or (override if os.access(override, os.X_OK) else None)
        return [resolved, str(HELPER)] if resolved else None
    if importlib.util.find_spec("playwright") is not None:
        return [sys.executable, str(HELPER)]
    uv = _uv_path()
    if uv:
        return [uv, "run", "--quiet", "--no-project", "--with", PLAYWRIGHT_REQ,
                "python", str(HELPER)]
    return None


def _describe_browser(config: Optional[Dict[str, Any]]) -> str:
    if not browser_enabled(config):
        return f"browser off ({BROWSER_ENV})"
    cmd = browser_command(config)
    if cmd is None:
        if HELPER.is_file() and not browser_installed():
            return "needs a browser: python -m playwright install chromium (or Google Chrome)"
        return "needs Playwright (pip install playwright) or uv on PATH"
    if len(cmd) > 1 and cmd[1] == "run":
        return "Playwright via uv run (keyless)"
    return f"Playwright via {Path(cmd[0]).name} (keyless)"


def describe_backend(config: Optional[Dict[str, Any]]) -> str:
    """One-line human description of how Threads would run here."""
    if (config or {}).get("SCRAPECREATORS_API_KEY"):
        return "ScrapeCreators"
    parts = [_describe_browser(config)]
    if user_token_present(config):
        parts.append("official API keyword search")
    if app_token_present(config):
        parts.append(f"trending topics ({trends_country(config)})")
    return " + ".join(parts)


def is_available(config: Optional[Dict[str, Any]]) -> bool:
    """True when any of the three search backends is available."""
    return (
        bool((config or {}).get("SCRAPECREATORS_API_KEY"))
        or user_token_present(config)
        or browser_command(config) is not None
    )


def _child_env() -> Dict[str, str]:
    env = {
        k: v for k, v in os.environ.items()
        if k.upper() in _CHILD_ENV_ALLOWLIST or k.upper().startswith(_CHILD_ENV_PREFIXES)
    }
    # A pipe on Windows defaults to the ANSI code page; keep stdio UTF-8.
    executable = _find_browser()
    if executable:
        env["LAST30DAYS_THREADS_EXECUTABLE"] = executable
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _extract_core_subject(topic: str) -> str:
    """Extract the core subject from a verbose query for Threads search.

    Threads' own search answers "No results." to long multi-word queries
    (four words already fail, three usually work) and to leaked boolean
    operators (the planner emits "A OR B"). Strip operators and noise, cap
    to the three most salient words.
    """
    from .query import SOCIAL_NOISE, extract_core_subject
    core = extract_core_subject(topic, noise=SOCIAL_NOISE, max_words=3)
    return " ".join(core.rstrip("?!.").split()[:3])


def _query_ladder(core: str) -> List[str]:
    """The query, then shorter prefixes, for Threads' long-query blind spot.

    A lone word is too broad for a multi-word topic, so the ladder stops at
    two words.
    """
    words = core.split()
    if len(words) <= 1:
        return [core] if core else []
    return [" ".join(words[:n]) for n in range(len(words), 1, -1)]


def _parse_date(item: Dict[str, Any]) -> Optional[str]:
    """Parse a Threads post date (unix ``taken_at``) to YYYY-MM-DD."""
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


def _parse_items(raw_items: List[Dict[str, Any]], core_topic: str, *, scrapecreators: bool = False) -> List[Dict[str, Any]]:
    """Parse raw Threads post objects (web shape) into normalized dicts."""
    items = []
    for i, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            continue
        primary_id = raw.get("id") if scrapecreators else raw.get("pk")
        post_id = str(primary_id or raw.get("id") or raw.get("pk") or raw.get("code") or f"TH{i + 1}")
        caption = (raw.get("text") if scrapecreators else None) or raw.get("caption")
        if isinstance(caption, dict):
            text = caption.get("text") or ""
        else:
            text = caption or raw.get("text") or raw.get("content") or ""
        text = str(text)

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

        code = str(raw.get("code") or raw.get("shortcode") or "")
        url = str(raw.get("permalink") or raw.get("canonical_url") or "")
        if not url.startswith(("https://www.threads.com/", "https://www.threads.net/")):
            url = ""
        if not url and code and handle:
            url = f"https://www.threads.com/@{handle}/post/{code}"
        elif not url and code:
            url = f"https://www.threads.com/post/{code}"

        if scrapecreators:
            url = raw.get("url") or raw.get("share_url") or ""
            if not url and code:
                url = f"https://www.threads.net/post/{code}"
            elif not url and handle and post_id:
                url = f"https://www.threads.net/@{handle}/post/{post_id}"

        rank_score = max(0.3, 1.0 - (i * 0.02))
        engagement_boost = min(0.2, math.log1p(likes + reposts) / 40)
        text_relevance = _compute_relevance(core_topic, text)
        relevance = min(1.0, text_relevance * 0.5 + rank_score * 0.3 + engagement_boost + 0.1)

        why = f"Threads: @{handle}: {text[:60]}" if text else f"Threads: {handle}"
        if raw.get("_trend"):
            why = f"Threads trending ({raw['_trend']}): @{handle}: {text[:60]}"
        items.append({
            "id": post_id,
            "handle": handle,
            "display_name": display_name,
            "text": text,
            "url": url,
            "date": _parse_date(raw),
            "engagement": {
                "likes": likes,
                "replies": replies,
                "reposts": reposts,
                "quotes": quotes,
            },
            "relevance": round(relevance, 2),
            "why_relevant": why,
        })
    return items


def _run_helper(cmd: List[str], cfg: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
    """Run the browser helper; return its JSON or {"error": ...}."""
    helper_budget = float(cfg["timeout"])
    deadline = config.get("_research_deadline")
    cancel = config.get("_enrich_cancel")
    if cancel is not None and cancel.is_set():
        return {"error": "browser cancelled"}
    # The helper's own clock starts only after `uv run` and Playwright are up
    # (a cold uv cache takes a while), so it also gets an absolute wall-clock
    # end: it stops searching and prints what it has before the research
    # deadline kills the process group.
    stop_epoch = time.time() + helper_budget + _LAUNCH_GRACE
    if deadline is not None:
        left = deadline - time.monotonic()
        helper_budget = min(helper_budget, max(5.0, left - 5))
        stop_epoch = min(stop_epoch, time.time() + left - 5)
    full_cmd = list(cmd) + [
        "--modes", cfg["modes"],
        "--timeout", f"{helper_budget:.0f}",
        "--stop-epoch", f"{stop_epoch:.1f}",
        "--scrolls", str(cfg["scrolls"]),
        "--",
    ] + list(cfg["queries"])
    subproc_kwargs: Dict[str, Any] = {
        "timeout": helper_budget + _LAUNCH_GRACE,
        "env": _child_env(),
        "deadline_monotonic": deadline,
        "capture_limit_bytes": _CAPTURE_LIMIT_BYTES,
    }
    if cancel is not None:
        subproc_kwargs["cancel"] = cancel
    try:
        result = subproc.run_with_timeout(full_cmd, **subproc_kwargs)
    except subproc.SubprocTimeout as exc:
        return {"error": f"browser timed out: {exc}"}
    except OSError as exc:
        return {"error": f"browser could not start: {type(exc).__name__}: {exc}"}
    out = (result.stdout or "").strip()
    if result.returncode != 0 or not out:
        tail = (result.stderr or "").strip().splitlines()[-1:] or [f"exit {result.returncode}"]
        return {"error": f"browser helper failed: {tail[0][:300]}"}
    try:
        # Only "\n" ends the JSON line; splitlines() would also break on
        # U+2028 and friends if a post carried them unescaped.
        data = json.loads(out.rsplit("\n", 1)[-1])
    except ValueError:
        return {"error": "browser helper returned non-JSON output"}
    return data if isinstance(data, dict) else {"error": "browser helper returned non-object JSON"}


def _scrapecreators_subject(topic: str) -> str:
    """Extract core subject from verbose query for Threads search.

    The ScrapeCreators Threads keyword endpoint only returns hits for short
    (1-2 word) queries; 3+ words or leaked boolean operators (the planner
    emits "A OR B") return zero. Strip boolean operators and cap to the two
    most salient words.
    """
    from .query import SOCIAL_NOISE, extract_core_subject
    core = extract_core_subject(topic, noise=SOCIAL_NOISE, max_words=2)
    return " ".join(core.rstrip("?!.").split()[:2])



def _search_scrapecreators(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: str = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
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
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return {"items": [], "error": "Threads search cancelled or deadline exceeded"}

    config = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    core_topic = _scrapecreators_subject(topic)

    _log(f"Searching for '{core_topic}' (depth={depth}, limit={config['results']})")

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
        data = http.get(
            f"{_sc_base()}/search",
            **req_kwargs,
        )
    except Exception as e:
        safe_err = auth_safety.scrub_secrets(str(e), (raw_token, clean_token))
        _log(f"ScrapeCreators error: {type(e).__name__}: {safe_err}")
        return {"items": [], "error": f"{type(e).__name__}: {safe_err}"}

    if not isinstance(data, dict):
        return {"items": [], "error": "Threads returned unexpected non-object response"}
    raw_items = (
        data.get("items")
        or data.get("data")
        or data.get("threads")
        or data.get("posts")
        or data.get("search_results")
        or []
    )
    if not isinstance(raw_items, list):
        raw_items = []

    raw_items = raw_items[:config["results"]]

    items = _parse_items(raw_items, core_topic, scrapecreators=True)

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


def search_threads(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
    *,
    deadline: Optional[float] = None,
    cancel: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Use ScrapeCreators if configured, otherwise browser and official API.

    Returns:
        Dict with 'items', 'error' on failure, 'partial_error' when posts
        survive a failure, and 'trend' on a trending topic match.
    """
    config = config or {}
    effective_deadline = deadline if deadline is not None else config.get("_research_deadline")
    effective_cancel = cancel if cancel is not None else config.get("_enrich_cancel")
    if token is not None or config.get("SCRAPECREATORS_API_KEY"):
        sc_kwargs: Dict[str, Any] = {}
        if effective_deadline is not None:
            sc_kwargs["deadline"] = effective_deadline
        if effective_cancel is not None:
            sc_kwargs["cancel"] = effective_cancel
        return _search_scrapecreators(
            topic,
            from_date,
            to_date,
            depth,
            token if token is not None else config["SCRAPECREATORS_API_KEY"],
            **sc_kwargs,
        )
    cmd = browser_command(config)
    use_api = user_token_present(config)
    if cmd is None and not use_api:
        return {"items": [], "error": f"Threads unavailable: {describe_backend(config)}"}

    cfg = dict(DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"]))
    core_topic = _extract_core_subject(topic)
    if not core_topic:
        return {"items": [], "error": "empty Threads query"}
    cfg["queries"] = _query_ladder(core_topic)
    helper_config = config
    if effective_deadline is not config.get("_research_deadline") or effective_cancel is not config.get("_enrich_cancel"):
        helper_config = {
            **config,
            "_research_deadline": effective_deadline,
            "_enrich_cancel": effective_cancel,
        }

    errors: List[str] = []
    api_posts: List[Dict[str, Any]] = []
    trend = None
    use_trends = app_token_present(config) and dates.is_today(to_date)

    def api_lane() -> Dict[str, Any]:
        # Bounded on its own: never longer than the API lane budget, never
        # past the research deadline.
        lane_deadline = time.monotonic() + _API_BUDGET
        if effective_deadline is not None:
            lane_deadline = min(lane_deadline, effective_deadline)
        out: Dict[str, Any] = {}
        if use_api:
            out["search"] = keyword_search(
                core_topic, from_date, to_date, cfg["results"], config, lane_deadline, effective_cancel)
        if use_trends:
            out["trending"] = matching_trend(core_topic, config, lane_deadline, effective_cancel)
        return out

    browser_posts: List[Dict[str, Any]] = []
    # The API lane runs beside the browser instead of delaying it.
    with ThreadPoolExecutor(max_workers=1) as pool:
        api_future = http.submit_with_context(pool, api_lane) if (use_api or use_trends) else None
        if cmd is not None:
            _log(f"Browser search for '{core_topic}' (depth={depth}, modes={cfg['modes']})")
            data = _run_helper(cmd, cfg, helper_config)
            posts = data.get("posts") or []
            browser_posts = posts if isinstance(posts, list) else []
            if data.get("error"):
                _log(f"Browser error: {data['error']}")
                errors.append(str(data["error"]))
        api_out = api_future.result() if api_future is not None else {}

    api = api_out.get("search")
    if api:
        api_posts.extend(api.get("posts") or [])
        if api.get("error"):
            _log(f"API error: {api['error']}")
            errors.append(f"API: {api['error']}")
    trending = api_out.get("trending")
    if trending:
        trend = trending.get("trend")
        api_posts.extend(trending.get("posts") or [])
        if trending.get("error"):
            _log(f"Trending topics error: {trending['error']}")
            errors.append(f"Trending topics: {trending['error']}")
        if trending.get("partial_error"):
            errors.append(trending["partial_error"])

    raw_items = _merge_posts(browser_posts, api_posts)
    if not raw_items:
        out: Dict[str, Any] = {"items": []}
        if errors:
            out["error"] = "; ".join(errors)
        else:
            _log("No Threads posts found")
        if trend:
            out["trend"] = trend
        return out

    items = _parse_items(raw_items, core_topic)

    in_range = [i for i in items if i["date"] and from_date <= i["date"] <= to_date]
    out_of_range = len(items) - len(in_range)
    if in_range:
        items = in_range
        if out_of_range:
            _log(f"Filtered {out_of_range} posts outside date range")
    else:
        _log(f"No posts within date range, keeping all {len(items)}")

    # API posts carry no counts, so relevance breaks the tie among them.
    items.sort(key=lambda x: (x["engagement"]["likes"], x["relevance"]), reverse=True)
    items = items[:cfg["results"]]
    _log(f"Found {len(items)} Threads posts")
    out = {"items": items}
    if errors:
        out["partial_error" if items else "error"] = "; ".join(errors)
    if trend:
        out["trend"] = trend
    return out


def _post_key(raw: Dict[str, Any]) -> str:
    return str(raw.get("code") or raw.get("pk") or raw.get("id") or "")


def _merge_posts(browser_posts: List[Any], api_posts: List[Any]) -> List[Dict[str, Any]]:
    """Browser posts first (they carry engagement), then API-only posts."""
    merged: List[Dict[str, Any]] = []
    seen: Dict[str, Dict[str, Any]] = {}
    for raw in list(browser_posts) + list(api_posts):
        if not isinstance(raw, dict):
            continue
        key = _post_key(raw)
        if key and key in seen:
            # The browser copy wins, but keeps the API copy's trend label.
            if raw.get("_trend"):
                seen[key].setdefault("_trend", raw["_trend"])
            continue
        if key:
            seen[key] = raw
        merged.append(raw)
    return merged


def parse_threads_response(response: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse Threads search response to normalized format."""
    return response.get("items", [])


SEARCH_URL = "https://www.threads.com/search?q={q}"
# Logged out, ``serp_type=default`` is the fresh mix (mostly the last days)
# and a bare ``?q=`` is the all-time top list. ``filter=recent`` redirects to
# ``serp_type=default`` and ``serp_type=recent`` is ignored, so neither is used.
MODE_SUFFIX = {"recent": "&serp_type=default", "top": ""}
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_SJS_RE = re.compile(
    r'<script type="application/json"[^>]*data-sjs[^>]*>(.*?)</script>', re.S
)
_LOGIN_HINTS = ("log in", "login", "sign up")

# Fields worth sending back; the raw post object is ~60 keys and mostly media.
_KEEP_KEYS = (
    "pk", "id", "code", "taken_at", "caption", "like_count", "user",
    "text_post_app_info", "permalink", "canonical_url", "media_type",
)


def _iter_posts(node: Any) -> Iterator[Dict[str, Any]]:
    """Yield every Threads post object inside a decoded JSON tree."""
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if "taken_at" in cur and "user" in cur and ("code" in cur or "pk" in cur):
                yield cur
                continue
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)


def _slim(post: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: post.get(k) for k in _KEEP_KEYS if k in post}
    user = post.get("user") or {}
    if isinstance(user, dict):
        out["user"] = {
            "username": user.get("username"),
            "full_name": user.get("full_name"),
            "is_verified": user.get("is_verified"),
        }
    info = post.get("text_post_app_info") or {}
    if isinstance(info, dict):
        out["text_post_app_info"] = {
            k: info.get(k)
            for k in ("direct_reply_count", "repost_count", "quote_count", "reshare_count")
        }
    return out


def posts_from_html(html: str) -> List[Dict[str, Any]]:
    """Extract search-result posts from server-rendered Threads HTML."""
    posts: List[Dict[str, Any]] = []
    for blob in _SJS_RE.findall(html):
        if "taken_at" not in blob or "searchResults" not in blob:
            continue
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        posts.extend(_iter_posts(data))
    return posts


def posts_from_json_text(text: str) -> List[Dict[str, Any]]:
    """Extract posts from a GraphQL response body (may be NDJSON)."""
    if "taken_at" not in text:
        return []
    posts: List[Dict[str, Any]] = []
    for chunk in text.splitlines() or [text]:
        chunk = chunk.strip()
        if chunk.startswith("for (;;);"):
            chunk = chunk[len("for (;;);"):]
        if not chunk.startswith("{"):
            continue
        try:
            posts.extend(_iter_posts(json.loads(chunk)))
        except ValueError:
            continue
    return posts


def _launch(p, headless: bool):
    """Bundled Chromium first, then an installed Chrome as a fallback."""
    errors = []
    executable = os.environ.get("LAST30DAYS_THREADS_EXECUTABLE")
    choices = [{"executable_path": executable}] if executable else []
    for kwargs in [*choices, {}, {"channel": "chrome"}]:
        try:
            return p.chromium.launch(headless=headless, **kwargs)
        except Exception as exc:  # noqa: BLE001 - report every attempt
            first = (str(exc).splitlines() or [""])[0]
            errors.append(f"{kwargs.get('channel', 'chromium')}: {first}")
    raise RuntimeError(
        "no browser could start ("
        + "; ".join(errors)
        + "). Run: python -m playwright install chromium"
    )


def search(queries: List[str], modes: List[str], timeout_s: float, scrolls: int, headless: bool) -> Dict[str, Any]:
    """Run each mode; within a mode try ``queries`` in order until one hits.

    Threads answers "No results." to long multi-word queries, so the caller
    passes the query plus shorter fallbacks.
    """
    from playwright.sync_api import sync_playwright

    deadline = time.monotonic() + timeout_s
    seen: Dict[str, Dict[str, Any]] = {}
    pages: List[Dict[str, Any]] = []

    def add(found: List[Dict[str, Any]], mode: str) -> int:
        added = 0
        for post in found:
            key = str(post.get("pk") or post.get("code") or "")
            if key and key not in seen:
                slim = _slim(post)
                slim["_mode"] = mode
                seen[key] = slim
                added += 1
        return added

    with sync_playwright() as p:
        browser = _launch(p, headless)
        try:
            ctx = browser.new_context(locale="en-US", user_agent=USER_AGENT)
            page = ctx.new_page()
            current = {"mode": modes[0] if modes else "recent"}

            def on_response(resp):
                if "/graphql" not in resp.url:
                    return
                try:
                    body = resp.text()
                except Exception:  # noqa: BLE001 - body may be gone
                    return
                add(posts_from_json_text(body), current["mode"])

            page.on("response", on_response)
            for mode in modes:
                current["mode"] = mode
                for query in queries:
                    remaining_ms = (deadline - time.monotonic()) * 1000
                    if remaining_ms < 3000:
                        pages.append({"mode": mode, "query": query, "error": "search deadline reached"})
                        break
                    url = SEARCH_URL.format(q=quote(query)) + MODE_SUFFIX.get(mode, "")
                    before = len(seen)
                    found: List[Dict[str, Any]] = []
                    try:
                        page.goto(url, wait_until="domcontentloaded", timeout=min(remaining_ms, 30000))
                        for _ in range(scrolls):
                            if time.monotonic() > deadline - 2:
                                break
                            page.mouse.wheel(0, 5000)
                            page.wait_for_timeout(1200)
                        html = page.content()
                        found = posts_from_html(html)
                        add(found, mode)
                        if not found and "searchResults" not in html:
                            wait = max(500, min(2000, (deadline - time.monotonic()) * 1000))
                            body = (page.inner_text("body", timeout=wait) or "").lower()[:2000]
                            if any(h in body for h in _LOGIN_HINTS):
                                pages.append({"mode": mode, "query": query,
                                              "error": "login_wall: Threads showed a login page instead of results"})
                                continue
                    except Exception as exc:  # noqa: BLE001 - keep other modes
                        first = (str(exc).splitlines() or [""])[0] or type(exc).__name__
                        pages.append({"mode": mode, "query": query, "error": first})
                        continue
                    got = len(seen) - before
                    pages.append({"mode": mode, "query": query, "url": page.url, "new_posts": got})
                    # A query that rendered posts answered this mode, even when
                    # every post was already seen; shorter fallbacks would only
                    # broaden it.
                    if found or got:
                        break
        finally:
            browser.close()

    out: Dict[str, Any] = {"posts": list(seen.values()), "pages": pages}
    failures = [f"{pg['mode']}: {pg['error']}" for pg in pages if "error" in pg]
    if failures:
        out["error"] = "; ".join(dict.fromkeys(failures))
    return out


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("query", nargs="+", help="query, then shorter fallbacks")
    ap.add_argument("--modes", default="recent,top", help="comma list of recent,top")
    ap.add_argument("--timeout", type=float, default=60.0, help="total seconds")
    ap.add_argument("--stop-epoch", type=float, default=None,
                    help="absolute wall-clock time (time.time()) to stop by")
    ap.add_argument("--scrolls", type=int, default=1)
    ap.add_argument("--headed", action="store_true", help="show the browser (debug)")
    args = ap.parse_args(argv)

    modes = [m.strip() for m in args.modes.split(",") if m.strip() in MODE_SUFFIX]
    budget = args.timeout
    if args.stop_epoch is not None:
        # Startup (uv resolving Playwright, imports) already spent part of
        # the caller's window; stop by its absolute end, with room to print.
        budget = min(budget, args.stop_epoch - time.time() - 2)
    try:
        result = search(args.query, modes or ["recent"], max(1.0, budget), max(0, args.scrolls), not args.headed)
    except ImportError:
        result = {"posts": [], "error": "playwright_missing: pip install playwright && python -m playwright install chromium"}
    except Exception as exc:  # noqa: BLE001 - always answer with JSON
        first = (str(exc).splitlines() or [""])[0]
        result = {"posts": [], "error": f"{type(exc).__name__}: {first}"}
    # ASCII-only JSON: one "\n"-terminated line whatever the posts contain
    # (U+2028, emoji) and whatever the stdout encoding.
    json.dump(result, sys.stdout, ensure_ascii=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
