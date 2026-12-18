"""Older background from the open web for a quiet, confirmed person.

When the window holds few items about a confirmed person, the run asks the
configured web search backend about talks and interviews, books and writing,
and career moves, with no date restriction, and reads a few of the pages it
returns. A page is kept only when the person's full name (whole words) and a
verified anchor (an employer, a domain) sit in the same short passage, and
only when the name is not one entry in a list of people. Data-broker and
people-aggregator sites are never searched through or read.

The result is background, not news: each kept page carries the date its own
metadata gives (at that precision), or none, and it is listed in the Person
Profile, never ranked. A backend that throttled or failed is recorded as
"not checked", so a report never claims nothing was found when the search
did not run.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from datetime import date
from typing import Any
from urllib.parse import urlparse

from . import employer_site, env, grounding, http, linkedin, log, person, person_privacy, public_host

# The lane's own wall-time budget, clamped further by the run's deadlines.
BACKGROUND_SECONDS = 15.0
# Below this much time, not even one search can finish.
QUERY_ATTEMPT_SECONDS = 3.0
MAX_PAGE_READS = 3
# Fewer window items than this about the person makes the window thin.
THIN_WINDOW_ITEMS = 5
# The name and an anchor must both fit in a passage this long.
PASSAGE_CHARS = 300
# This many sibling entries around the name make the page a list of people.
LISTING_MIN_ENTRIES = 5
PAGE_TIMEOUT_SECONDS = 6
# The earliest date asked for: the search has no window, only an end.
SEARCH_FROM = "1990-01-01"

CHECKED = "checked"
PARTLY_CHECKED = "partly checked"
NOT_CHECKED = "not checked"
NO_TIME = "skipped, no time left"
OPTED_OUT = "skipped, web search off"

# People-search, data-broker and contact-aggregator sites. Their pages are
# never evidence about a person.
BROKER_DOMAINS = frozenset({
    "spokeo.com", "whitepages.com", "beenverified.com", "truepeoplesearch.com",
    "fastpeoplesearch.com", "peoplefinders.com", "intelius.com", "radaris.com",
    "mylife.com", "instantcheckmate.com", "truthfinder.com", "peoplelooker.com",
    "zabasearch.com", "ussearch.com", "thatsthem.com", "clustrmaps.com", "nuwber.com",
    "familytreenow.com", "addresses.com", "publicrecordsnow.com", "spydialer.com",
    "peekyou.com", "pipl.com", "idcrawl.com", "searchpeoplefree.com", "peoplesearchnow.com",
    "cyberbackgroundchecks.com", "usphonebook.com", "411.com", "anywho.com",
    "rocketreach.co", "zoominfo.com", "contactout.com", "lusha.com", "signalhire.com",
    "apollo.io", "leadiq.com", "seamless.ai", "adapt.io", "datanyze.com", "skymem.info",
    "theorg.com", "crunchbase.com", "golden.com", "celebritynetworth.com",
})
# The profile lane already read the person's LinkedIn; a page read here
# would only spend one of the few reads on a login wall.
_ALREADY_READ = frozenset({"linkedin.com"})

_QUERY_TOPICS = (
    "talk OR interview OR podcast OR keynote",
    "book OR author OR wrote OR writing",
    "appointed OR joins OR named OR career",
)

_KEYLESS_ANSWERED = frozenset({"ok", "empty", "skipped"})

_META_DATE_RE = re.compile(
    r"<meta\b[^>]*?(?:property|name|itemprop)\s*=\s*[\"']"
    r"(?:article:published_time|og:published_time|datePublished|date|pubdate|publishdate"
    r"|publish[-_]date|dc\.date|dc\.date\.issued|dcterms\.created|citation_publication_date)"
    r"[\"'][^>]*>",
    re.IGNORECASE,
)
_CONTENT_RE = re.compile(r"\bcontent\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_JSON_LD_RE = re.compile(
    r"<script\b[^>]*type\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_JSON_DATE_RE = re.compile(r"\"datePublished\"\s*:\s*\"([^\"]+)\"")
_DATE_PREFIX_RE = re.compile(r"^\s*(\d{4})-(\d{2})(?:-(\d{2}))?")


def _log(message: str) -> None:
    log.source_log("Person", message, tty_only=False)


def window_items(ranked_candidates: Iterable[Any]) -> int:
    """Distinct items behind the ranked candidates, each counted once."""
    seen: set[tuple[str, str]] = set()
    for candidate in ranked_candidates or ():
        for item in getattr(candidate, "source_items", None) or ():
            seen.add((str(item.source), str(item.url or item.item_id)))
    return len(seen)


def should_run(ctx: person.PersonContext | None, items_in_window: int) -> bool:
    """Only a matched identity (confirmed or a likely match) with a thin
    window gets background."""
    return (
        ctx is not None
        and ctx.identity_usable
        and bool(ctx.full_name.strip())
        and items_in_window < THIN_WINDOW_ITEMS
    )


def allowance_deadline(
    config: dict[str, Any], finalization_deadline: float | None, *, now: float | None = None,
) -> float:
    """The earliest of the lane's own budget, the run's finalization
    deadline and its research deadline."""
    now = time.monotonic() if now is None else now
    deadlines = [now + BACKGROUND_SECONDS]
    if finalization_deadline is not None:
        deadlines.append(finalization_deadline)
    if config.get("_research_deadline") is not None:
        deadlines.append(config["_research_deadline"])
    return min(deadlines)


def _backend(config: dict[str, Any]) -> str | None:
    """The backend to ask, or None when the user turned web search off.

    Asked directly rather than through the run's automatic choice: a
    native-search host turns the keyless floor off for the run's own web
    source, but this lane runs engine-side either way.
    """
    if "grounding" in env.exclude_sources(config):
        return None
    backend = env.web_backend(config)
    if backend == "none":
        return None
    if backend == "auto":
        return grounding.configured_backend(config) or "keyless"
    return backend


def queries(full_name: str) -> list[str]:
    return [f'"{full_name}" {topic}' for topic in _QUERY_TOPICS]


def _answered(backend: str, items: list[dict], artifact: dict) -> bool:
    """Whether the backend actually answered. A keyless floor that came back
    empty because its rungs were throttled, blocked or erroring did not."""
    if items or backend != "keyless":
        return True
    rungs = (artifact or {}).get("keyless_rungs") or {}
    if (artifact or {}).get("reason") == "keyless-search-timeout":
        return False
    tried = [state for state in rungs.values() if state != "skipped"]
    return bool(tried) and all(state in _KEYLESS_ANSWERED for state in tried)


def _search(
    backend: str, query: str, config: dict[str, Any], to_date: str, deadline: float,
) -> tuple[list[dict], bool]:
    """Results for one query and whether the backend answered it."""
    try:
        if backend == "exa":
            key = config.get("EXA_API_KEY")
            if not key:
                raise RuntimeError("EXA_API_KEY is required when web_backend='exa'")
            items, artifact = grounding.exa_search(
                query, None, key, deadline_monotonic=deadline, retries=0,
            )
        else:
            items, artifact = grounding.web_search(
                query, (SEARCH_FROM, to_date), config, backend=backend,
                deadline_monotonic=deadline, cancel=config.get("_enrich_cancel"),
            )
    except Exception as exc:  # noqa: BLE001 - a failed search is "not checked", never "nothing"
        _log(f"background search failed: {type(exc).__name__}: {exc}")
        return [], False
    items = [item for item in items or [] if isinstance(item, dict)]
    return items, _answered(backend, items, artifact)


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _on(host: str, domains: Iterable[str]) -> bool:
    return any(person.same_or_subdomain(host, domain) for domain in domains)


def is_broker(url: str) -> bool:
    return _on(_host(url), BROKER_DOMAINS)


def _phrase_re(text: str) -> re.Pattern[str] | None:
    tokens = linkedin._normalize_name(text).split()
    if not tokens:
        return None
    body = r"[^a-z0-9]+".join(re.escape(token) for token in tokens)
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])", re.IGNORECASE)


def _names(text: str, full_name: str) -> bool:
    pattern = _phrase_re(full_name)
    return bool(pattern and pattern.search(text or ""))


def _anchor_patterns(anchors: Iterable[str]) -> list[re.Pattern[str]]:
    patterns = []
    for anchor in anchors:
        anchor = str(anchor or "")
        if anchor.lower().startswith(("http://", "https://")):
            continue
        pattern = _phrase_re(anchor)
        if pattern is not None:
            patterns.append(pattern)
    return patterns


def passage(text: str, full_name: str, anchors: Iterable[str]) -> str:
    """The shortest stretch around a mention of the full name that also
    holds an anchor, padded to about ``PASSAGE_CHARS``; "" when no mention
    has an anchor that close."""
    name_re = _phrase_re(full_name)
    if name_re is None or not text:
        return ""
    anchor_spans = [m.span() for pattern in _anchor_patterns(anchors) for m in pattern.finditer(text)]
    best: tuple[int, int] | None = None
    for name in name_re.finditer(text):
        for start, end in anchor_spans:
            lo, hi = min(name.start(), start), max(name.end(), end)
            if hi - lo <= PASSAGE_CHARS and (best is None or hi - lo < best[1] - best[0]):
                best = (lo, hi)
    if best is None:
        return ""
    pad = max(0, (PASSAGE_CHARS - (best[1] - best[0])) // 2)
    lo, hi = max(0, best[0] - pad), min(len(text), best[1] + pad)
    return " ".join(text[lo:hi].split())


def page_date(html: str, *, to_date: str | None = None) -> str:
    """The publication date the page's own metadata gives, as YYYY-MM-DD or
    YYYY-MM, or "". Dates in the page's text are never read."""
    raw: list[str] = []
    for tag in _META_DATE_RE.findall(html or ""):
        content = _CONTENT_RE.search(tag)
        if content:
            raw.append(content.group(1))
    for block in _JSON_LD_RE.findall(html or ""):
        try:
            data = json.loads(block)
        except ValueError:
            raw.extend(_JSON_DATE_RE.findall(block))
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                value = node.get("datePublished")
                if isinstance(value, str):
                    raw.append(value)
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
    for value in raw:
        match = _DATE_PREFIX_RE.match(value)
        if not match:
            continue
        year, month, day = match.group(1), match.group(2), match.group(3)
        try:
            date(int(year), int(month), int(day or 1))
        except ValueError:
            continue
        found = f"{year}-{month}" + (f"-{day}" if day else "")
        if to_date and found[:len(to_date)] > to_date[:len(found)]:
            continue
        return found
    return ""


def _in_listing(root: Any, full_name: str) -> bool:
    """True when the name is one entry among many siblings of its kind (a
    directory, an attendee list), not a passage about the person."""
    tokens = employer_site._tokens(full_name)
    node = employer_site._deepest_with_name(root, tokens, {})
    while node is not None and node.tag not in employer_site._PAGE_TAGS:
        parent = node.parent
        if parent is not None and node.tag in employer_site._ENTRY_TAGS:
            siblings = sum(
                1 for child in parent.children
                if isinstance(child, employer_site._Node) and child.tag == node.tag
            )
            if siblings >= LISTING_MIN_ENTRIES:
                return True
        node = parent
    return False


def _fetch_html(url: str, deadline: float) -> str | None:
    """The page at ``url``, on public networks only, or None."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    with http.expected_misses(403, 404, 410), http.tee_failures():
        try:
            return http.get_text(
                url, timeout=PAGE_TIMEOUT_SECONDS, retries=0, accept="text/html", retry_dns=False,
                deadline_monotonic=time.monotonic() + min(remaining, PAGE_TIMEOUT_SECONDS),
                redirect_guard=public_host.redirect_guard(url), public_only=True,
            )
        except Exception:  # noqa: BLE001 - an unreadable page is a page not kept
            return None


def _read_page(
    url: str, title: str, html: str | None, ctx: person.PersonContext, to_date: str,
) -> dict[str, Any] | None:
    if not html:
        return None
    root = employer_site._parse(html)
    found = passage(employer_site._text(root), ctx.full_name, ctx.anchors)
    if not found or _in_listing(root, ctx.full_name):
        return None
    return {
        "url": url,
        "domain": _host(url).removeprefix("www."),
        "title": person_privacy.sanitize_headline(" ".join(str(title or "").split()))[:200],
        "date": page_date(html, to_date=to_date),
        "snippet": employer_site._fence(found),
    }


def _candidates(results: list[list[dict]], full_name: str) -> list[tuple[str, str]]:
    """(url, title) to read, interleaved across queries so each query gets a
    turn, deduplicated, skipping brokers and results that never name the
    person."""
    picked: list[tuple[str, str]] = []
    seen: set[str] = set()
    longest = max((len(rows) for rows in results), default=0)
    for index in range(longest):
        for rows in results:
            if index >= len(rows):
                continue
            row = rows[index]
            url = str(row.get("url") or "").strip()
            key = url.split("#", 1)[0].rstrip("/")
            host = _host(url)
            if (
                not url or key in seen or not public_host.is_public_address_syntax(url)
                or _on(host, BROKER_DOMAINS) or _on(host, _ALREADY_READ)
                or not _names(f"{row.get('title') or ''} {row.get('snippet') or ''}", full_name)
            ):
                continue
            seen.add(key)
            picked.append((url, str(row.get("title") or "")))
    return picked


def _within(deadline: float, jobs: list[Callable[[], Any]], missing: Any) -> list[Any]:
    """Each job's result, or ``missing`` for one still running at the
    deadline (or one that raised). Jobs run on daemon threads, so a slow
    backend is left behind and never holds the command open at exit."""
    results: list[Any] = [missing] * len(jobs)
    finished = [threading.Event() for _ in jobs]

    def run(index: int, job: Callable[[], Any]) -> None:
        try:
            results[index] = job()
        except Exception:  # noqa: BLE001 - a failed job is a missing result
            results[index] = missing
        finally:
            finished[index].set()

    for index, job in enumerate(jobs):
        threading.Thread(
            target=run, args=(index, job), name="last30days-person-background", daemon=True,
        ).start()
    for event in finished:
        event.wait(max(0.0, deadline - time.monotonic()))
    return [results[index] if event.is_set() else missing for index, event in enumerate(finished)]


def read_background(
    ctx: person.PersonContext,
    *,
    config: dict[str, Any],
    to_date: str,
    deadline: float,
    fetch: Callable[[str, float], str | None] | None = None,
) -> dict[str, Any]:
    """``{"status": ..., "pages": [...]}`` for this confirmed person."""
    fetch = fetch or _fetch_html
    if deadline - time.monotonic() < QUERY_ATTEMPT_SECONDS:
        _log(f"background: {NO_TIME}")
        return {"status": NO_TIME, "pages": []}
    backend = _backend(config)
    if backend is None:
        _log(f"background: {OPTED_OUT}")
        return {"status": OPTED_OUT, "pages": []}

    asked = queries(ctx.full_name)
    outcomes = _within(deadline, [
        (lambda query=query: _search(backend, query, config, to_date, deadline)) for query in asked
    ], ([], False))
    answered = sum(1 for _items, ok in outcomes if ok)
    if answered == 0:
        _log(f"background: {NOT_CHECKED} ({backend} search unavailable)")
        return {"status": NOT_CHECKED, "pages": []}
    status = CHECKED if answered == len(asked) else PARTLY_CHECKED

    to_read = _candidates([items for items, _ok in outcomes], ctx.full_name)[:MAX_PAGE_READS]
    pages: list[dict[str, Any]] = []
    if to_read and deadline > time.monotonic():
        htmls = _within(deadline, [(lambda url=url: fetch(url, deadline)) for url, _title in to_read], None)
        for (url, title), html in zip(to_read, htmls):
            try:
                page = _read_page(url, title, html, ctx, to_date)
            except Exception as exc:  # noqa: BLE001 - a page that breaks the reader is a page not kept
                _log(f"background: a page could not be read ({type(exc).__name__})")
                continue
            if page is not None:
                pages.append(page)
    _log(
        f"background: {status}, {len(pages)} of {len(to_read)} page"
        f"{'s' if len(to_read) != 1 else ''} read kept"
    )
    return {"status": status, "pages": pages}
