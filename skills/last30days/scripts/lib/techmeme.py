"""Techmeme tech-news source for last30days.

Shells out to ``techmeme-pp-cli`` (no auth). The CLI's ``search`` command hits
Techmeme's live archive search endpoint (results back to ~2005) -- it never
reads the locally synced headline cache, so the adapter performs no ``sync``.

Activation gate: only available when ``techmeme-pp-cli`` is on PATH.
``pipeline.available_sources`` checks ``shutil.which`` before including
``techmeme``. The functions below also detect the missing-binary case.

Surface choice: ``search "<topic>" --json`` (NOT ``--agent``). ``--agent``
implies ``--compact``, which on older binaries stripped headline records to
``{}`` (fixed upstream in printing-press-library PR #1383); ``--json`` without
``--compact`` returns the populated record shape on every binary version, so
the adapter is robust regardless of the installed build.

Dates: current binaries emit ``{num, source, headline, link, date}`` where
``date`` is ISO ``YYYY-MM-DD`` (or ``""`` when Techmeme's markup was
unparseable). The adapter windows records to the research range
(``from_date <= date <= to_date``) so archive hits from years past never
masquerade as current news. Records with no usable date -- old binaries emit
no ``date`` key at all -- are kept but flow downstream with no date, so
``normalize._normalize_techmeme`` assigns ``date_confidence: low``. Headlines
are never stamped with today's date. (This deliberately diverges from
``lib/arxiv.py``, which drops entries with unparseable dates -- arXiv's feed
reliably carries dates, so an unparseable one is anomalous; Techmeme's old
binaries emit no ``date`` key at all, so dropping would zero out the source
for every user on an old binary.) Old binaries also print prose
(``No results for "q"``) to stdout on zero hits; that parses as an empty
result set, not a decode failure. Publication-name header rows (very short
``headline`` values) are dropped; ranking is topic relevance plus rank decay.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from typing import Any, Dict, List

from . import health, log, subproc
from .relevance import token_overlap_relevance


CLI_BIN = "techmeme-pp-cli"

DEPTH_CONFIG = {
    "quick": 8,
    "default": 16,
    "deep": 30,
}

# A real story headline is a sentence; bare publication-name rows ("TechCrunch",
# "New York Times") are section headers in the feed, not stories. Require at
# least this many words to keep a record.
MIN_HEADLINE_WORDS = 4

SEARCH_TIMEOUT = 30
# Techmeme's archive search returns 10 newest-first hits per page. Helpers
# from the printing-press-library release with `search --pages` read enough
# pages to fill the depth cap; each extra page gets this many more seconds.
SEARCH_PAGE_SIZE = 10
SEARCH_PAGE_TIMEOUT = 10

# Old binaries print this prose to stdout (exit 0) on zero hits, even in JSON
# mode. It is a zero-result response, not malformed output.
_NO_RESULTS_PREFIX = "No results"

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_UNKNOWN_PAGES_FLAG_RE = re.compile(r"unknown flag:\s*--pages(?:\s|$)")
_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]{0,15}://)[^\s/?#]+@")


def _scrub_url_userinfo(text: str) -> str:
    return _URL_USERINFO_RE.sub(r"\1", text) if text else text

# Keep only OS, cache/config-dir, locale, TLS, and proxy settings.
# Never inherit unrelated provider secrets or runtime-injection vars like NODE_OPTIONS.
_CHILD_ENV_ALLOWLIST = frozenset({
    "PATH", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA",
    "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
    "XDG_STATE_HOME", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC",
    "PATHEXT", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
    "TZ", "NO_COLOR", "TERM", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
})


def _child_env() -> Dict[str, str]:
    """Allowlisted child environment for techmeme-pp-cli."""
    return {
        name: value
        for name, value in os.environ.items()
        if name.upper() in _CHILD_ENV_ALLOWLIST or name.upper().startswith("LC_")
    }


def _log(msg: str) -> None:
    log.source_log("Techmeme", msg, tty_only=False)


def _is_available() -> bool:
    """True when the techmeme-pp-cli binary is on PATH."""
    return shutil.which(CLI_BIN) is not None


def _techmeme_date(iso: str) -> str | None:
    """ISO YYYY-MM-DD as Techmeme's M/D/YY (no zero padding), else None."""
    if not isinstance(iso, str) or not _ISO_DATE_RE.match(iso.strip()):
        return None
    year, month, day = (int(part) for part in iso.strip().split("-"))
    return f"{month}/{day}/{year % 100:02d}"


def _date_clause(from_date: str | None, to_date: str | None) -> str:
    """Techmeme's server-side window operator, ``date:[M/D/YY TO M/D/YY]``.

    No space after the colon: that is the form verified live against
    d3results.jsp. Empty when either bound is missing or malformed."""
    start = _techmeme_date(from_date) if from_date else None
    end = _techmeme_date(to_date) if to_date else None
    if not start or not end:
        return ""
    return f"date:[{start} TO {end}]"


def _pages_for(limit: int) -> int:
    """Result pages needed to fill a depth cap of ``limit`` records."""
    return max(1, -(-limit // SEARCH_PAGE_SIZE))


def _rejects_pages_flag(response: Dict[str, Any]) -> bool:
    """The helper predates ``search --pages`` (cobra: ``unknown flag: --pages``)."""
    error = str(response.get("error") or "")
    return bool(_UNKNOWN_PAGES_FLAG_RE.search(error))


def _build_search_args(
    topic: str,
    from_date: str | None = None,
    to_date: str | None = None,
    pages: int = 1,
) -> List[str]:
    # --json (not --agent) avoids --compact, which blanks headline records on
    # pre-PR-1383 binaries. Techmeme's `search` has no result-limit flag and
    # returns pages of 10 newest-first hits, so the run window goes into the
    # query as Techmeme's `date:[...]` operator; otherwise narrow queries burn
    # all 10 slots on years-old archive hits. The helper passes the operator
    # through to Techmeme unchanged. The depth cap and the date window are
    # still applied client-side as a backstop. ``pages`` above 1 adds
    # ``--pages N`` so a busy topic's window is not capped at those 10.
    query = topic
    clause = _date_clause(from_date, to_date)
    if clause and "date:" not in topic:
        query = f"{topic} {clause}"
    args = [CLI_BIN, "search", "--json"]
    if pages > 1:
        args += ["--pages", str(pages)]
    args += ["--", query]
    return args


def _coerce_list(data: Any) -> List[Dict[str, Any]]:
    """Techmeme search returns a bare JSON array; tolerate a results-wrapped
    envelope too."""
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        results = data.get("results")
        if isinstance(results, list):
            return [r for r in results if isinstance(r, dict)]
    return []


def _record_iso_date(rec: Dict[str, Any]) -> str | None:
    """The record's ``date`` as a valid ISO YYYY-MM-DD string, else None.

    Old binaries emit no ``date`` key; current binaries emit ``""`` when
    Techmeme's markup was unparseable. Anything that isn't a clean ISO date is
    treated as absent."""
    value = rec.get("date")
    if isinstance(value, str) and _ISO_DATE_RE.match(value.strip()):
        return value.strip()
    return None


def _run_cli(cmd: List[str], timeout: int) -> Dict[str, Any]:
    """Invoke techmeme-pp-cli and return ``{"results": [...records...]}``.
    Never raises."""
    if not _is_available():
        return {"results": [], "error": f"{CLI_BIN} not on PATH"}
    try:
        result = subproc.run_with_timeout(cmd, timeout=timeout, env=_child_env())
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

    stdout = result.stdout or ""
    if not stdout.strip():
        return {"results": []}
    # Old binaries print `No results for "q"` prose (exit 0) even in JSON
    # mode: a legitimate zero-hit response, not a decode failure.
    if stdout.strip().startswith(_NO_RESULTS_PREFIX):
        return {"results": []}
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        msg = _scrub_url_userinfo(str(exc))
        _log(f"JSON decode failed: {msg}")
        return {"results": [], "error": f"json decode: {msg}"}

    if not isinstance(data, list) and not (
        isinstance(data, dict) and isinstance(data.get("results"), list)
    ):
        msg = "unexpected Techmeme response shape"
        _log(msg)
        return {"results": [], "error": msg}
    return {"results": _coerce_list(data)}


def search_techmeme(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
) -> Dict[str, Any]:
    """Search Techmeme's live archive via techmeme-pp-cli.

    Windows records to ``from_date..to_date`` on each record's own ISO date
    (lexicographic compare is exact for ISO strings). Records with no usable
    date are kept -- their recency is resolved downstream as low confidence.
    There is deliberately no keep-all fallback when nothing is in-window:
    Techmeme's archive reaches back decades, so zero in-window records means
    zero results, not "serve stale news". Returns a dict with a ``results``
    list of raw records; on failure ``results`` is empty.
    """
    if not topic or not topic.strip():
        return {"results": []}
    if not _is_available():
        return {"results": [], "error": f"{CLI_BIN} not on PATH"}
    limit = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    pages = _pages_for(limit)
    cmd = _build_search_args(topic, from_date, to_date, pages=pages)
    _log(f"search '{topic}' (cap={limit}, pages={pages})")
    response = _run_cli(
        cmd, timeout=SEARCH_TIMEOUT + SEARCH_PAGE_TIMEOUT * (pages - 1),
    )
    if pages > 1 and _rejects_pages_flag(response):
        # An older helper reads one page; upgrading it lifts the 10-hit cap.
        _log(
            "helper has no `search --pages`; reading one page of 10 (upgrade "
            f"via `npx -y {health.PRINTING_PRESS_NPM} install techmeme "
            "--cli-only`)"
        )
        cmd = _build_search_args(topic, from_date, to_date)
        response = _run_cli(cmd, timeout=SEARCH_TIMEOUT)
    records = response.get("results") or []
    if isinstance(records, list):
        # Hard date window: drop records whose date falls outside the research
        # range; keep undated records (old binaries / unparseable markup).
        dated_in_window = []
        undated = []
        dropped = 0
        for rec in records:
            iso = _record_iso_date(rec)
            if iso is None:
                undated.append(rec)
            elif from_date <= iso <= to_date:
                dated_in_window.append(rec)
            else:
                dropped += 1
        if dropped:
            _log(f"dropped {dropped} records outside {from_date}..{to_date}")
        if records and not dated_in_window and not dropped:
            # Every record lacks a usable date: old techmeme-pp-cli (no date
            # key) or a Techmeme markup change upstream. Windowing is inactive.
            _log(
                "no records carry usable dates; date windowing inactive "
                "(old techmeme-pp-cli binary or upstream markup change; upgrade "
                f"via `npx -y {health.PRINTING_PRESS_NPM} install techmeme "
                "--cli-only`)"
            )
        # Techmeme returns all matches; apply the depth cap after windowing.
        # Dated in-window records take cap slots first so undated archive
        # hits can never evict confirmed-fresh stories; undated records fill
        # whatever slots remain.
        response["results"] = (dated_in_window + undated)[:limit]
    _log(f"found {len(response.get('results') or [])} records")
    return response


def _is_story_headline(headline: str, source: str) -> bool:
    """Reject bare publication-name header rows; keep sentence-shaped stories."""
    if not headline:
        return False
    if len(headline.split()) < MIN_HEADLINE_WORDS:
        return False
    # A row whose headline is just the publication name is a header.
    if source and headline.strip().lower() == source.strip().lower():
        return False
    return True


def parse_techmeme_response(
    response: Dict[str, Any],
    query: str = "",
) -> List[Dict[str, Any]]:
    """Parse a Techmeme search envelope into normalized item dicts.

    Drops publication-name header rows and records missing a link. Each item
    carries the record's own ISO date, or None when the record has no usable
    date (never today's date -- undated items get ``date_confidence: low``
    downstream). Computes a token-overlap relevance hint. Returns dicts ready
    for ``normalize._normalize_techmeme``.
    """
    raw = response.get("results") if isinstance(response, dict) else None
    if not isinstance(raw, list):
        return []

    items: List[Dict[str, Any]] = []
    for i, rec in enumerate(raw):
        if not isinstance(rec, dict):
            continue
        headline = " ".join(str(rec.get("headline") or "").split()).strip()
        source_name = str(rec.get("source") or "").strip()
        if not _is_story_headline(headline, source_name):
            continue
        link = str(rec.get("link") or "").strip()
        if not link:
            continue

        rank_decay = max(0.3, 1.0 - (i * 0.03))
        content_score = token_overlap_relevance(query, headline) if query else 0.5
        relevance = min(1.0, 0.55 * rank_decay + 0.45 * content_score)

        items.append(
            {
                "id": link,
                "title": headline,
                "url": link,
                "source_name": source_name,
                "date": _record_iso_date(rec),
                "engagement": {},
                "relevance": round(relevance, 2),
                "why_relevant": (
                    f"Techmeme headline ({source_name})" if source_name else "Techmeme headline"
                ),
            }
        )

    return items
