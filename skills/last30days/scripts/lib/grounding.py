"""Web search retrieval via Brave Search, Exa, Serper, Parallel, or a keyless floor."""

from __future__ import annotations

import math
import re
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
from urllib.parse import urlparse

from . import dates, env, fusion, http, parallel_mcp, proxy, public_host, relevance, schema, web_search_keyless


@dataclass(frozen=True)
class GroundedClaimText:
    """Candidate text with its exact primary evidence item."""

    candidate_id: str
    title: str
    summary: str
    item: schema.SourceItem


def claim_source_map(report: schema.Report) -> dict[str, GroundedClaimText]:
    """Expose only candidate claims that have a clean primary-item trace.

    Freshness verification deliberately starts here instead of scanning all
    report prose. A candidate without a primary ``SourceItem`` cannot produce
    an auditable per-claim verdict.
    """
    grounded: dict[str, GroundedClaimText] = {}
    for candidate in report.ranked_candidates:
        item = schema.candidate_primary_item(candidate)
        if item is None:
            continue
        grounded[candidate.candidate_id] = GroundedClaimText(
            candidate_id=candidate.candidate_id,
            title=candidate.title,
            summary=candidate.snippet or item.snippet or item.body,
            item=item,
        )
    return grounded


# ---------------------------------------------------------------------------
# Brave Search API
# ---------------------------------------------------------------------------

def brave_search(
    query: str, date_range: tuple[str, str], api_key: str, count: int = 5,
    freshness: str | None = None,
    *,
    include_news: bool = False,
    deadline_monotonic: float | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[dict], dict]:
    """``freshness`` overrides the request's date-range freshness (e.g. "pm").

    ``deadline_monotonic`` and ``cancel`` bound the request to a caller's run.
    """
    url = (
        "https://api.search.brave.com/res/v1/web/search?"
        + urllib.parse.urlencode(
            {
                "q": query,
                "count": count,
                "freshness": freshness or f"{date_range[0]}to{date_range[1]}",
            }
        )
    )
    data = http.request(
        "GET", url, headers={"X-Subscription-Token": api_key}, timeout=15,
        deadline_monotonic=deadline_monotonic, cancel=cancel,
    )
    items = []
    web = _result_rows(data.get("web"))
    for i, r in enumerate(web if include_news else web[:count]):
        if not isinstance(r, dict) or not public_host.is_public_address_syntax(r.get("url")):
            continue
        raw_date = r.get("page_age")
        pub_date = _normalize_date(raw_date[:10]) if isinstance(raw_date, str) else None
        if _known_date_out_of_range(pub_date, date_range):
            continue
        items.append({
            "id": f"WB{i + 1}",
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "source_domain": _domain(r.get("url", "")),
            "snippet": r.get("description") or "",
            "date": pub_date,
            "relevance": 0.8,
            "why_relevant": "Brave web search",
            "metadata": {"date_window_basis": "server_bounds"},
        })
    if include_news:
        items = _with_dated_news(items, _result_rows(data.get("news")), query, date_range, count, backend="brave")
    artifact = {"label": "brave", "webSearchQueries": [query], "resultCount": len(items)}
    return items, artifact


# ---------------------------------------------------------------------------
# Exa AI Search
# ---------------------------------------------------------------------------

# Exa's company and people indexes reject publication-date filters (HTTP 400).
# people also rejects excludeDomains. See https://exa.ai/docs/reference/search
_EXA_UNDATED_CATEGORIES = frozenset({"company", "people"})
_EXA_SEARCH_URL = "https://api.exa.ai/search"


def exa_api_key(config: dict | None) -> str:
    """Return EXA_API_KEY when the caller configured one, else ''."""
    return str((config or {}).get("EXA_API_KEY") or "")


def _exa_snippet(result: dict) -> str:
    """Prefer highlights (Exa's recommended excerpt) and fall back to text."""
    highlights = result.get("highlights")
    if isinstance(highlights, str) and highlights.strip():
        return highlights[:500]
    if isinstance(highlights, list):
        parts = [part for part in highlights if isinstance(part, str) and part.strip()]
        if parts:
            return " ".join(parts)[:500]
    return (result.get("text") or "")[:500]


def _exa_search_body(
    query: str,
    count: int,
    date_range: tuple[str, str] | None = None,
    *,
    category: str | None = None,
    objective: str | None = None,
) -> dict:
    """Build an Exa /search body.

    Highlights are the recommended content shape
    (https://exa.ai/docs/search/best-practices). Publication-date filters stay
    on dated, uncategorized paths only: ``company`` and ``people`` reject them.
    """
    body: dict = {
        "query": query,
        "type": "auto",
        "numResults": count,
        "contents": {"highlights": True},
    }
    if objective:
        body["objective"] = objective
    if category:
        body["category"] = category
    if date_range and category not in _EXA_UNDATED_CATEGORIES:
        body["startPublishedDate"] = f"{date_range[0]}T00:00:00.000Z"
        body["endPublishedDate"] = f"{date_range[1]}T23:59:59.999Z"
    return body


def exa_search(
    query: str,
    date_range: tuple[str, str] | None,
    api_key: str,
    count: int = 5,
    *,
    category: str | None = None,
    objective: str | None = None,
    deadline_monotonic: float | None = None,
    retries: int | None = None,
) -> tuple[list[dict], dict]:
    """Search Exa. ``date_range`` is omitted for entity lookups and for
    ``category`` values that reject publication-date filters. A caller with a
    wall-clock budget passes ``deadline_monotonic`` and fewer ``retries``."""
    limits: dict = {}
    if deadline_monotonic is not None:
        limits["deadline_monotonic"] = deadline_monotonic
    if retries is not None:
        limits["retries"] = retries
    data = http.request(
        "POST", _EXA_SEARCH_URL,
        headers={"x-api-key": api_key},
        json_data=_exa_search_body(
            query, count, date_range, category=category, objective=objective,
        ),
        timeout=15,
        **limits,
    )
    items = []
    for i, r in enumerate((data.get("results", []))[:count]):
        if not isinstance(r, dict):
            continue
        url = r.get("url", "")
        if not url:
            continue
        raw_date = r.get("publishedDate") or ""
        pub_date = _normalize_date(raw_date.split("T")[0] if "T" in raw_date else raw_date[:10]) if raw_date else None
        if date_range and _known_date_out_of_range(pub_date, date_range):
            continue
        metadata = {}
        if date_range and category not in _EXA_UNDATED_CATEGORIES:
            metadata["date_window_basis"] = "server_bounds"
        items.append({
            "id": f"WE{i + 1}",
            "title": r.get("title", ""),
            "url": url,
            "source_domain": _domain(url),
            "snippet": _exa_snippet(r),
            "date": pub_date,
            "relevance": 0.8,
            "why_relevant": "Exa web search",
            "metadata": metadata,
        })
    artifact = {"label": "exa", "webSearchQueries": [query], "resultCount": len(items)}
    if category:
        artifact["category"] = category
    return items, artifact


def exa_company_search(
    query: str,
    api_key: str,
    count: int = 8,
    *,
    objective: str | None = None,
) -> tuple[list[dict], dict]:
    """Undated ``category=company`` search. Never sends publication dates."""
    return exa_search(
        query, None, api_key, count, category="company", objective=objective,
    )


def exa_people_search(
    query: str,
    api_key: str,
    count: int = 5,
    *,
    objective: str | None = None,
    deadline_monotonic: float | None = None,
    retries: int | None = None,
) -> tuple[list[dict], dict]:
    """Undated ``category=people`` search. Never sends dates or excludeDomains."""
    return exa_search(
        query, None, api_key, count, category="people", objective=objective,
        deadline_monotonic=deadline_monotonic, retries=retries,
    )


# ---------------------------------------------------------------------------
# Serper (Google Search wrapper)
# ---------------------------------------------------------------------------

def serper_search(
    query: str, date_range: tuple[str, str], api_key: str, count: int = 5,
    *, include_news: bool = False,
) -> tuple[list[dict], dict]:
    data = http.request(
        "POST", "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key},
        json_data={
            "q": query,
            "num": count,
            "tbs": f"cdr:1,cd_min:{_serper_date_param(date_range[0])},cd_max:{_serper_date_param(date_range[1])}",
        },
        timeout=15,
    )
    items = []
    organic = _result_rows(data.get("organic"))
    for i, r in enumerate(organic if include_news else organic[:count]):
        if not isinstance(r, dict) or not public_host.is_public_address_syntax(r.get("link")):
            continue
        raw_date = r.get("date") if isinstance(r.get("date"), str) else ""
        pub_date = _parse_serper_date(raw_date)
        if pub_date is None and _SERPER_RELATIVE_RE.match(raw_date.strip()):
            continue
        if _known_date_out_of_range(pub_date, date_range):
            continue
        items.append({
            "id": f"WS{i + 1}",
            "title": r.get("title", ""),
            "url": r.get("link", ""),
            "source_domain": _domain(r.get("link", "")),
            "snippet": r.get("snippet") or "",
            "date": pub_date,
            "relevance": 0.8,
            "why_relevant": "Serper web search",
            "metadata": {"date_window_basis": "server_bounds"},
        })
    if include_news:
        items = _with_dated_news(items, _result_rows(data.get("topStories")), query, date_range, count, backend="serper")
    artifact = {"label": "serper", "webSearchQueries": [query], "resultCount": len(items)}
    return items, artifact


# ---------------------------------------------------------------------------
# Parallel AI Search
# ---------------------------------------------------------------------------

def parallel_search(
    query: str, date_range: tuple[str, str], api_key: str, count: int = 5,
    *, deadline_monotonic: float | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[dict], dict]:
    current_window = date_range[1] >= datetime.now(timezone.utc).date().isoformat()
    data = http.request(
        "POST", "https://api.parallel.ai/v1/search",
        headers={"x-api-key": api_key, "Content-Type": "application/json"},
        json_data={
            "search_queries": [query],
            "advanced_settings": {
                "max_results": count,
                "source_policy": {"after_date": date_range[0]},
            },
        },
        timeout=15,
        deadline_monotonic=deadline_monotonic, cancel=cancel,
    )
    items = []
    for i, r in enumerate((data.get("results", []))[:count]):
        if not isinstance(r, dict):
            continue
        url = r.get("url", "")
        if not url:
            continue
        raw_date = r.get("publish_date") or ""
        pub_date = _normalize_date(raw_date[:10]) if raw_date else None
        if _known_date_out_of_range(pub_date, date_range):
            continue
        if pub_date is None and not current_window:
            continue
        items.append({
            "id": f"WP{i + 1}",
            "title": r.get("title", ""),
            "url": url,
            "source_domain": _domain(url),
            "snippet": ((r.get("excerpts") or [""])[0] or "")[:500],
            "date": pub_date,
            "relevance": 0.8,
            "why_relevant": "Parallel AI web search",
            "metadata": {
                "date_window_basis": "server_start_current" if current_window else "server_start"
            },
        })
    artifact = {"label": "parallel", "webSearchQueries": [query], "resultCount": len(items)}
    return items, artifact


_SERPER_RELATIVE_RE = re.compile(
    r"^(?:about\s+)?(\d+)\s+(minute|min|hour|hr|day|week|month|year)s?\s+ago$", re.I
)
_SERPER_RELATIVE_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}
_SERPER_RELATIVE_WORDS = {"just now": 0, "today": 0, "yesterday": 1}


def _now() -> datetime:
    """Query-time UTC clock. Isolated so tests can pin it."""
    return datetime.now(timezone.utc)


def _parse_serper_relative(raw: str, now: datetime | None = None) -> str | None:
    """Resolve Serper's relative dates ("2 hours ago") to an ISO date.

    Google renders a relative date for recent results, so the fresher a result
    is the more likely it arrives in this form. Left unparsed it becomes None
    and `_in_date_range` drops the item, which silently empties the web lane on
    short research windows.

    The label states the result's age **at query time**, so it resolves against
    the clock rather than against the end of the research window. The two differ
    whenever `--as-of` names a past window: a result inside a window ending two
    weeks ago is still labelled with its age as of today, and anchoring to the
    window end would place it a further two weeks back and discard it.

    Sub-day units ("N minutes/hours ago") are subtracted from the clock rather
    than rounded up to the current date, which would name the wrong day across
    midnight: at 00:30 "23 hours ago" is yesterday. Residual slack comes only
    from the timezone `_now()` reads against Google's.

    An age large enough to overflow `timedelta` or run past the end of `date`
    reads as unparseable, like any other junk label, so one malformed value
    cannot abort the whole result loop in `serper_search`.
    """
    anchor = now or _now()
    text = raw.strip().lower()
    if text in _SERPER_RELATIVE_WORDS:
        return (anchor.date() - timedelta(days=_SERPER_RELATIVE_WORDS[text])).isoformat()
    m = _SERPER_RELATIVE_RE.match(text)
    if not m:
        return None
    unit = {"min": "minute", "hr": "hour"}.get(m.group(2), m.group(2))
    try:
        amount = int(m.group(1).lstrip("0") or "0")
        if unit == "minute":
            return (anchor - timedelta(minutes=amount)).date().isoformat()
        if unit == "hour":
            return (anchor - timedelta(hours=amount)).date().isoformat()
        return (
            anchor.date() - timedelta(days=amount * _SERPER_RELATIVE_DAYS[unit])
        ).isoformat()
    except (OverflowError, ValueError):
        return None


def _parse_serper_date(raw: str, now: datetime | None = None) -> str | None:
    if not raw:
        return None
    normalized = _normalize_date(raw)
    if normalized:
        return normalized
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return _parse_serper_relative(raw, now)


def _result_rows(section: object) -> list:
    if isinstance(section, dict):
        section = section.get("results")
    return section if isinstance(section, list) else []


def _with_dated_news(
    web: list[dict], stories: list, query: str, date_range: tuple[str, str], count: int, *, backend: str,
) -> list[dict]:
    """Interleave dated stories and web results from one response at the requested limit."""
    if not stories or count <= 0:
        return web[:max(count, 0)]
    web_by_url = {}
    for item in web:
        web_by_url.setdefault(fusion._normalize_url(item["url"]), item)
    news_by_url = {}
    brave = backend == "brave"
    now = _now()
    for index, story in enumerate(stories, 1):
        if not isinstance(story, dict):
            continue
        url = story.get("url" if brave else "link")
        title = story.get("title")
        if not public_host.is_public_address_syntax(url) or not isinstance(title, str) or not title.strip():
            continue
        raw_date = (story.get("page_age") or story.get("age")) if brave else story.get("date")
        day = _parse_serper_date(raw_date, now) if isinstance(raw_date, str) else None
        if not _in_date_range(day, date_range):
            continue
        key = fusion._normalize_url(url)
        if key in news_by_url:
            continue
        snippet = story.get("description" if brave else "snippet")
        if not isinstance(snippet, str) or not snippet.strip():
            snippet = web_by_url.get(key, {}).get("snippet", "")
        news_by_url[key] = {
            "id": f"WBN{index}" if brave else f"WSN{index}",
            "title": title.strip(), "url": url, "source_domain": _domain(url),
            "snippet": snippet, "date": day, "relevance": 0.8,
            "why_relevant": "Brave news result" if brave else "Serper top story",
            "metadata": {"date_window_basis": "server_bounds", "web_result_type": "news"},
        }
    if not news_by_url:
        return web[:count]
    # The carousel can be longer than the entire stream. Let stories that name
    # the subject reach the report ranker, keeping the provider order on ties.
    topic = relevance.PreparedQuery(query)
    news = sorted(news_by_url.values(), key=lambda item: relevance.token_overlap_relevance(
        topic, f"{item['title']} {item['snippet']}",
    ), reverse=True)
    other_web = (item for key, item in web_by_url.items() if key not in news_by_url)
    items = []
    for pair in zip_longest(news, other_web):
        for item in pair:
            if item is not None:
                items.append(item)
                if len(items) == count:
                    return items
    return items




# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

def configured_backend(config: dict) -> str | None:
    """Return the first configured search API backend, excluding keyless search.

    A backend the user holds a key for wins over one served by the API-key
    proxy (lib/proxy.py), whatever their order below.
    """
    backends = (
        ("brave", "BRAVE_API_KEY"),
        ("exa", "EXA_API_KEY"),
        ("serper", "SERPER_API_KEY"),
        ("parallel", "PARALLEL_API_KEY"),
    )
    for backend, key in backends:
        if config.get(key) and not proxy.is_sentinel(config.get(key)):
            return backend
    for backend, key in backends:
        # A proxy lane the service said it cannot serve is skipped for the run.
        if config.get(key) and not proxy.provider_unavailable(backend):
            return backend
    return None


def web_search(
    query: str,
    date_range: tuple[str, str],
    config: dict,
    backend: str | None = None,
    *,
    include_news: bool = False,
    deadline_monotonic: float | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[dict], dict]:
    """Run web search with the specified or auto-detected backend."""
    backend = env.web_backend(config, backend)
    if backend != "auto":
        return _web_search_with(
            backend,
            query,
            date_range,
            config,
            include_news=include_news,
            deadline_monotonic=deadline_monotonic,
            cancel=cancel,
        )
    tried: set[str] = set()
    while True:
        chosen = configured_backend(config) or (
            "keyless" if env.keyless_web_allowed(config) else "none"
        )
        try:
            return _web_search_with(
                chosen,
                query,
                date_range,
                config,
                include_news=include_news,
                deadline_monotonic=deadline_monotonic,
                cancel=cancel,
            )
        except Exception:
            # The service has no key for this proxied provider: try the next
            # backend instead of failing the web source.
            if chosen in tried or not proxy.provider_unavailable(chosen):
                raise
            tried.add(chosen)


def _web_search_with(
    backend: str,
    query: str,
    date_range: tuple[str, str],
    config: dict,
    *,
    include_news: bool = False,
    deadline_monotonic: float | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[dict], dict]:
    items: list[dict] = []
    artifact: dict = {}
    effective_deadline = (
        deadline_monotonic
        if deadline_monotonic is not None
        else config.get("_research_deadline")
    )
    effective_cancel = (
        cancel
        if cancel is not None
        else config.get("_enrich_cancel")
    )
    news_options = {"include_news": True} if include_news else {}
    if backend == "brave":
        key = config.get("BRAVE_API_KEY")
        if not key:
            raise RuntimeError("BRAVE_API_KEY is required when web_backend='brave'")
        items, artifact = brave_search(query, date_range, key, **news_options)
    elif backend == "exa":
        key = config.get("EXA_API_KEY")
        if not key:
            raise RuntimeError("EXA_API_KEY is required when web_backend='exa'")
        items, artifact = exa_search(query, date_range, key)
    elif backend == "serper":
        key = config.get("SERPER_API_KEY")
        if not key:
            raise RuntimeError("SERPER_API_KEY is required when web_backend='serper'")
        items, artifact = serper_search(query, date_range, key, **news_options)
    elif backend == "parallel":
        key = config.get("PARALLEL_API_KEY")
        if not key:
            raise RuntimeError("PARALLEL_API_KEY is required when web_backend='parallel'")
        items, artifact = parallel_search(query, date_range, key)
    elif backend == "parallel-mcp":
        # The MCP client is not behind the http.request proxy seam, so it
        # never receives the proxy-lane placeholder.
        mcp_kwargs: dict = {}
        if effective_deadline is not None:
            mcp_kwargs["deadline_monotonic"] = min(
                effective_deadline,
                time.monotonic() + parallel_mcp._DEFAULT_SEARCH_TIMEOUT,
            )
        if effective_cancel is not None:
            mcp_kwargs["cancel"] = effective_cancel
        items, artifact = parallel_mcp.search(
            query, date_range, proxy.real_key(config.get("PARALLEL_API_KEY")),
            **mcp_kwargs,
        )
    elif backend == "keyless":
        keyless_kwargs: dict = {}
        if effective_deadline is not None:
            keyless_kwargs["deadline_monotonic"] = effective_deadline
        if effective_cancel is not None:
            keyless_kwargs["cancel"] = effective_cancel
        items, artifact = web_search_keyless.keyless_search(
            query, date_range, config, **keyless_kwargs,
        )
    elif backend != "none":
        raise ValueError(f"Unsupported web backend: {backend!r}")
    else:
        return [], {}
    enrich_deadline = _reddit_enrich_deadline(effective_deadline)
    budget_stopped = bool(
        (effective_cancel is not None and effective_cancel.is_set())
        or (enrich_deadline is not None and time.monotonic() >= enrich_deadline)
    )
    if items and not _reddit_excluded(config) and not budget_stopped:
        # Reddit enrichment is a best-effort secondary fetch on already-retrieved
        # web results. Isolate its HTTP failures in a throwaway capture sink so a
        # reddit.com fetch failure (e.g. a 403 on a datacenter IP) is not
        # attributed to the web/grounding source itself — which would otherwise
        # discard the successfully retrieved results and report the source failed.
        enrich_kwargs: dict = {}
        if effective_deadline is not None:
            enrich_kwargs["deadline_monotonic"] = effective_deadline
        if effective_cancel is not None:
            enrich_kwargs["cancel"] = effective_cancel
        with http.capture_failures():
            items = _enrich_reddit_items(items, **enrich_kwargs)
    return items, artifact


# Reserve headroom before the outer run deadline so optional Reddit enrichment
# never crowds the stream future timeout and causes retrieved web results to be discarded.
_REDDIT_ENRICH_HEADROOM_SECONDS = 3.0


def _reddit_enrich_deadline(deadline_monotonic: float | None) -> float | None:
    if deadline_monotonic is None:
        return None
    return deadline_monotonic - _REDDIT_ENRICH_HEADROOM_SECONDS


def _reddit_excluded(config: dict) -> bool:
    """Return True when EXCLUDE_SOURCES contains 'reddit'.

    Respects the same suppression knob the pipeline uses for source gating,
    so a user who set EXCLUDE_SOURCES=reddit doesn't get Reddit content
    smuggled back in via web-search URLs.
    """
    raw = (config.get("EXCLUDE_SOURCES") or "").split(",")
    return any(s.strip().lower() == "reddit" for s in raw)


def _enrich_reddit_items(
    items: list[dict],
    *,
    deadline_monotonic: float | None = None,
    cancel: threading.Event | None = None,
) -> list[dict]:
    """Enrich web search results that are Reddit threads with body and comments.

    Claude Code's WebFetch blocks reddit.com, so the model can't retrieve
    Reddit content from web search results. Anonymous thread ``.json`` has
    been refused since 2026, so the threads are filled through the Reddit
    hydrator (Arctic Shift), which needs no key and never calls reddit.com.
    A thread the hydrator could not fill stays as the search result gave it.

    Callers should gate this with EXCLUDE_SOURCES=reddit handling (see
    `_reddit_excluded`) so a user who explicitly excluded Reddit doesn't
    get Reddit content via web-search URLs.
    """
    from . import reddit_hydrate, reddit_refs

    enrich_deadline = _reddit_enrich_deadline(deadline_monotonic)
    if (cancel is not None and cancel.is_set()) or (
        enrich_deadline is not None and time.monotonic() >= enrich_deadline
    ):
        return items
    refs_by_item: list[tuple[dict, reddit_refs.ThreadRef]] = []
    for item in items:
        ref = reddit_refs.canonical_thread(str(item.get("url") or ""))
        if ref is not None:
            ref.provenance.add("web")
            refs_by_item.append((item, ref))
    if not refs_by_item:
        return items
    hydrate_kwargs: dict = {}
    if enrich_deadline is not None:
        hydrate_kwargs["deadline"] = enrich_deadline
    try:
        hydrated = reddit_hydrate.hydrate(
            [ref for _item, ref in refs_by_item],
            **hydrate_kwargs,
        )
    except (http.DeadlineExceeded, TimeoutError) as exc:
        sys.stderr.write(f"[Web] Reddit enrichment timed out: {exc}\n")
        return items
    except Exception as exc:  # enrichment is best-effort on results already in hand
        sys.stderr.write(f"[Web] Reddit enrichment failed: {exc}\n")
        return items
    by_id: dict[str, dict] = {}
    for thread in hydrated.items:
        if not isinstance(thread, dict) or thread.get("engagement_source") == reddit_refs.UNKNOWN:
            continue
        meta = thread.get("metadata")
        post_id = meta.get("post_id") if isinstance(meta, dict) else None
        if post_id:
            by_id[str(post_id)] = thread
    for item, ref in refs_by_item:
        thread = by_id.get(ref.post_id)
        if thread is None:
            continue
        if not item.get("date") and thread.get("date"):
            item["date"] = thread["date"]
        selftext = thread.get("selftext") or ""
        if selftext:
            item["snippet"] = selftext[:2000]
        thread_eng = thread.get("engagement")
        if isinstance(thread_eng, dict):
            thread_score = thread_eng.get("score")
            if (
                isinstance(thread_score, (int, float))
                and not isinstance(thread_score, bool)
                and math.isfinite(thread_score)
            ):
                item["reddit_thread_score"] = thread_score
        subreddit = str(thread.get("subreddit") or ref.subreddit or "").strip().removeprefix("r/")
        if subreddit:
            item["reddit_subreddit"] = subreddit
        top = thread.get("top_comments") or []
        if top:
            enriched_comments: list[dict] = []
            for c in top[:5]:
                if not isinstance(c, dict):
                    continue
                entry: dict = {
                    "score": c.get("score"),
                    "excerpt": str(c.get("body") or c.get("excerpt") or "")[:200],
                    "depth": c.get("depth", 0),
                }
                if c.get("id"):
                    entry["id"] = str(c["id"])
                if c.get("author"):
                    entry["author"] = str(c["author"])
                if c.get("date"):
                    entry["date"] = str(c["date"])
                comment_url = c.get("url")
                if not comment_url:
                    permalink = str(c.get("permalink") or "")
                    if permalink.startswith(("http://", "https://")):
                        comment_url = permalink
                    elif permalink.startswith("/"):
                        comment_url = f"https://reddit.com{permalink}"
                if comment_url:
                    entry["url"] = str(comment_url)
                if isinstance(c.get("is_uploader"), bool):
                    entry["is_uploader"] = c["is_uploader"]
                if c.get("score_pending"):
                    entry["score_pending"] = True
                enriched_comments.append(entry)
            if enriched_comments:
                item["top_comments"] = enriched_comments
        item["enriched_via"] = "arctic"
    return items


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalize_date(value: object) -> str | None:
    if value is None:
        return None
    parsed = dates.parse_date(str(value).strip())
    if not parsed:
        return None
    return parsed.date().isoformat()


def _serper_date_param(iso_date: str) -> str:
    """Convert YYYY-MM-DD to MM/DD/YYYY for Serper tbs parameter."""
    parts = iso_date.split("-")
    return f"{parts[1]}/{parts[2]}/{parts[0]}"


def _in_date_range(pub_date: str | None, date_range: tuple[str, str]) -> bool:
    if not pub_date:
        return False
    return date_range[0] <= pub_date <= date_range[1]


def _known_date_out_of_range(pub_date: str | None, date_range: tuple[str, str]) -> bool:
    """True when a parseable date falls outside the window. Unknown dates stay."""
    return pub_date is not None and not _in_date_range(pub_date, date_range)


def _domain(url: str) -> str:
    return urlparse(url).netloc.strip().lower()
