"""Mainstream news & RSS/OPML source for last30days.

Shells out to ``news-rss-pp-cli`` (free, keyless). The CLI combines Google News
RSS (primary), Bing News RSS (summaries, direct publisher URLs, failover), and
any local OPML/pack feeds synced into its SQLite FTS5 store, with built-in
anti-spam guardrails (evergreen-domain blocking, syndication demotion,
cross-source deduplication, per-publisher domain caps).

Activation gate: default-on whenever ``news-rss-pp-cli`` is on PATH.
``pipeline.available_sources`` checks ``shutil.which`` before including
``news_rss``. The functions below also detect the missing-binary case.

Surface choice: ``news --json --days <N> --limit <L> -- <query>`` (NOT
``--agent``, which enables ``--compact`` and trims summary/metadata fields).
"""

from __future__ import annotations

import datetime
from email.utils import parsedate_to_datetime
import json
import os
import re
import shutil
import threading
import time
from typing import Any, Dict, List
from urllib.parse import parse_qs, urlparse

from . import cjk, log, subproc
from .fusion import _normalize_url
from .relevance import token_overlap_relevance


CLI_BIN = "news-rss-pp-cli"

DEPTH_CONFIG = {
    "quick": 4,
    "default": 8,
    "deep": 15,
}

SEARCH_TIMEOUT = 30
MIN_HEADLINE_WORDS = 3

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]{0,15}://)[^\s/?#]+@")
_ALLOWED_SOURCES = frozenset({"google", "bing", "local"})

_CHILD_ENV_ALLOWLIST = frozenset({
    "PATH", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA",
    "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
    "XDG_STATE_HOME", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC",
    "PATHEXT", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
    "TZ", "NO_COLOR", "TERM", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
})


def _scrub_url_userinfo(text: str) -> str:
    return _URL_USERINFO_RE.sub(r"\1", text) if text else text


def _child_env() -> Dict[str, str]:
    """Allowlisted child environment for news-rss-pp-cli."""
    return {
        name: value
        for name, value in os.environ.items()
        if name.upper() in _CHILD_ENV_ALLOWLIST or name.upper().startswith("LC_")
    }


def _log(msg: str) -> None:
    log.source_log("News RSS", msg, tty_only=False)


def _is_available() -> bool:
    """True when the news-rss-pp-cli binary is on PATH."""
    return shutil.which(CLI_BIN) is not None


def _today_utc() -> datetime.date:
    return datetime.datetime.now(datetime.timezone.utc).date()


def _utc_date(moment: datetime.datetime) -> datetime.date:
    """The UTC calendar day of a timestamp; naive timestamps are treated as UTC."""
    if moment.tzinfo is not None:
        moment = moment.astimezone(datetime.timezone.utc)
    return moment.date()


def _parse_iso_date(value: Any) -> datetime.date | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if len(raw) >= 10 and _ISO_DATE_RE.match(raw[:10]):
        if len(raw) == 10:
            try:
                return datetime.date.fromisoformat(raw)
            except ValueError:
                return None
        candidate = raw[:-1] + "+00:00" if raw[-1:] in ("Z", "z") else raw
        try:
            return _utc_date(datetime.datetime.fromisoformat(candidate))
        except OverflowError:
            return None
        except ValueError:
            # An unrecognized suffix after a valid calendar-date prefix keeps
            # the date-only fallback this parser has always accepted.
            try:
                return datetime.date.fromisoformat(raw[:10])
            except ValueError:
                return None
    try:
        return _utc_date(parsedate_to_datetime(raw))
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def _window_days(from_date: str | None, to_date: str | None) -> int:
    """Compute a safe ``--days`` value covering ``from_date`` through today in UTC."""
    start = _parse_iso_date(from_date)
    if start is None:
        return 30
    today = _today_utc()
    end = _parse_iso_date(to_date) or today
    anchor = max(end, today)
    span = (anchor - start).days + 1
    return max(1, min(365, span))


def _sanitize_sources_csv(raw: Any) -> str:
    """Validate optional comma-separated source override (google,bing,local)."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    tokens = [
        tok.strip().lower()
        for tok in raw.split(",")
        if tok.strip().lower() in _ALLOWED_SOURCES
    ]
    seen: list[str] = []
    for tok in tokens:
        if tok not in seen:
            seen.append(tok)
    return ",".join(seen)


def _build_search_args(
    topic: str,
    *,
    days: int = 30,
    limit: int = 18,
    sources_csv: str = "",
    db_path: str = "",
) -> List[str]:
    args = [
        CLI_BIN,
        "news",
        "--json",
        "--days",
        str(max(1, min(365, days))),
        "--limit",
        str(max(1, limit)),
    ]
    if sources_csv:
        args += ["--sources", sources_csv]
    if db_path:
        args += ["--db", db_path]
    args += ["--", topic]
    return args


def _record_iso_date(rec: Dict[str, Any]) -> str | None:
    """Return the article's YYYY-MM-DD date from published_date or published_at."""
    for key in ("published_date", "published_at", "date"):
        parsed = _parse_iso_date(rec.get(key))
        if parsed is not None:
            return parsed.isoformat()
    return None


def _unwrap_bing_redirect(raw_url: str) -> str:
    """Extract the target publisher URL from Bing News ``apiclick.aspx`` redirects."""
    if not raw_url:
        return ""
    try:
        parsed = urlparse(raw_url)
    except ValueError:
        return raw_url
    host = (parsed.hostname or "").lower()
    if (host == "bing.com" or host.endswith(".bing.com")) and "/news/apiclick.aspx" in parsed.path.lower():
        targets = parse_qs(parsed.query).get("url") or []
        for candidate in targets:
            cand = candidate.strip()
            if not cand:
                continue
            try:
                inner = urlparse(cand)
            except ValueError:
                continue
            if inner.scheme.lower() in {"http", "https"} and inner.netloc:
                return cand
    return raw_url


def _clean_publisher(raw: str) -> str:
    """Trim SEO tagline suffixes from verbose RSS publisher names."""
    pub = raw.strip()
    if len(pub) <= 30:
        return pub
    for sep in (" - ", " | "):
        if sep in pub:
            head = pub.split(sep, 1)[0].strip()
            if len(head) >= 2:
                return head
    return pub


def _best_url(rec: Dict[str, Any]) -> str:
    """Prefer a direct canonical publisher URL over Google/Bing News redirects."""
    canonical = _unwrap_bing_redirect(str(rec.get("canonical_url") or "").strip())
    url = _unwrap_bing_redirect(str(rec.get("url") or "").strip())
    if canonical and "news.google.com/rss/articles/" not in canonical:
        return canonical
    return url or canonical


def _coerce_items(data: Any) -> List[Dict[str, Any]] | None:
    """Extract the items array from ``news-rss-pp-cli news --json`` output.

    Returns None when the top-level JSON shape is unexpected so callers can
    distinguish malformed output from a legitimate empty result set.
    """
    if isinstance(data, dict):
        items = data.get("items")
        if items is None and "query" in data:
            return []
        if isinstance(items, list):
            return [r for r in items if isinstance(r, dict)]
        results = data.get("results")
        if isinstance(results, list):
            return [r for r in results if isinstance(r, dict)]
        return None
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    return None


def _run_cli(
    cmd: List[str],
    timeout: int,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> Dict[str, Any]:
    """Invoke news-rss-pp-cli and return ``{"results": [...]}``. Never raises."""
    if not _is_available():
        return {"results": [], "error": f"{CLI_BIN} not on PATH"}
    subproc_kwargs: Dict[str, Any] = {"timeout": timeout, "env": _child_env()}
    if deadline is not None:
        subproc_kwargs["deadline_monotonic"] = deadline
    if cancel is not None:
        subproc_kwargs["cancel"] = cancel
    try:
        result = subproc.run_with_timeout(cmd, **subproc_kwargs)
    except subproc.SubprocTimeout as exc:
        msg = _scrub_url_userinfo(str(exc))
        _log(f"Timeout: {msg}")
        return {"results": [], "error": msg}
    except FileNotFoundError as exc:
        msg = _scrub_url_userinfo(str(exc))
        _log(f"Binary missing: {msg}")
        return {"results": [], "error": msg}
    except OSError as exc:
        msg = _scrub_url_userinfo(str(exc))
        _log(f"Spawn failed: {msg}")
        return {"results": [], "error": msg}

    if result.returncode != 0:
        stderr = _scrub_url_userinfo(result.stderr or "")
        snippet = stderr.strip().splitlines()[:1]
        first = snippet[0] if snippet else f"exit {result.returncode}"
        _log(f"CLI exit {result.returncode}: {first}")
        return {"results": [], "error": first}

    stdout = (result.stdout or "").strip()
    if not stdout:
        return {"results": []}
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        msg = _scrub_url_userinfo(str(exc))
        _log(f"JSON decode failed: {msg}")
        return {"results": [], "error": f"json decode: {msg}"}

    items = _coerce_items(data)
    if items is None:
        msg = "unexpected News RSS response shape"
        _log(msg)
        return {"results": [], "error": msg}

    out: Dict[str, Any] = {"results": items}
    if isinstance(data, dict):
        if isinstance(data.get("sources_used"), list):
            out["sources_used"] = data["sources_used"]
        if isinstance(data.get("fetch_failures"), list) and data["fetch_failures"]:
            out["fetch_failures"] = data["fetch_failures"]
    return out


def search_news_rss(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    config: Dict[str, Any] | None = None,
    *,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> Dict[str, Any]:
    """Search mainstream news and synced OPML RSS feeds via news-rss-pp-cli.

    Windows records strictly to ``from_date..to_date`` on each article's ISO
    date; undated articles (rare) pass through with low date confidence.
    """
    if not topic or not topic.strip():
        return {"results": []}
    if not _is_available():
        return {"results": [], "error": f"{CLI_BIN} not on PATH"}
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return {"results": [], "error": "News RSS search cancelled or deadline exceeded"}

    cfg = config or {}
    limit = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    days = _window_days(from_date, to_date)
    sources_csv = _sanitize_sources_csv(
        cfg.get("LAST30DAYS_NEWS_RSS_SOURCES")
        or os.environ.get("LAST30DAYS_NEWS_RSS_SOURCES")
    )
    db_path = str(
        cfg.get("LAST30DAYS_NEWS_RSS_DB")
        or os.environ.get("LAST30DAYS_NEWS_RSS_DB")
        or ""
    ).strip()

    fetch_limit = min(40, limit + 8)
    cmd = _build_search_args(
        topic.strip(),
        days=days,
        limit=fetch_limit,
        sources_csv=sources_csv,
        db_path=db_path,
    )
    _log(f"news '{topic.strip()}' (days={days}, cap={limit})")
    cli_kwargs: Dict[str, Any] = {}
    if deadline is not None:
        cli_kwargs["deadline"] = deadline
    if cancel is not None:
        cli_kwargs["cancel"] = cancel
    response = _run_cli(cmd, timeout=SEARCH_TIMEOUT, **cli_kwargs)

    records = response.get("results") or []
    if isinstance(records, list):
        in_window: list[dict[str, Any]] = []
        undated: list[dict[str, Any]] = []
        dropped = 0
        for rec in records:
            iso = _record_iso_date(rec)
            if iso is None:
                undated.append(rec)
            elif from_date <= iso <= to_date:
                in_window.append(rec)
            else:
                dropped += 1
        if dropped:
            _log(f"dropped {dropped} articles outside {from_date}..{to_date}")
        kept = in_window + undated
        if len(kept) > limit:
            kept = kept[:limit]
        response["results"] = kept

    return response


def summarize_fetch_failures(response: Dict[str, Any]) -> str:
    """Summarize upstream ``fetch_failures`` reported by news-rss-pp-cli.

    Returns an empty string when no fetch failures are present.
    """
    if not isinstance(response, dict):
        return ""
    failures = response.get("fetch_failures")
    if not isinstance(failures, list) or not failures:
        return ""
    parts: list[str] = []
    for entry in failures[:3]:
        if not isinstance(entry, dict):
            continue
        src = str(entry.get("source") or "feed").strip()
        err = _scrub_url_userinfo(str(entry.get("error") or "fetch failed").strip())
        parts.append(f"{src}: {err}")
    if len(failures) > 3:
        parts.append(f"+{len(failures) - 3} more")
    return "; ".join(parts)


def _is_valid_headline(title: str) -> bool:
    """Reject bare publication-name header rows while keeping CJK headlines without spaces."""
    if not title:
        return False
    if cjk.has_cjk(title):
        return len(title) >= 4
    return len(title.split()) >= MIN_HEADLINE_WORDS


def parse_news_rss_response(
    response: Dict[str, Any],
    query: str = "",
) -> List[Dict[str, Any]]:
    """Transform ``search_news_rss()`` output into normalized raw dicts for
    ``normalize._normalize_news_rss``.
    """
    raw_items = response.get("results") or []
    if not isinstance(raw_items, list):
        return []

    parsed: List[Dict[str, Any]] = []
    seen_urls: set[str] = set()
    for idx, rec in enumerate(raw_items):
        if not isinstance(rec, dict):
            continue
        title = str(rec.get("clean_title") or rec.get("title") or "").strip()
        if not _is_valid_headline(title):
            continue
        url = _best_url(rec)
        if not url:
            continue
        url_key = _normalize_url(url)
        if url_key in seen_urls:
            continue

        publisher = _clean_publisher(str(rec.get("publisher") or ""))
        domain = str(rec.get("publisher_domain") or "").strip()
        summary = str(rec.get("summary") or "").strip()
        content = str(rec.get("content") or "").strip()
        body = summary or content[:600] or title
        iso_date = _record_iso_date(rec)
        rss_source = str(rec.get("source") or "").strip()

        raw_cluster = rec.get("cluster_count")
        try:
            cluster_count = max(1, int(raw_cluster)) if raw_cluster is not None else 1
        except (TypeError, ValueError):
            cluster_count = 1

        outlets_raw = rec.get("cluster_outlets")
        cluster_outlets: list[str] = []
        if isinstance(outlets_raw, list):
            for o in outlets_raw:
                if isinstance(o, dict):
                    pub = _clean_publisher(str(o.get("publisher") or ""))
                    if pub and pub not in cluster_outlets:
                        cluster_outlets.append(pub)
                elif isinstance(o, str):
                    pub = _clean_publisher(o)
                    if pub and pub not in cluster_outlets:
                        cluster_outlets.append(pub)

        if query:
            text_for_rel = f"{title} {body}".strip() if body != title else title
            rel = token_overlap_relevance(query, text_for_rel)
            min_rel = 0.15 if cjk.has_cjk(query) else 0.20
            if rel < min_rel:
                continue
        else:
            rel = 0.7

        seen_urls.add(url_key)
        rank_decay = max(0.0, 0.10 - idx * 0.005)
        cluster_bonus = min(0.10, max(0, cluster_count - 1) * 0.03)
        relevance = round(min(1.0, max(0.2, rel * 0.85 + rank_decay + cluster_bonus)), 2)

        why_parts: list[str] = []
        if publisher:
            why_parts.append(publisher)
        if cluster_count > 1:
            why_parts.append(f"{cluster_count} outlets")
        if rss_source:
            why_parts.append(rss_source)
        why = " · ".join(why_parts) if why_parts else "Mainstream news RSS"

        parsed.append({
            "id": str(rec.get("id") or url),
            "title": title,
            "summary": body,
            "url": url,
            "publisher": publisher or domain,
            "publisher_domain": domain,
            "date": iso_date,
            "cluster_count": cluster_count,
            "cluster_outlets": cluster_outlets,
            "rss_source": rss_source,
            "relevance": relevance,
            "why_relevant": why,
        })

    return parsed
