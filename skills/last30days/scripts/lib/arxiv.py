"""arXiv research-paper source for last30days.

Shells out to ``arxiv-pp-cli`` (open Atom API, no auth) to surface recent
research papers relevant to a topic. arXiv carries no engagement signal, so
ranking leans on relevance (the CLI's own relevance sort plus token overlap)
and recency.

Activation gate: this source is only available when ``arxiv-pp-cli`` is on
PATH. ``pipeline.available_sources`` checks ``shutil.which`` before including
``arxiv``. The functions below also detect the missing-binary case defensively.

Default-on safety (two gates, both required):
  1. Query construction. arXiv is queried with a *quoted* phrase and
     ``--sort-by relevance``. Sorting by submitted-date instead returns the
     newest cs.* papers regardless of topic -- topic-blind noise.
  2. Recency cutoff. Entries older than ``RECENCY_DAYS`` are dropped. Research
     does not trend on a 30-day clock, so this window is wider than the social
     sources' 30 days; it keeps arXiv current while dropping stale keyword
     matches (e.g. a 2017 sports-statistics paper that an off-topic query like
     "Golden State Warriors" would otherwise surface).
"""

from __future__ import annotations

import json
import shutil
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional

from . import log, subproc
from .relevance import token_overlap_relevance


CLI_BIN = "arxiv-pp-cli"

# Per-depth result counts.
DEPTH_CONFIG = {
    "quick": 5,
    "default": 10,
    "deep": 20,
}

# Recency window for arXiv specifically. Papers do not trend daily; a year keeps
# the source current (the off-topic 2017 paper still drops) without discarding
# the genuinely-relevant work from the last few months.
RECENCY_DAYS = 365

SEARCH_TIMEOUT = 30


def _log(msg: str) -> None:
    log.source_log("arXiv", msg, tty_only=False)


def _is_available() -> bool:
    """True when the arxiv-pp-cli binary is on PATH."""
    return shutil.which(CLI_BIN) is not None


def _today() -> datetime:
    return datetime.now(timezone.utc)


def _build_search_query(topic: str, *, quoted: bool = True) -> str:
    """Build the arXiv search-query string for ``topic``.

    Quoted (default): phrase-scoped exact match across all fields. Precise
    for topics that genuinely appear as a phrase in a title/abstract, but a
    natural-language multi-word topic ("AI video generation advances") almost
    never appears verbatim, so it returns zero results (#908). Unquoted uses
    an AND-conjoined clause for every individual term as a fallback retry.

    Inner double-quotes are stripped (arXiv has no phrase-escaping) either way.
    """
    phrase = _clean_phrase(topic)
    if quoted:
        return f'all:"{phrase}"'
    return " AND ".join(f'all:"{term}"' for term in phrase.split())


def _clean_phrase(topic: str) -> str:
    """Strip quotes and collapse whitespace into a phrase for the query."""
    return " ".join(topic.replace('"', " ").split())


def _end_of_day(day: date) -> datetime:
    return datetime.combine(day, time.max, tzinfo=timezone.utc)


def _submitted_date_clause(to_date: str) -> str:
    end_date = date.fromisoformat(to_date)
    end = _end_of_day(end_date)
    anchor = min(_today(), end)
    # The parser floors age to whole days, so an age just under 366 days still
    # qualifies. Round down to the start of the first eligible minute.
    lookback = timedelta(days=RECENCY_DAYS + 1) - datetime.resolution
    earliest = datetime.min.replace(tzinfo=timezone.utc)
    start = anchor - min(lookback, anchor - earliest)
    # arXiv interprets an upper minute as HH:MM:00. Query through midnight
    # so the full final minute reaches the parser, which checks the end date.
    query_end = end + datetime.resolution if end_date < date.max else end
    return (
        f"submittedDate:[{start.year:04d}{start:%m%d%H%M} "
        f"TO {query_end.year:04d}{query_end:%m%d%H%M}]"
    )


def _build_search_args(
    topic: str, limit: int, date_clause: str, *, quoted: bool = True,
) -> List[str]:
    return [
        CLI_BIN,
        "query",
        "--search-query",
        f"{_build_search_query(topic, quoted=quoted)} AND {date_clause}",
        "--sort-by",
        "relevance",
        "--max-results",
        str(limit),
        "--agent",
    ]


def _run_cli(cmd: List[str], timeout: int) -> Dict[str, Any]:
    """Invoke arxiv-pp-cli and parse the JSON envelope.

    arXiv returns ``{"meta": ..., "results": {"entries": [...]}}``. This
    normalizes to ``{"results": [...entries...]}`` so the parse step sees a
    flat list, matching the other sources' shape. Never raises.
    """
    if not _is_available():
        return {"results": [], "error": f"{CLI_BIN} not on PATH"}
    try:
        result = subproc.run_with_timeout(cmd, timeout=timeout)
    except subproc.SubprocTimeout as exc:
        _log(f"Timeout: {exc}")
        return {"results": [], "error": str(exc)}
    except FileNotFoundError as exc:
        _log(f"Binary missing: {exc}")
        return {"results": [], "error": str(exc)}
    except OSError as exc:
        _log(f"Spawn failed: {exc}")
        return {"results": [], "error": str(exc)}

    if result.returncode != 0:
        snippet = (result.stderr or "").strip().splitlines()[:1]
        first = snippet[0] if snippet else f"exit {result.returncode}"
        _log(f"CLI exit {result.returncode}: {first}")
        return {"results": [], "error": first}

    stdout = result.stdout or ""
    if not stdout.strip():
        _log("CLI returned empty stdout")
        return {"results": [], "error": "empty stdout"}
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        _log(f"JSON decode failed: {exc}")
        return {"results": [], "error": f"json decode: {exc}"}

    if not _is_entry_envelope(data):
        _log("CLI returned an unrecognized JSON response")
        return {"results": [], "error": "unrecognized JSON response"}

    return {"results": _extract_entries(data)}


def _extract_entries(data: Any) -> List[Dict[str, Any]]:
    """Pull the entries list out of arXiv's nested envelope.

    Tolerates ``{"results": {"entries": [...]}}`` (current shape),
    ``{"entries": [...]}``, and a bare list.
    """
    if isinstance(data, list):
        return [e for e in data if isinstance(e, dict)]
    if isinstance(data, dict):
        results = data.get("results")
        if isinstance(results, dict):
            entries = results.get("entries")
            if isinstance(entries, list):
                return [e for e in entries if isinstance(e, dict)]
        if isinstance(results, list):
            return [e for e in results if isinstance(e, dict)]
        entries = data.get("entries")
        if isinstance(entries, list):
            return [e for e in entries if isinstance(e, dict)]
    return []


def _is_entry_envelope(data: Any) -> bool:
    """Return whether ``data`` has one of the supported entry-list shapes."""
    if isinstance(data, list):
        return True
    if not isinstance(data, dict):
        return False
    results = data.get("results")
    return (
        isinstance(results, list)
        or (isinstance(results, dict) and isinstance(results.get("entries"), list))
        or isinstance(data.get("entries"), list)
    )


def search_arxiv(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
) -> Dict[str, Any]:
    """Search arXiv by relevance within its recency window ending at to_date.

    Returns a dict with a flat ``results`` list of entry dicts. On failure,
    ``results`` is empty and an ``error`` key carries a one-line description.
    """
    if not topic or not topic.strip():
        return {"results": []}
    # A topic of only quote characters cleans to an empty phrase (all:""),
    # which is a topic-blind query; bail rather than search for nothing.
    if not _clean_phrase(topic):
        return {"results": []}
    limit = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    date_clause = _submitted_date_clause(to_date)
    cmd = _build_search_args(topic, limit, date_clause)
    _log(f"query '{topic}' (relevance, max={limit})")
    response = _run_cli(cmd, timeout=SEARCH_TIMEOUT)
    _log(f"found {len(response.get('results') or [])} entries")
    # Retry a clean zero-result phrase match with individually quoted AND terms.
    # CLI failures, malformed responses, and missing binaries skip the retry.
    if not response.get("error") and not response.get("results"):
        retry_cmd = _build_search_args(topic, limit, date_clause, quoted=False)
        _log(f"quoted phrase matched nothing; retrying unquoted for '{topic}'")
        response = _run_cli(retry_cmd, timeout=SEARCH_TIMEOUT)
        _log(f"unquoted retry found {len(response.get('results') or [])} entries")
    return response


def _parse_timestamp(timestamp: Optional[str]) -> Optional[datetime]:
    """Parse an arXiv entry timestamp (ISO 8601, e.g.
    '2026-06-25T17:59:48Z') into an aware datetime. Returns None on failure."""
    if not timestamp or not isinstance(timestamp, str):
        return None
    text = timestamp.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _alternate_url(entry: Dict[str, Any]) -> str:
    """Return the human-facing abstract URL (rel=alternate), not the PDF."""
    links = entry.get("links")
    if isinstance(links, list):
        for link in links:
            if isinstance(link, dict) and link.get("rel") == "alternate":
                href = str(link.get("href") or "").strip()
                if href:
                    return href
    # Fall back to the abstract URL derived from the entry id.
    entry_id = str(entry.get("id") or "").strip()
    if entry_id.startswith("http"):
        return entry_id
    return ""


def _author_names(entry: Dict[str, Any]) -> List[str]:
    authors = entry.get("authors")
    out: List[str] = []
    if isinstance(authors, list):
        for a in authors:
            if isinstance(a, dict):
                name = str(a.get("name") or "").strip()
                if name:
                    out.append(name)
    return out


def parse_arxiv_response(
    response: Dict[str, Any],
    query: str = "",
    today: Optional[datetime] = None,
    to_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Parse an arXiv envelope into normalized item dicts.

    Applies the recency cutoff (drops entries older than ``RECENCY_DAYS`` and
    entries with an unparseable date) and computes a token-overlap relevance
    hint. Returns dicts ready for ``normalize._normalize_arxiv``.

    ``to_date`` (the report window's inclusive end, e.g. from ``--as-of``)
    anchors the cutoff at that day and drops papers published or revised after it.
    """
    raw = response.get("results") if isinstance(response, dict) else None
    if not isinstance(raw, list):
        return []

    now = today or _today()
    end_date = date.fromisoformat(to_date) if to_date else None
    cutoff = _end_of_day(end_date) if end_date is not None else None
    if cutoff is not None:
        now = min(now, cutoff)
    items: List[Dict[str, Any]] = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        title = " ".join(str(entry.get("title") or "").split()).strip()
        if not title:
            continue
        published = _parse_timestamp(entry.get("published") or entry.get("updated"))
        if published is None:
            # No usable date -> cannot honor the recency contract; drop.
            continue
        if end_date is not None and published.date() > end_date:
            continue
        if cutoff is not None:
            updated = _parse_timestamp(entry.get("updated"))
            if updated is not None and updated > cutoff:
                continue
        age_days = (now - published).days
        # Allow a one-day grace on the future side: a paper announced later in
        # the same UTC day yields age_days == -1 (timedelta.days floors toward
        # negative); dropping it as "future" would discard the freshest work.
        if age_days > RECENCY_DAYS or age_days < -1:
            continue

        summary = " ".join(str(entry.get("summary") or "").split()).strip()
        authors = _author_names(entry)
        url = _alternate_url(entry)

        rank_decay = max(0.3, 1.0 - (i * 0.03))
        if query:
            content_score = token_overlap_relevance(query, f"{title} {summary}".strip())
        else:
            content_score = 0.5
        relevance = min(1.0, 0.6 * rank_decay + 0.4 * content_score)

        primary_author = authors[0] if authors else ""
        author_label = primary_author
        if len(authors) > 1:
            author_label = f"{primary_author} et al."

        items.append(
            {
                "id": str(entry.get("id") or url or f"AX{i + 1}"),
                "title": title,
                "url": url,
                "summary": summary,
                "author": author_label,
                "authors": authors,
                "date": published.date().isoformat(),
                "engagement": {},
                "relevance": round(relevance, 2),
                "why_relevant": (
                    f"arXiv paper ({primary_author}, {published.date().isoformat()})"
                    if primary_author
                    else f"arXiv paper ({published.date().isoformat()})"
                ),
            }
        )

    return items
