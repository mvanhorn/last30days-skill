"""dev.to (Forem) source for last30days.

Uses the public Forem API at dev.to (no key):

- ``/api/articles?tag=<tag>&top=<days>`` returns the most-engaged articles for
  a tag in the window. Precise, but only as good as the tag.
- ``/api/articles/search?q=<term>&top=<days>`` is free-text search sorted
  roughly by recency. Single distinctive terms match well; multi-word queries
  match loosely, so every search hit must pass the engine's token-overlap
  relevance check before it is kept.
- ``/api/comments?a_id=<id>`` returns the comment tree for an article.

The source is off by default. Host-inferred tags (``--devto-tags``) turn it
on for a run; ``INCLUDE_SOURCES=devto`` or ``--search devto`` turn it on
without tags, in which case only the keyword search runs. An unknown tag
returns ``[]`` with HTTP 200, so a wrong tag stays quiet instead of failing.

Both endpoints count ``top`` back from now and accept no end date, sort, or
date-range parameter. A window that ends before today therefore pages
through everything published since its start and filters locally, within
``HISTORICAL_MAX_PAGES`` and ``HISTORICAL_BUDGET_SECONDS``.
"""

from __future__ import annotations

import datetime
import html
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Any

from . import dates, fetch_memo, http, log
from .relevance import token_overlap_relevance

ARTICLES_URL = "https://dev.to/api/articles"
SEARCH_URL = "https://dev.to/api/articles/search"
COMMENTS_URL = "https://dev.to/api/comments"
_SEARCH_HEADERS = {"Accept": "application/vnd.forem.api-v1+json"}

TAG_LIMITS = {"quick": 1, "default": 2, "deep": 3}
SEARCH_PER_PAGE = {"quick": 10, "default": 20, "deep": 30}
TAG_PER_PAGE = 30
ENRICH_LIMIT = 3
MAX_COMMENTS = 5
SEARCH_RELEVANCE_FLOOR = 0.25
REQUEST_DEADLINE_SECONDS = 20.0
# Forem's per_page ceiling. A busy term ("kubernetes") has ~4,000 search hits
# over 78 days, about 2 MB and 4-5 s per full page.
HISTORICAL_PER_PAGE = 1000
HISTORICAL_MAX_PAGES = 10
HISTORICAL_BUDGET_SECONDS = 45.0
ENRICH_WAIT_SECONDS = 25.0

_TAG_RE = re.compile(r"[^a-z0-9]")
_SHORTENER_RE = re.compile(
    r"\b(?:bit\.ly|tinyurl\.com|tr\.ee|shorturl\.at|t\.co|rb\.gy|cutt\.ly|is\.gd|ow\.ly|tiny\.cc)/",
    re.IGNORECASE,
)


def _log(msg: str) -> None:
    log.source_log("dev.to", msg, tty_only=False)


def normalize_tag(value: str) -> str:
    return _TAG_RE.sub("", (value or "").lower().lstrip("#"))


def resolve_tags(tags: list[str] | None, depth: str = "default") -> list[str]:
    """Normalize and dedupe host-supplied tags, capped by depth."""
    resolved: list[str] = []
    for tag in (normalize_tag(t) for t in (tags or [])):
        if tag and tag not in resolved:
            resolved.append(tag)
    return resolved[: TAG_LIMITS.get(depth, TAG_LIMITS["default"])]


def _today() -> datetime.date:
    return datetime.datetime.now(datetime.timezone.utc).date()


def _is_historical(to_date: str | None) -> bool:
    return bool(to_date) and str(to_date) < _today().isoformat()


def _window_days(from_date: str | None, to_date: str | None) -> int:
    try:
        start = datetime.date.fromisoformat(from_date or "")
        # Forem counts top=N back from now, including for historical windows,
        # so the reach always runs to today and _in_window enforces to_date.
        # The extra day keeps all of from_date: a now-anchored cutoff of
        # exactly N days lands partway through it.
        return max(1, (_today() - start).days + 1)
    except ValueError:
        return 30


def _get_list(
    url: str,
    headers: dict[str, str] | None = None,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> list[dict[str, Any]]:
    if cancel is not None and cancel.is_set():
        raise http.DeadlineExceeded()
    end = time.monotonic() + REQUEST_DEADLINE_SECONDS
    if deadline is not None:
        end = min(end, deadline)
        if time.monotonic() >= end:
            raise http.DeadlineExceeded()

    def fetch() -> list[dict[str, Any]]:
        req_kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": 15,
            "retries": 2,
            "deadline_monotonic": end,
            "owned_get": True,
        }
        if cancel is not None:
            req_kwargs["cancel"] = cancel
        data = http.request("GET", url, **req_kwargs)
        if not isinstance(data, list):
            raise ValueError(f"unexpected dev.to response shape: {type(data).__name__}")
        return [row for row in data if isinstance(row, dict)]

    return fetch_memo.fetch_once(
        ("devto", url, tuple(sorted((headers or {}).items()))), fetch,
        timeout=max(0.0, end - time.monotonic()),
        cancel=cancel,
    )


def _published(article: dict[str, Any]) -> str:
    return dates.iso_day(article.get("published_at")) or ""


def _fetch_rows(
    base_url: str,
    params: dict[str, Any],
    to_date: str | None,
    *,
    label: str,
    deadline: float,
    partial_errors: list[str],
    headers: dict[str, str] | None = None,
    caller_deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> list[dict[str, Any]]:
    """Fetch one page for a current window, or page through a past one.

    Every page after the first stops at ``deadline``, which the caller shares
    across all endpoints so a deep run's tags cannot each spend the budget.
    """
    if not _is_historical(to_date):
        extra: dict[str, Any] = {}
        if caller_deadline is not None:
            extra["deadline"] = caller_deadline
        if cancel is not None:
            extra["cancel"] = cancel
        return _get_list(f"{base_url}?{urllib.parse.urlencode(params)}", headers=headers, **extra)
    rows: list[dict[str, Any]] = []
    for page in range(1, HISTORICAL_MAX_PAGES + 1):
        if cancel is not None and cancel.is_set():
            _log(f"{label}: stopped after {page - 1} pages on cancel")
            return rows
        if (page > 1 or caller_deadline is not None) and time.monotonic() >= deadline:
            _log(f"{label}: stopped after {page - 1} pages at the time budget; older in-window articles may be missing")
            return rows
        page_params = {**params, "per_page": HISTORICAL_PER_PAGE, "page": page}
        url = f"{base_url}?{urllib.parse.urlencode(page_params)}"
        extra = {}
        if page > 1 or caller_deadline is not None:
            extra["deadline"] = deadline
        if cancel is not None:
            extra["cancel"] = cancel
        try:
            batch = _get_list(url, headers=headers, **extra)
        except Exception as exc:
            if page == 1:
                raise
            detail = f"{label}: page {page} failed ({exc})"
            partial_errors.append(detail)
            _log(f"{detail}; keeping the {page - 1} pages fetched")
            return rows
        rows.extend(batch)
        if len(batch) < HISTORICAL_PER_PAGE:
            return rows
    _log(f"{label}: stopped at {HISTORICAL_MAX_PAGES} pages; older in-window articles may be missing")
    return rows


def _top_engaged(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    return sorted(
        rows,
        key=lambda row: int(row.get("public_reactions_count") or row.get("positive_reactions_count") or 0),
        reverse=True,
    )[:limit]


def _in_window(article: dict[str, Any], from_date: str | None, to_date: str | None) -> bool:
    published = _published(article)
    if not published:
        return True
    if from_date and published < from_date:
        return False
    if to_date and published > to_date:
        return False
    return True


def _article_text(article: dict[str, Any]) -> str:
    tags = article.get("tag_list") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    return " ".join([str(article.get("title") or ""), str(article.get("description") or ""), " ".join(tags)])


def search_devto(
    topic: str,
    from_date: str | None = None,
    to_date: str | None = None,
    *,
    depth: str = "default",
    tags: list[str] | None = None,
    search_query: str | None = None,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    """Fetch tag-feed and keyword-search articles for the topic.

    Returns ``{"articles": [...], "tags": [...], "errors": [...]}``. A failed
    endpoint is recorded in ``errors`` and the other endpoint still counts.
    """
    days = _window_days(from_date, to_date)
    historical = _is_historical(to_date)
    paging_deadline = time.monotonic() + HISTORICAL_BUDGET_SECONDS
    if deadline is not None:
        paging_deadline = min(paging_deadline, deadline)
    resolved_tags = resolve_tags(tags, depth)
    articles: dict[int, dict[str, Any]] = {}
    errors: list[str] = []
    partial_errors: list[str] = []

    for tag in resolved_tags:
        if (cancel is not None and cancel.is_set()) or (
            deadline is not None and time.monotonic() >= deadline
        ):
            errors.append(f"tag {tag}: deadline exceeded or cancelled")
            break
        params = {"tag": tag, "top": days, "per_page": TAG_PER_PAGE}
        try:
            rows = _fetch_rows(
                ARTICLES_URL, params, to_date, label=f"tag '{tag}'",
                deadline=paging_deadline, partial_errors=partial_errors,
                caller_deadline=deadline, cancel=cancel,
            )
        except Exception as exc:
            errors.append(f"tag {tag}: {exc}")
            _log(f"tag feed failed for '{tag}': {exc}")
            continue
        rows = [row for row in rows if row.get("id") is not None and _in_window(row, from_date, to_date)]
        if historical:
            rows = _top_engaged(rows, TAG_PER_PAGE)
        kept = 0
        for row in rows:
            row.setdefault("_devto_match", f"tag:{tag}")
            articles.setdefault(row["id"], row)
            kept += 1
        _log(f"tag '{tag}': {kept} articles in window")

    # Planner queries quote phrases for engines with phrase syntax; Forem
    # search treats the quotes as literal characters.
    query = (search_query or topic or "").replace('"', " ").strip()
    query = " ".join(query.split())
    if query:
        per_page = SEARCH_PER_PAGE.get(depth, SEARCH_PER_PAGE["default"])
        if (cancel is not None and cancel.is_set()) or (
            deadline is not None and time.monotonic() >= deadline
        ):
            errors.append("search: deadline exceeded or cancelled")
            rows = []
        else:
            params = {"q": query, "top": days, "per_page": per_page}
            try:
                rows = _fetch_rows(
                    SEARCH_URL, params, to_date, label=f"search '{query}'",
                    deadline=paging_deadline, partial_errors=partial_errors, headers=_SEARCH_HEADERS,
                    caller_deadline=deadline, cancel=cancel,
                )
            except Exception as exc:
                errors.append(f"search: {exc}")
                _log(f"search failed for '{query}': {exc}")
                rows = []
        kept = dropped = 0
        relevant = []
        for row in rows:
            if row.get("id") is None or not _in_window(row, from_date, to_date):
                continue
            if token_overlap_relevance(topic or query, _article_text(row)) < SEARCH_RELEVANCE_FLOOR:
                dropped += 1
                continue
            relevant.append(row)
        if historical:
            relevant = _top_engaged(relevant, per_page)
        for row in relevant:
            row.setdefault("_devto_match", "search")
            articles.setdefault(row["id"], row)
            kept += 1
        _log(f"search '{query}': kept {kept}, dropped {dropped} off-topic")

    result: dict[str, Any] = {"articles": list(articles.values()), "tags": resolved_tags, "errors": errors}
    attempted = len(resolved_tags) + (1 if query else 0)
    if partial_errors or (errors and len(errors) < attempted):
        result["partial_error"] = "; ".join(partial_errors + errors)
    if attempted and len(errors) == attempted:
        result["error"] = "; ".join(errors)
    return result


def parse_devto_response(response: dict[str, Any], query: str = "") -> list[dict[str, Any]]:
    """Map Forem articles to engine item dicts (the HN item shape)."""
    items: list[dict[str, Any]] = []
    for article in response.get("articles") or []:
        reactions = int(article.get("public_reactions_count") or article.get("positive_reactions_count") or 0)
        comments = int(article.get("comments_count") or 0)
        user = article.get("user") or {}
        content_score = token_overlap_relevance(query, _article_text(article)) if query else 0.5
        relevance = min(1.0, 0.7 * content_score + min(0.3, (reactions + comments) / 100))
        tags = article.get("tag_list") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        items.append({
            "id": str(article.get("id")),
            "title": str(article.get("title") or "").strip(),
            "url": str(article.get("url") or ""),
            "author": str(user.get("username") or user.get("name") or ""),
            "date": _published(article) or None,
            "text": str(article.get("description") or "").strip(),
            "engagement": {"reactions": reactions, "comments": comments},
            "relevance": round(relevance, 2),
            "why_relevant": f"dev.to article ({article.get('_devto_match', 'match')})",
            "metadata": {
                "tags": tags,
                "reading_time_minutes": article.get("reading_time_minutes"),
                "ai_disclosure_level": article.get("ai_disclosure_level"),
                "match": article.get("_devto_match"),
            },
        })
    return items


def _strip_html(text: str) -> str:
    text = re.sub(r"<(br|/p)\s*/?>", "\n", text or "", flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def _fetch_comments(
    article_id: str, deadline: float | None = None, cutoff: str | None = None,
) -> list[dict[str, Any]]:
    if deadline is not None and time.monotonic() >= deadline:
        return []
    url = f"{COMMENTS_URL}?{urllib.parse.urlencode({'a_id': article_id})}"
    try:
        rows = _get_list(url, deadline=deadline)
    except Exception as exc:
        _log(f"comments failed for article {article_id}: {exc}")
        return []
    comments = []
    for row in rows:
        day = dates.iso_day(row.get("created_at"))
        if cutoff and (not day or day > cutoff):
            continue
        body_html = str(row.get("body_html") or "")
        text = _strip_html(body_html)
        if not text or _SHORTENER_RE.search(html.unescape(body_html)):
            continue
        user = row.get("user") or {}
        replies = row.get("children") or []
        if cutoff:
            replies = [
                reply for reply in replies
                if isinstance(reply, dict) and (reply_day := dates.iso_day(reply.get("created_at")))
                and reply_day <= cutoff
            ]
        comments.append({
            "date": day,
            "author": str(user.get("username") or user.get("name") or ""),
            "text": text[:300] + "..." if len(text) > 300 else text,
            # The comments API exposes no like count; direct replies are the
            # only engagement signal it returns.
            "replies": len(replies),
            "ai_disclosure_level": row.get("ai_disclosure_level"),
        })
    comments.sort(key=lambda c: c["replies"], reverse=True)
    return comments[:MAX_COMMENTS]


def enrich_source_items(
    items: list[Any],
    top_k: int = ENRICH_LIMIT,
    deadline: float | None = None,
    cutoff: str | None = None,
) -> list[Any]:
    """Attach top comments to the first ``top_k`` ranked SourceItems with comments.

    Runs from ``_finalize_items_by_source`` so the comment calls land on the
    articles that survived relevance pruning and dedupe, not on high-engagement
    tag-feed articles the ranking later drops.
    """
    from .normalize import _remap_comments

    targets = []
    for item in items:
        if len(targets) >= top_k:
            break
        if getattr(item, "source", None) != "devto":
            continue
        if (item.metadata or {}).get("top_comments"):
            continue
        if not (item.engagement or {}).get("comments"):
            continue
        targets.append(item)
    if not targets:
        return items
    wait_budget = ENRICH_WAIT_SECONDS
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _log("comment enrichment skipped: no time left")
            return items
        wait_budget = min(wait_budget, remaining)
    executor = ThreadPoolExecutor(max_workers=len(targets))
    options = {}
    if deadline is not None:
        options["deadline"] = deadline
    if cutoff:
        options["cutoff"] = cutoff
    futures = {
        http.submit_with_context(executor, _fetch_comments, item.item_id, **options): item
        for item in targets
    }
    try:
        for future in as_completed(futures, timeout=wait_budget):
            item = futures[future]
            item.metadata["top_comments"] = _remap_comments(
                future.result(),
                score_keys=("replies",),
                excerpt_keys=("text", "excerpt"),
                preserve_absent_score=True,
            )
    except FuturesTimeout:
        _log("comment enrichment hit its time limit; keeping the comments that arrived")
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    attached = sum(1 for item in targets if item.metadata.get("top_comments"))
    _log(f"attached comments to {attached} of {len(targets)} top articles")
    return items
