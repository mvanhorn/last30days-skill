"""Juejin (掘金) and other opt-in Chinese sources for last30days.

Juejin (juejin.cn) is a large Chinese-language developer article platform.
Its web client calls two keyless JSON endpoints, both POST:

- ``api.juejin.cn/search_api/v1/search`` searches articles. It takes no date
  filter and returns 20 rows a page whatever ``limit`` says. ``sort_type=1``
  favors recent articles, but pages are not in date order: every page of a
  busy term mixes dates from the whole month. ``sort_type=0`` and ``2``
  return mostly articles from months or years ago. So the source pages
  through ``sort_type=1``, keeps the in-window rows, and ranks them locally.
- ``api.juejin.cn/interact_api/v1/comment/list`` returns an article's
  top-level comments with like counts.

Most recent Juejin articles have no likes (a 2026-11 sample of 467 in-window
articles had a median of 0 likes and 35 views), so views count toward
engagement.

The source is off by default: ``INCLUDE_SOURCES=juejin`` or
``--search juejin`` turns it on.
"""

from __future__ import annotations

import datetime
import email.utils
import html
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import Any

from . import dates, health, http, log, signals
from .relevance import token_overlap_relevance

# aid=2608 is the Juejin web client's app id; the API rejects calls without it.
SEARCH_URL = "https://api.juejin.cn/search_api/v1/search?aid=2608&spider=0"
COMMENTS_URL = "https://api.juejin.cn/interact_api/v1/comment/list?aid=2608"
ARTICLE_URL = "https://juejin.cn/post/{id}"
_HEADERS = {"Content-Type": "application/json"}

SEARCH_PAGES = {"quick": 1, "default": 3, "deep": 5}
KEEP_LIMIT = {"quick": 10, "default": 20, "deep": 30}
ENRICH_LIMIT = 3
MAX_COMMENTS = 5
# Same bar as dev.to and V2EX search hits: Juejin search also matches a term
# buried in an unrelated article.
SEARCH_RELEVANCE_FLOOR = 0.25
REQUEST_DEADLINE_SECONDS = 20.0
SEARCH_BUDGET_SECONDS = 30.0
ENRICH_WAIT_SECONDS = 25.0
TEXT_LIMIT = 500


def _log(msg: str) -> None:
    log.source_log("Juejin", msg, tty_only=False)


def _epoch(day: str | None, *, end_of_day: bool = False) -> int | None:
    """UTC epoch seconds for the start (or end) of an ISO date."""
    try:
        date = datetime.date.fromisoformat(day or "")
    except ValueError:
        return None
    moment = datetime.datetime.combine(
        date,
        datetime.time.max if end_of_day else datetime.time.min,
        tzinfo=datetime.timezone.utc,
    )
    return int(moment.timestamp())


def _post(
    url: str,
    body: dict[str, Any],
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        raise http.DeadlineExceeded()
    req_kwargs: dict[str, Any] = {
        "headers": _HEADERS,
        "json_data": body,
        "timeout": 15,
        "retries": 2,
        "deadline_monotonic": min(
            time.monotonic() + REQUEST_DEADLINE_SECONDS,
            deadline if deadline is not None else float("inf"),
        ),
    }
    if cancel is not None:
        req_kwargs["cancel"] = cancel
    data = http.request("POST", url, **req_kwargs)
    if not isinstance(data, dict) or data.get("err_no") != 0:
        detail = (data.get("err_msg") or data.get("err_no")) if isinstance(data, dict) else type(data).__name__
        raise ValueError(f"unexpected Juejin response: {detail}")
    return data


def _int(value: Any) -> int:
    """Parse a count or id, treating malformed or negative input as absent."""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _clean(text: Any) -> str:
    return " ".join(html.unescape(str(text or "")).split())


def _tags(row: dict[str, Any]) -> list[str]:
    return [str(tag.get("tag_name")) for tag in row.get("tags") or [] if isinstance(tag, dict) and tag.get("tag_name")]


def _article_text(row: dict[str, Any]) -> str:
    info = row.get("article_info") or {}
    return " ".join([str(info.get("title") or ""), str(info.get("brief_content") or ""), " ".join(_tags(row))])


def _engagement(row: dict[str, Any]) -> dict[str, int]:
    info = row.get("article_info") or {}
    return {
        "likes": _int(info.get("digg_count")),
        "comments": _int(info.get("comment_count")),
        "saves": _int(info.get("collect_count")),
        "views": _int(info.get("view_count")),
    }


def _engagement_mix(row: dict[str, Any]) -> float:
    """The weighted log mix signals scores Juejin engagement on.

    Ranking on the same mix keeps the articles the engine will score highest;
    likes first would let one like outrank thousands of views.
    """
    engagement = _engagement(row)
    return sum(
        weight * signals.log1p_safe(engagement.get(field, 0))
        for field, weight in signals.ENGAGEMENT_WEIGHTS["juejin"]
    )


def search_juejin(
    topic: str,
    from_date: str | None = None,
    to_date: str | None = None,
    *,
    depth: str = "default",
    search_query: str | None = None,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    """Page through recent Juejin articles and keep the in-window, on-topic ones.

    Returns ``{"articles": [...]}``, plus ``"error"`` when the first page
    failed so the run reports a source failure instead of a quiet empty result.
    A later page failing keeps the pages already fetched and adds "partial_error".
    """
    # Planner queries quote phrases for engines with phrase syntax; Juejin
    # treats the quotes as literal characters.
    query = " ".join((search_query or topic or "").replace('"', " ").split())
    if not query:
        return {"articles": []}
    start = _epoch(from_date)
    end = _epoch(to_date, end_of_day=True)
    search_deadline = time.monotonic() + SEARCH_BUDGET_SECONDS
    if deadline is not None:
        search_deadline = min(search_deadline, deadline)
    pages = SEARCH_PAGES.get(depth, SEARCH_PAGES["default"])
    rows: list[dict[str, Any]] = []
    partial_error = None
    cursor = "0"
    for page in range(1, pages + 1):
        if cancel is not None and cancel.is_set():
            if page == 1:
                return {"articles": [], "error": "search: cancelled"}
            partial_error = f"search: cancelled after {page - 1} pages"
            break
        if (page > 1 or deadline is not None) and time.monotonic() >= search_deadline:
            if page == 1:
                return {"articles": [], "error": "search: deadline exceeded"}
            _log(f"search '{query}': stopped after {page - 1} pages at the time budget")
            break
        body = {
            "key_word": query, "id_type": 2, "cursor": cursor, "limit": 20,
            "search_type": 0, "sort_type": 1, "version": 1,
        }
        post_kwargs: dict[str, Any] = {}
        if page > 1 or deadline is not None:
            post_kwargs["deadline"] = search_deadline
        if cancel is not None:
            post_kwargs["cancel"] = cancel
        try:
            data = _post(SEARCH_URL, body, **post_kwargs)
            if not isinstance(data.get("data"), list):
                raise ValueError(f"unexpected Juejin search data: {type(data.get('data')).__name__}")
        except Exception as exc:
            if page == 1:
                _log(f"search failed for '{query}': {exc}")
                return {"articles": [], "error": f"search: {exc}"}
            partial_error = f"search: page {page} failed ({exc})"
            _log(f"{partial_error}; keeping the {page - 1} pages fetched")
            break
        batch = [
            r["result_model"] for r in data["data"]
            if isinstance(r, dict) and isinstance(r.get("result_model"), dict)
            and isinstance(r["result_model"].get("article_info"), dict)
        ]
        rows.extend(batch)
        created = [_int(row["article_info"].get("ctime")) for row in batch]
        # Pages are only loosely date-ordered, so stop early only once a whole
        # page predates the window.
        if not data.get("has_more") or not data.get("cursor") or (
            start is not None and created and all(created) and max(created) < start
        ):
            break
        cursor = str(data["cursor"])

    articles: dict[str, dict[str, Any]] = {}
    dropped = 0
    for row in rows:
        article_id = str(row.get("article_id") or row["article_info"].get("article_id") or "")
        created = _int(row["article_info"].get("ctime"))
        if not article_id or article_id in articles or not created:
            continue
        if (start is not None and created < start) or (end is not None and created > end):
            continue
        if token_overlap_relevance(topic or query, _article_text(row)) < SEARCH_RELEVANCE_FLOOR:
            dropped += 1
            continue
        articles[article_id] = row
    kept = sorted(articles.values(), key=_engagement_mix, reverse=True)
    kept = kept[: KEEP_LIMIT.get(depth, KEEP_LIMIT["default"])]
    _log(f"search '{query}': kept {len(kept)} of {len(rows)} rows, dropped {dropped} off-topic")
    if partial_error is not None:
        return {"articles": kept, "partial_error": partial_error}
    return {"articles": kept}


def parse_juejin_response(response: dict[str, Any], query: str = "") -> list[dict[str, Any]]:
    """Map Juejin articles to engine item dicts (the HN item shape)."""
    items: list[dict[str, Any]] = []
    for row in response.get("articles") or []:
        info = row.get("article_info") or {}
        author = row.get("author_user_info") or {}
        article_id = str(row.get("article_id") or info.get("article_id"))
        engagement = _engagement(row)
        likes, comments = engagement["likes"], engagement["comments"]
        content_score = token_overlap_relevance(query, _article_text(row)) if query else 0.5
        engagement_bonus = min(0.3, (min(likes, 100) + min(comments, 100)) / 100)
        relevance = min(1.0, 0.7 * content_score + engagement_bonus)
        created_at = dates.parse_date(_int(info.get("ctime")))
        text = _clean(info.get("brief_content"))
        items.append({
            "id": article_id,
            "title": _clean(info.get("title")),
            "url": ARTICLE_URL.format(id=article_id),
            "author": str(author.get("user_name") or ""),
            "date": created_at.date().isoformat() if created_at else "",
            "text": text[:TEXT_LIMIT] + "..." if len(text) > TEXT_LIMIT else text,
            "engagement": engagement,
            "relevance": round(relevance, 2),
            "why_relevant": "Juejin article (search)",
            "metadata": {
                "tags": _tags(row),
                "category": str((row.get("category") or {}).get("category_name") or ""),
                "author_id": str(author.get("user_id") or info.get("user_id") or ""),
            },
        })
    return items


def _comment_date(created: Any) -> str:
    try:
        return datetime.datetime.fromtimestamp(int(created), datetime.timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _fetch_comments(
    article_id: str, author_id: str, deadline: float | None = None, cutoff: str | None = None,
) -> list[dict[str, Any]]:
    """Return an article's most-liked community comments.

    Bot comments (``bot_id`` set) and the article author's own comments are
    never community comments.
    """
    if deadline is not None and time.monotonic() >= deadline:
        return []
    body = {"client_type": 2608, "cursor": "0", "item_id": article_id, "item_type": 2, "limit": 20}
    try:
        data = _post(COMMENTS_URL, body, deadline=deadline)
    except Exception as exc:
        _log(f"comments failed for article {article_id}: {exc}")
        return []
    comments = []
    for row in data.get("data") or []:
        if not isinstance(row, dict):
            continue
        info = row.get("comment_info")
        user = row.get("user_info")
        if not isinstance(info, dict) or not isinstance(user, dict):
            continue
        day = _comment_date(info.get("ctime"))
        if cutoff and (not day or day > cutoff):
            continue
        text = _clean(info.get("comment_content"))
        if not text or _int(info.get("bot_id")):
            continue
        if author_id and str(info.get("user_id") or user.get("user_id") or "") == author_id:
            continue
        comments.append({
            "author": str(user.get("user_name") or ""),
            "text": text[:300] + "..." if len(text) > 300 else text,
            "likes": _int(info.get("digg_count")),
            "date": day,
        })
    comments.sort(key=lambda c: c["likes"], reverse=True)
    return comments[:MAX_COMMENTS]


def _get(url: str, params: dict, deadline: float | None, cancel=None) -> dict:
    response = http.request(
        "GET", url + "?" + urllib.parse.urlencode(params), timeout=15, retries=2,
        deadline_monotonic=min(time.monotonic() + REQUEST_DEADLINE_SECONDS, deadline if deadline is not None else float("inf")),
        cancel=cancel, owned_get=True,
    )
    if not isinstance(response, dict):
        raise ValueError("expected a JSON object")
    return response


def _obj(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict]:
    if not isinstance(value, list):
        raise ValueError("missing search results")
    return [row for row in value if isinstance(row, dict)]


def _weibo_page(query, page, deadline, cancel):
    data = _get("https://m.weibo.cn/api/container/getIndex", {
        "containerid": "100103type=2&q=" + query, "page": page,
    }, deadline, cancel)
    cards = _rows(_obj(data.get("data", data)).get("cards"))
    rows = []
    for card in cards:
        group = card.get("card_group")
        for entry in [card, *(_rows(group) if isinstance(group, list) else [])]:
            if isinstance(entry.get("mblog"), dict):
                rows.append(entry["mblog"])
    return rows, bool(cards and data.get("ok"))


def _zhihu_page(query, page, deadline, cancel):
    data = _get("https://www.zhihu.com/api/v4/search_v3", {
        "q": query, "limit": 20, "offset": (page - 1) * 20, "t": "general",
    }, deadline, cancel)
    rows = [_obj(entry.get("object", entry)) for entry in _rows(data.get("data"))]
    return rows, bool(rows and _obj(data.get("paging")).get("is_end") is False)


def _bilibili_page(query, page, deadline, start, end, cancel):
    data = _get("https://api.bilibili.com/x/web-interface/search/type", {
        "keyword": query, "page": page, "page_size": 20, "search_type": "video",
        "order": "totalrank", "pubdate_begin": _epoch(start), "pubdate_end": _epoch(end, end_of_day=True),
    }, deadline, cancel)
    if data.get("code") != 0:
        raise ValueError(f"Bilibili search failed ({data.get('code')})")
    payload = _obj(data.get("data"))
    rows = _rows(payload.get("result"))
    return rows, bool(rows and (payload.get("has_more") or page < _int(payload.get("numPages"))))


def _douyin_eligible(row: dict, start: str, end: str) -> bool:
    if not isinstance(row, dict) or not isinstance(row.get("url"), str):
        return False
    try:
        url = urllib.parse.urlsplit(row["url"])
        if url.scheme not in ("http", "https") or url.hostname not in {"douyin.com", "www.douyin.com"}:
            return False
        if not re.fullmatch(r"/video/[0-9]+/?", url.path):
            return False
    except ValueError:
        return False
    if row.get("date"):
        day = dates.iso_day(row["date"])
        return day is not None and start <= day <= end
    return start <= datetime.datetime.now(datetime.timezone.utc).date().isoformat() <= end


def _douyin_page(query, start, end, deadline, cancel):
    from .web_search_keyless import EMPTY, OK, SKIPPED, THROTTLED, keyless_search

    rows, artifact = keyless_search(
        f"site:douyin.com {query}", (start, end), {}, 20, deadline_monotonic=deadline,
        cancel=cancel, accept_result=lambda row: _douyin_eligible(row, start, end),
    )
    if not rows:
        if outcome := artifact.get("_source_outcome"):
            return [], outcome
        rungs = artifact.get("keyless_rungs", {})
        tried = set(rungs.values()) - {SKIPPED}
        if not tried or not tried <= {EMPTY, OK}:
            return [], {
                "state": health.RATE_LIMITED if THROTTLED in tried else health.UNREACHABLE,
                "detail": f"Douyin web search unavailable ({rungs})",
                "attempted": bool(tried),
            }
    return [row for row in rows if _douyin_eligible(row, start, end)], None


def _weibo_day(value):
    parsed = dates.parse_date(value)
    if parsed:
        return parsed.date().isoformat()
    try:
        parsed = email.utils.parsedate_to_datetime(str(value))
        if parsed.tzinfo:
            return parsed.astimezone(datetime.timezone.utc).date().isoformat()
    except (ValueError, TypeError, OverflowError, IndexError):
        pass
    return None


def _regional_item(source, row, topic, start, end):
    metadata = {}
    title = row.get("title")
    text = row.get("description")
    author = row.get("author")
    if source == "douyin":
        url = row["url"]
        item_id = urllib.parse.urlsplit(url).path.strip("/").split("/")[-1]
        day = dates.iso_day(row.get("date"))
        text = row.get("snippet")
        likes, comments, views = row.get("likes"), row.get("comments"), row.get("views")
        metadata = {"source_url": url, **_obj(row.get("metadata"))}
    elif source == "bilibili":
        item_id = str(row.get("bvid") or "")
        if not re.fullmatch(r"BV[a-zA-Z0-9]+", item_id):
            return None
        url = f"https://www.bilibili.com/video/{item_id}"
        day = dates.timestamp_to_date(_int(row.get("pubdate")))
        likes, comments, views = row.get("like"), row.get("reply") or row.get("comment"), row.get("play")
        metadata = {"aid": _int(row.get("aid")), "author_id": str(row.get("mid") or ""),
                    "tid": str(row.get("tid") or ""), "duration": str(row.get("duration") or "")}
    elif source == "weibo":
        item_id = str(row.get("mid") or "")
        if not item_id.isdecimal():
            return None
        url = f"https://m.weibo.cn/status/{item_id}"
        day = _weibo_day(row.get("created_at") or row.get("created"))
        text = row.get("text") or row.get("status_text")
        title = title if isinstance(title, str) else ""
        author = _obj(row.get("user")).get("screen_name")
        likes = row.get("attitudes_count") or row.get("like_count")
        comments = row.get("comments_count") or row.get("comment_count")
        views = row.get("views") or row.get("reading_count")
    else:
        item_id = str(row.get("id") or "")
        if not item_id.isdecimal():
            return None
        kind = row.get("type")
        question = _obj(row.get("question"))
        if kind == "article":
            url = f"https://zhuanlan.zhihu.com/p/{item_id}"
        elif kind == "answer" and str(question.get("id")).isdecimal():
            url = f"https://www.zhihu.com/question/{question['id']}/answer/{item_id}"
        elif kind == "question":
            url = f"https://www.zhihu.com/question/{item_id}"
        elif kind in ("video", "zvideo"):
            url = f"https://www.zhihu.com/zvideo/{item_id}"
        else:
            return None
        day = dates.timestamp_to_date(_int(row.get("created_time") or row.get("created") or row.get("updated_time")))
        title = title or question.get("title")
        text = row.get("excerpt") or row.get("content") or text
        metadata = {"type": kind, "author_id": str(_obj(author).get("id") or "")}
        author = _obj(author).get("name")
        likes = row.get("voteup_count") or row.get("like_count")
        comments, views = row.get("comment_count"), row.get("view_count") or row.get("views")
    if (not day and source != "douyin") or (day and not start <= day <= end):
        return None
    title = _clean(re.sub(r"<[^>]*>", "", str(title or "")))
    text = _clean(re.sub(r"<[^>]*>", "", str(text or "")))
    if not title and not text:
        return None
    relevance = token_overlap_relevance(topic, title + " " + text)
    if relevance < SEARCH_RELEVANCE_FLOOR:
        return None
    engagement = {"likes": _int(likes), "comments": _int(comments), "views": _int(views)}
    if source in ("zhihu", "bilibili"):
        engagement["favorites"] = _int(row.get("favorite") or row.get("favorite_count") or row.get("collect_count"))
    return {
        "id": item_id, "url": url, "title": title or text[:100], "text": text[:TEXT_LIMIT],
        "date": day or "", "author": _clean(author), "metadata": metadata,
        "engagement": engagement, "relevance": relevance, "why_relevant": f"{source} search",
    }


def search_regional(
    source: str, topic: str, start: str, end: str, *, depth: str, search_query: str,
    deadline: float | None = None, cancel=None,
) -> dict:
    query = " ".join((search_query or topic).replace('"', " ").split())
    if not query:
        return {"items": []}
    source_deadline = time.monotonic() + SEARCH_BUDGET_SECONDS
    deadline = min(deadline, source_deadline) if deadline is not None else source_deadline
    items = {}
    result = {}
    for page in range(1, SEARCH_PAGES.get(depth, SEARCH_PAGES["default"]) + 1):
        try:
            if time.monotonic() >= deadline or (cancel is not None and cancel.is_set()):
                raise TimeoutError("search cancelled or timed out")
            if source == "douyin":
                rows, outcome = _douyin_page(query, start, end, deadline, cancel)
                if outcome:
                    return {"items": [], "_source_outcome": outcome}
                more = False
            elif source == "bilibili":
                rows, more = _bilibili_page(query, page, deadline, start, end, cancel)
            elif source == "weibo":
                rows, more = _weibo_page(query, page, deadline, cancel)
            elif source == "zhihu":
                rows, more = _zhihu_page(query, page, deadline, cancel)
            else:
                raise ValueError(f"unknown source {source}")
        except Exception as exc:
            result["partial_error" if items else "error"] = f"{source} page {page}: {exc}"
            break
        for row in rows:
            item = _regional_item(source, row, topic, start, end)
            if item:
                items.setdefault(item["url"], item)
        if not more:
            break

    def rank(item):
        score = sum(weight * signals.log1p_safe(item["engagement"].get(field, 0))
                    for field, weight in signals.ENGAGEMENT_WEIGHTS[source])
        return score, item["relevance"]

    result["items"] = sorted(items.values(), key=rank, reverse=True)[:KEEP_LIMIT.get(depth, KEEP_LIMIT["default"])]
    return result


def _bilibili_comments(aid, author_id, deadline=None, cutoff=None):
    if not aid or (deadline is not None and time.monotonic() >= deadline):
        return []
    try:
        data = _get("https://api.bilibili.com/x/v2/reply/main",
                    {"type": 1, "oid": aid, "mode": 3, "plat": 1}, deadline)
        if data.get("code") != 0:
            return []
        replies = _rows(_obj(data.get("data")).get("replies"))
    except Exception as exc:
        log.source_log("Bilibili", f"comments failed: {exc}", tty_only=False)
        return []
    comments = []
    for reply in replies:
        day = _comment_date(reply.get("ctime"))
        if cutoff and (not day or day > cutoff):
            continue
        member = _obj(reply.get("member"))
        text = _clean(_obj(reply.get("content")).get("message"))
        if not text or (author_id and str(member.get("mid")) == author_id):
            continue
        comments.append({"author": _clean(member.get("uname")), "text": text[:300],
                         "likes": _int(reply.get("like")), "date": day})
    return sorted(comments, key=lambda c: c["likes"], reverse=True)[:MAX_COMMENTS]


def enrich_source_items(
    items: list[Any],
    top_k: int = ENRICH_LIMIT,
    deadline: float | None = None,
    *,
    source: str = "juejin",
    cutoff: str | None = None,
) -> list[Any]:
    """Attach top comments to the first ``top_k`` ranked SourceItems with comments.

    Runs from ``_finalize_items_by_source`` so the comment calls land on the
    articles that survived relevance pruning and dedupe.
    """
    from .normalize import _remap_comments

    targets = [
        item for item in items
        if getattr(item, "source", None) == source
        and not (item.metadata or {}).get("top_comments")
        and (item.engagement or {}).get("comments")
    ][:top_k]
    if not targets:
        return items
    wait_budget = ENRICH_WAIT_SECONDS
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            log.source_log(source.capitalize(), "comment enrichment skipped: no time left", tty_only=False)
            return items
        wait_budget = min(wait_budget, remaining)
    executor = ThreadPoolExecutor(max_workers=len(targets))
    options = {}
    if deadline is not None:
        options["deadline"] = deadline
    if cutoff:
        options["cutoff"] = cutoff
    futures = {}
    for item in targets:
        metadata = item.metadata or {}
        fetch = _bilibili_comments if source == "bilibili" else _fetch_comments
        key = metadata.get("aid") if source == "bilibili" else item.item_id
        futures[http.submit_with_context(executor, fetch, key, metadata.get("author_id", ""), **options)] = item
    try:
        for future in as_completed(futures, timeout=wait_budget):
            item = futures[future]
            item.metadata["top_comments"] = _remap_comments(
                future.result(),
                score_keys=("likes",),
                excerpt_keys=("text", "excerpt"),
            )
    except FuturesTimeout:
        log.source_log(source.capitalize(), "comment enrichment hit its time limit; keeping the comments that arrived", tty_only=False)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    attached = sum(1 for item in targets if item.metadata.get("top_comments"))
    if source == "bilibili":
        log.source_log("Bilibili", f"attached comments to {attached} of {len(targets)} videos", tty_only=False)
    else:
        _log(f"attached comments to {attached} of {len(targets)} top articles")
    return items
