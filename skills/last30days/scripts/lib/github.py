"""GitHub Issues/PRs search via the public GitHub Search API.

Uses api.github.com/search/issues for issue/PR discovery and per-item comment
enrichment. Search and repository metadata can use GITHUB_TOKEN or
`gh auth token` for higher limits. Comments, PR timelines, READMEs and releases
use the anonymous REST tier because those responses do not certify repository visibility.
"""

import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait as futures_wait
from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import HTTPException
from typing import Any, Callable, Dict, List, Optional

from . import dates, env, http, log, schema
from .query import extract_core_subject
from .relevance import token_overlap_relevance

SEARCH_URL = "https://api.github.com/search/issues"
_REPO_SLUG = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")

DEPTH_LIMITS = {
    "quick": 15,
    "default": 30,
    "deep": 60,
}

ENRICH_LIMITS = {
    "quick": 3,
    "default": 5,
    "deep": 8,
}

# Unauthenticated GitHub search allows ~10 requests/min, so cap result volume
# conservatively when running without a token to stay within the anon tier.
UNAUTH_COUNT_CAP = 10

USER_AGENT = "last30days/3.0 (research tool)"


def _log(msg: str):
    log.source_log("GitHub", msg, tty_only=False)


def _resolve_token(token: Optional[str] = None) -> Optional[str]:
    """Resolve GitHub auth token from argument, env, or gh CLI."""
    if token:
        return token
    env_token = env.read_secret_env("GITHUB_TOKEN")
    if env_token:
        return env_token
    # Fallback: try gh CLI
    try:
        result = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    return None


def resolve_token(token: Optional[str] = None) -> Optional[str]:
    """Public alias for ``_resolve_token``.

    The pipeline uses this to select the authenticated search tier.
    """
    return _resolve_token(token)


def _fetch_json(
    url: str,
    token: Optional[str] = None,
    timeout: float = 15,
    failure_out: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch JSON from GitHub API. Returns None on failure.

    When ``failure_out`` is provided, a short human-readable reason is
    appended for every failure branch so callers can distinguish transport
    failures from genuinely empty results (issue #384).
    """

    def _note(msg: str) -> None:
        if failure_out is not None:
            failure_out.append(msg)
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, headers=headers)
    try:
        with http.open_request(req, timeout) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            _log(f"403 rate limited or forbidden: {url}")
            _note("HTTP 403: rate limited or forbidden")
            return None
        if e.code == 422:
            _log(f"422 unprocessable: {url}")
            _note("HTTP 422: unprocessable query")
            return None
        _log(f"HTTP {e.code}: {e.reason}")
        _note(f"HTTP {e.code}: {e.reason}")
        return None
    except (urllib.error.URLError, OSError, TimeoutError, HTTPException) as e:
        _log(f"Network error: {e}")
        _note(f"network error: {e}")
        return None
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        _log(f"JSON decode error: {e}")
        _note(f"invalid JSON: {e}")
        return None


def _parse_repo_from_url(html_url: str) -> str:
    """Extract 'owner/repo' from a GitHub issue/PR URL."""
    parts = html_url.replace("https://github.com/", "").split("/")
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return ""


def _parse_date(iso_str: Optional[str]) -> Optional[str]:
    """Parse a GitHub ISO 8601 datetime string and return YYYY-MM-DD.

    Returns None for non-date input. GitHub's API always emits ISO 8601
    (e.g. "2026-02-26T16:00:00Z"), but we defer to dates.parse_date() so
    garbage input gets rejected instead of silently sliced.
    """
    dt = dates.parse_date(iso_str)
    return dt.strftime("%Y-%m-%d") if dt else None


def _compute_relevance(
    query: str,
    title: str,
    rank_index: int,
    reactions: int,
    comments: int,
) -> float:
    """Blend text relevance with engagement signals."""
    rank_score = max(0.3, 1.0 - (rank_index * 0.02))
    engagement_boost = min(0.2, math.log1p(reactions + comments) / 20)

    if query:
        content_score = token_overlap_relevance(query, title)
        relevance = min(1.0, 0.6 * rank_score + 0.4 * content_score + engagement_boost)
    else:
        relevance = min(1.0, rank_score * 0.7 + engagement_boost + 0.1)

    return round(relevance, 2)


# Issue search matches body text, so an off-topic query still returns a full
# page: keyword-stuffed spam issues and passing mentions in unrelated repos.
# Their search rank is as good as a real hit's, so the blended score above
# cannot separate them. A keyword result is kept only when its title names the
# topic or its repo is named for it. 0.25 sits just above the 0.24 cap that
# token_overlap_relevance gives a match on generic words alone.
TOPICAL_FLOOR = 0.25


def _clears_topical_floor(topic: str, title: str, repo: str) -> bool:
    """True when a keyword-search result is about ``topic``.

    Rank and engagement play no part. Person and project modes never call this.
    """
    repo_words = re.sub(r"[/_.\-]+", " ", repo)
    return max(
        token_overlap_relevance(topic, title),
        token_overlap_relevance(topic, repo_words),
    ) >= TOPICAL_FLOOR


# GitHub search qualifiers the planner sometimes writes straight into the topic
# string (e.g. "open source AI stars:>1000 created:>2025-03-20"). They must not
# reach the query builder in `search_github`: it appends its own
# `created:{from_date}..{to_date}`, and when two `created:` qualifiers collide GitHub
# honours the FIRST and silently ignores ours. The API then returns
# out-of-window items that `parse_github_response`'s date filter drops
# wholesale — a source that fetches results and reports zero (issue #949).
# Qualifiers may also arrive fully wrapped in one pair of parens/brackets/
# quotes ("(created:>2025-03-20)", '"stars:>1000"'), which an LLM planner
# plausibly emits; _WRAPPED_QUALIFIER_RE consumes the whole wrapper pair with
# the qualifier so no stray `()`/`""` residue reaches the query (issue #952).
# The plain regex's boundary also accepts wrapper openers so a qualifier with
# a missing closer ("(created:>2025-03-20") is still stripped rather than
# leaking into the query; qualifier-only wrapper residue is discarded below.
QUALIFIER_KEYS = frozenset({
    "answered", "archived", "assignee", "author", "base", "category", "closed",
    "comments", "commenter", "created", "draft", "fork", "forks", "head", "in",
    "interactions", "involves", "is", "label", "language", "license", "linked",
    "mentions", "merged", "milestone", "no", "org", "owner", "parent-issue",
    "project", "pushed", "reactions", "reason", "repo", "review",
    "review-requested", "reviewed-by", "sha", "size", "sort", "stars", "state",
    "status", "sub-issue", "team", "topic", "topics", "type", "updated", "user",
    "visibility",
})

_QUALIFIER_KEYS_ALT = "|".join(sorted(QUALIFIER_KEYS, key=lambda k: (-len(k), k)))

_QUALIFIER_RE = re.compile(
    r"(?:(?<=[\s,;(\)\[\]\"'])|^)[-+]*?(?:"
    + _QUALIFIER_KEYS_ALT
    + r"):(?:[<>]=?)?(?:\([^)]*\)|\"[^\"]*\"|\([^\s,;()\[\]]+|[^\s,;()\[\]]+)[,;]?",
    re.IGNORECASE,
)

# A qualifier fully wrapped in a single pair of parens/brackets/quotes. The
# wrapper pair is consumed with the qualifier, so stripping leaves no residue.
# Optional leading +/- negation before the wrapper (e.g. `-(is:public)`,
# `-"is:public"`) is consumed when bounded by whitespace/punctuation.
# An unbalanced quote (e.g. `label:"bug`) is not a wrapper shape and is left
# to _QUALIFIER_RE, which strips the qualifier as before.
_WRAPPED_QUALIFIER_RE = re.compile(
    r"(?:(?:(?<=[\s,;(\)\[\]\"'])|^)[-+]+)?[\(\[\"'][-+]*(?:"
    + _QUALIFIER_KEYS_ALT
    + r"):(?:[<>]=?)?(?:\([^)]*\)|\"[^\"]*\"|[^\s,;()\[\]\"']+)[\)\]\"']",
    re.IGNORECASE,
)

_ESCAPED_QUOTE_RE = re.compile(r'(?<!\\)\\+(?=")')
_BRACKET_OPEN_FOR_CLOSE = {")": "(", "]": "["}


def _collapse_empty_wrappers(text: str) -> str:
    """Collapse nested empty (), [], "", '' pairs (ignoring inner whitespace) in O(N)."""
    out: list[str] = []
    non_ws_indices: list[int] = []
    in_dquote = False
    in_squote = False
    for ch in text:
        bracket_opener = _BRACKET_OPEN_FOR_CLOSE.get(ch)
        if bracket_opener is not None:
            if non_ws_indices and out[non_ws_indices[-1]] == bracket_opener:
                open_idx = non_ws_indices.pop()
                del out[open_idx:]
                continue
        elif ch == '"':
            if in_dquote:
                in_dquote = False
                if non_ws_indices and out[non_ws_indices[-1]] == '"':
                    open_idx = non_ws_indices.pop()
                    del out[open_idx:]
                    continue
            else:
                in_dquote = True
        elif ch == "'":
            if in_squote:
                in_squote = False
                if non_ws_indices and out[non_ws_indices[-1]] == "'":
                    open_idx = non_ws_indices.pop()
                    del out[open_idx:]
                    continue
            else:
                in_squote = True
        if not ch.isspace():
            non_ws_indices.append(len(out))
        out.append(ch)
    return "".join(out)


def strip_search_qualifiers(text: str) -> str:
    """Strip GitHub search qualifiers from a topic, leaving plain-language text.

    Whitespace is collapsed. Returns an empty string when the topic was nothing
    but qualifiers; callers must handle that rather than searching on an empty
    term, which would match the entire site.
    """
    stripped = _ESCAPED_QUOTE_RE.sub("", text)
    had_qualifier = False

    def _strip_to_fixpoint(value: str) -> tuple[str, bool]:
        changed_qualifier = False
        cur = _collapse_empty_wrappers(value)
        while True:
            after_wrap = _WRAPPED_QUALIFIER_RE.sub(" ", cur)
            after_plain = _QUALIFIER_RE.sub(" ", after_wrap)
            if after_plain != cur:
                changed_qualifier = True
            cleaned = _collapse_empty_wrappers(after_plain)
            if cleaned == cur:
                return cur, changed_qualifier
            cur = cleaned

    stripped, found = _strip_to_fixpoint(stripped)
    had_qualifier = had_qualifier or found

    # Drop an unmatched trailing double quote so an unclosed phrase in `core`
    # cannot swallow engine-added qualifiers (`created:...`, `is:issue`).
    if stripped.count('"') % 2 == 1:
        idx = stripped.rfind('"')
        stripped = stripped[:idx] + stripped[idx + 1:]
        stripped, found = _strip_to_fixpoint(stripped)
        had_qualifier = had_qualifier or found

    # Malformed/nested wrappers can leave only punctuation after a qualifier
    # is removed (#969). There is no subject to search in that case. Keep
    # wrappers around actual topic text, including unbalanced ones like "ai (foo".
    if had_qualifier and re.fullmatch(r"[\s()\[\]\"'-]*", stripped):
        return ""
    return " ".join(stripped.split())


# Bound topic fragments in logs/error envelopes so fanout cannot blow them up (#954).
_DIAGNOSTIC_TOPIC_LIMIT = 120


def _truncate_diagnostic(text: str, limit: int = _DIAGNOSTIC_TOPIC_LIMIT) -> str:
    """Cap a topic fragment used in logs or error envelopes."""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}..."


def search_github(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: Optional[str] = None,
    *,
    title_only: bool = True,
    deadline: Optional[float] = None,
    stopped: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Search GitHub Issues and PRs (HTTP fetch only).

    Returns a raw envelope shaped like every other adapter's ``search_X``:
    ``{"items": [raw GitHub API items], "context": {core, from_date,
    to_date, count}}``. Normalization, date filtering, and sorting move
    to ``parse_github_response``; comment enrichment moves to
    ``enrich_with_comments``.

    Args:
        topic: Search topic
        from_date: Start date (YYYY-MM-DD)
        to_date: End date (YYYY-MM-DD)
        depth: 'quick', 'default', or 'deep'
        token: Optional GitHub token (falls back to env/gh CLI)

    Returns:
        Dict envelope. Empty ``items`` list on any failure.
    """
    count = DEPTH_LIMITS.get(depth, DEPTH_LIMITS["default"])
    core = extract_core_subject(topic)
    plain_core = strip_search_qualifiers(core)
    if not plain_core:
        # A qualifier-only (or empty) topic leaves nothing to search on.
        # Skip the network rather than querying an empty term, which would
        # match the whole site (#949). Return a clean empty envelope, not an
        # error, so the pipeline records NO_RESULTS instead of ERROR (#953)
        # and GitHub is not marked as a failed attempt. Mixed-topic strip
        # logs below stay bounded by _truncate_diagnostic (#954).
        _log("Topic contained only search qualifiers or was empty; nothing to search")
        return {
            "items": [],
            "context": {"core": core, "from_date": from_date,
                        "to_date": to_date, "count": count},
        }
    if plain_core != core:
        _log(
            "Stripped search qualifiers: "
            f"'{_truncate_diagnostic(core)}' -> '{_truncate_diagnostic(plain_core)}'"
        )
    core = plain_core
    resolved_token = _resolve_token(token)
    authed = bool(resolved_token)
    if not authed:
        # Fall back to the unauthenticated REST tier instead of returning nothing.
        # It is rate-limited, so cap the request volume.
        count = min(count, UNAUTH_COUNT_CAP)
        _log("No GitHub token; using the unauthenticated REST tier (low rate limit)")
    _log(f"Searching for '{core}' (raw: '{topic}', since {from_date}, count={count})")

    # Only results whose title names the topic survive the topical floor, so
    # search titles first: a body search fills the page with popular issues that
    # merely mention the topic, and the floor then drops all of them. Callers
    # pass title_only=False as a fallback when planner-expanded queries yield
    # no title matches.
    base_q = f"is:public {core} created:{from_date}..{to_date}"
    if title_only:
        base_q += " in:title"

    def _search(qualifier: Optional[str]) -> Optional[Dict[str, Any]]:
        if stopped is not None and stopped():
            fetch_failures.append("cancelled")
            return None
        req_timeout: float = 30.0
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                fetch_failures.append("deadline exceeded")
                return None
            req_timeout = min(req_timeout, remaining)
        q = f"{base_q} {qualifier}" if qualifier else base_q
        params = {
            "q": q,
            "sort": "reactions",
            "order": "desc",
            "per_page": str(min(count, 100)),
        }
        url = f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"
        return _fetch_json(url, token=resolved_token, timeout=req_timeout,
                           failure_out=fetch_failures)

    fetch_failures: List[str] = []
    partition_failure: Optional[str] = None
    if authed:
        # GitHub rejects AUTHENTICATED /search/issues queries that carry
        # neither `is:issue` nor `is:pull-request` (HTTP 422). Anonymous
        # queries are still grandfathered, which is why this only bites once
        # a token is present -- including via the `gh auth token` fallback.
        #
        # Appending a single qualifier would silently halve the corpus: for
        # "rust async created:>2026-08-02" GitHub reports 1,072 issues and
        # 7,044 pull requests against 8,115 combined, so `is:issue` alone
        # drops ~87% of matches. Query both and merge instead, which keeps
        # coverage AND the authenticated rate limit.
        merged: List[Dict[str, Any]] = []
        seen_ids = set()
        failed_qualifiers: List[str] = []
        for qualifier in ("is:issue", "is:pull-request"):
            if stopped is not None and stopped():
                fetch_failures.append("cancelled")
                failed_qualifiers.append(qualifier)
                break
            if deadline is not None and time.monotonic() >= deadline:
                fetch_failures.append("deadline exceeded")
                failed_qualifiers.append(qualifier)
                break
            part = _search(qualifier)
            if part is None:
                failed_qualifiers.append(qualifier)
                continue
            for item in part.get("items", []):
                item_id = item.get("id")
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                merged.append(item)
        # Keep both pages in reaction order. The parser applies the depth
        # limit once it knows which results match the topic and date window.
        merged.sort(key=lambda i: (i.get("reactions") or {}).get("total_count", 0),
                    reverse=True)
        data = {"items": merged} if merged else None
        if failed_qualifiers:
            partition_failure = (
                f"GitHub partition(s) failed: {', '.join(failed_qualifiers)}"
                + (f" ({fetch_failures[-1]})" if fetch_failures else "")
            )
    else:
        data = _search(None)
    stop_reason = (
        fetch_failures[-1]
        if fetch_failures and fetch_failures[-1] in {"cancelled", "deadline exceeded"}
        else None
    )
    if not data:
        envelope = {"items": [], "context": {"core": core, "from_date": from_date,
                                             "to_date": to_date, "count": count}}
        if stop_reason is not None:
            envelope["stopped_reason"] = stop_reason
            envelope["error"] = f"GitHub search timed out ({stop_reason})"
        elif authed and partition_failure:
            envelope["error"] = partition_failure
        elif authed and fetch_failures:
            # Authenticated transport failures must not be laundered into a
            # clean no-results outcome (issue #384).
            envelope["error"] = f"GitHub API request failed: {fetch_failures[-1]}"
        elif not authed:
            # Could be the anon rate limit (403) or an unprocessable query (422)
            # -- _fetch_json maps both to None. Don't over-claim which; suggest a
            # token since that fixes the common (rate-limit) case.
            envelope["error"] = (
                "GitHub unauthenticated request returned no data (anon rate limit "
                "or unprocessable query; set GITHUB_TOKEN or run gh auth login)"
            )
        return envelope

    raw_items = data.get("items", [])
    _log(f"Found {len(raw_items)} issues/PRs")

    envelope: Dict[str, Any] = {
        "items": raw_items,
        "context": {
            "core": core,
            "from_date": from_date,
            "to_date": to_date,
            "count": count,
        },
    }
    if stop_reason is not None:
        envelope["stopped_reason"] = stop_reason
    if partition_failure:
        envelope["error"] = partition_failure
    return envelope


def _search_outcome(item: dict, cutoff: str) -> dict[str, str]:
    """What the GitHub row establishes about this issue or PR by the UTC cutoff."""
    closed_on = _parse_date(item.get("closed_at")) if item.get("state") == "closed" else None
    if cutoff and closed_on and closed_on > cutoff:
        closed_on = None
    if "pull_request" not in item:
        return {"state": "issue_closed", "date": closed_on} if closed_on else {"state": "issue"}

    pr = item["pull_request"]
    if isinstance(pr, dict) and "merged_at" in pr:
        merged_on = _parse_date(pr["merged_at"])
        if merged_on:
            if not cutoff or merged_on <= cutoff:
                return {"state": "merged", "date": merged_on}
            return {"state": "unmerged", "date": cutoff}
        if pr["merged_at"] is None:
            if closed_on:
                return {"state": "closed_unmerged", "date": closed_on}
            # A null describes the response. It cannot predict a future merge
            # or establish whether the PR was open before a close/reopen.
            return {"state": "no_merge_recorded"}
    return {"state": "pull_request"}


_SEARCH_BODY_PREAMBLE = re.compile(
    r"[ \t]*\r?\n"  # Blank separator.
    r"| {0,3}<!--[\s\S]*?-->"  # Complete HTML comment.
    r"| {0,3}(?:!\[[^\]\r\n]*\]\([^()\s]+\)|<img(?=[\s/>])[^<>]*>)"
    r"[ \t]*(?:\r?\n|\Z)",  # Image on its own line.
    re.IGNORECASE,
)
_BODY_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+([^\r\n]+)\r?\n", re.MULTILINE)


def _search_body_preview(body: str) -> str:
    """Put source text ahead of a leading image or comment block when the body is clipped."""
    excerpt = body[:300]
    if len(body) <= len(excerpt):
        return excerpt
    pos = 0
    while match := _SEARCH_BODY_PREAMBLE.match(body, pos):
        pos = match.end()
    if not body[:pos].strip():
        return excerpt
    rest = body[pos:]
    if not rest.strip():
        return excerpt

    # When the old excerpt showed only markup, prefer the author's description
    # over an opening reference list. Keep references that were already visible.
    first = _BODY_HEADING.match(rest) if pos >= len(excerpt) else None
    if first and re.search(r"\breferences\b", first.group(1), re.IGNORECASE):
        following = _BODY_HEADING.search(rest, first.end(), len(excerpt))
        if (
            following
            and following.group(1).strip().casefold() in {"description", "summary"}
            and not re.search(r"(?m)^ {0,3}(?:`{3}|~{3})", rest[:following.start()])
        ):
            rest = rest[following.end():].lstrip("\r\n") or rest
    recovered = rest[:400]  # The existing normalized GitHub snippet budget.
    # Another comment can close a generated review block or introduce more
    # template instructions. That mixed block is not a plain source excerpt.
    return excerpt if "<!--" in recovered else recovered


def parse_github_response(
    response: Dict[str, Any],
    topic: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Normalize a ``search_github`` envelope into the skill's item shape.

    Pure function: no I/O, no token, no enrichment. Drops results that are
    not about the topic, applies the date filter using the search context and
    sorts by relevance.

    ``topic`` is the research topic the results are judged against. It
    defaults to the subject the search ran on.
    """
    if not isinstance(response, dict):
        return []
    raw_items = response.get("items") or []
    if not isinstance(raw_items, list):
        return []
    context = response.get("context") or {}
    core = context.get("core") or ""
    from_date = context.get("from_date") or ""
    to_date = context.get("to_date") or ""
    count = context.get("count") or DEPTH_LIMITS["default"]
    floor_topic = strip_search_qualifiers(extract_core_subject(topic or "")) or core

    items: List[Dict[str, Any]] = []
    off_topic = 0
    for i, item in enumerate(raw_items):
        html_url = item.get("html_url", "")
        repo = _parse_repo_from_url(html_url)
        title = item.get("title", "")
        if not _clears_topical_floor(floor_topic, title, repo):
            off_topic += 1
            continue
        date = _parse_date(item.get("created_at"))
        if from_date and to_date and date is not None and not (from_date <= date <= to_date):
            continue
        body_text = item.get("body") or ""
        reactions_total = item.get("reactions", {}).get("total_count", 0) if isinstance(item.get("reactions"), dict) else 0
        comment_count = item.get("comments") or 0
        labels = [
            lbl.get("name", "") for lbl in (item.get("labels") or [])
            if isinstance(lbl, dict)
        ]
        state = item.get("state", "")
        is_pr = "pull_request" in item
        author = item.get("user", {}).get("login", "") if isinstance(item.get("user"), dict) else ""

        relevance = _compute_relevance(core, title, i, reactions_total, comment_count)

        items.append({
            "id": f"GH{i + 1}",
            "title": title,
            "url": html_url,
            "date": date,
            "author": author,
            "source": "github",
            "score": reactions_total,
            "container": repo,
            "snippet": _search_body_preview(body_text),
            "relevance": relevance,
            "why_relevant": f"GitHub {'PR' if is_pr else 'issue'}: {title[:60]}",
            "engagement": {
                "reactions": reactions_total,
                "comments": comment_count,
            },
            "metadata": {
                "labels": labels,
                "state": state,
                "github_search_outcome": _search_outcome(item, to_date),
                "comment_count": comment_count,
                "reactions": reactions_total,
                "is_pr": is_pr,
            },
        })
        if len(items) == count:
            break

    if off_topic:
        _log(
            f"Dropped {off_topic} of {i + 1} results not about "
            f"'{_truncate_diagnostic(floor_topic)}'"
        )

    items.sort(key=lambda x: x.get("relevance", 0), reverse=True)
    return items


def enrich_with_comments(
    items: List[Dict[str, Any]],
    depth: str = "default",
    *,
    deadline: Optional[float] = None,
    stopped: Optional[Callable[[], bool]] = None,
    to_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Enrich the most-reacted-to results with public discussion and PR merge attribution."""
    if not items:
        return items
    if stopped is not None and stopped():
        return items
    req_timeout = 15.0
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return items
        req_timeout = min(req_timeout, remaining)

    limit = ENRICH_LIMITS.get(depth, ENRICH_LIMITS["default"])

    by_reactions = sorted(
        range(len(items)),
        key=lambda i: items[i].get("score", 0),
        reverse=True,
    )
    to_enrich = by_reactions[:limit]
    as_of = dates.historical_cutoff(to_date)

    _log(f"Enriching top {len(to_enrich)} items with comments")

    executor = ThreadPoolExecutor(max_workers=5)
    try:
        futures = {
            executor.submit(
                _fetch_discussion,
                items[idx],
                timeout=req_timeout,
                deadline=deadline,
                as_of=as_of,
                stopped=stopped,
            ): idx
            for idx in to_enrich
        }

        def attach(future):
            item = items[futures[future]]
            metadata = item["metadata"]
            metadata.pop("github_review", None)
            metadata.pop("github_merge_actor", None)
            try:
                metadata.update(future.result())
            except (KeyError, TypeError, OSError) as exc:
                _log(f"Comment enrichment failed for {item.get('url', '?')}: {type(exc).__name__}: {exc}")
                metadata["top_comments"] = []

        if deadline is None and stopped is None:
            for future in as_completed(futures):
                attach(future)
        else:
            pending = set(futures)
            while pending:
                if stopped is not None and stopped():
                    break
                if deadline is not None:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    step = min(0.1, left)
                else:
                    step = 0.1
                done, pending = futures_wait(pending, timeout=step, return_when=FIRST_COMPLETED)
                for future in done:
                    attach(future)
            for future in pending:
                future.cancel()
    finally:
        executor.shutdown(wait=(deadline is None and stopped is None), cancel_futures=True)

    return items


def _fetch_item_comments(
    issue_url: str,
    max_comments: int = 5,
    timeout: float = 15,
    *,
    as_of: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Fetch comments for a GitHub issue/PR.

    Args:
        issue_url: HTML URL like https://github.com/owner/repo/issues/123
        max_comments: Max comments to return
        timeout: Request timeout in seconds

    Returns:
        List of comment dicts with score, excerpt, author.
    """
    if max_comments <= 0:
        return []

    path = issue_url.replace("https://github.com/", "")
    path = path.replace("/pull/", "/issues/")
    # GitHub's per-issue comments endpoint orders by ascending ID and does not
    # support reaction sorting, so fetch its largest page and rank locally.
    api_url = f"https://api.github.com/repos/{path}/comments?per_page=100"

    return _rank_issue_comments(_fetch_json(api_url, timeout=timeout), max_comments, as_of)


def _rank_issue_comments(data: Any, max_comments: int, as_of: Optional[str]) -> List[Dict[str, Any]]:
    if not data or not isinstance(data, list):
        return []

    comments = []
    for c in data:
        if not isinstance(c, dict):
            continue
        user = c.get("user")
        if _is_bot_user(user):
            continue
        created = _parse_date(c.get("created_at"))
        if as_of:
            if not created or created > as_of:
                continue
            # The REST endpoint returns only the current revision of a comment.
            if c.get("updated_at"):
                updated = _parse_date(c["updated_at"])
                if not updated or updated > as_of:
                    continue
        body = c.get("body") or ""
        excerpt = body[:300] + "..." if len(body) > 300 else body
        reactions = c.get("reactions", {})
        reaction_count = reactions.get("total_count", 0) if isinstance(reactions, dict) else 0
        author = user.get("login", "") if isinstance(user, dict) else ""

        comment = {
            "score": reaction_count,
            "excerpt": excerpt,
            "author": author,
        }
        if created:
            comment["date"] = created
        if c.get("html_url"):
            comment["url"] = c["html_url"]
        comments.append(comment)

    # Python's sort is stable, preserving API order for reaction-count ties.
    comments.sort(key=lambda comment: comment["score"], reverse=True)
    return comments[:max_comments]


def _fetch_discussion(
    item: Dict[str, Any], *, timeout: float, deadline: Optional[float], as_of: Optional[str],
    stopped: Optional[Callable[[], bool]],
) -> Dict[str, Any]:
    """A short PR timeline supplies the same issue comments plus published reviews."""
    url = item["url"]
    match = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/([0-9]+)", url)
    if not match:
        return {"top_comments": _fetch_item_comments(url, timeout=timeout, as_of=as_of)}

    api = f"https://api.github.com/repos/{match[1]}/issues/{match[2]}"
    end = time.monotonic() + timeout
    if deadline is not None:
        end = min(end, deadline)

    def time_left() -> float:
        return 0.0 if stopped and stopped() else max(0.0, end - time.monotonic())

    events = []
    complete = False
    for suffix in ("", "&page=2"):
        remaining = time_left()
        if not remaining:
            break
        page = _fetch_json(f"{api}/timeline?per_page=100{suffix}", timeout=remaining)
        if not isinstance(page, list):
            break
        events.extend(event for event in page if isinstance(event, dict))
        if len(page) < 100:
            complete = True
            break

    comments = [event for event in events if event.get("event") == "commented"]
    # Commits and reviews can occupy both pages of a busy PR. Preserve the
    # original first 100 issue comments from which the reaction ranking selects.
    if not complete and len(comments) < 100 and (remaining := time_left()):
        dedicated = _fetch_json(f"{api}/comments?per_page=100", timeout=remaining)
        if isinstance(dedicated, list):
            comments = dedicated
    result = {"top_comments": _rank_issue_comments(comments[:100], 5, as_of)}
    merger = _timeline_merger(events, as_of)
    if merger:
        result["github_merge_actor"] = merger
    review = _project_review(events, url, item.get("author"), as_of, merger)
    if review:
        result["github_review"] = review
    return result


_REVIEW_ACKNOWLEDGEMENTS = {
    "approved", "lgtm", "lgtm thanks", "looks good", "looks good to me", "nice", "thanks", "thank you", "thx",
}


def _timeline_merger(events: List[Dict[str, Any]], as_of: Optional[str]) -> Optional[Dict[str, Any]]:
    for event in events:
        actor = event.get("actor")
        if event.get("event") != "merged" or not isinstance(actor, dict):
            continue
        login = actor.get("login")
        day = _parse_date(event.get("created_at"))
        if isinstance(login, str) and login and day and (not as_of or day <= as_of):
            return {"login": login, "date": day, "is_bot": _is_bot_user(actor)}
    return None


def _project_review(
    events: List[Dict[str, Any]], url: str, submitter: Optional[str], as_of: Optional[str],
    merger: Optional[Dict[str, Any]],
) -> Optional[Dict[str, str]]:
    """Prefer a published review by the recorded merger, then by another project member."""
    merger_login = merger["login"].casefold() if merger and not merger["is_bot"] else ""
    best = None
    best_key = None
    submitter_login = str(submitter or "").casefold()
    for event in events:
        state = str(event.get("state") or "").lower()
        if event.get("event") != "reviewed" or state not in ("approved", "commented", "changes_requested"):
            continue
        user = event.get("user")
        if not isinstance(user, dict) or _is_bot_user(user):
            continue
        author = str(user.get("login") or "").strip()
        if not author or author.casefold() == submitter_login:
            continue
        by_merger = author.casefold() == merger_login
        if not by_merger and event.get("author_association") not in ("OWNER", "MEMBER", "COLLABORATOR"):
            continue
        submitted = dates.parse_date(event.get("submitted_at"))
        if not submitted:
            continue
        day = submitted.date().isoformat()
        if as_of:
            edited = _parse_date(event.get("updated_at"))
            if day > as_of or not edited or edited > as_of:
                continue
        body = event.get("body")
        link = event.get("html_url")
        if not isinstance(body, str) or not isinstance(link, str):
            continue
        body = body.strip()
        if not re.fullmatch(re.escape(url) + r"#pullrequestreview-[0-9]+", link):
            continue
        if len(body) <= 80:
            words = re.findall(r"\w+", re.sub(r"@[\w-]+", "", body.casefold()))
            if not words or body == "+1" or " ".join(words) in _REVIEW_ACKNOWLEDGEMENTS:
                continue
        key = (by_merger, submitted)
        if best_key is None or key >= best_key:
            best_key = key
            best = {
                "author": author, "date": day, "state": state.replace("_", " "),
                "excerpt": body[:300] + "..." if len(body) > 300 else body, "url": link,
            }
    return best


def _is_bot_user(user: Any) -> bool:
    """Return whether a GitHub comment author is recognizably automated.

    GitHub's REST payload marks bot accounts with ``user.type == "Bot"``.
    Some compatible or partial payloads omit that field but retain the
    conventional ``[bot]`` suffix on the login or display name. Missing user
    metadata represents an unknown/deleted author, not evidence of automation.
    """
    if not isinstance(user, dict):
        return False
    if str(user.get("type") or "").casefold() == "bot":
        return True
    return any(
        isinstance(user.get(field), str)
        and user[field].strip().casefold().endswith("[bot]")
        for field in ("login", "name")
    )


# ---------------------------------------------------------------------------
# Person-mode search: author-scoped queries, star enrichment, release notes
# ---------------------------------------------------------------------------

PERSON_DEPTH_LIMITS = {
    "quick": {"pr_pages": 1, "own_repos": 3, "external_repos": 5},
    "default": {"pr_pages": 1, "own_repos": 5, "external_repos": 10},
    "deep": {"pr_pages": 10, "own_repos": 5, "external_repos": 15},
}

PERSON_EVENTS_PER_PAGE = 100
_PERSON_PRS_PER_PAGE = 100  # GitHub search exposes up to 1,000 results.
_PERSON_PR_URL = re.compile(rf"https://github\.com/({_REPO_SLUG.pattern})/pull/[0-9]+/?", re.I)


def _fetch_readme_snippet(repo: str, max_chars: int = 500) -> Optional[str]:
    """Fetch README content for a repo, truncated to first ~max_chars."""
    url = f"https://api.github.com/repos/{repo}/readme"
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github.raw+json",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with http.open_request(req, 10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, TimeoutError):
        return None

    if not raw:
        return None
    # Try to break at a paragraph boundary
    if len(raw) <= max_chars:
        return raw
    cut = raw[:max_chars]
    last_double_newline = cut.rfind("\n\n")
    if last_double_newline > max_chars // 3:
        return cut[:last_double_newline].rstrip()
    return cut.rstrip() + "..."


_RELEASE_HISTORY_PAGES = 3


def _fetch_latest_releases(
    repo: str, count: int = 3, max_body: int = 300, *, as_of: Optional[str] = None,
    failure_out: Optional[List[str]] = None,
) -> List[Dict[str, str]]:
    """Fetch published releases through the cutoff. Live lookups use one small page."""
    page_size = 100 if as_of else count
    page_limit = _RELEASE_HISTORY_PAGES if as_of else 1
    cutoff = as_of or dates.get_date_range(0)[1]
    releases = []
    for page in range(1, page_limit + 1):
        url = f"https://api.github.com/repos/{repo}/releases?per_page={page_size}"
        if page > 1:
            url += f"&page={page}"
        rows = _fetch_json(url, timeout=10, failure_out=failure_out)
        if not isinstance(rows, list):
            break
        for row in rows:
            if not isinstance(row, dict) or row.get("draft"):
                continue
            published = dates.parse_date(row.get("published_at"))
            if not published or published.date().isoformat() > cutoff:
                continue
            tag = row.get("tag_name") or ""
            releases.append((published, {
                "tag": tag, "name": row.get("name") or tag, "date": published.date().isoformat(),
                "body": (row.get("body") or "")[:max_body],
            }))
        # A later page can contain an older draft published closer to the cutoff.
        if len(rows) < page_size:
            break
    else:
        if as_of:
            _log(f"{repo}: historical release lookup reached its {page_limit * page_size}-record limit")
    releases.sort(key=lambda entry: entry[0], reverse=True)
    return [release for _, release in releases[:count]]


def _add_repo_details(
    lines: List[str], releases: List[Dict[str, Any]], readme: Optional[str] = None,
    *, as_of: Optional[str], counts_observed_at: Optional[str] = None,
    readme_limit: int = 300, release_label: str = "Latest release",
) -> None:
    if readme:
        lines.append(f"  README: {readme[:readme_limit]}")
    versions = []
    for release in releases[:2]:
        preview = f" - {release['body'][:150]}" if release.get("body") else ""
        versions.append(f"  {release_label}: {release['name']} ({release['date']}){preview}")
    if as_of:
        # Normalized snippets are truncated. Keep dated evidence ahead of a long live README.
        note = "  Descriptions, README and issue status are current at retrieval."
        observed = dates.parse_date(counts_observed_at)
        if observed:
            note = (f"  Repository counts observed {observed.date()} UTC. "
                    "Descriptions, README and issue status are current at retrieval.")
        if not versions:
            versions.append(f"  No verified release evidence through {as_of} is available for this card.")
        lines[1:1] = [note, *versions]
    else:
        lines.extend(versions)


def _fetch_top_issues(
    repo: str, token: str, as_of: Optional[str] = None, *, failure_out: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Fetch top feature request (by reactions) and top complaint (by comments)."""
    result: Dict[str, Any] = {}

    # Top feature request: issues with enhancement label, sorted by reactions
    issue_query = f"is:public repo:{repo} is:issue is:open"
    if as_of:
        issue_query += f" created:<={as_of}"
    feat_q = urllib.parse.quote(f"{issue_query} label:enhancement")
    feat_url = f"{SEARCH_URL}?q={feat_q}&sort=reactions&order=desc&per_page=1"
    feat_data = _fetch_json(feat_url, token=token, timeout=10, failure_out=failure_out)
    if feat_data and feat_data.get("items"):
        item = feat_data["items"][0]
        result["top_feature_request"] = {
            "title": item.get("title", ""),
            "reactions": item.get("reactions", {}).get("total_count", 0) if isinstance(item.get("reactions"), dict) else 0,
            "comments": item.get("comments") or 0,
            "url": item.get("html_url", ""),
        }
    elif feat_data and feat_data.get("total_count", 0) == 0:
        # No enhancement label; fall back to top issue by reactions
        fallback_q = urllib.parse.quote(issue_query)
        fallback_url = f"{SEARCH_URL}?q={fallback_q}&sort=reactions&order=desc&per_page=1"
        fallback_data = _fetch_json(fallback_url, token=token, timeout=10, failure_out=failure_out)
        if fallback_data and fallback_data.get("items"):
            item = fallback_data["items"][0]
            result["top_feature_request"] = {
                "title": item.get("title", ""),
                "reactions": item.get("reactions", {}).get("total_count", 0) if isinstance(item.get("reactions"), dict) else 0,
                "comments": item.get("comments") or 0,
                "url": item.get("html_url", ""),
            }

    # Top complaint: most-discussed open issue (by comments)
    bug_q = urllib.parse.quote(issue_query)
    bug_url = f"{SEARCH_URL}?q={bug_q}&sort=comments&order=desc&per_page=1"
    bug_data = _fetch_json(bug_url, token=token, timeout=10, failure_out=failure_out)
    if bug_data and bug_data.get("items"):
        item = bug_data["items"][0]
        result["top_complaint"] = {
            "title": item.get("title", ""),
            "reactions": item.get("reactions", {}).get("total_count", 0) if isinstance(item.get("reactions"), dict) else 0,
            "comments": item.get("comments") or 0,
            "url": item.get("html_url", ""),
        }

    return result


def _is_public_repo(data: Any) -> bool:
    return (
        isinstance(data, dict)
        and data.get("visibility") == "public"
        and data.get("private") is not True
    )


def _repo_count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _repo_metadata(data: dict, observed_at: str) -> dict:
    """Decode both single-repository and repository-search responses."""
    info = {
        "created_on": _parse_date(data.get("created_at")),
        "description": (data.get("description") or "")[:200],
        "language": data.get("language") or "",
    }
    for field, key in (("stargazers_count", "stars"), ("open_issues_count", "open_issues"),
                       ("forks_count", "forks")):
        count = _repo_count(data.get(field))
        if count is not None:
            info[key] = count
    if "stars" in info or "open_issues" in info:
        info["repo_counts_observed_at"] = observed_at
    return info


def _fetch_repo_info(repo: str, token: str, *, failure_out: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """Fetch metadata for a public repository."""
    if not _REPO_SLUG.fullmatch(repo):
        return None
    url = f"https://api.github.com/repos/{repo}"
    data = _fetch_json(url, token=token, timeout=10, failure_out=failure_out)
    if not _is_public_repo(data):
        return None
    return _repo_metadata(data, datetime.now(timezone.utc).isoformat())


def _format_stars(n: int) -> str:
    """Format star count as human-readable (e.g., 349K, 2.9K, 42)."""
    if n >= 999_500:  # rounds to 1000K otherwise
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}K" if n >= 10_000 else f"{n / 1_000:.1f}K"
    return str(n)


def _repo_card_counts(info: dict, *, stars_only: bool = False) -> tuple[dict[str, int], str, str]:
    """Display missing counters explicitly and keep them out of numeric evidence."""
    keys = ("stars",) if stars_only else ("stars", "open_issues")
    counts = {key: info[key] for key in keys if key in info}
    stars = f"{_format_stars(counts['stars'])} stars" if "stars" in counts else "stars unavailable"
    issues = (f"{counts['open_issues']} open issues/PRs" if "open_issues" in counts
              else "open issue/PR count unavailable")
    return counts, stars, issues


def refetch_datum(item: schema.SourceItem | None, datum_key: str) -> dict[str, Any]:
    """Re-fetch one repository counter through the shared HTTP wrapper.

    ``datum_key`` is either the literal ``"stars"`` (item-level claim; the
    repo derives from the grounding item) or an ``owner/repo`` slug
    (candidate-enrichment claim; the repo itself is the refetch subject and
    the item is not consulted, so it may be ``None``).
    """
    if _REPO_SLUG.fullmatch(datum_key):
        repo = datum_key
    elif datum_key != "stars":
        raise KeyError(f"Unsupported GitHub datum: {datum_key}")
    else:
        if item is None:
            raise ValueError("Item-level star refetch requires the grounding item")
        repo = item.container or ""
        if not _REPO_SLUG.fullmatch(repo):
            match = re.match(r"https?://github\.com/([^/]+/[^/#?]+)", item.url)
            repo = _normalize_repo_slug(match.group(1)) if match else ""
        if not _REPO_SLUG.fullmatch(repo):
            raise ValueError("GitHub item has no owner/repository reference")
    headers = {"Accept": "application/vnd.github+json"}
    token = _resolve_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = http.request(
        "GET", f"https://api.github.com/repos/{repo}",
        headers=headers, timeout=10, retries=2,
    )
    if not _is_public_repo(data) or _repo_count(data.get("stargazers_count")) is None:
        raise KeyError("Public GitHub star count was not returned")
    fallback_url = item.url if item is not None else f"https://github.com/{repo}"
    return {
        "value": data["stargazers_count"],
        "url": str(data.get("html_url") or fallback_url),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def _search_count(response: Any) -> Optional[int]:
    if isinstance(response, dict) and not response.get("incomplete_results"):
        return _repo_count(response.get("total_count"))
    return None


@dataclass
class _RepoMerges:
    count: int = 0
    latest_at: datetime | None = None
    example: str = ""


def _person_merged_repos(
    url: str, first_page: Any, token: str, page_limit: int,
    *, from_date: str, to_date: str, deadline: Optional[float] = None,
) -> tuple[dict[str, _RepoMerges], bool]:
    """Count distinct public PRs per repo and retain one dated example from the pages read."""
    expected = _search_count(first_page)
    repos: dict[str, _RepoMerges] = defaultdict(_RepoMerges)
    seen = set()
    page = first_page
    for number in range(1, page_limit + 1):
        if number > 1:
            timeout = min(20, deadline - time.monotonic()) if deadline is not None else 20
            if timeout <= 0:
                break
            page = _fetch_json(f"{url}&page={number}", token=token, timeout=timeout)
        if not isinstance(page, dict) or not isinstance(page.get("items"), list):
            return repos, False
        for item in page["items"]:
            link = item.get("html_url") if isinstance(item, dict) else None
            match = _PERSON_PR_URL.fullmatch(link) if isinstance(link, str) else None
            if not match:
                continue
            key = _repo_count(item.get("id")) or link.rstrip("/").casefold()
            if key in seen:
                continue
            seen.add(key)
            group = repos[match[1]]
            group.count += 1
            pr = item.get("pull_request")
            merged_at = dates.parse_date(pr.get("merged_at")) if isinstance(pr, dict) else None
            if (merged_at and from_date <= merged_at.date().isoformat() <= to_date
                    and (group.latest_at is None or merged_at > group.latest_at)):
                group.latest_at = merged_at
                title = item.get("title")
                title = " ".join(title.split())[:120] if isinstance(title, str) else ""
                group.example = f"  Merged {merged_at.date()} · {link}" + (f" · {title}" if title else "")
        page_total = _search_count(page)
        if page_total is None or page_total != expected:
            return repos, False
        if len(seen) >= page_total or len(page["items"]) < _PERSON_PRS_PER_PAGE:
            break
    return repos, len(seen) == expected


def search_github_person(
    username: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: Optional[str] = None,
    *, deadline: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Person-mode GitHub search: author-scoped queries with star enrichment.

    Returns SourceItems for:
    - 1 velocity summary item
    - Per-repo items for top external repos (with stars + release notes)
    - Per-repo items for own repos (with stars + README + top issues + releases)
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+(?:\[bot\])?", username):
        return []
    resolved_token = _resolve_token(token)
    if not resolved_token:
        _log("No GitHub token available for person-mode search")
        return []

    limits = PERSON_DEPTH_LIMITS.get(depth, PERSON_DEPTH_LIMITS["default"])
    _log(f"Person-mode search for @{username} (since {from_date})")

    # Phase 1: PR velocity via search API
    as_of = dates.historical_cutoff(to_date)
    author_query = f"is:public author:{username} type:pr created:{from_date}..{to_date}"
    total_q = urllib.parse.quote(author_query)
    merged_by = f" merged:<={as_of}" if as_of else ""
    merged_q = urllib.parse.quote(f"{author_query}{merged_by} is:merged")

    total_url = f"{SEARCH_URL}?q={total_q}&per_page=1"
    merged_url = f"{SEARCH_URL}?q={merged_q}&sort=reactions&order=desc&per_page={_PERSON_PRS_PER_PAGE}"

    total_data = _fetch_json(total_url, token=resolved_token, timeout=20)
    merged_data = _fetch_json(merged_url, token=resolved_token, timeout=20)

    total_prs = _search_count(total_data)
    merged_count = _search_count(merged_data)
    repo_merges, repo_counts_complete = _person_merged_repos(
        merged_url, merged_data, resolved_token, limits["pr_pages"],
        from_date=from_date, to_date=to_date, deadline=deadline,
    )
    sample_size = sum(group.count for group in repo_merges.values())
    if merged_count is not None and merged_count < sample_size:
        merged_count = None
    if total_prs is not None and total_prs < (merged_count or sample_size):
        total_prs = None

    _log(f"Found {total_prs} total PRs, {merged_count} merged")

    if not (total_prs or merged_count or sample_size):
        # An empty PR search can mean no PRs in the window or an account that
        # GitHub's issue index cannot search. Public PushEvents provide an
        # actor-attributed fallback for either case.
        search_unavailable = total_data is None or merged_data is None
        recent = _person_recent_pushes(
            username, from_date, to_date, limits, resolved_token,
        )
        if recent:
            reason = "account not searchable" if search_unavailable else "no PRs in window"
            _log(f"PR search empty ({reason}); public events returned {len(recent)} items")
            return recent
        _log("No PRs found, falling back to keyword search")
        return []

    open_q = urllib.parse.quote(f"{author_query} is:open")
    open_data = _fetch_json(f"{SEARCH_URL}?q={open_q}&per_page=1", token=resolved_token, timeout=20)
    open_count = _search_count(open_data)

    # Sort repos by PR count (most active first)
    sorted_repos = sorted(repo_merges.items(), key=lambda x: x[1].count, reverse=True)

    # Repository search supports sorting by stars before the per-page limit.
    repo_query = f"is:public user:{username}"
    if as_of:
        repo_query += f" created:<={as_of}"
    params = urllib.parse.urlencode({
        "q": repo_query, "sort": "stars", "order": "desc", "per_page": limits["own_repos"],
    })
    found = _fetch_json(f"https://api.github.com/search/repositories?{params}", token=resolved_token, timeout=15)
    own_repos_data = found.get("items") if isinstance(found, dict) else []
    own_repos_info: List[Dict[str, Any]] = []
    if own_repos_data and isinstance(own_repos_data, list):
        observed_at = datetime.now(timezone.utc).isoformat()
        for r in own_repos_data:
            created = _parse_date(r.get("created_at"))
            if as_of and created and created > as_of:
                continue
            full_name = r.get("full_name", "")
            if _REPO_SLUG.fullmatch(full_name or "") and not r.get("fork"):
                own_repos_info.append({
                    "full_name": full_name,
                    **_repo_metadata(r, observed_at),
                })

    # Separate external repos from own repos
    external_repos = [
        (repo, group) for repo, group in sorted_repos
        if repo.split("/", 1)[0].casefold() != username.casefold()
    ]
    external_repos = external_repos[:limits["external_repos"]]

    # Phase 4: Parallel enrichment (star counts, releases, READMEs, top issues)
    items: List[Dict[str, Any]] = []
    idx = 0

    # Build velocity summary
    submitted_line = f"{total_prs} total PRs submitted" if total_prs is not None else ""
    if total_prs is not None and open_count is not None and open_count <= total_prs:
        submitted_line += f", {open_count} still open"
        if as_of:
            submitted_line += " at retrieval"
    num_repos = len(repo_merges)
    repo_label = f"{num_repos} {'repo' if num_repos == 1 else 'repos'}"
    merged_line = f"{merged_count} PRs merged" if merged_count is not None else ""
    if repo_counts_complete:
        merged_line += f" across {repo_label}"
    if total_prs and merged_count is not None:
        merged_line += f" ({round(100 * merged_count / total_prs)}% merge rate)"
    if sample_size and not repo_counts_complete:
        if merged_line:
            merged_line += f", {sample_size} sampled across {repo_label}"
        else:
            merged_line = f"Sampled {sample_size} merged PRs across {repo_label}"
    headline = merged_line or submitted_line
    velocity_text = (
        f"GitHub Person Profile: @{username}\n\n"
        f"CONTRIBUTION VELOCITY (last {dates.days_ago(from_date, to_date)} days)\n"
        + "".join(f"- {line}\n" for line in (merged_line, submitted_line) if line)
    )

    idx += 1
    items.append({
        "id": f"GH{idx}",
        "title": f"@{username}: {headline}",
        "url": f"https://github.com/{username}",
        "date": to_date,
        "author": username,
        "source": "github",
        "score": merged_count if merged_count is not None else sample_size or None,
        "container": f"@{username}",
        "snippet": velocity_text,
        "relevance": 0.95,
        "why_relevant": f"GitHub profile: @{username} - {headline}",
        "engagement": {key: value for key, value in (("merged_prs", merged_count), ("total_prs", total_prs))
                       if value is not None},
        "metadata": {
            "labels": ["person-profile", "velocity"],
            "state": "open",
            "comment_count": 0,
            "reactions": merged_count,
            "is_pr": False,
        },
    })

    # Phase 5: Enrich external repos (parallel: star counts + releases)
    _log(f"Enriching {len(external_repos)} external repos + {len(own_repos_info)} own repos")

    with ThreadPoolExecutor(max_workers=8) as executor:
        # External repo enrichment: stars + releases
        ext_futures = {}
        for repo, group in external_repos:
            ext_futures[executor.submit(_enrich_external_repo, repo, resolved_token, as_of)] = (repo, group)

        # Own repo enrichment: README + releases + top issues
        own_futures = {}
        for own_repo in own_repos_info:
            own_futures[executor.submit(_enrich_own_repo, own_repo["full_name"], resolved_token, as_of)] = own_repo

        # Collect external repo results
        for future in as_completed(ext_futures):
            repo, group = ext_futures[future]
            pr_count = group.count
            try:
                enrichment = future.result(timeout=20)
            except Exception as exc:
                _log(f"External repo enrichment failed for {repo}: {exc}")
                enrichment = {}

            repo_info = enrichment.get("info") or {}
            releases = enrichment.get("releases", [])

            counts, stars_label, _ = _repo_card_counts(repo_info, stars_only=True)
            stars = counts.get("stars")
            observed_at = repo_info.get("repo_counts_observed_at") if counts else None
            desc = repo_info.get("description")

            if repo_counts_complete:
                pr_label = "PR" if pr_count == 1 else "PRs"
                contribution = f"{pr_count} {pr_label} merged"
                summary = f"Contributed {pr_count} merged {pr_label} to {repo} ({stars_label})"
                metric = "contributed_prs"
            else:
                contribution = f"{pr_count} of {sample_size} sampled merged PRs"
                summary = f"{contribution} were in {repo} ({stars_label})"
                metric = "sampled_contributed_prs"
            snippet_parts = [summary]
            if desc:
                snippet_parts.append(f"  {desc}")
            _add_repo_details(snippet_parts, releases, as_of=as_of, counts_observed_at=observed_at)
            if group.example:
                snippet_parts.insert(1, group.example)

            idx += 1
            items.append({
                "id": f"GH{idx}",
                "title": f"{repo} ({stars_label}) - {contribution}",
                "url": f"https://github.com/{repo}",
                "date": (group.latest_at.date().isoformat() if group.latest_at
                         else _snapshot_date(releases, from_date, to_date)),
                "author": username,
                "source": "github",
                "score": stars,
                "container": repo,
                "snippet": "\n".join(snippet_parts),
                "relevance": min(0.9, 0.6 + math.log1p(stars or 0) / 30 + min(0.15, pr_count / 20)),
                "why_relevant": f"GitHub contribution to {repo}: {contribution}",
                "engagement": {**counts, metric: pr_count},
                "metadata": {
                    "labels": ["person-profile", "external-repo"],
                    "repo_counts_observed_at": observed_at,
                    "state": "open",
                    "comment_count": 0,
                    "reactions": stars,
                    "is_pr": False,
                    "date_is_snapshot": group.latest_at is None and not _has_in_window_release(
                        releases, from_date, to_date,
                    ),
                },
            })

        # Collect own repo results
        for future in as_completed(own_futures):
            own_repo = own_futures[future]
            try:
                enrichment = future.result(timeout=25)
            except Exception as exc:
                _log(f"Own repo enrichment failed for {own_repo['full_name']}: {exc}")
                enrichment = {}

            repo_name = own_repo["full_name"]
            counts, stars_label, issues_label = _repo_card_counts(own_repo)
            stars = counts.get("stars")
            observed_at = own_repo.get("repo_counts_observed_at")
            desc = own_repo["description"]

            readme = enrichment.get("readme")
            releases = enrichment.get("releases", [])
            top_issues = enrichment.get("top_issues", {})

            snippet_parts = [f"Own project: {repo_name} ({stars_label}, {issues_label})"]
            if desc:
                snippet_parts.append(f"  {desc}")
            _add_repo_details(snippet_parts, releases, readme, as_of=as_of, counts_observed_at=observed_at)
            feat = top_issues.get("top_feature_request")
            if feat:
                snippet_parts.append(f"  Top feature request: \"{feat['title']}\" ({feat['reactions']} reactions, {feat['comments']} comments)")
            complaint = top_issues.get("top_complaint")
            if complaint:
                snippet_parts.append(f"  Top complaint: \"{complaint['title']}\" ({complaint['comments']} comments)")

            idx += 1
            items.append({
                "id": f"GH{idx}",
                "title": f"{repo_name} ({stars_label}) - own project, {issues_label}",
                "url": f"https://github.com/{repo_name}",
                "date": _snapshot_date(releases, from_date, to_date),
                "author": username,
                "source": "github",
                "score": stars,
                "container": repo_name,
                "snippet": "\n".join(snippet_parts),
                "relevance": min(0.95, 0.7 + math.log1p(stars or 0) / 25),
                "why_relevant": f"GitHub own project: {repo_name} ({stars_label})",
                "engagement": counts,
                "metadata": {
                    "labels": ["person-profile", "own-repo"],
                    "repo_counts_observed_at": observed_at,
                    "state": "open",
                    "comment_count": 0,
                    "reactions": stars,
                    "is_pr": False,
                    "date_is_snapshot": not _has_in_window_release(releases, from_date, to_date),
                },
            })

    # Popular projects often reach the same relevance cap. Worker completion
    # order must not decide which project leads or displace the profile summary.
    items.sort(key=lambda item: (
        -item["relevance"],
        "velocity" not in item["metadata"]["labels"],
        -item["engagement"].get("stars", 0),
        item["container"].casefold(),
    ))
    _log(f"Person-mode returned {len(items)} items")
    return items


def _person_recent_pushes(
    username: str,
    from_date: str,
    to_date: str,
    limits: Dict[str, int],
    token: str,
) -> List[Dict[str, Any]]:
    """Return repos the selected actor publicly pushed inside the window."""
    latest_by_repo: Dict[str, Dict[str, str]] = {}
    encoded_username = urllib.parse.quote(username, safe="")

    page = 1
    while True:
        url = (
            f"https://api.github.com/users/{encoded_username}/events/public"
            f"?per_page={PERSON_EVENTS_PER_PAGE}&page={page}"
        )
        data = _fetch_json(url, token=token, timeout=15)
        if not data or not isinstance(data, list):
            break

        reached_before_window = False
        for event in data:
            created_at = event.get("created_at")
            pushed = _parse_date(created_at)
            if not pushed:
                continue
            if pushed < from_date:
                reached_before_window = True
                break
            if pushed > to_date or event.get("type") != "PushEvent":
                continue

            actor = event.get("actor")
            actor_login = actor.get("login", "") if isinstance(actor, dict) else ""
            if actor_login.casefold() != username.casefold():
                continue

            repo = event.get("repo")
            full_name = repo.get("name", "") if isinstance(repo, dict) else ""
            if not _REPO_SLUG.fullmatch(full_name or ""):
                continue

            previous = latest_by_repo.get(full_name)
            if previous is None or created_at > previous["created_at"]:
                latest_by_repo[full_name] = {
                    "full_name": full_name,
                    "pushed": pushed,
                    "created_at": created_at,
                    "actor": actor_login,
                    "event_id": str(event.get("id") or ""),
                }

        if reached_before_window or len(data) < PERSON_EVENTS_PER_PAGE:
            break
        page += 1

    if not latest_by_repo:
        return []

    recent = sorted(
        latest_by_repo.values(),
        key=lambda r: r["created_at"],
        reverse=True,
    )
    _log(
        f"Public events: {len(recent)} actor-attributed repos pushed in window, "
        "loading repository metadata for ranking"
    )

    repo_info: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=8) as executor:
        info_futures = {
            executor.submit(_fetch_repo_info, r["full_name"], token): r["full_name"]
            for r in recent
        }
        for future in as_completed(info_futures):
            name = info_futures[future]
            try:
                repo_info[name] = future.result(timeout=20) or {}
            except Exception as exc:
                _log(f"Push-event repo metadata failed for {name}: {exc}")
                repo_info[name] = {}

    recent.sort(
        key=lambda r: (
            repo_info.get(r["full_name"], {}).get("stars", 0),
            r["created_at"],
        ),
        reverse=True,
    )
    selected = recent[:limits["own_repos"]]

    enrichments: Dict[str, Dict[str, Any]] = {}
    as_of = dates.historical_cutoff(to_date)
    _log(f"Public events: enriching {len(selected)} top-ranked repositories")
    with ThreadPoolExecutor(max_workers=8) as executor:
        enrichment_futures = {
            executor.submit(_enrich_own_repo, r["full_name"], token, as_of): r["full_name"]
            for r in selected
        }
        for future in as_completed(enrichment_futures):
            name = enrichment_futures[future]
            try:
                enrichments[name] = future.result(timeout=25)
            except Exception as exc:
                _log(f"Push-event enrichment failed for {name}: {exc}")
                enrichments[name] = {}

    items: List[Dict[str, Any]] = []
    for idx, repo in enumerate(selected, start=1):
        name = repo["full_name"]
        info = repo_info.get(name, {})
        counts, stars_label, issues_label = _repo_card_counts(info)
        stars = counts.get("stars")
        observed_at = info.get("repo_counts_observed_at")
        enrichment = enrichments.get(name, {})
        readme = enrichment.get("readme")
        releases = enrichment.get("releases", [])

        snippet_parts = [
            f"@{repo['actor']} pushed {name} on {repo['pushed']} "
            f"({stars_label}, {issues_label})"
        ]
        if info.get("description"):
            snippet_parts.append(f"  {info['description']}")
        _add_repo_details(snippet_parts, releases, readme, as_of=as_of,
                          counts_observed_at=observed_at, release_label="Release")

        items.append({
            "id": f"GH{idx}",
            "title": f"@{repo['actor']} pushed {name} on {repo['pushed']}",
            "url": f"https://github.com/{name}",
            "date": repo["pushed"],
            "author": repo["actor"],
            "source": "github",
            "score": stars,
            "container": name,
            "snippet": "\n".join(snippet_parts),
            "relevance": min(0.9, 0.6 + math.log1p(stars or 0) / 30),
            "why_relevant": (
                f"GitHub activity: @{repo['actor']} pushed {name} on {repo['pushed']} "
                f"({stars_label})"
            ),
            "engagement": counts,
            "metadata": {
                "labels": ["person-profile", "recent-push"],
                "repo_counts_observed_at": observed_at,
                "state": "open",
                "comment_count": 0,
                "reactions": stars,
                "is_pr": False,
                "event_type": "PushEvent",
                "event_id": repo["event_id"],
            },
        })

    return items


def _enrich_external_repo(repo: str, token: str, as_of: Optional[str] = None) -> Dict[str, Any]:
    """Fetch star count + releases for an external repo."""
    info = _fetch_repo_info(repo, token)
    releases = _fetch_latest_releases(repo, as_of=as_of)
    return {"info": info, "releases": releases}


def _enrich_own_repo(
    repo: str, token: str, as_of: Optional[str] = None, *, failure_out: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Fetch README + releases + top issues for an own repo."""
    readme = _fetch_readme_snippet(repo, max_chars=500)
    releases = _fetch_latest_releases(repo, as_of=as_of, failure_out=failure_out)
    top_issues = _fetch_top_issues(repo, token, as_of, failure_out=failure_out)
    return {"readme": readme, "releases": releases, "top_issues": top_issues}


# ---------------------------------------------------------------------------
# Project-mode search: fetch comprehensive data for specific repos
# ---------------------------------------------------------------------------

def _snapshot_date(releases: List[Dict[str, Any]], from_date: str, to_date: str) -> str:
    """Date for a live repo snapshot item (stars, issues, PRs read now).

    The newest release's date when it falls in the window, else ``to_date``.
    An older release date would make the report's date filter drop a repo the
    user pinned: Ghostty's newest release object is its 2022 "tip" nightly.
    """
    if _has_in_window_release(releases, from_date, to_date):
        return releases[0]["date"]
    return to_date


def _has_in_window_release(releases: List[Dict[str, Any]], from_date: str, to_date: str) -> bool:
    """True when the newest release date is a real in-window event.

    False means ``_snapshot_date`` fell back to ``to_date``: that date keeps the
    item through the date filter but says nothing about recency, so the item is
    marked ``date_is_snapshot`` and ranks on neutral freshness.
    """
    release_date = releases[0].get("date") if releases else None
    return bool(release_date and from_date <= release_date <= to_date)


def search_github_project(
    repos: List[str],
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: Optional[str] = None,
    *,
    failure_out: Optional[List[tuple[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """Project-mode GitHub search: fetch stars, README, releases, top issues for repos.

    Args:
        repos: List of 'owner/repo' strings.
        from_date: Start date (YYYY-MM-DD).
        to_date: End date (YYYY-MM-DD).
        depth: 'quick', 'default', or 'deep'.
        token: Optional GitHub token.
        failure_out: Optional list of (repository, raw lookup error) pairs for source coverage.

    Returns:
        List of SourceItems, one per repo.
    """
    repos = [repo for repo in repos if _REPO_SLUG.fullmatch(repo)]
    if not repos:
        return []
    resolved_token = _resolve_token(token)
    if not resolved_token:
        _log("No GitHub token available for project-mode search")
        return []

    _log(f"Project-mode search for {len(repos)} repos: {', '.join(repos)}")

    items: List[Dict[str, Any]] = []

    as_of = dates.historical_cutoff(to_date)
    with ThreadPoolExecutor(max_workers=min(8, len(repos))) as executor:
        futures = {
            executor.submit(_enrich_project_repo, repo, resolved_token, as_of): repo
            for repo in repos
        }

        for idx, future in enumerate(as_completed(futures)):
            repo = futures[future]
            try:
                enrichment = future.result(timeout=25)
            except Exception as exc:
                _log(f"Project enrichment failed for {repo}: {exc}")
                if failure_out is not None:
                    failure_out.append((repo, str(exc)))
                continue

            if failure_out is not None:
                failure_out.extend((repo, reason) for reason in enrichment.get("failures", []))
            info = enrichment.get("info")
            if not info:
                _log(f"No repo info for {repo}, skipping")
                continue

            readme = enrichment.get("readme")
            releases = enrichment.get("releases", [])
            top_issues = enrichment.get("top_issues", {})

            counts, stars_label, issues_label = _repo_card_counts(info)
            stars = counts.get("stars")
            observed_at = info.get("repo_counts_observed_at")
            desc = info["description"]
            lang = info["language"]

            summary = ", ".join(part for part in (stars_label, issues_label, lang) if part)
            star_evidence = f"{stars_label}, live" if stars is not None else stars_label
            snippet_parts = [f"Project: {repo} ({summary})"]
            if desc:
                snippet_parts.append(f"  {desc}")
            _add_repo_details(snippet_parts, releases, readme, as_of=as_of,
                              counts_observed_at=observed_at, readme_limit=400)
            feat = top_issues.get("top_feature_request")
            if feat:
                snippet_parts.append(f"  Top feature request: \"{feat['title']}\" ({feat['reactions']} reactions, {feat['comments']} comments)")
            complaint = top_issues.get("top_complaint")
            if complaint:
                snippet_parts.append(f"  Top complaint: \"{complaint['title']}\" ({complaint['comments']} comments)")

            items.append({
                "id": f"GH{idx + 1}",
                "title": f"{repo} ({stars_label}) - {issues_label}",
                "url": f"https://github.com/{repo}",
                "date": _snapshot_date(releases, from_date, to_date),
                "author": repo.split("/")[0],
                "source": "github",
                "score": stars,
                "container": repo,
                "snippet": "\n".join(snippet_parts),
                "relevance": min(0.95, 0.7 + math.log1p(stars or 0) / 25),
                "why_relevant": f"GitHub project: {repo} ({star_evidence})",
                "engagement": counts,
                "metadata": {
                    "labels": ["project-mode"],
                    "repo_counts_observed_at": observed_at,
                    "repo_description": desc or "",
                    "state": "open",
                    "comment_count": 0,
                    "reactions": stars,
                    "is_pr": False,
                    "date_is_snapshot": not _has_in_window_release(releases, from_date, to_date),
                    **({"github_stars": {repo: stars}} if stars is not None else {}),
                },
            })

    items.sort(key=lambda x: x.get("relevance", 0), reverse=True)
    _log(f"Project-mode returned {len(items)} items")
    return items


def _enrich_project_repo(repo: str, token: str, as_of: Optional[str] = None) -> Dict[str, Any]:
    """Fetch all project data for a repo: info + README + releases + top issues."""
    failures: List[str] = []
    info = _fetch_repo_info(repo, token, failure_out=failures)
    if not info or (as_of and info.get("created_on") and info["created_on"] > as_of):
        return {"failures": failures}
    details = _enrich_own_repo(repo, token, as_of, failure_out=failures)
    return {"info": info, **details, "failures": failures}


# ---------------------------------------------------------------------------
# Post-rerank star enrichment: annotate candidates with live star counts
# ---------------------------------------------------------------------------

_REPO_URL_PATTERN = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
_SKIP_PATHS = {"topics", "search", "orgs", "settings", "features", "about", "pricing", "enterprise", "explore", "marketplace", "sponsors"}


def _normalize_repo_slug(match: str) -> str:
    """Strip trailing sentence punctuation and a literal case-insensitive .git suffix."""
    slug = (match or "").rstrip(".")
    if slug.lower().endswith(".git"):
        slug = slug[:-4]
    return slug.rstrip(".")


def extract_repo_refs(candidates: List[Any]) -> List[str]:
    """Extract unique owner/repo strings from candidate URLs, titles, and snippets."""
    seen: set = set()
    repos: List[str] = []
    for c in candidates:
        texts = [
            getattr(c, "url", "") or "",
            getattr(c, "title", "") or "",
        ]
        # Also check evidence snippets if available
        evidence = getattr(c, "evidence", None)
        if evidence:
            texts.append(str(evidence))
        for text in texts:
            for match in _REPO_URL_PATTERN.findall(text):
                slug = _normalize_repo_slug(match)
                if not _REPO_SLUG.fullmatch(slug):
                    continue
                repo = slug.lower()
                owner = repo.split("/")[0]
                if owner in _SKIP_PATHS:
                    continue
                if repo not in seen:
                    seen.add(repo)
                    repos.append(slug)  # preserve original case
    return repos


def enrich_candidates_with_stars(
    candidates: List[Any],
    token: Optional[str] = None,
    already_enriched: Optional[set] = None,
    max_repos: int = 10,
    collect_map: Optional[Dict[str, int]] = None,
    *,
    collect_snapshots: Optional[Dict[str, dict[str, Any]]] = None,
) -> int:
    """Annotate candidates with live GitHub star counts.

    Returns the number of repos enriched.
    """
    resolved_token = _resolve_token(token)
    if not resolved_token:
        return 0

    refs = extract_repo_refs(candidates)
    if not refs:
        return 0

    skip = already_enriched or set()
    to_fetch = [r for r in refs if r.lower() not in {s.lower() for s in skip}][:max_repos]
    if not to_fetch:
        return 0

    _log(f"Star enrichment: fetching {len(to_fetch)} repos")

    # Parallel fetch star counts
    snapshots: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(to_fetch))) as executor:
        futures = {executor.submit(_fetch_repo_info, repo, resolved_token): repo for repo in to_fetch}
        for future in as_completed(futures):
            repo = futures[future]
            try:
                info = future.result(timeout=10)
                if info and "stars" in info:
                    snapshots[repo.lower()] = {
                        "stars": info["stars"], "observed_at": info.get("repo_counts_observed_at"),
                    }
            except Exception:
                pass

    if collect_map is not None:
        collect_map.update({repo: snapshot["stars"] for repo, snapshot in snapshots.items()})
    if collect_snapshots is not None:
        collect_snapshots.update(snapshots)
    return apply_star_map(candidates, snapshots)


def apply_star_map(candidates: List[Any], star_map: Dict[str, Any]) -> int:
    """Annotate candidates with recorded star counts and their observation times.

    Older offline recordings contain just the count for each repository.
    """
    if not star_map:
        return 0
    # Annotate candidates
    enriched_count = 0
    for c in candidates:
        texts = [getattr(c, "url", "") or "", getattr(c, "title", "") or ""]
        evidence = getattr(c, "evidence", None)
        if evidence:
            texts.append(str(evidence))
        combined = " ".join(texts)
        for match in _REPO_URL_PATTERN.findall(combined):
            slug = _normalize_repo_slug(match)
            if not _REPO_SLUG.fullmatch(slug):
                continue
            repo_lower = slug.lower()
            snapshot = star_map.get(repo_lower)
            stars = schema.github_repo_count(snapshot.get("stars") if isinstance(snapshot, dict) else snapshot)
            if stars is None or getattr(c, "metadata", None) is None:
                continue
            c.metadata.setdefault("github_stars", {})[slug] = stars
            observed_at = snapshot.get("observed_at") if isinstance(snapshot, dict) else None
            receipts = c.metadata.get("github_stars_observed_at")
            if isinstance(observed_at, str) and observed_at:
                if not isinstance(receipts, dict):
                    receipts = c.metadata["github_stars_observed_at"] = {}
                receipts[slug] = observed_at
            elif isinstance(receipts, dict):
                receipts.pop(slug, None)
            if hasattr(c, "evidence") and c.evidence and "(live:" not in c.evidence:
                c.evidence = c.evidence + f" (live: {_format_stars(stars)} stars)"
            enriched_count += 1
            break  # one annotation per candidate

    _log(f"Star enrichment: annotated {enriched_count} candidates")
    return enriched_count
