"""Keyless Reddit listing scrape via shreddit /svc partials — with real scores.

The subreddit listing partial
``/svc/shreddit/community-more-posts/{sort}/?name={sub}[&t={range}]`` serves
HTTP 200 with no API key and **server-renders each post's upvote score**, which
the comments endpoint does not provide. Each post is a
``<shreddit-post>`` element whose start-tag attributes carry ``score``,
``comment-count``, ``post-title``, ``permalink``, ``author``, ``subreddit-name``
and ``created-timestamp``.

This is the keyless source of post-level upvotes. It works for normal users on
ordinary connections (verified), so reddit_keyless uses it both as a scored
discovery source and to backfill scores onto posts discovered elsewhere.
"""

import html as _html
import re
import time
import sys
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import Any, Dict, List, Mapping, Optional, Set
from urllib.parse import quote, urlencode

from . import http, reddit_refs
from .relevance import DISCOVERY_GENERIC_DOMAIN_TERMS, token_overlap_relevance, tokenize

_DISCOVERY_GENERIC_DOMAIN_TERMS = DISCOVERY_GENERIC_DOMAIN_TERMS

LISTING_SORTS = {
    "quick": ["top"],
    "default": ["top", "hot"],
    "deep": ["top", "hot", "new"],
}
DEPTH_LIMITS = {"quick": 10, "default": 25, "deep": 50}
TIMEFRAME = "month"
MAX_WORKERS = 4
LISTING_TIMEOUT = 15

_TAG_BODY = r'(?:"[^"]*"|\'[^\']*\'|[^>"\'])*'
_POST_CARD = re.compile(rf"<shreddit-post(?=[\s>]){_TAG_BODY}>", re.IGNORECASE)
_TAG_HEAD = re.compile(r"^<\s*[^\s>/]+")
_TAG_ATTR = re.compile(
    r'(?<![A-Za-z0-9_.:-])([A-Za-z_:][A-Za-z0-9_.:-]*)'
    r'(?:\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'=<>`]+)))?'
)
_BLOCK_MARKERS = (
    "verify you are human",
    "confirm you are a human",
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "/svc/shreddit/js-challenge",
    # Reddit's proof-of-work page: a hidden GET form carrying js_challenge=1
    # and a jsc_token, with no post cards. Served to keyless r/all requests.
    'name="js_challenge"',
    "please wait for verification",
    "enable javascript and reload",
    "you've been blocked",
    "whoa there",
)


def _log(msg: str) -> None:
    sys.stderr.write(f"[RedditListing] {msg}\n")
    sys.stderr.flush()


def _matches_discovery_domain(domain: str, text: str) -> bool:
    """Require a distinctive domain term, not a generic token such as ``AI``.

    Duplicated from pipeline._matches_discovery_domain to avoid circular imports.
    The rule must stay in sync: pipeline.py owns the authoritative version and
    test_reddit_listing.py verifies parity.
    """
    def terms(value: str) -> Set[str]:
        words: Set[str] = set()
        for word in tokenize(value):
            words.add(word)
            if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
                words.add(word[:-1])
        return words

    domain_terms = terms(domain)
    anchors = domain_terms - _DISCOVERY_GENERIC_DOMAIN_TERMS
    return bool((anchors or domain_terms) & terms(text))


def _attr(tag: str, name: str) -> Optional[str]:
    if not tag or not name:
        return None
    wanted = name.lower()
    body = _TAG_HEAD.sub("", tag.strip())
    if body.endswith(">"):
        body = body[:-1].rstrip()
        if body.endswith("/"):
            body = body[:-1]
    for m in _TAG_ATTR.finditer(body):
        if m.group(1).lower() != wanted:
            continue
        raw = (
            m.group(2)
            if m.group(2) is not None
            else (m.group(3) if m.group(3) is not None else m.group(4))
        )
        if raw is not None:
            return _html.unescape(raw)
    return None


def _to_date(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc)
        return dt.date().isoformat()
    except (ValueError, TypeError):
        return None


def _to_epoch(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError):
        return None


def _post_id(permalink: str) -> str:
    m = re.search(r"/comments/([A-Za-z0-9]+)", permalink or "")
    return m.group(1) if m else ""


_ERROR_PATTERN = re.compile(r"^r/(\S+)\s+(\S+):", re.IGNORECASE)


def _shreddit_error_recovered(error: str, successes: Set[tuple[str, str]]) -> bool:
    """Return True if the error's (sub, sort) pair is in the successes set.

    Error format: "r/{sub} {sort}: {message}".
    """
    m = _ERROR_PATTERN.match(error)
    if not m:
        return False
    sub, sort = m.group(1).lower(), m.group(2).lower()
    return (sub, sort) in successes


def parse_cards(html_text: str, query: str = "") -> List[Dict[str, Any]]:
    """Parse <shreddit-post> cards into normalized post dicts with real scores."""
    posts: List[Dict[str, Any]] = []
    for m in _POST_CARD.finditer(html_text or ""):
        tag = m.group(0)
        permalink = _attr(tag, "permalink") or ""
        if "/comments/" not in permalink:
            continue
        score_raw = _attr(tag, "score")
        has_live_score = False
        try:
            score = int(score_raw or 0)
            has_live_score = score_raw is not None and score_raw.strip() != ""
        except ValueError:
            score = 0
        try:
            num_comments = int(_attr(tag, "comment-count") or 0)
        except ValueError:
            num_comments = 0
        title = _attr(tag, "post-title") or ""
        author = _attr(tag, "author") or "[deleted]"
        subreddit = _attr(tag, "subreddit-name") or ""
        created = _attr(tag, "created-timestamp")
        url = f"https://www.reddit.com{permalink}"

        card: Dict[str, Any] = {
            "id": "",
            "title": title,
            "url": url,
            "score": score,
            "num_comments": num_comments,
            "subreddit": subreddit,
            "created_utc": _to_epoch(created),
            "author": author if author not in ("[deleted]", "[removed]") else "[deleted]",
            "selftext": "",
            "date": _to_date(created),
            "engagement": {
                "score": score,
                "num_comments": num_comments,
                "upvote_ratio": None,
            },
            "relevance": round(token_overlap_relevance(query, title), 3) if query else 0.0,
            "why_relevant": "Reddit listing",
            "metadata": {"post_id": _post_id(permalink)},
        }
        card["engagement_source"] = (
            reddit_refs.LIVE if has_live_score else reddit_refs.UNKNOWN
        )
        posts.append(card)
    return posts


_OLD_THING = re.compile(rf"<div(?=\s){_TAG_BODY}>", re.IGNORECASE)
_OLD_TITLE = re.compile(
    r'<a\b[^>]*\bclass="(?:[^"]*\s)?title(?:\s[^"]*)?"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_OLD_LISTING_START = 'id="siteTable"'
_OLD_LISTING_END = 'class="nav-buttons"'
# Community types a logged-out reader could also see; private and paid-only
# communities only show up because of who is logged in.
_OLD_PUBLIC_TYPES = frozenset({"public", "restricted", "archived"})


def _old_is_post(tag: str) -> bool:
    classes = (_attr(tag, "class") or "").split()
    return "thing" in classes and (_attr(tag, "data-fullname") or "").startswith("t3_")


def _old_listing_region(text: str) -> tuple[int, int]:
    start = text.find(_OLD_LISTING_START)
    if start < 0:
        return 0, 0
    end = text.find(_OLD_LISTING_END, start)
    return start, (end if end >= 0 else len(text))


def parse_old_listing(html_text: str, query: str = "") -> List[Dict[str, Any]]:
    """Parse an old.reddit.com listing page into the parse_cards shape.

    Only the main listing (``#siteTable`` up to the page's nav buttons) is
    read. Each post there is a ``<div class="thing ...">`` whose data
    attributes carry the score, comment count, permalink, author, subreddit,
    community type and a millisecond timestamp; the title is the post's
    ``a.title`` link. Promoted posts, NSFW posts and posts from communities a
    logged-out reader could not see are skipped.
    """
    text = html_text or ""
    start, end = _old_listing_region(text)
    if end <= start:
        return []
    tags = [m for m in _OLD_THING.finditer(text, start, end) if _old_is_post(m.group(0))]
    posts: List[Dict[str, Any]] = []
    for index, m in enumerate(tags):
        tag = m.group(0)
        if (_attr(tag, "data-promoted") or "").lower() == "true":
            continue
        if (_attr(tag, "data-nsfw") or "").lower() == "true":
            continue
        sub_type = (_attr(tag, "data-subreddit-type") or "public").lower()
        if sub_type not in _OLD_PUBLIC_TYPES:
            continue
        permalink = _attr(tag, "data-permalink") or ""
        if "/comments/" not in permalink:
            continue
        stop = tags[index + 1].start() if index + 1 < len(tags) else end
        title_match = _OLD_TITLE.search(text, m.end(), stop)
        title = (
            _html.unescape(re.sub(r"<[^>]+>", "", title_match.group(1))).strip()
            if title_match
            else ""
        )
        if not title:
            continue
        score_raw = _attr(tag, "data-score")
        try:
            score = int(score_raw or 0)
            has_live_score = bool((score_raw or "").strip())
        except ValueError:
            score, has_live_score = 0, False
        try:
            num_comments = int(_attr(tag, "data-comments-count") or 0)
        except ValueError:
            num_comments = 0
        created_utc: Optional[float] = None
        date: Optional[str] = None
        try:
            created_utc = int(_attr(tag, "data-timestamp") or "") / 1000.0
            date = datetime.fromtimestamp(created_utc, tz=timezone.utc).date().isoformat()
        except (ValueError, OverflowError, OSError):
            created_utc, date = None, None
        author = _attr(tag, "data-author") or "[deleted]"
        card: Dict[str, Any] = {
            "id": "",
            "title": title,
            "url": f"https://www.reddit.com{permalink}",
            "score": score,
            "num_comments": num_comments,
            "subreddit": _attr(tag, "data-subreddit") or "",
            "created_utc": created_utc,
            "author": author if author not in ("[deleted]", "[removed]") else "[deleted]",
            "selftext": "",
            "date": date,
            "engagement": {
                "score": score,
                "num_comments": num_comments,
                "upvote_ratio": None,
            },
            "relevance": round(token_overlap_relevance(query, title), 3) if query else 0.0,
            "why_relevant": "Reddit listing",
            "metadata": {"post_id": _post_id(permalink)},
        }
        card["engagement_source"] = (
            reddit_refs.LIVE if has_live_score else reddit_refs.UNKNOWN
        )
        posts.append(card)
    return posts


def _old_listing_url(subreddit: str, sort: str, timeframe: str) -> str:
    sub = reddit_refs.normalize_subreddit(subreddit, allow_all=True)
    clean_sort = str(sort or "").strip().lower()
    if not sub or clean_sort not in _VALID_SORTS:
        raise ValueError(f"Invalid listing for old.reddit URL: {subreddit!r} {sort!r}")
    url = f"https://old.reddit.com/r/{quote(sub, safe='')}/{quote(clean_sort, safe='')}/"
    if clean_sort == "top":
        url += f"?{urlencode({'t': timeframe})}"
    return url


def _session_listing(
    subreddit: str,
    sort: str,
    query: str,
    timeframe: str,
    config: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """A subreddit listing through the user's consented Reddit login, via
    old.reddit.com.

    Keyless r/all requests get Reddit's JS challenge, keyless
    ``/svc/shreddit/community-more-posts/`` partials can be 403 Blocked, and
    the logged-in new site renders only the first few cards server-side.
    old.reddit.com (which the session search lane already uses) renders the
    whole listing for a logged-in session.

    Only evidence about the login itself changes the session's health: a
    logged-out page (or a 403 whose body says the user is logged out) marks it
    expired, and a 429 that survives one retry marks it throttled. Any other
    403 belongs to that one feed (a private, banned or quarantined
    subreddit), so it is skipped and the other lanes keep the login. Returns
    [] whenever the session gate refuses, the run is stopping, there is no
    usable login, ScrapeCreators is pinned, or the page is not a logged-in listing.
    """
    from . import env, reddit_session

    if env.reddit_scrapecreators_primary(config):
        return []

    cancel = config.get("_enrich_cancel")
    deadline = config.get("_research_deadline")
    if (cancel is not None and cancel.is_set()) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        return []
    session = reddit_session.session_for(config)
    if session is None or not session.alive:
        return []
    url = _old_listing_url(subreddit, sort, timeframe)
    status, body = session.fetch(url, deadline=deadline, cancel=cancel)
    if status == 429:
        status, body = session.fetch(url, deadline=deadline, cancel=cancel)
        if status in (None, 429):
            reddit_session._record(session, reddit_session.THROTTLED, "HTTP 429")
            return []
    if status == 403:
        if reddit_session._is_logged_out_403(body):
            reddit_session._record(session, reddit_session.EXPIRED, "HTTP 403")
        else:
            _log(f"r/{subreddit} {sort}: 403 through the Reddit login, skipping this feed")
        return []
    if status != 200:
        return []
    if reddit_session.page_state(status, body) != reddit_session.OK:
        reddit_session._record(session, reddit_session.EXPIRED, "logged-out page")
        return []
    reddit_session._record(session, reddit_session.OK)
    posts = parse_old_listing(body or "", query)
    if posts:
        _log(f"r/{subreddit} {sort}: {len(posts)} posts through the Reddit login (old.reddit)")
    return posts


_VALID_SORTS = frozenset({"top", "hot", "new", "rising", "controversial", "best"})
_VALID_TIMEFRAMES = frozenset({"hour", "day", "week", "month", "year", "all"})


def _valid_subreddits(subreddits: List[str]) -> List[str]:
    valid: List[str] = []
    seen: Set[str] = set()
    for raw in subreddits or []:
        sub = reddit_refs.normalize_subreddit(raw, allow_all=True)
        if sub and sub.lower() not in seen:
            seen.add(sub.lower())
            valid.append(sub)
    return valid


def _listing_url(subreddit: str, sort: str, timeframe: str = TIMEFRAME) -> str:
    sub = reddit_refs.normalize_subreddit(subreddit, allow_all=True)
    if not sub:
        raise ValueError(f"Invalid subreddit for listing URL: {subreddit!r}")
    clean_sort = str(sort or "").strip().lower()
    if clean_sort not in _VALID_SORTS:
        raise ValueError(f"Invalid sort for listing URL: {sort!r}")
    clean_tf = str(timeframe or TIMEFRAME).strip().lower()
    if clean_sort == "top" and clean_tf not in _VALID_TIMEFRAMES:
        raise ValueError(f"Invalid timeframe for listing URL: {timeframe!r}")
    if sub.lower() == "all":
        url = f"https://www.reddit.com/r/all/{quote(clean_sort, safe='')}/"
        if clean_sort == "top":
            url += f"?{urlencode({'t': clean_tf})}"
        return url
    params = [("name", sub)]
    if clean_sort == "top":
        params.append(("t", clean_tf))
    return (
        f"https://www.reddit.com/svc/shreddit/community-more-posts/"
        f"{quote(clean_sort, safe='')}/?{urlencode(params)}"
    )


def _listing_body_problem(subreddit: str, body: str) -> Optional[str]:
    lower = body.lower()
    is_blocked = any(marker in lower for marker in _BLOCK_MARKERS)
    is_all = (reddit_refs.normalize_subreddit(subreddit, allow_all=True) or "").lower() == "all"
    if not is_all and not is_blocked:
        return None
    if parse_cards(body):
        return None
    if is_blocked:
        return "Reddit listing interstitial: HTTP 2xx with no post cards"
    return "Reddit r/all listing schema drift: HTTP 2xx with no post cards"


def _fetch_one(
    subreddit: str,
    sort: str,
    query: str,
    timeframe: str = TIMEFRAME,
) -> List[Dict[str, Any]]:
    items, _ = _fetch_one_with_status(subreddit, sort, query, timeframe)
    return items


def _fetch_one_with_status(
    subreddit: str,
    sort: str,
    query: str,
    timeframe: str = TIMEFRAME,
) -> tuple[List[Dict[str, Any]], Optional[str]]:
    try:
        with http.tee_failures() as local_failures:
            text, error = http.reddit_keyless_get_text_retry_429(
                _listing_url(subreddit, sort, timeframe),
                timeout=LISTING_TIMEOUT,
                accept="text/html",
                validate=lambda body: _listing_body_problem(subreddit, body),
            )
        if text is None:
            if not local_failures:
                http._record_failure(http.HTTPError(error or "no response"))
            return [], (error or "no response")
        return parse_cards(text, query), None
    except Exception as e:
        http._record_failure(e if isinstance(e, http.HTTPError) else http.HTTPError(str(e)))
        _log(f"listing fetch failed r/{subreddit} {sort}: {e}")
        return [], str(e)


def _result_timeout(batch_size: int) -> float:
    """Per-future wait: the fetch's own timeout plus the bucket's queue depth."""
    return LISTING_TIMEOUT + 5 + http.reddit_keyless_wait_allowance(batch_size)


def fetch_listings(
    subreddits: List[str],
    depth: str = "default",
    query: str = "",
    sorts: Optional[List[str]] = None,
    timeframe: str = TIMEFRAME,
    deadline: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Fetch scored post cards across subreddits × sorts.

    ``deadline`` is a ``time.monotonic()`` bound: feeds still running then are
    left behind and the cards of the feeds that answered are returned.

    Returns deduped normalized posts (with real scores), unranked/unsliced —
    the caller merges these with other sources, ranks, and slices.

    ``sorts`` overrides the depth-derived sort set. Dedicated-subreddit lanes
    pass ``["top", "hot", "new"]`` so fresh threads (which the top-of-month
    listing misses) are caught with their scores regardless of depth.
    """
    valid_subs = _valid_subreddits(subreddits)
    if not valid_subs:
        return []
    sorts = sorts or LISTING_SORTS.get(depth, LISTING_SORTS["default"])
    jobs = [(sub, sort) for sub in valid_subs for sort in sorts]
    all_posts: List[Dict[str, Any]] = []
    executor = ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(jobs)) or 1)
    try:
        futures = {http.submit_with_context(executor, _fetch_one, sub, sort, query, timeframe): (sub, sort)
                   for sub, sort in jobs}
        for future in futures:
            wait = _result_timeout(len(jobs))
            if deadline is not None:
                wait = max(0.0, min(wait, deadline - time.monotonic()))
            try:
                all_posts.extend(future.result(timeout=wait))
            except FuturesTimeoutError as e:
                http._record_failure(http.DeadlineExceeded())
                _log(f"listing future failed: {e or 'still running at the deadline'}")
            except Exception as e:
                http._record_failure(e if isinstance(e, http.HTTPError) else http.HTTPError(str(e)))
                _log(f"listing future failed: {e or 'still running at the deadline'}")
    finally:
        executor.shutdown(wait=deadline is None, cancel_futures=deadline is not None)

    seen: set = set()
    unique: List[Dict[str, Any]] = []
    for p in all_posts:
        if p["url"] not in seen:
            seen.add(p["url"])
            unique.append(p)
    return unique


def fetch_discovery_listings(
    subreddits: List[str],
    *,
    query: str,
    depth: str = "default",
    config: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Fetch rising/top-week listings while preserving per-feed failures.

    When ``config`` is given, a keyless lane that comes back without cards
    (a JS challenge on r/all, a 403 on the subreddit partials) is retried
    through the user's consented Reddit login; see ``_session_listing``.

    When shreddit fails and arctic-shift recovers, errors are cleared only for
    subreddits whose posts survive the keyword gate. If query is empty (global
    ``--discover`` with no domain), the gate is skipped and any arctic result
    counts as recovery.
    """
    valid_subs = _valid_subreddits(subreddits)
    if not valid_subs:
        return {"items": [], "errors": []}
    jobs = [(subreddit, sort) for subreddit in valid_subs for sort in ("rising", "top")]
    items: List[Dict[str, Any]] = []
    errors: List[str] = []
    shreddit_successes: Set[tuple[str, str]] = set()
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(jobs)) or 1) as executor:
        futures = {
            http.submit_with_context(
                executor, _fetch_one_with_status, subreddit, sort, query, "week"
            ): (subreddit, sort)
            for subreddit, sort in jobs
        }
        for future, (subreddit, sort) in futures.items():
            try:
                fetched, error = future.result(timeout=_result_timeout(len(jobs)))
            except (Exception, FuturesTimeoutError) as exc:
                errors.append(f"r/{subreddit} {sort}: {exc}")
                continue
            items.extend(fetched)
            if error:
                errors.append(f"r/{subreddit} {sort}: {error}")
            elif fetched:
                shreddit_successes.add((subreddit.lower(), sort.lower()))

    if config is not None:
        for subreddit, sort in jobs:
            key = (subreddit.lower(), sort.lower())
            if key in shreddit_successes:
                continue
            try:
                fetched = _session_listing(subreddit, sort, query, "week", config)
            except Exception as exc:
                _log(f"r/{subreddit} {sort} through the Reddit login failed: {exc}")
                continue
            if fetched:
                items.extend(fetched)
                shreddit_successes.add(key)

    seen: set[str] = set()
    unique = []
    for item in items:
        if item["url"] in seen:
            continue
        seen.add(item["url"])
        unique.append(item)

    from . import reddit_arctic
    arctic_items = reddit_arctic.fetch_listings(
        valid_subs, depth=depth, query=query, sorts=("rising", "top")
    )
    if arctic_items:
        _log(f"discovery arctic supplement: {len(arctic_items)} posts")
        if query:
            arctic_items = [
                item for item in arctic_items
                if _matches_discovery_domain(
                    query,
                    f"{item.get('title') or ''} {item.get('selftext') or ''}",
                )
            ]
        added = 0
        for item in arctic_items:
            if item["url"] not in seen:
                seen.add(item["url"])
                unique.append(item)
                added += 1
        if added:
            _log(f"discovery arctic supplement added {added} new posts")

    if errors and shreddit_successes:
        errors = [
            e for e in errors
            if not _shreddit_error_recovered(e, shreddit_successes)
        ]
    return {"items": unique, "errors": errors}
