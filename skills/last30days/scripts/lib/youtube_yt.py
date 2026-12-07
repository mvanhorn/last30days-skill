"""YouTube search and transcript extraction via yt-dlp for the v3.0.0 pipeline.

Uses yt-dlp (https://github.com/yt-dlp/yt-dlp) for both YouTube search and
transcript extraction. No API keys needed — just have yt-dlp installed.

Inspired by Peter Steinberger's toolchain approach (yt-dlp + summarize CLI).
"""

import contextlib
import contextvars
import copy
import glob
import json
import math
import os
import re
import shlex
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import datetime as _dt
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

# Depth configurations: how many videos to search / transcribe
DEPTH_CONFIG = {
    "quick": 6,
    "default": 8,
    "deep": 40,
}

TRANSCRIPT_LIMITS = {
    "quick": 0,
    "default": 2,
    "deep": 8,
}

# Cumulative yt-dlp transcript-fetch stats for the current process. The final
# report only sees post-pruning items, so it can't distinguish "fetches failed
# (stale binary)" from "fetches succeeded but the videos were pruned later".
# quality_nudge reads these via last30days.py to suppress the stale-yt-dlp
# nudge when every attempted fetch actually succeeded. yt-dlp path only: the
# nudge diagnoses the local binary, not the ScrapeCreators API.
#
# ``target`` sums each search's transcript target, so health is measured
# against what the run tried to get rather than every surviving video.
# ``blocked`` counts searches whose yt-dlp hit a YouTube bot check or rate
# limit, and ``sc_rescued`` counts transcripts the ScrapeCreators fallback
# fetched instead: those failures are the network, not a stale binary.
_TRANSCRIPT_FETCH_STATS = {
    "attempts": 0, "failures": 0, "target": 0, "blocked": 0, "sc_rescued": 0,
}
_TRANSCRIPT_FETCH_STATS_LOCK = threading.Lock()


def get_transcript_fetch_stats() -> Dict[str, int]:
    """Return cumulative transcript-fetch stats for this process."""
    with _TRANSCRIPT_FETCH_STATS_LOCK:
        return dict(_TRANSCRIPT_FETCH_STATS)


def reset_transcript_fetch_stats() -> None:
    """Reset cumulative transcript-fetch stats (used by tests)."""
    with _TRANSCRIPT_FETCH_STATS_LOCK:
        for key in _TRANSCRIPT_FETCH_STATS:
            _TRANSCRIPT_FETCH_STATS[key] = 0


def _add_transcript_fetch_stats(**counts: int) -> None:
    with _TRANSCRIPT_FETCH_STATS_LOCK:
        for key, value in counts.items():
            _TRANSCRIPT_FETCH_STATS[key] += value

# Max words to keep from each transcript
TRANSCRIPT_MAX_WORDS = 5000

from . import bounded_get, dates, health, http, log, public_host, subproc
from .query import infer_query_intent

from .relevance import token_overlap_relevance as _compute_relevance

# yt-dlp transcript-fetch resilience. A non-zero yt-dlp exit means a real fetch
# error (rate-limit / bot-check / network), NOT "no captions" — yt-dlp exits 0
# with no file for a video that genuinely lacks the requested captions. So we
# capture the returncode, log a classified reason instead of failing silently,
# and retry transient errors a couple of times with a small per-video staggered
# backoff.
_TRANSCRIPT_MAX_RETRIES = 2
_TRANSCRIPT_BACKOFF_BASE = 2.0  # seconds; multiplied by (attempt + 1)
_TRANSCRIPT_TIMEOUT = 30  # seconds per yt-dlp attempt (keyless: no fallback to fail over to)
_TRANSCRIPT_FAST_TIMEOUT = 12  # seconds per attempt when a ScrapeCreators fallback exists
_SEARCH_TIMEOUT = 120  # seconds per ytsearch metadata extraction
# Comparison-mode fan-out (and nested transcript/comment pools) can stampede the
# same throttled YouTube IP. Cap concurrent yt-dlp processes process-wide.
_YTDLP_MAX_CONCURRENT = 2
_ytdlp_slots = threading.Semaphore(_YTDLP_MAX_CONCURRENT)
# In-run search cache: comparison mode re-issues identical ytsearch queries from
# every entity sub-run; cache hits avoid the redundant expensive --dump-json work.
# Inflight coalescing prevents N concurrent identical searches from all missing
# the cache and stampeding YouTube together.
_search_cache: Dict[Tuple[str, int, str, str, Optional[str], Optional[str]], Dict[str, Any]] = {}
_search_inflight: Dict[Tuple[str, int, str, str, Optional[str], Optional[str]], tuple[threading.Event, list]] = {}
_search_cache_lock = threading.Lock()
# Comments are enrichment, not core evidence: keep the budget tight so a slow
# comment API can never dominate a run's wall clock (bounded to 3 videos).
_COMMENT_TIMEOUT = 20
_SC_LOW_CREDIT_THRESHOLD = 50  # warn once ScrapeCreators credits drop below this
_SC_TRANSCRIPT_MAX_LANGUAGES = 3
_SC_TRANSCRIPT_TIMEOUT = 30
# Transient = worth retrying (and definitely not "no captions").
_TRANSIENT_RE = re.compile(
    r"429|too many requests|sign in to confirm|not a bot|rate.?limit"
    r"|temporarily|try again|timed out|timeout|connection|unable to (extract|download)"
    r"|failed to (extract|download)|got error|read error",
    re.IGNORECASE,
)
# A genuine no-captions signal — treat as no captions, never retry/surface.
_NO_CAPTION_RE = re.compile(
    r"no subtitles|requested (format|language)|there'?s no .*subtitles",
    re.IGNORECASE,
)


def extract_transcript_highlights(
    transcript: str, topic: str, limit: int = 5, *, max_words: int = 50,
) -> list[str]:
    """Extract quotable highlights from a YouTube transcript.

    ``max_words`` bounds a sentence; short-form spoken captions run long
    sentences together, so their callers pass a higher bound.

    Filters filler (subscribe, welcome back, etc.), scores sentences by
    specificity (numbers, proper nouns, topic relevance), and returns
    the top highlights.
    """
    if not transcript:
        return []

    sentences = re.split(r'(?<=[.!?])\s+', transcript)

    # Fallback for punctuation-free transcripts (common with auto-captions):
    # chunk into ~20-word segments so they pass the 8-to-max_words filter.
    if len(sentences) <= 1 and len(transcript.split()) > max_words:
        words = transcript.split()
        sentences = [' '.join(words[i:i+20]) for i in range(0, len(words), 20)]

    filler = [
        r"^(hey |hi |what's up|welcome back|in today's video|don't forget to)",
        r"(subscribe|like and comment|hit the bell|check out the link|down below)",
        r"^(so |and |but |okay |alright |um |uh )",
        r"(thanks for watching|see you (next|in the)|bye)",
    ]

    topic_words = [w.lower() for w in topic.lower().split() if len(w) > 2]

    candidates = []
    for sent in sentences:
        sent = sent.strip()
        words = sent.split()
        if len(words) < 8 or len(words) > max_words:
            continue
        if any(re.search(p, sent, re.IGNORECASE) for p in filler):
            continue

        score = 0
        if re.search(r'\d', sent):
            score += 2
        if re.search(r'[A-Z][a-z]+', sent):
            score += 1
        if '?' in sent:
            score += 1
        sent_lower = sent.lower()
        if any(w in sent_lower for w in topic_words):
            score += 2

        candidates.append((score, sent))

    candidates.sort(key=lambda x: -x[0])
    return [sent for _, sent in candidates[:limit]]


def _log(msg: str):
    log.source_log("YouTube", msg, tty_only=False)


# The research run's stop state, set by the pipeline for the YouTube lane:
# ``stopped()`` is True once the run is over (deadline passed or cancelled),
# and ``cancel``/``deadline`` bound each paid request and its retries to the
# same moment. An abandoned lane keeps running after the report is saved, and
# every ScrapeCreators call it made then was a paid result nobody would read
# (#1315). Pool workers inherit it through http.submit_with_context.
@dataclass(frozen=True)
class _SCSpendLimit:
    stopped: Callable[[], bool]
    cancel: Optional[threading.Event] = None
    deadline: Optional[float] = None
    return_deadline: Optional[float] = None


_sc_spend_limit: contextvars.ContextVar[Optional[_SCSpendLimit]] = (
    contextvars.ContextVar("youtube_sc_spend_limit", default=None)
)


@contextlib.contextmanager
def sc_spend_until(
    stopped: Callable[[], bool],
    *,
    cancel: Optional[threading.Event] = None,
    deadline: Optional[float] = None,
    return_deadline: Optional[float] = None,
) -> Iterator[None]:
    """Refuse ScrapeCreators YouTube calls in this context once ``stopped()``.

    ``cancel`` and ``deadline`` (monotonic) also cut off a request, or its
    retries, that is still running when the run ends. A lane can supply an
    earlier ``return_deadline`` to preserve time for handing back its results.
    """
    token = _sc_spend_limit.set(_SCSpendLimit(stopped, cancel, deadline, return_deadline))
    try:
        yield
    finally:
        _sc_spend_limit.reset(token)


# The pipeline discards a lane that is still running at its deadline, so the
# lane must hand back what it found this long before that moment.
_LANE_RETURN_MARGIN_SECONDS = 10.0


def _lane_deadline() -> Optional[float]:
    limit = _sc_spend_limit.get()
    if limit is None:
        return None
    deadline = limit.return_deadline
    if deadline is None:
        if limit.deadline is None:
            return None
        deadline = limit.deadline - _LANE_RETURN_MARGIN_SECONDS
    return deadline


def _lane_seconds_left() -> Optional[float]:
    """Seconds until this lane must return its results, or None if unbounded."""
    deadline = _lane_deadline()
    return None if deadline is None else deadline - time.monotonic()


def _lane_out_of_time() -> bool:
    limit = _sc_spend_limit.get()
    if limit is not None and limit.cancel is not None and limit.cancel.is_set():
        return True
    seconds_left = _lane_seconds_left()
    return seconds_left is not None and seconds_left <= 0


# Another expanded search has to leave this long for transcripts. A default
# run targets 2 (60s); a deep run targets 8 (75s). In between, scale linearly.
_TRANSCRIPT_RESERVE_FLOOR_SECONDS = 60.0
_TRANSCRIPT_RESERVE_CEILING_SECONDS = 75.0
_TRANSCRIPT_RESERVE_FLOOR_TARGET = 2
_TRANSCRIPT_RESERVE_CEILING_TARGET = 8


def _transcript_search_reserve(transcript_limit: int) -> float:
    """Seconds to keep for transcripts before starting another expanded search."""
    if transcript_limit <= 0:
        return 0.0
    span = (transcript_limit - _TRANSCRIPT_RESERVE_FLOOR_TARGET) / (
        _TRANSCRIPT_RESERVE_CEILING_TARGET - _TRANSCRIPT_RESERVE_FLOOR_TARGET
    )
    span = min(1.0, max(0.0, span))
    return _TRANSCRIPT_RESERVE_FLOOR_SECONDS + (
        _TRANSCRIPT_RESERVE_CEILING_SECONDS - _TRANSCRIPT_RESERVE_FLOOR_SECONDS
    ) * span


def _lane_under_transcript_reserve(reserve: float) -> bool:
    """True when another search would spend the time kept for transcripts."""
    seconds_left = _lane_seconds_left()
    return reserve > 0 and seconds_left is not None and seconds_left < reserve


# yt-dlp text for "stop calling YouTube for transcripts this search".
# Timeouts are not included: one slow video is not a block.
_YOUTUBE_BLOCK_RE = re.compile(
    r"429|too many requests|sign in to confirm(?! your age)|not a bot|bot-gate",
    re.IGNORECASE,
)


def _is_youtube_bot_or_rate_limit(detail: str) -> bool:
    return bool(detail) and _YOUTUBE_BLOCK_RE.search(detail) is not None


class _YouTubeBlock:
    """Shared 'yt-dlp is blocked' flag for one search and its transcript workers."""

    def __init__(self) -> None:
        self.tripped = False
        self._lock = threading.Lock()

    def note(self, detail: str) -> None:
        if not _is_youtube_bot_or_rate_limit(detail):
            return
        with self._lock:
            self.tripped = True


_youtube_block: contextvars.ContextVar[Optional["_YouTubeBlock"]] = (
    contextvars.ContextVar("youtube_ytdlp_block", default=None)
)


@contextlib.contextmanager
def _youtube_block_scope() -> Iterator["_YouTubeBlock"]:
    """Reuse a parent flag, or own one for this call and the workers it submits."""
    current = _youtube_block.get()
    if current is not None:
        yield current
        return
    block = _YouTubeBlock()
    token = _youtube_block.set(block)
    try:
        yield block
    finally:
        _youtube_block.reset(token)


@contextlib.contextmanager
def isolated_youtube_block_scope() -> Iterator["_YouTubeBlock"]:
    """Always own a fresh yt-dlp block flag isolated from any outer YouTube scope."""
    block = _YouTubeBlock()
    token = _youtube_block.set(block)
    try:
        yield block
    finally:
        _youtube_block.reset(token)


def _note_youtube_block(detail: str) -> None:
    block = _youtube_block.get()
    if block is not None:
        block.note(detail)


def _youtube_transcripts_blocked() -> bool:
    block = _youtube_block.get()
    return block is not None and block.tripped


def _sc_spend_blocked(what: str) -> bool:
    """True when research stopped or the lane must return before buying ``what``."""
    limit = _sc_spend_limit.get()
    if limit is None:
        return False
    lane_expired = limit.return_deadline is not None and time.monotonic() >= limit.return_deadline
    if not limit.stopped() and not lane_expired:
        return False
    _log(f"Skipping ScrapeCreators {what}: the research stopped or the lane deadline passed")
    return True


def _sc_request_bounds(deadline: Optional[float] = None) -> Dict[str, Any]:
    """``http.get`` kwargs that stop a paid request when the research run ends.

    ``deadline`` is the caller's own monotonic deadline, if any; the earlier
    of it, the run's deadline, and the lane's return deadline wins.
    """
    limit = _sc_spend_limit.get()
    bounds: Dict[str, Any] = {}
    deadlines = [d for d in (
        deadline,
        limit.deadline if limit else None,
        limit.return_deadline if limit else None,
    ) if d is not None]
    if deadlines:
        bounds["deadline_monotonic"] = min(deadlines)
    if limit is not None and limit.cancel is not None:
        bounds["cancel"] = limit.cancel
    return bounds


def reset_search_cache() -> None:
    """Clear the in-run ytsearch cache.

    Call at the start of each top-level research run so a long-lived process
    (agent host, REPL, test suite) does not reuse results across runs. Within
    one comparison fan-out the cache stays hot so identical queries coalesce.
    """
    with _search_cache_lock:
        _search_cache.clear()
        _search_inflight.clear()


def _env_positive_float(name: str, default: float) -> float:
    """Read a positive finite float from the environment, else ``default``."""
    raw = os.environ.get(name, "").strip()
    try:
        value = float(raw) if raw else float(default)
    except ValueError:
        return float(default)
    if not math.isfinite(value) or value <= 0:
        return float(default)
    return value


def _search_timeout() -> float:
    """Return the ytsearch timeout, preserving the 120s default."""
    return _env_positive_float("LAST30DAYS_YT_SEARCH_TIMEOUT", float(_SEARCH_TIMEOUT))


class _YtdlpBlocked(Exception):
    """A keyed transcript got a free slot only after YouTube was already blocked."""


def _remember_youtube_block(result: subproc.SubprocResult) -> subproc.SubprocResult:
    """Record a bot-check or 429 before this worker gives up its yt-dlp slot.

    The next worker rechecks the flag after acquire. The slot has to still be
    held here, or that worker starts yt-dlp before this one records the block.
    """
    if result.returncode != 0:
        _note_youtube_block(result.stderr or "")
    return result


def _run_ytdlp(
    cmd: List[str],
    *,
    timeout: float,
    abort_if_blocked: bool = False,
) -> subproc.SubprocResult:
    """Run a yt-dlp (or SSH-wrapped) command under the process-wide concurrency gate.

    The wait for a slot and the run itself both end when the lane must return.
    A keyed transcript checks the bot-check flag again after the wait. It may
    have been clear when the worker queued and set while the worker was waiting.
    """
    def _abort_if_blocked() -> None:
        if abort_if_blocked and _youtube_transcripts_blocked():
            raise _YtdlpBlocked()

    limit = _sc_spend_limit.get()
    cancel = limit.cancel if limit else None
    deadline = _lane_deadline()
    if deadline is None and cancel is None:
        with _ytdlp_slots:
            _abort_if_blocked()
            return _remember_youtube_block(subproc.run_with_timeout(cmd, timeout=timeout))
    if deadline is None:
        deadline = time.monotonic() + timeout
    while True:
        if cancel is not None and cancel.is_set():
            raise subproc.SubprocTimeout("YouTube lane cancelled", started=False)
        seconds_left = deadline - time.monotonic()
        if seconds_left <= 0:
            raise subproc.SubprocTimeout("no yt-dlp slot before the lane deadline", started=False)
        if _ytdlp_slots.acquire(timeout=min(0.05, seconds_left) if cancel is not None else seconds_left):
            break
    try:
        _abort_if_blocked()
        seconds_left = deadline - time.monotonic()
        if seconds_left <= 0:
            raise subproc.SubprocTimeout("lane deadline passed", started=False)
        bounded = min(timeout, seconds_left)
        try:
            result = subproc.run_with_timeout(
                cmd, timeout=bounded, deadline_monotonic=deadline, cancel=cancel,
            )
        except subproc.SubprocTimeout as exc:
            # The attempt cap was not what stopped the process. The lane
            # deadline was shorter, so don't report the full cap.
            if bounded < timeout:
                raise subproc.SubprocTimeout(
                    "lane deadline reached", started=exc.started,
                ) from exc
            raise
        return _remember_youtube_block(result)
    finally:
        _ytdlp_slots.release()


def _claim_search_slot(
    cache_key: Tuple[str, int, str, str, Optional[str], Optional[str]],
) -> tuple[Optional[Dict[str, Any]], Optional[threading.Event], Optional[list], bool]:
    """Return ``(cached, event, slot, is_leader)`` for search coalesce.

    - Cache hit: ``(payload, None, None, False)`` — caller returns ``payload``.
    - Waiter: ``(None, event, slot, False)`` — caller awaits ``slot`` via ``event``.
    - Leader: ``(None, event, slot, True)`` — caller runs yt-dlp and finishes the slot.
    """
    with _search_cache_lock:
        cached = _search_cache.get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached), None, None, False
        existing = _search_inflight.get(cache_key)
        if existing is not None:
            return None, existing[0], existing[1], False
        event = threading.Event()
        slot: list = [None]
        _search_inflight[cache_key] = (event, slot)
        return None, event, slot, True


def _finish_search_slot(
    cache_key: Tuple[str, int, str, str, Optional[str], Optional[str]],
    payload: Dict[str, Any],
    *,
    event: threading.Event,
    slot: list,
) -> Dict[str, Any]:
    """Publish a search result to waiters; cache only clean (non-error) payloads.

    Ownership is by slot identity: after ``reset_search_cache()`` clears the
    registry, a stale leader must still wake its own waiters but must not pop
    or overwrite a newer run's registration for the same key.
    """
    shared = copy.deepcopy(payload)
    with _search_cache_lock:
        if slot[0] is not None:
            # Idempotent re-finish of this slot (e.g. finally after return).
            event.set()
            return payload
        slot[0] = shared
        current = _search_inflight.get(cache_key)
        if current is not None and current[1] is slot:
            if not payload.get("error"):
                _search_cache[cache_key] = shared
            _search_inflight.pop(cache_key, None)
        # else: stale leader after a reset — wake local waiters only.
        event.set()
    return payload


def _await_search_slot(
    event: threading.Event,
    slot: list,
) -> Dict[str, Any]:
    """Wait for a leader search to publish.

    Waiters block until the leader finishes (success or failure). The leader
    path always publishes via ``_finish_search_slot``, including on unexpected
    exceptions, so a timed wait would only invent a false timeout while the
    leader was still queued behind other yt-dlp work.
    """
    event.wait()
    shared = slot[0]
    if isinstance(shared, dict):
        return copy.deepcopy(shared)
    return {"items": [], "error": "YouTube search failed"}


def classify_run_failure(detail: str) -> str:
    """Map yt-dlp's text-only throttling and bot-gate errors."""
    text = detail.lower()
    if any(marker in text for marker in ("yt-dlp not installed", "yt-dlp not found")):
        return health.SKIPPED_UNCONFIGURED
    if any(marker in text for marker in ("timed out", "timeout")):
        return health.TIMEOUT
    if any(
        marker in text
        for marker in ("http error 429", "confirm you're not a bot", "confirm you’re not a bot", "bot-gate")
    ):
        return health.RATE_LIMITED
    if any(marker in text for marker in ("sign in", "login required", "cookies are no longer valid")):
        return health.AUTH_FAILED
    return http.classify_failure(message=detail)


_ssh_host_override: contextvars.ContextVar[Optional[str]] = (
    contextvars.ContextVar("youtube_ssh_host_override", default=None)
)


@contextlib.contextmanager
def ssh_host_scope(host: Optional[str]) -> Iterator[None]:
    """Scope a config-supplied LAST30DAYS_YOUTUBE_SSH_HOST to this call tree."""
    token = _ssh_host_override.set(host)
    try:
        yield
    finally:
        _ssh_host_override.reset(token)


def is_ytdlp_installed() -> bool:
    """Check if yt-dlp is available locally, or if SSH routing is configured.

    When LAST30DAYS_YOUTUBE_SSH_HOST is set, returns True without a local check —
    yt-dlp lives on the remote host. Failures surface naturally on first use.
    """
    if _ytdlp_ssh_host():
        return True
    return shutil.which("yt-dlp") is not None


# Host aliases must be plain hostnames / SSH config aliases — no flags, no
# shell metacharacters. Rejects any value that could be reinterpreted by ssh
# (or the surrounding shell) as something other than a destination.
_SSH_HOST_ALIAS_RE = re.compile(r"^(?!-)[a-zA-Z0-9._-]+$")


def _ytdlp_ssh_host() -> Optional[str]:
    """Return SSH host alias if yt-dlp should be routed via SSH, else None.

    Set LAST30DAYS_YOUTUBE_SSH_HOST=<ssh-alias> (e.g. 'macmini') in the environment
    to route yt-dlp through SSH for residential IP egress. This bypasses
    YouTube's bot-wall on datacenter IPs (Hetzner, DigitalOcean, AWS, etc.)
    where ytsearch returns 0 results regardless of cookies.

    The remote host must have yt-dlp installed and reachable via the named
    SSH alias (configured in ~/.ssh/config). On macOS hosts with Homebrew,
    add brew shellenv to ~/.zshenv (not just ~/.zprofile) so non-login SSH
    shells find yt-dlp on PATH.

    Validation: host value must match ``[A-Za-z0-9._-]+``. Anything starting
    with ``-`` or containing shell/SSH metacharacters is rejected with a
    stderr warning and treated as unset, so a misconfigured or attacker-
    controlled value can't slip through as an SSH option flag or proxy command.
    The ``--`` option terminator in ``_wrap_ytdlp_cmd`` is a second line of
    defense; this regex closes the door on the env var ever reaching ssh
    in the first place.

    To use a value from ~/.config/last30days/.env, export it into the
    environment before invoking the engine, e.g. in a wrapper:
        set -a; source ~/.config/last30days/.env; set +a
        python3 last30days.py "..."
    """
    if "LAST30DAYS_YOUTUBE_SSH_HOST" in os.environ:
        host = os.environ.get("LAST30DAYS_YOUTUBE_SSH_HOST", "").strip()
    else:
        host = str(_ssh_host_override.get() or "").strip()
    if not host:
        return None
    if not _SSH_HOST_ALIAS_RE.match(host):
        sys.stderr.write(
            f"[youtube_yt] WARNING: LAST30DAYS_YOUTUBE_SSH_HOST={host!r} "
            "does not look like a plain hostname/alias; ignoring. "
            "Expected pattern: letters, digits, dot, underscore, hyphen.\n"
        )
        return None
    return host


_PLAYER_CLIENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _ytdlp_player_client() -> Optional[str]:
    """Return the yt-dlp YouTube player_client, or None to leave the default.

    Default is ``android``, which bypasses the web bot-gate without cookies.
    Set ``LAST30DAYS_YT_PLAYER_CLIENT`` empty to disable; any other value is
    passed through when it is a safe extractor token.
    """
    if "LAST30DAYS_YT_PLAYER_CLIENT" in os.environ:
        raw = os.environ.get("LAST30DAYS_YT_PLAYER_CLIENT", "").strip()
        if not raw:
            return None
    else:
        raw = "android"
    if not _PLAYER_CLIENT_RE.match(raw):
        sys.stderr.write(
            f"[youtube_yt] WARNING: LAST30DAYS_YT_PLAYER_CLIENT={raw!r} "
            "is not a plain player-client token; ignoring.\n"
        )
        return None
    return raw


def _ytdlp_cmd_needs_player_client(cmd: List[str]) -> bool:
    blob = " ".join(cmd)
    return any(
        marker in blob
        for marker in (
            "ytsearch",
            "youtube.com",
            "--write-comments",
            "--write-auto-subs",
        )
    )


def _append_ytdlp_option(cmd: List[str], option_args: List[str]) -> List[str]:
    """Insert ``option_args`` before ``--`` if present, else append to ``cmd``."""
    out = list(cmd)
    if "--" in out:
        idx = out.index("--")
        return out[:idx] + list(option_args) + out[idx:]
    out.extend(option_args)
    return out


def _inject_youtube_player_client(cmd: List[str]) -> List[str]:
    """Merge player_client into a single youtube --extractor-args (#1052).

    yt-dlp does not merge two ``--extractor-args`` for the same extractor;
    the last one wins. Always fold into an existing ``youtube:`` spec.
    """
    client = _ytdlp_player_client()
    if not client or not _ytdlp_cmd_needs_player_client(cmd):
        return list(cmd)
    out = list(cmd)
    needle = f"player_client={client}"
    for i, arg in enumerate(out):
        if arg == "--":
            break
        if arg == "--extractor-args" and i + 1 < len(out):
            spec = out[i + 1]
            if spec.startswith("youtube:"):
                if "player_client=" in spec:
                    return out
                out[i + 1] = f"{spec};{needle}"
                return out
    return _append_ytdlp_option(out, ["--extractor-args", f"youtube:{needle}"])


def _ytdlp_proxy() -> Optional[str]:
    """Return the proxy URL for yt-dlp, or None when unset.

    Set ``YOUTUBE_PROXY`` (or ``YT_PROXY``) to any proxy URL that yt-dlp
    accepts: ``socks5://127.0.0.1:1080``, ``http://proxy:3128``, etc.
    ``YOUTUBE_PROXY`` takes precedence over ``YT_PROXY``.  Only routes
    yt-dlp traffic through the proxy — other HTTP requests the skill makes
    are unaffected (use ``HTTP_PROXY`` / ``HTTPS_PROXY`` for those).
    """
    proxy = os.environ.get("YOUTUBE_PROXY", "").strip() or os.environ.get("YT_PROXY", "").strip()
    return proxy or None


def wrap_ytdlp_cmd(cmd: List[str]) -> List[str]:
    """Wrap a yt-dlp command list with `ssh <host>` when SSH routing is set.

    Args are shell-quoted to survive the remote shell. Uses BatchMode=yes so
    a misconfigured key fails fast instead of hanging on a password prompt.
    The `--` option terminator prevents an SSH option-injection if
    LAST30DAYS_YOUTUBE_SSH_HOST were ever set to a value starting with `-`.
    """
    cmd = _inject_youtube_player_client(cmd)
    proxy = _ytdlp_proxy()
    if proxy:
        cmd = _append_ytdlp_option(cmd, ["--proxy", proxy])
    host = _ytdlp_ssh_host()
    if not host:
        return cmd
    remote_cmd = " ".join(shlex.quote(a) for a in cmd)
    return ["ssh", "-o", "BatchMode=yes", "--", host, remote_cmd]


def _extract_core_subject(topic: str) -> str:
    """Extract core subject from verbose query for YouTube search.

    NOTE: 'tips', 'tricks', 'tutorial', 'guide', 'review', 'reviews'
    are intentionally KEPT — they're YouTube content types that improve search.
    """
    from .query import VIRAL_NOISE, extract_core_subject
    # YouTube extends VIRAL_NOISE with temporal/meta words the planner emits
    # that don't appear in YouTube titles (months, recent year tokens, etc.).
    _YT_EXTRA = frozenset({
        'last', 'days', 'recent', 'recently', 'month', 'week',
        'january', 'february', 'march', 'april', 'may', 'june',
        'july', 'august', 'september', 'october', 'november', 'december',
        '2025', '2026', '2027',
        'music', 'public', 'appearances', 'developments', 'discussions', 'coverage',
    })
    return extract_core_subject(topic, noise=VIRAL_NOISE | _YT_EXTRA)


def comparison_share(total: int, entity_count: int) -> int:
    """One comparison entity's share of a single-topic yt-dlp budget (#1335).

    Every entity's yt-dlp work queues on the same ``_YTDLP_MAX_CONCURRENT``
    slots, so N full budgets overran the stream wait; each keeps at least one.
    """
    if total <= 0 or entity_count <= 1:
        return total
    return max(1, -(-total // entity_count))


def expand_youtube_queries(topic: str, depth: str, entity_count: int = 1) -> List[str]:
    """Generate multiple YouTube search queries from a topic.

    Mirrors reddit.py's expand_reddit_queries() pattern:
    1. Extract core subject (strip noise words)
    2. Include original topic if different from core
    3. Add intent-specific OR-joined content-type variants
    4. Cap by depth: 1 for quick, 2 for default, 3 for deep

    Returns 1-3 query strings depending on depth.
    """
    core = _extract_core_subject(topic)
    queries = [core]

    # Include cleaned original topic as variant if different from core
    original_clean = topic.strip().rstrip('?!.')
    if core.lower() != original_clean.lower() and len(original_clean.split()) <= 8:
        queries.append(original_clean)

    qtype = infer_query_intent(topic)

    # Intent-specific YouTube content-type variants
    if qtype == "opinion":
        queries.append(f"{core} review OR reaction OR breakdown")
    elif qtype == "product":
        queries.append(f"{core} review OR comparison OR unboxing")
    elif qtype == "comparison":
        queries.append(f"{core} vs OR compared OR head to head")
    elif qtype == "how_to":
        queries.append(f"{core} tutorial OR guide OR explained")
    else:
        # breaking_news / general — YouTube content types
        queries.append(f"{core} review OR reaction OR breakdown")

    # Deep depth: add full-length content variant
    if depth == "deep":
        queries.append(f"{core} full OR complete OR official")

    # Cap by depth budget
    caps = {"quick": 1, "default": 2, "deep": 3}
    cap = comparison_share(caps.get(depth, 2), entity_count)
    return queries[:cap]


# Freshness modes where an out-of-window video is noise, not a fallback: a
# recent topic with no in-range videos returns an honest empty result rather
# than years-old, often off-topic matches.
_RECENT_FRESHNESS_MODES = frozenset({"strict_recent", "balanced_recent"})


def _apply_date_window(
    items: List[Dict[str, Any]],
    from_date: str,
    to_date: str,
    freshness_mode: Optional[str],
) -> List[Dict[str, Any]]:
    """Prefer in-window videos; scope the keep-all fallback by freshness mode.

    Videos published after ``to_date`` (an --as-of window) are never kept.
    3+ in-window videos: keep only those (every mode). Fewer: recent modes
    keep only the in-window ones; evergreen_ok and unknown/None keep all so
    evergreen topics can still fall back to older videos.
    """
    items = [i for i in items if not (i["date"] and i["date"] > to_date)]
    recent = [i for i in items if i["date"] and i["date"] >= from_date]
    if len(recent) >= 3:
        _log(f"Found {len(recent)} videos within date range")
        return recent
    if freshness_mode in _RECENT_FRESHNESS_MODES:
        _log(
            f"Found {len(items)} videos ({len(recent)} within date range, "
            f"keeping only in-range for {freshness_mode})"
        )
        return recent
    _log(f"Found {len(items)} videos ({len(recent)} within date range, keeping all)")
    return items


# YouTube's own upload-date search filters (the ``sp`` results-page parameter),
# smallest first: this week, this month, this year.
_UPLOAD_DATE_FILTERS = ((7, "EgIIAw=="), (31, "EgIIBA=="), (366, "EgIIBQ=="))
# The filters count back from now, so they only fit a window ending about today.
_UPLOAD_FILTER_MAX_END_LAG_DAYS = 2


def _upload_date_filter(from_date: str, to_date: str) -> Optional[str]:
    """Return the smallest YouTube upload filter covering the window, or None."""
    try:
        start = _dt.date.fromisoformat(from_date)
        end = _dt.date.fromisoformat(to_date)
    except ValueError:
        return None
    today = _dt.datetime.now(_dt.timezone.utc).date()
    if (today - end).days > _UPLOAD_FILTER_MAX_END_LAG_DAYS:
        return None
    span = (today - start).days
    for max_days, sp in _UPLOAD_DATE_FILTERS:
        if span <= max_days:
            return sp
    return None


def _first_stderr_line(stderr: Optional[str]) -> str:
    lines = (stderr or "").strip().splitlines()
    return lines[0] if lines else "(no stderr)"


def _count_in_window(items: List[Dict[str, Any]], from_date: str, to_date: str) -> int:
    return sum(1 for i in items if i["date"] and from_date <= i["date"] <= to_date)


def _parse_search_stdout(stdout: str, core_topic: str) -> List[Dict[str, Any]]:
    """Parse yt-dlp ``--dump-json`` lines into video items."""
    items = []
    for line in stdout.strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            video = json.loads(line)
        except json.JSONDecodeError:
            continue

        video_id = video.get("id", "")
        if not isinstance(video_id, str):
            video_id = ""
        if video_id and not _is_valid_video_id(video_id):
            _log(f"Skipping YouTube search item with invalid video_id: {video_id!r}")
            continue
        view_count = video.get("view_count") if video.get("view_count") is not None else 0
        like_count = video.get("like_count") if video.get("like_count") is not None else 0
        comment_count = video.get("comment_count") if video.get("comment_count") is not None else 0
        upload_date = video.get("upload_date", "")  # YYYYMMDD

        # Convert YYYYMMDD to YYYY-MM-DD
        date_str = None
        if upload_date and len(upload_date) == 8:
            date_str = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]}"

        description = str(video.get("description", ""))[:500]
        items.append({
            "video_id": video_id,
            "title": video.get("title", ""),
            "url": _youtube_watch_url(video_id) if video_id else "",
            "channel_name": video.get("channel", video.get("uploader", "")),
            "date": date_str,
            "engagement": {
                "views": view_count,
                "likes": like_count,
                "comments": comment_count,
            },
            "duration": video.get("duration"),
            "relevance": _compute_relevance(core_topic, f"{video.get('title', '')} {description}"),
            "why_relevant": f"YouTube: {video.get('title', core_topic)[:60]}",
            "description": description,
        })
    return items


def _search_recent_uploads(
    core_topic: str, count: int, sp: str, timeout: float,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Search YouTube's results page with an upload-date filter.

    Relevance-ranked ``ytsearch`` fills its top results with years-old videos
    for topics that have a big back catalog (a music artist's official videos),
    so a recent window can come back empty while new uploads exist. The
    filtered results page returns only uploads from the period.

    Returns the parsed videos and an error string when the search failed
    without producing any, so the caller can keep the failure visible.
    """
    query = urllib.parse.urlencode({"search_query": core_topic, "sp": sp})
    cmd = [
        "yt-dlp",
        "--ignore-config",
        "--no-cookies-from-browser",
        f"https://www.youtube.com/results?{query}",
        "--playlist-end",
        str(count),
        "--dump-json",
        "--no-warnings",
        "--no-download",
    ]
    try:
        result = _run_ytdlp(_wrap_ytdlp_cmd(cmd), timeout=timeout)
    except subproc.SubprocTimeout:
        _log(f"YouTube upload-date search timed out ({timeout:g}s)")
        return [], f"Upload-date search timed out after {timeout:g}s"
    except FileNotFoundError:
        return [], "yt-dlp not found"
    if result.returncode != 0:
        _note_youtube_block(result.stderr or "")
    items = _parse_search_stdout(result.stdout or "", core_topic)
    _log(f"YouTube upload-date search found {len(items)} videos")
    if result.returncode != 0 and not items:
        return [], f"yt-dlp upload-date search failed: {_first_stderr_line(result.stderr)}"
    return items, None


def search_youtube(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    freshness_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Search YouTube via yt-dlp. No API key needed.

    Args:
        topic: Search topic
        from_date: Start date (YYYY-MM-DD)
        to_date: End date (YYYY-MM-DD)
        depth: 'quick', 'default', or 'deep'
        freshness_mode: Plan freshness mode; scopes the out-of-window
            fallback (see _apply_date_window). None keeps the soft fallback.

    Returns:
        Dict with 'items' list of video metadata dicts.
    """
    if not is_ytdlp_installed():
        return {"items": [], "error": "yt-dlp not installed"}

    count = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    core_topic = _extract_core_subject(topic)
    ssh_host = _ytdlp_ssh_host()
    cache_key = (core_topic, count, from_date, to_date, freshness_mode, ssh_host)
    timeout = _search_timeout()

    cached, event, slot, is_leader = _claim_search_slot(cache_key)
    if cached is not None:
        _log(f"YouTube search cache hit for '{core_topic}' (count={count})")
        return cached
    assert event is not None and slot is not None
    if not is_leader:
        _log(f"YouTube search awaiting in-flight query for '{core_topic}'")
        return _await_search_slot(event, slot)

    def _publish(payload: Dict[str, Any]) -> Dict[str, Any]:
        return _finish_search_slot(cache_key, payload, event=event, slot=slot)

    _log(f"Searching YouTube for '{core_topic}' (since {from_date}, count={count})")

    # yt-dlp search with full metadata (no --flat-playlist so dates are real).
    # NOTE: --dateafter intentionally omitted — YouTube search returns
    # relevance-sorted results and strict date filtering returns 0 for
    # evergreen topics. Python soft filter (below) handles date filtering.
    cmd = [
        "yt-dlp",
        "--ignore-config",
        "--no-cookies-from-browser",
        f"ytsearch{count}:{core_topic}",
        "--dump-json",
        "--no-warnings",
        "--no-download",
    ]
    cmd = _wrap_ytdlp_cmd(cmd)

    published: Dict[str, Any] | None = None
    try:
        try:
            result = _run_ytdlp(cmd, timeout=timeout)
        except subproc.SubprocTimeout:
            _log(f"YouTube search timed out ({timeout:g}s)")
            published = _publish(
                {"items": [], "error": f"Search timed out after {timeout:g}s"}
            )
            return published
        except FileNotFoundError:
            published = _publish({"items": [], "error": "yt-dlp not found"})
            return published

        stdout = result.stdout
        # A bot-check can land after yt-dlp has already printed some videos.
        # Keep those videos. Still record the block so later transcripts in
        # this search do not start another yt-dlp call. An empty stdout keeps
        # going through the error path below.
        if result.returncode != 0:
            _note_youtube_block(result.stderr or "")
        stderr = result.stderr or ""
        blocked = result.returncode != 0 and _is_youtube_bot_or_rate_limit(stderr)
        search_error: Optional[str] = None
        if result.returncode != 0 and not stdout.strip():
            first_line = _first_stderr_line(stderr)
            if ssh_host:
                _log(
                    f"YouTube search via SSH host {ssh_host!r} failed "
                    f"(rc={result.returncode}): {first_line}"
                )
                search_error = f"SSH routing to {ssh_host!r} failed: {first_line}"
            else:
                _log(f"YouTube search failed (rc={result.returncode}): {first_line}")
                search_error = f"yt-dlp search failed: {first_line}"

        items = _parse_search_stdout(stdout, core_topic) if stdout.strip() else []

        # Old catalog videos can crowd every relevance slot, and an age-gated
        # result can leave stdout empty. For a recent window, retry once with
        # YouTube's upload-date filter and merge. A bot block skips it.
        retry_error: Optional[str] = None
        sp = None
        if (
            freshness_mode in _RECENT_FRESHNESS_MODES
            and _count_in_window(items, from_date, to_date) < 3
            and not blocked
            and not _lane_out_of_time()
        ):
            sp = _upload_date_filter(from_date, to_date)
        if sp:
            _log(f"Retrying YouTube for '{core_topic}' with an upload-date filter")
            recent_items, retry_error = _search_recent_uploads(core_topic, count, sp, timeout)
            seen = {i["video_id"] for i in items}
            for item in recent_items:
                if item["video_id"] not in seen:
                    seen.add(item["video_id"])
                    items.append(item)
        if not items and not search_error and not retry_error:
            _log("YouTube search returned 0 results")

        # Date filter: prefer recent items; the keep-all fallback is scoped
        # by freshness mode (evergreen only), see _apply_date_window.
        items = _apply_date_window(items, from_date, to_date, freshness_mode)

        # Sort by views descending
        items.sort(key=lambda x: x["engagement"]["views"], reverse=True)
        payload: Dict[str, Any] = {"items": items}
        # Nothing usable survived: keep whichever search failed visible so the
        # run reports a failed source instead of a quiet zero.
        if not items and (search_error or retry_error):
            payload["error"] = search_error or retry_error
        published = _publish(payload)
        return published
    except Exception as exc:
        # Post-subprocess failures (parse/relevance/sort) must still unblock
        # coalesced waiters — otherwise the inflight key orphans forever.
        published = _publish({"items": [], "error": str(exc)})
        return published
    finally:
        if published is None:
            _publish({"items": [], "error": "YouTube search failed"})


def _clean_vtt(vtt_text: str) -> str:
    """Convert VTT subtitle format to clean plaintext."""
    # Strip VTT header
    text = re.sub(r'^WEBVTT.*?\n\n', '', vtt_text, flags=re.DOTALL)
    # Strip timestamps
    text = re.sub(r'\d{2}:\d{2}:\d{2}\.\d{3}\s*-->\s*\d{2}:\d{2}:\d{2}\.\d{3}.*\n', '', text)
    # Strip position/alignment tags
    text = re.sub(r'<[^>]+>', '', text)
    # Strip cue numbers
    text = re.sub(r'^\d+\s*$', '', text, flags=re.MULTILINE)
    # Deduplicate overlapping lines
    lines = text.strip().split('\n')
    seen = set()
    unique = []
    for line in lines:
        stripped = line.strip()
        if stripped and stripped not in seen:
            seen.add(stripped)
            unique.append(stripped)
    return re.sub(r'\s+', ' ', ' '.join(unique)).strip()


_YT_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

# Safe YouTube video ID alphabet (base64url; real IDs are 11 chars, 1-64 permits
# synthetic/fallback IDs while blocking path separators, traversal dots, glob
# metacharacters, whitespace, control characters, and URL delimiters).
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_MAX_TRANSCRIPT_RESPONSE_BYTES = 5 * 1024 * 1024  # 5 MiB cap for watch HTML & VTT
_YT_TRANSCRIPT_EXACT_HOSTS = frozenset({"youtube.com", "video.google.com"})
_YT_TRANSCRIPT_SUFFIX_HOSTS = (".youtube.com", ".googlevideo.com", ".ytimg.com")
_YT_TRANSCRIPT_REDIRECT_POLICY = {
    "https_only": True,
    "require_public_syntax": True,
    "exact_hosts": sorted(_YT_TRANSCRIPT_EXACT_HOSTS),
    "suffix_hosts": list(_YT_TRANSCRIPT_SUFFIX_HOSTS),
    "allowed_ports": [443],
}
_STRICT_HOSTNAME_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)


def _is_valid_video_id(video_id: Any) -> bool:
    """Return True when ``video_id`` is a safe YouTube video identifier."""
    return isinstance(video_id, str) and bool(_VIDEO_ID_RE.fullmatch(video_id))


def _youtube_watch_url(video_id: str) -> str:
    """Build a canonical YouTube watch URL after strictly validating ``video_id``."""
    if not _is_valid_video_id(video_id):
        raise ValueError(f"invalid YouTube video_id: {video_id!r}")
    return f"https://www.youtube.com/watch?v={urllib.parse.quote(video_id, safe='')}"


def _is_allowed_youtube_transcript_url(url: str) -> bool:
    """Validate a YouTube watch or caption URL (and any redirect target)."""
    if not isinstance(url, str) or not url or url != url.strip():
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return False
    if not public_host.is_public_address_syntax(url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme.lower() != "https":
        return False
    if parts.username is not None or parts.password is not None:
        return False
    if "\\" in parts.netloc or port not in (None, 443):
        return False
    raw_host = parts.hostname or ""
    if not raw_host or not raw_host.isascii():
        return False
    host = raw_host[:-1].lower() if raw_host.endswith(".") else raw_host.lower()
    if len(host) > 253 or not _STRICT_HOSTNAME_RE.fullmatch(host):
        return False
    if public_host._parse_ip_literal(host) is not None:
        return False
    return host in _YT_TRANSCRIPT_EXACT_HOSTS or host.endswith(_YT_TRANSCRIPT_SUFFIX_HOSTS)


def _read_bounded_response(
    response: Any,
    max_bytes: int = _MAX_TRANSCRIPT_RESPONSE_BYTES,
) -> bytes:
    """Read at most ``max_bytes`` from an HTTP response object."""
    try:
        data = response.read(max_bytes + 1)
    except TypeError:
        # Minimal unit-test stubs implement read() without a size parameter.
        data = response.read()
    if not isinstance(data, (bytes, bytearray)):
        raise OSError("unexpected non-bytes HTTP response body")
    if len(data) > max_bytes:
        raise OSError(f"YouTube transcript response exceeded {max_bytes} bytes")
    return bytes(data)


def _read_transcript_url(req: urllib.request.Request, timeout: float) -> str:
    if not _is_allowed_youtube_transcript_url(req.full_url):
        raise urllib.error.URLError(
            f"refused disallowed YouTube transcript URL: {req.full_url!r}"
        )
    setattr(req, http._REDIRECT_GUARD_ATTR, _is_allowed_youtube_transcript_url)
    setattr(req, http._PUBLIC_ONLY_ATTR, True)
    setattr(req, bounded_get._REDIRECT_POLICY_ATTR, _YT_TRANSCRIPT_REDIRECT_POLICY)
    deadline = _lane_deadline()
    if deadline is None:
        with http.open_request(req, timeout) as response:
            raw = _read_bounded_response(response, _MAX_TRANSCRIPT_RESPONSE_BYTES)
            return raw.decode("utf-8", errors="replace")
    if deadline <= time.monotonic():
        raise TimeoutError("YouTube lane deadline passed")
    limit = _sc_spend_limit.get()
    _, body, error = bounded_get.get(
        req, timeout=timeout, deadline_monotonic=deadline,
        cancel=limit.cancel if limit else None, read_error_body=False,
        max_bytes=_MAX_TRANSCRIPT_RESPONSE_BYTES,
    )
    if error is not None:
        raise error
    if body is not None and len(body) > _MAX_TRANSCRIPT_RESPONSE_BYTES:
        raise OSError(
            f"YouTube transcript response exceeded {_MAX_TRANSCRIPT_RESPONSE_BYTES} bytes"
        )
    return (body or b"").decode("utf-8", errors="replace")


def _fetch_transcript_direct(
    video_id: str,
    timeout: int = 30,
    status: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Fetch YouTube transcript via direct HTTP without yt-dlp.

    Scrapes the watch page HTML for the captions track URL in
    ytInitialPlayerResponse, then fetches the VTT subtitle file.

    Args:
        video_id: YouTube video ID
        timeout: HTTP request timeout in seconds
        status: Optional dict mutated to record per-video signals. Sets
            ``status["no_caption_tracks"] = True`` when the player response
            confirms the uploader has no caption tracks (vs. fetch failure).

    Returns:
        Raw VTT text, or None if captions are unavailable.
    """
    if not _is_valid_video_id(video_id):
        _log(f"Direct transcript: refused invalid video_id {video_id!r}")
        return None
    watch_url = _youtube_watch_url(video_id)
    headers = {
        "User-Agent": _YT_USER_AGENT,
        "Accept-Language": "en-US,en;q=0.9",
    }

    # Step 1: Fetch the watch page HTML
    req = urllib.request.Request(watch_url, headers=headers)
    try:
        html = _read_transcript_url(req, timeout)
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, TimeoutError) as exc:
        _log(f"Direct transcript: failed to fetch watch page for {video_id}: {exc}")
        return None

    # Step 2: Extract captions URL from ytInitialPlayerResponse
    # YouTube embeds this as a JS variable in the page HTML
    match = re.search(
        r'ytInitialPlayerResponse\s*=\s*(\{.+?\})\s*;(?:\s*var\s|\s*<\/script>)',
        html,
    )
    if not match:
        # Fallback: try the JSON embedded in the script tag
        match = re.search(
            r'var\s+ytInitialPlayerResponse\s*=\s*(\{.+?\})\s*;',
            html,
        )
    if not match:
        _log(f"Direct transcript: no ytInitialPlayerResponse found for {video_id}")
        return None

    try:
        player_response = json.loads(match.group(1))
    except json.JSONDecodeError:
        _log(f"Direct transcript: failed to parse ytInitialPlayerResponse for {video_id}")
        return None
    if not isinstance(player_response, dict):
        return None

    # Navigate to caption tracks
    captions = player_response.get("captions") or {}
    renderer = captions.get("playerCaptionsTracklistRenderer") or {} if isinstance(captions, dict) else {}
    caption_tracks = renderer.get("captionTracks") or [] if isinstance(renderer, dict) else []
    if not isinstance(caption_tracks, list):
        caption_tracks = []
    caption_tracks = [track for track in caption_tracks if isinstance(track, dict)]

    if not caption_tracks:
        _log(f"Direct transcript: no caption tracks for {video_id}")
        if status is not None:
            status["no_caption_tracks"] = True
        return None

    # Find English track (prefer exact 'en', then any en variant, then first track)
    base_url = None
    for track in caption_tracks:
        lang = track.get("languageCode", "")
        if lang == "en":
            base_url = track.get("baseUrl")
            break
    if not base_url:
        for track in caption_tracks:
            lang = track.get("languageCode", "")
            if isinstance(lang, str) and lang.startswith("en"):
                base_url = track.get("baseUrl")
                break
    if not base_url:
        # Fall back to first available track
        base_url = caption_tracks[0].get("baseUrl")
    if not isinstance(base_url, str) or not base_url:
        _log(f"Direct transcript: no baseUrl in caption tracks for {video_id}")
        return None
    if not _is_allowed_youtube_transcript_url(base_url):
        _log(f"Direct transcript: refused disallowed caption baseUrl for {video_id}: {base_url!r}")
        return None

    # Step 3: Fetch the VTT subtitle file
    parsed_base = urllib.parse.urlsplit(base_url)
    clean_base = urllib.parse.urlunsplit(parsed_base._replace(fragment=""))
    sep = "&" if "?" in clean_base else "?"
    vtt_url = f"{clean_base}{sep}fmt=vtt"
    if not _is_allowed_youtube_transcript_url(vtt_url):
        _log(f"Direct transcript: refused disallowed VTT URL for {video_id}")
        return None
    vtt_req = urllib.request.Request(vtt_url, headers=headers)
    try:
        vtt_text = _read_transcript_url(vtt_req, timeout)
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, TimeoutError) as exc:
        _log(f"Direct transcript: failed to fetch VTT for {video_id}: {exc}")
        return None

    if not vtt_text or not vtt_text.strip():
        return None

    return vtt_text


def _fetch_transcript_ytdlp_via_ssh(
    video_id: str,
    ssh_host: str,
    *,
    abort_if_blocked: bool = False,
) -> Optional[str]:
    """Fetch transcript via yt-dlp on a remote SSH host (mktemp + cat pipeline)."""
    if not _SSH_HOST_ALIAS_RE.match(ssh_host) or not _is_valid_video_id(video_id):
        return None
    url = _youtube_watch_url(video_id)
    quoted_url = shlex.quote(url)
    sub_langs = shlex.quote(_ytdlp_request_langs())
    client = _ytdlp_player_client()
    extractor = (
        f"--extractor-args {shlex.quote(f'youtube:player_client={client}')} "
        if client
        else ""
    )
    proxy = _ytdlp_proxy()
    proxy_flag = f"--proxy {shlex.quote(proxy)} " if proxy else ""
    remote_script = (
        "set -e; "
        "TMPD=$(mktemp -d); "
        "YTDLP_RC=0; "
        "yt-dlp --ignore-config --no-cookies-from-browser "
        f"{extractor}"
        f"{proxy_flag}"
        f"--write-subs --write-auto-subs --sub-lang {sub_langs} --sub-format vtt "
        "--skip-download --no-warnings "
        f'-o "$TMPD/%(id)s" -- {quoted_url} >/dev/null || YTDLP_RC=$?; '
        'VTT=$(find "$TMPD" -maxdepth 1 -name "*.vtt" 2>/dev/null | head -1); '
        '[ -n "$VTT" ] && cat "$VTT"; '
        'rm -rf "$TMPD"; exit "$YTDLP_RC"'
    )
    cmd = ["ssh", "-o", "BatchMode=yes", "--", ssh_host, remote_script]
    try:
        result = _run_ytdlp(cmd, timeout=45, abort_if_blocked=abort_if_blocked)
    except subproc.SubprocTimeout:
        _log(f"SSH yt-dlp transcript timed out for {video_id} via {ssh_host!r}")
        return None
    except FileNotFoundError:
        _log("ssh executable not found; cannot route transcript fetch")
        return None
    out = result.stdout or ""
    if not out.strip().startswith("WEBVTT"):
        if result.returncode != 0 and result.stderr:
            first_line = result.stderr.strip().splitlines()[0]
            _log(
                f"SSH yt-dlp transcript via {ssh_host!r} failed for "
                f"{video_id} (rc={result.returncode}): {first_line}"
            )
        return None
    return out


def _ytdlp_sub_langs() -> str:
    """Caption languages to try, from LAST30DAYS_YT_SUB_LANGS (default en,es,pt)."""
    raw = os.environ.get("LAST30DAYS_YT_SUB_LANGS", "").strip()
    if not raw:
        return "en,es,pt"
    return ",".join(code.strip().lower() for code in raw.split(",") if code.strip()) or "en,es,pt"


def _ytdlp_request_langs() -> str:
    """The ``--sub-lang`` value: every configured ``<lang>-orig``, then the plain codes.

    Auto-dubbed videos expose the original-speech auto track as
    ``<lang>-orig``, and their plain ``<lang>`` tracks are translations that
    can 429 every time while ``-orig`` downloads (#1314). yt-dlp downloads
    languages in order and stops at the first error, so every ``-orig`` track
    comes before any plain code: a Spanish video dubbed into English must
    reach ``es-orig`` before the translated ``en`` can fail. The partial-VTT
    salvage keeps the ``-orig`` file when a plain track then fails. yt-dlp
    skips languages a video does not have, so non-dubbed videos are
    unaffected. A code configured as ``-orig`` stays original-only.
    """
    codes = _ytdlp_sub_langs().split(",")
    originals = [code if code.endswith("-orig") else f"{code}-orig" for code in codes]
    plain = [code for code in codes if not code.endswith("-orig")]
    return ",".join(dict.fromkeys(originals + plain))


def _transcript_fast_timeout() -> float:
    """Return the keyed-run yt-dlp timeout, preserving the 12s default."""
    return _env_positive_float(
        "LAST30DAYS_YT_TRANSCRIPT_FAST_TIMEOUT",
        float(_TRANSCRIPT_FAST_TIMEOUT),
    )


def _transcript_fast_attempts() -> int:
    """Return keyed-run yt-dlp attempts before the SC rescue (default 1, #1316)."""
    raw = os.environ.get("LAST30DAYS_YT_TRANSCRIPT_FAST_ATTEMPTS", "").strip()
    try:
        value = int(raw)
    except ValueError:
        return 1
    return value if value > 0 else 1

def _pick_ytdlp_vtt(video_id: str, temp_dir: str, priority: List[str]) -> Optional[Path]:
    """Return the best on-disk VTT match for video_id, preferring priority order."""
    if not _is_valid_video_id(video_id):
        return None
    base_dir = Path(temp_dir).resolve()
    escaped = glob.escape(video_id)
    # Require a dot separator after video_id so prefix IDs like YT1 cannot match YT10.en.vtt.
    raw_matches = list(base_dir.glob(f"{escaped}.*.vtt"))
    exact_vtt = base_dir / f"{video_id}.vtt"
    if exact_vtt.exists():
        raw_matches.append(exact_vtt)
    matches: List[Path] = []
    seen_paths: Set[Path] = set()
    for candidate in raw_matches:
        if candidate.is_symlink():
            continue
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if resolved.parent != base_dir or not resolved.is_file():
            continue
        if resolved not in seen_paths:
            seen_paths.add(resolved)
            matches.append(resolved)
    if not matches:
        return None
    # A configured "en-orig" ranks as "en": files are matched by base code.
    priority_index: Dict[str, int] = {}
    for code in priority:
        priority_index.setdefault(code.removesuffix("-orig"), len(priority_index))

    def rank(p: Path) -> Tuple[int, int]:
        stem = p.stem
        suffix = stem[len(video_id) + 1:] if stem.startswith(video_id + ".") else ""
        code = suffix.split("-")[0].split(".")[0]
        # Within one language, a plain track that downloaded wins: it is the
        # uploaded subtitle when one exists, and otherwise the same speech
        # recognition as -orig. The -orig file is the fallback for when the
        # plain track 429s (#1314).
        return (priority_index.get(code, len(priority_index)), 1 if suffix.endswith("-orig") else 0)

    return sorted(matches, key=rank)[0]


def _transcript_backoff(video_id: str, attempt: int) -> float:
    """Backoff seconds before a transcript retry.

    Staggered per-video (a sub-second offset derived from the id) so parallel
    workers don't retry in lockstep and re-trip YouTube's limiter.
    """
    offset = (sum(ord(c) for c in video_id) % 1000) / 1000.0  # 0.0–1.0s
    return _TRANSCRIPT_BACKOFF_BASE * (attempt + 1) + offset


def _wait_for_transcript_retry(video_id: str, attempt: int) -> bool:
    delay = _transcript_backoff(video_id, attempt)
    remaining = _lane_seconds_left()
    if remaining is not None and delay >= remaining:
        return False
    limit = _sc_spend_limit.get()
    if limit is not None and limit.cancel is not None:
        return not limit.cancel.wait(delay)
    time.sleep(delay)
    return True


def _read_vtt(video_id: str, temp_dir: str) -> Optional[str]:
    """Return the VTT text yt-dlp wrote for ``video_id``, or None if absent."""
    vtt_path = _pick_ytdlp_vtt(video_id, temp_dir, _ytdlp_sub_langs().split(","))
    if vtt_path is None:
        return None

    try:
        return vtt_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _fetch_transcript_ytdlp(
    video_id: str,
    temp_dir: str,
    status: Optional[Dict[str, Any]] = None,
    fast_fail: bool = False,
) -> Optional[str]:
    """Fetch transcript using yt-dlp (original implementation).

    Args:
        video_id: YouTube video ID
        temp_dir: Temporary directory for subtitle files
        status: Optional dict mutated to record a yt-dlp failure reason
            (``status["ytdlp_error"]``) so the caller can tell a real fetch
            error (rate-limit / bot-check / network / timeout) apart from a
            video that genuinely has no captions, and skip the misleading
            "no captions found" log + the YouTube-blocked HTTP fallback.
        fast_fail: When True, a ScrapeCreators fallback is available, so a
            transient failure (429 / bot-gate) should fail over fast rather
            than retry into the same rate limit. Collapses to a single attempt
            (``LAST30DAYS_YT_TRANSCRIPT_FAST_ATTEMPTS`` raises it) with a
            shorter per-attempt timeout. The slow thing in a run is
            yt-dlp retrying, not the fast SC fetch, so this is what keeps
            "yt-dlp first" from reintroducing the multi-minute hang.

    Returns:
        Raw VTT text, or None if no captions are available or the fetch failed.
        On a hard (non-no-caption) failure, sets ``status["ytdlp_error"]``.
    """
    if not _is_valid_video_id(video_id):
        _log(f"yt-dlp transcript: refused invalid video_id {video_id!r}")
        return None
    watch_url = _youtube_watch_url(video_id)
    cmd = [
        "yt-dlp",
        "--ignore-config",
        "--no-cookies-from-browser",
        # --write-subs: a video with uploaded subtitles and no auto track
        # otherwise exits 0 with no file and falls through to paid SC (#1313).
        # yt-dlp prefers the uploaded track when both exist for a language.
        "--write-subs",
        "--write-auto-subs",
        "--sub-lang", _ytdlp_request_langs(),
        "--sub-format", "vtt",
        "--skip-download",
        "--no-warnings",
        "-o", f"{temp_dir}/%(id)s",
        "--",
        watch_url,
    ]
    cmd = _inject_youtube_player_client(cmd)
    proxy = _ytdlp_proxy()
    if proxy:
        cmd = _append_ytdlp_option(cmd, ["--proxy", proxy])

    timeout = _transcript_fast_timeout() if fast_fail else _TRANSCRIPT_TIMEOUT
    attempts = _transcript_fast_attempts() if fast_fail else _TRANSCRIPT_MAX_RETRIES + 1
    last_reason: Optional[str] = None
    for attempt in range(attempts):
        try:
            result = _run_ytdlp(
                cmd, timeout=timeout, abort_if_blocked=fast_fail,
            )
        except subproc.SubprocTimeout as exc:
            if "lane deadline" in str(exc).lower():
                last_reason = "lane deadline reached"
                _log(
                    f"yt-dlp transcript for {video_id} hit the lane deadline "
                    f"(attempt {attempt + 1}/{attempts})"
                )
            else:
                last_reason = f"timed out after {timeout}s"
                _log(f"yt-dlp transcript timed out after {timeout}s for {video_id} "
                     f"(attempt {attempt + 1}/{attempts})")
            # yt-dlp downloads requested languages sequentially. A timeout can
            # therefore leave a complete first-choice VTT on disk; keep it
            # instead of spending a ScrapeCreators fallback credit.
            partial_vtt = _read_vtt(video_id, temp_dir)
            if partial_vtt is not None:
                return partial_vtt
            if attempt < attempts - 1 and _wait_for_transcript_retry(video_id, attempt):
                continue
            break
        except FileNotFoundError:
            # yt-dlp binary missing — not transient, not retryable.
            if status is not None:
                status["ytdlp_error"] = "yt-dlp not found"
            return None

        if result.returncode == 0:
            vtt = _read_vtt(video_id, temp_dir)
            if vtt is not None:
                return vtt
            # Exit 0 with no file == the uploader has no matching captions.
            # Genuine no-captions: return quietly (caller may still try direct).
            return None

        # Non-zero exit, but yt-dlp may have written a usable VTT before the
        # failing language errored. With the default `--sub-lang en,es,pt`, an
        # English video fetches `en` fine, then `es`/`pt` hit a 429 and yt-dlp
        # exits non-zero — yet the `en` track is already on disk. A partial
        # success is still a real transcript, so salvage any VTT before
        # classifying this as an error (and, worse, retrying straight back into
        # the same rate limit). This is the root cause of the 0/N transcript
        # runs reported when every video had captions.
        partial_vtt = _read_vtt(video_id, temp_dir)
        if partial_vtt is not None:
            return partial_vtt

        # Non-zero exit == a real error worth classifying & surfacing.
        stderr = (result.stderr or "").strip()
        snippet = (stderr.splitlines()[-1][:200] if stderr
                   else f"exit {result.returncode}")
        if _NO_CAPTION_RE.search(stderr):
            # yt-dlp can exit non-zero when the requested language is absent.
            # Treat as genuine no-captions, not an error worth retrying.
            return None
        last_reason = snippet
        if (
            _TRANSIENT_RE.search(stderr) and attempt < attempts - 1
            and _wait_for_transcript_retry(video_id, attempt)
        ):
            _log(f"yt-dlp transcript transient failure for {video_id} "
                 f"(attempt {attempt + 1}/{attempts}): {snippet}")
            continue
        # Non-transient, or retries exhausted — surface the real reason.
        _log(f"yt-dlp transcript failed for {video_id} "
             f"(exit {result.returncode}): {snippet}")
        break

    if status is not None and last_reason is not None:
        status["ytdlp_error"] = last_reason
    return None


def _should_try_sc_transcript(status: Optional[Dict[str, Any]]) -> bool:
    """Whether to spend a ScrapeCreators credit after the keyless cascade failed.

    Skip when the keyless path *proved* the uploader has no caption track
    (``no_caption_tracks``): SC would also return nothing, so a credit would be
    wasted. A transient hard failure (``ytdlp_error``: 429 / bot-gate / timeout)
    is a false negative, so SC is worth trying.
    """
    st = status or {}
    return not st.get("no_caption_tracks")


class _RescueBudget:
    """Thread-safe cap on successful SC transcript rescues in one batch.

    A call reserves a slot before it is made and settles it afterwards: a
    transcript fills the slot, an empty result frees it. While every open slot
    is held by a call still in flight, other workers wait for one to settle
    instead of skipping their video, so a miss never leaves the target short.
    """

    def __init__(self, limit: int):
        self._limit = limit
        self._filled = 0
        self._pending = 0
        self._cond = threading.Condition()

    def reserve(self) -> bool:
        with self._cond:
            while self._filled < self._limit and self._filled + self._pending >= self._limit:
                self._cond.wait()
            if self._filled >= self._limit:
                return False
            self._pending += 1
            return True

    def settle(self, filled: bool) -> None:
        with self._cond:
            self._pending -= 1
            if filled:
                self._filled += 1
            self._cond.notify_all()


def fetch_transcript(
    video_id: str,
    temp_dir: str,
    status: Optional[Dict[str, Any]] = None,
    token: Optional[str] = None,
    rescue_budget: Optional[_RescueBudget] = None,
) -> Optional[str]:
    """Fetch auto-generated transcript for a YouTube video.

    Uses yt-dlp when available (preferred, more robust). Falls back to
    direct HTTP transcript fetching when yt-dlp is not installed, and finally
    to the ScrapeCreators transcript endpoint when a key is present and the
    keyless cascade comes back empty.

    Args:
        video_id: YouTube video ID
        temp_dir: Temporary directory for subtitle files
        status: Optional dict mutated by the direct-HTTP path to record
            per-video signals like ``no_caption_tracks``. Used to surface a
            captions-disabled count so the quality nudge avoids false-positive
            "stale yt-dlp" flags.
        token: Optional ScrapeCreators API key. When present, yt-dlp fails over
            fast (see ``_fetch_transcript_ytdlp`` ``fast_fail``) and a true hard
            failure falls back to the SC transcript endpoint. A credit is only
            spent on a genuine yt-dlp failure, never on success and never on a
            video proven to have no captions. None preserves keyless behavior.
        rescue_budget: Optional cap shared across a batch. A rescue reserves a
            slot before the paid call and keeps it only when it returns a
            transcript; once the cap is filled the video stays without one.

    Returns:
        Plaintext transcript string, or None if no captions available.
    """
    if not _is_valid_video_id(video_id):
        _log(f"Refused invalid YouTube video_id: {video_id!r}")
        return None
    raw_vtt = None
    skip_ytdlp = False
    ssh_host = _ytdlp_ssh_host()
    # A bot-check or 429 already happened in this search. More yt-dlp calls
    # hit the same wall, so a keyed run goes straight to ScrapeCreators.
    # With no key, every video still tries yt-dlp. Workers that queued for a
    # slot before the flag flipped raise _YtdlpBlocked once the slot is free.
    if token and _youtube_transcripts_blocked():
        skip_ytdlp = True
    elif ssh_host and is_ytdlp_installed():
        try:
            if token:
                raw_vtt = _fetch_transcript_ytdlp_via_ssh(
                    video_id, ssh_host, abort_if_blocked=True,
                )
            else:
                raw_vtt = _fetch_transcript_ytdlp_via_ssh(video_id, ssh_host)
        except _YtdlpBlocked:
            skip_ytdlp = True
        else:
            if not raw_vtt:
                if token and _youtube_transcripts_blocked():
                    skip_ytdlp = True
                else:
                    _log(f"SSH yt-dlp transcript failed for {video_id}, trying direct HTTP fallback")
                    raw_vtt = _fetch_transcript_direct(video_id, status=status)
    elif is_ytdlp_installed():
        try:
            raw_vtt = _fetch_transcript_ytdlp(
                video_id, temp_dir, status=status, fast_fail=bool(token),
            )
        except _YtdlpBlocked:
            skip_ytdlp = True
        else:
            if not raw_vtt:
                ytdlp_error = (status or {}).get("ytdlp_error")
                if ytdlp_error:
                    # Hard failure (429 / bot-gate / timeout). The direct-HTTP
                    # fallback is also YouTube-blocked, so skip it and let the
                    # ScrapeCreators fallback below handle it when a key is present.
                    # A 429 or bot-check also stops later videos in this search
                    # from starting another yt-dlp call.
                    _note_youtube_block(ytdlp_error)
                    _log(f"Transcript fetch failed for {video_id}: {ytdlp_error}")
                else:
                    _log(f"yt-dlp found no captions for {video_id}, trying direct HTTP fallback")
                    raw_vtt = _fetch_transcript_direct(video_id, status=status)
    else:
        _log("yt-dlp not installed, using direct HTTP transcript fetch")
        raw_vtt = _fetch_transcript_direct(video_id, status=status)

    if skip_ytdlp:
        _log(
            f"Skipping yt-dlp transcript for {video_id} after a YouTube "
            f"bot-check or rate limit"
        )

    if raw_vtt:
        transcript = _clean_vtt(raw_vtt)
        # Truncate to max words
        words = transcript.split()
        if len(words) > TRANSCRIPT_MAX_WORDS:
            transcript = ' '.join(words[:TRANSCRIPT_MAX_WORDS]) + '...'
        return transcript if transcript else None

    # Keyless cascade produced nothing. When a ScrapeCreators key is present and
    # the video was not proven caption-less, fall back to the SC transcript
    # endpoint (fetched server-side: no 429, cookies, or PO tokens). Returns
    # already-cleaned, word-capped plaintext.
    if (
        token
        and _should_try_sc_transcript(status)
        and not _lane_out_of_time()
        and (rescue_budget is None or rescue_budget.reserve())
    ):
        sc_transcript = None
        try:
            sc_transcript = _sc_fetch_transcript(video_id, token)
        finally:
            if rescue_budget is not None:
                rescue_budget.settle(bool(sc_transcript))
        if sc_transcript:
            # The keyless cascade (yt-dlp / direct HTTP) already logged its
            # failure above. Without this line that failure is the last thing
            # printed for this video, and the batch summary in
            # fetch_transcripts_parallel() counts it as a plain success —
            # making a rate-limited/bot-gated run look like nothing went
            # wrong. Log the rescue and flag it in `status` so the summary
            # can report it explicitly instead of masking it (#831).
            _log(f"ScrapeCreators transcript fallback rescued {video_id} "
                 f"after the keyless fetch cascade failed")
            if status is not None:
                status["sc_rescued"] = True
            return sc_transcript

    _log(f"No transcript available for {video_id}")
    return None


def fetch_transcripts_parallel(
    video_ids: List[str],
    max_workers: int = 5,
    out_captions_disabled: Optional[Set[str]] = None,
    token: Optional[str] = None,
    max_sc_rescues: Optional[int] = None,
) -> Dict[str, Optional[str]]:
    """Fetch transcripts for multiple videos in parallel.

    Args:
        video_ids: List of YouTube video IDs
        max_workers: Max parallel fetches
        out_captions_disabled: Optional set mutated to record video_ids whose
            uploader confirmed no caption tracks (vs. transient fetch failures).
            Backward-compatible: callers that don't care can omit.
        token: Optional ScrapeCreators API key, threaded to each
            ``fetch_transcript`` so the per-video SC fallback activates on
            yt-dlp failure. None preserves keyless behavior.
        max_sc_rescues: Cap on successful SC rescues across the batch,
            normally the transcript target. Callers try up to 3x the target so
            free fetches have headroom; without a cap every yt-dlp failure in
            that headroom was a paid call. None = no cap.

    Returns:
        Dict mapping video_id to transcript text (or None). A video still
        fetching when the lane ran out of time has no entry.
    """
    with _youtube_block_scope():
        return _fetch_transcripts_parallel(
            video_ids,
            max_workers=max_workers,
            out_captions_disabled=out_captions_disabled,
            token=token,
            max_sc_rescues=max_sc_rescues,
        )


def _fetch_transcripts_parallel(
    video_ids: List[str],
    max_workers: int = 5,
    out_captions_disabled: Optional[Set[str]] = None,
    token: Optional[str] = None,
    max_sc_rescues: Optional[int] = None,
) -> Dict[str, Optional[str]]:
    if not video_ids:
        return {}
    rescue_budget = _RescueBudget(max_sc_rescues) if max_sc_rescues is not None else None

    _log(f"Fetching transcripts for {len(video_ids)} videos")

    results = {}
    statuses: Dict[str, Dict[str, Any]] = {vid: {} for vid in video_ids}
    unfinished: List[str] = []
    seconds_left = _lane_seconds_left()
    # A yt-dlp child killed at the lane deadline can still be writing here.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
        executor = ThreadPoolExecutor(max_workers=max_workers)
        try:
            futures = {}
            for idx, vid in enumerate(video_ids):
                vid_dir = os.path.join(temp_dir, f"v{idx}")
                os.makedirs(vid_dir, exist_ok=True)
                fut = http.submit_with_context(
                    executor, fetch_transcript, vid, vid_dir, statuses[vid], token,
                    rescue_budget=rescue_budget,
                )
                futures[fut] = vid
            try:
                for future in as_completed(
                    futures, timeout=None if seconds_left is None else max(0.0, seconds_left),
                ):
                    vid = futures[future]
                    try:
                        results[vid] = future.result()
                    except OSError as exc:
                        _log(f"Transcript fetch error for {vid}: {exc}")
                        results[vid] = None
                    except Exception as exc:
                        _log(f"Unexpected transcript error for {vid}: {type(exc).__name__}: {exc}")
                        results[vid] = None
            except FuturesTimeout:
                unfinished = [vid for future, vid in futures.items() if vid not in results]
                _log(f"Stopped waiting for {len(unfinished)} transcripts: the lane is out of time")
        finally:
            executor.shutdown(wait=not unfinished, cancel_futures=bool(unfinished))

    if out_captions_disabled is not None:
        for vid, st in statuses.items():
            if st.get("no_caption_tracks"):
                out_captions_disabled.add(vid)

    got = sum(1 for v in results.values() if v)
    errors = sum(1 for v in results.values() if v is None)
    # `got` includes videos that only succeeded because the ScrapeCreators
    # fallback rescued a failed keyless fetch — yt-dlp when available, or the
    # direct HTTP path alone (see fetch_transcript()). Folding
    # those into a bare "M failed" count previously made a fully rate-limited
    # yt-dlp run — every fetch failing, silently saved by the fallback — read
    # as "0 failed", with no trace of the fallback ever having fired (#831).
    # Surface the split so the summary can't misrepresent a masked failure
    # as a clean success.
    sc_rescued = sum(1 for st in statuses.values() if st.get("sc_rescued"))
    _add_transcript_fetch_stats(sc_rescued=sc_rescued)
    if sc_rescued:
        _log(f"Got transcripts for {got}/{len(video_ids)} videos "
             f"({errors} failed, {sc_rescued} rescued via ScrapeCreators fallback)")
    else:
        _log(f"Got transcripts for {got}/{len(video_ids)} videos ({errors} failed)")
    return results


def backfill_transcripts(
    items: List[Any], topic: str = "", depth: str = "default",
    token: Optional[str] = None, entity_count: int = 1,
) -> None:
    """Second-pass transcript fetch for finalized items that lack one (#542).

    ``token`` is the optional ScrapeCreators key, threaded to
    ``fetch_transcripts_parallel`` so the SC fallback covers backfill survivors
    that yt-dlp can't fetch. None preserves keyless behavior.
    """
    limit = comparison_share(
        TRANSCRIPT_LIMITS.get(depth, TRANSCRIPT_LIMITS["default"]), entity_count,
    )
    if limit <= 0 or not items or not is_ytdlp_installed():
        return
    have = sum(
        1 for it in items
        if it.metadata.get("transcript_highlights") or it.metadata.get("transcript_snippet")
    )
    need = limit - have
    if need <= 0:
        return
    missing = [
        it for it in items
        if it.item_id
        and not it.metadata.get("transcript_highlights")
        and not it.metadata.get("transcript_snippet")
        and not it.metadata.get("captions_disabled")
    ]
    attempts = missing[: need * 3]
    if not attempts:
        return
    _log(f"Backfilling transcripts for {len(attempts)} finalized videos (target: {need})")
    captions_disabled: Set[str] = set()
    with _youtube_block_scope() as block:
        transcripts = fetch_transcripts_parallel(
            [it.item_id for it in attempts],
            out_captions_disabled=captions_disabled,
            token=token,
            max_sc_rescues=need,
        )
    # A bot check here is a network loss like one in the search pass, so the
    # footer gives the bot-check advice rather than "upgrade yt-dlp".
    if block.tripped:
        _add_transcript_fetch_stats(blocked=1)
    for it in attempts:
        if it.item_id in captions_disabled:
            it.metadata["captions_disabled"] = True
            continue
        transcript = transcripts.get(it.item_id)
        if not transcript:
            continue
        it.metadata["transcript_snippet"] = transcript
        highlights = extract_transcript_highlights(transcript, topic)
        if highlights:
            it.metadata["transcript_highlights"] = highlights
        if not it.snippet:
            it.snippet = " ".join(transcript.split()[:80])


def _transcript_candidate_sort_key(item: dict) -> tuple:
    """Sort key for transcript candidate selection.

    Combines views with recency so that recent videos (which survive
    strict_recent freshness pruning) are prioritised over old high-view
    videos whose transcripts would be discarded downstream.
    """
    views = item.get("engagement", {}).get("views", 0) or 0
    recency = dates.recency_score(item.get("date", ""))
    return (views, recency)


def _prefer_search_error(current: Optional[str], new: str) -> str:
    """Keep the most actionable search failure across multi-query merges."""
    if current is None:
        return new
    priority = ("timed out", "timeout", "429", "bot")

    def _rank(text: str) -> int:
        lower = text.lower()
        for index, marker in enumerate(priority):
            if marker in lower:
                return index
        return len(priority)

    return new if _rank(new) < _rank(current) else current


def search_and_transcribe(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: Optional[str] = None,
    freshness_mode: Optional[str] = None,
    entity_count: int = 1,
) -> Dict[str, Any]:
    """Full YouTube search: find videos, then fetch transcripts for top results.

    Uses expand_youtube_queries() to generate multiple search queries,
    runs yt-dlp for each, and merges/deduplicates results by video ID.

    Args:
        topic: Search topic
        from_date: Start date (YYYY-MM-DD)
        to_date: End date (YYYY-MM-DD)
        depth: 'quick', 'default', or 'deep'
        token: Optional ScrapeCreators key for the per-video transcript
            fallback (threaded to fetch_transcripts_parallel).
        freshness_mode: Plan freshness mode, threaded to search_youtube().
        entity_count: Comparison entities sharing the yt-dlp slots; each
            gets ``comparison_share`` of the queries and transcripts.

    Returns:
        Dict with 'items' list. Each item has a 'transcript_snippet' field.
    """
    with _youtube_block_scope():
        return _search_and_transcribe(
            topic, from_date, to_date, depth, token, freshness_mode, entity_count,
        )


def _search_and_transcribe(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: Optional[str] = None,
    freshness_mode: Optional[str] = None,
    entity_count: int = 1,
) -> Dict[str, Any]:
    # Step 1: Multi-query search — run yt-dlp for each expanded query.
    # Leave a reserve for transcripts: another full search is not worth
    # starting once the lane has less than that left.
    transcript_limit = comparison_share(
        TRANSCRIPT_LIMITS.get(depth, TRANSCRIPT_LIMITS["default"]), entity_count,
    )
    reserve = _transcript_search_reserve(transcript_limit)
    queries = expand_youtube_queries(topic, depth, entity_count)
    seen_ids: Set[str] = set()
    items: List[Dict[str, Any]] = []
    search_error: Optional[str] = None
    skipped_queries = 0
    for done_queries, q in enumerate(queries):
        if items and _lane_out_of_time():
            skipped_queries = len(queries) - done_queries
            _log(f"Skipping {skipped_queries} YouTube searches: the lane is out of time")
            break
        if items and _lane_under_transcript_reserve(reserve):
            held = len(queries) - done_queries
            seconds_left = _lane_seconds_left() or 0.0
            _log(
                f"Skipping {held} YouTube searches: {seconds_left:.0f}s left, "
                f"under the {reserve:.0f}s transcript reserve"
            )
            break
        search_result = search_youtube(
            q, from_date, to_date, depth, freshness_mode=freshness_mode,
        )
        err = search_result.get("error")
        if err:
            search_error = _prefer_search_error(search_error, str(err))
            _note_youtube_block(str(err))
        for item in search_result.get("items", []):
            vid = item.get("video_id", "")
            if vid and vid not in seen_ids:
                seen_ids.add(vid)
                items.append(item)

    # Sort merged results by views descending
    items.sort(key=lambda x: x.get("engagement", {}).get("views") or 0, reverse=True)

    if not items:
        result = {"items": [], **({"error": search_error} if search_error else {})}
        if _lane_out_of_time():
            result["out_of_time"] = "no search finished before the stream deadline"
        return result

    # Step 2: Fetch transcripts for top videos.
    # Sort candidates by a combination of views and recency so that recent
    # videos (which survive strict_recent pruning) are not starved of
    # transcript budget by older high-view-count outliers.
    # Try more candidates than the limit because some videos (music videos,
    # short clips) lack captions. Attempt up to 3x the limit so we have a
    # good chance of reaching the target number of successful transcripts.
    transcripts: Dict[str, Optional[str]] = {}
    captions_disabled_ids: Set[str] = set()
    unfinished_ids: Set[str] = set()
    if transcript_limit > 0:
        attempt_count = min(len(items), transcript_limit * 3)
        transcript_candidates = sorted(
            items, key=_transcript_candidate_sort_key, reverse=True,
        )
        candidate_ids = [item["video_id"] for item in transcript_candidates[:attempt_count]]
        _log(f"Fetching transcripts for up to {attempt_count} videos (target: {transcript_limit}): {candidate_ids}")
        transcripts = fetch_transcripts_parallel(
            candidate_ids, out_captions_disabled=captions_disabled_ids,
            token=token, max_sc_rescues=transcript_limit,
        )
        unfinished_ids = {vid for vid in candidate_ids if vid not in transcripts}
        # Record fetch outcomes (captions-disabled videos can never succeed,
        # and unfinished ones never ran to an answer, so neither counts as a
        # failure) for the stale-yt-dlp nudge.
        finished_ids = [vid for vid in candidate_ids if vid not in unfinished_ids]
        _add_transcript_fetch_stats(
            attempts=len(finished_ids),
            failures=sum(
                1 for vid in finished_ids
                if not transcripts.get(vid) and vid not in captions_disabled_ids
            ),
            target=transcript_limit,
            blocked=int(_youtube_transcripts_blocked()),
        )
    else:
        _log(f"Transcript limit is 0 for depth={depth}, skipping transcript fetch")

    # Step 3: Attach transcripts and extract highlights. Mark captions_disabled
    # so quality_nudge can subtract those videos from the degraded-ratio
    # denominator (uploader-disabled captions can never produce a transcript;
    # counting them was producing false-positive stale-yt-dlp nudges).
    core_topic = _extract_core_subject(topic)
    for item in items:
        vid = item["video_id"]
        transcript = transcripts.get(vid)
        item["transcript_snippet"] = transcript or ""
        item["transcript_highlights"] = extract_transcript_highlights(
            transcript or "", core_topic,
        )
        item["captions_disabled"] = vid in captions_disabled_ids

    result: Dict[str, Any] = {"items": items}
    if search_error:
        # Partial coverage: some queries succeeded; keep the failure visible so
        # source_status becomes partial/timeout rather than a quiet OK.
        result["error"] = search_error
    cut = []
    if skipped_queries:
        cut.append(f"skipped {skipped_queries} of {len(queries)} searches")
    if unfinished_ids:
        cut.append(f"left {len(unfinished_ids)} of {len(candidate_ids)} transcript fetches unfinished")
    if cut:
        result["out_of_time"] = f"{' and '.join(cut)} to return before the stream deadline"
    elif _lane_out_of_time():
        # Transcript fetches that hit the deadline answer None instead of
        # going missing, so the deadline itself is the signal.
        result["out_of_time"] = "reached the stream deadline while fetching transcripts"
    return result


def parse_youtube_response(response: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse YouTube search response to normalized format.

    Returns:
        List of item dicts ready for normalization.
    """
    return response.get("items", [])


# ---------------------------------------------------------------------------
# ScrapeCreators YouTube API support
# ---------------------------------------------------------------------------

SCRAPECREATORS_YT_BASE = "https://api.scrapecreators.com/v1/youtube"


def _sc_yt_base() -> str:
    if SCRAPECREATORS_YT_BASE != "https://api.scrapecreators.com/v1/youtube":
        return SCRAPECREATORS_YT_BASE
    from . import env
    return f"{env.get_scrapecreators_base_url()}/v1/youtube"


def _total_engagement(item: Dict[str, Any]) -> int:
    """Combined engagement score for ranking which videos to enrich."""
    eng = item.get("engagement", {})
    views = eng.get("views", 0) or 0
    likes = eng.get("likes", 0) or 0
    comments = eng.get("comments", 0) or 0
    return views + likes + comments


def enrich_with_comments(
    items: List[Dict[str, Any]],
    token: str,
    max_videos: int = 3,
    max_comments: int = 5,
    entity_count: int = 1,
) -> List[Dict[str, Any]]:
    """Enrich top YouTube videos with comment data from ScrapeCreators.

    For the top N videos by engagement, fetches comments via the SC API
    and attaches them as a ``top_comments`` field on each item.

    Args:
        items: YouTube items from search_and_transcribe() or search_youtube_sc()
        token: ScrapeCreators API key
        max_videos: How many videos to enrich with comments
        max_comments: Max comments to keep per video
        entity_count: Comparison entities sharing the yt-dlp slots; each
            enriches ``comparison_share`` of ``max_videos``.

    Returns:
        Items list (mutated in place) with top_comments added to enriched items.
    """
    max_videos = comparison_share(max_videos, entity_count)
    if not items or max_videos <= 0:
        return items
    # yt-dlp needs no key, so an empty token is only fatal when it is absent too.
    if not token and not is_ytdlp_installed():
        return items

    ranked = sorted(items, key=_total_engagement, reverse=True)
    top_items = ranked[:max_videos]
    _log(f"Enriching comments for {len(top_items)} YouTube videos")

    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _enrich_one(item: dict) -> bool:
        video_id = item.get("video_id", "")
        if not video_id:
            return False
        try:
            comments = _fetch_video_comments(video_id, token, max_comments)
            if comments:
                item["top_comments"] = comments
                return True
        except Exception as exc:
            _log(f"Comment enrichment failed for {video_id}: {exc}")
        return False

    enriched_count = 0
    with ThreadPoolExecutor(max_workers=min(4, len(top_items))) as executor:
        futures = {http.submit_with_context(executor, _enrich_one, item): item for item in top_items}
        for future in as_completed(futures):
            if future.result():
                enriched_count += 1

    _log(f"Enriched {enriched_count}/{len(top_items)} videos with comments")
    return items


def _ytdlp_comments_result(
    video_id: str,
    max_comments: int = 5,
) -> tuple[List[Dict[str, Any]], bool]:
    """Fetch top comments via yt-dlp, returning ``(comments, ran_cleanly)``.

    The bool distinguishes "yt-dlp succeeded, this video simply has no
    comments" (True, []) from "yt-dlp was absent or errored" (False, []), so
    the caller only spends a ScrapeCreators credit on a genuine failure — not
    on a video that legitimately has zero comments. Mirrors the transcript
    path, which is likewise careful not to bill SC for a caption-less video.

    Comments are sorted by top so a low ``max_comments`` still returns the
    highest-voted ones rather than an arbitrary slice.
    """
    if not _is_valid_video_id(video_id) or not is_ytdlp_installed():
        return [], False
    if max_comments <= 0:
        return [], True

    # Request top-level parents only (0 replies, 0 replies per thread) with a
    # small buffer so empty-text entries do not starve the requested cap.
    fetch_cap = max_comments + 2
    cmd = _wrap_ytdlp_cmd([
        "yt-dlp",
        "--write-comments",
        "--skip-download",
        "--dump-single-json",
        "--no-warnings",
        "--ignore-config",
        "--no-cookies-from-browser",
        "--extractor-args",
        f"youtube:comment_sort=top;max_comments={fetch_cap},{fetch_cap},0,0",
        "--",
        _youtube_watch_url(video_id),
    ])

    try:
        result = _run_ytdlp(cmd, timeout=_COMMENT_TIMEOUT)
    except Exception as exc:
        _log(f"yt-dlp comment fetch failed for {video_id}: {exc}")
        return [], False

    if result.returncode != 0 or not result.stdout:
        _log(f"yt-dlp comment fetch failed for {video_id} (exit {result.returncode})")
        return [], False

    try:
        payload = json.loads(result.stdout)
    except (ValueError, TypeError) as exc:
        _log(f"yt-dlp comment JSON parse failed for {video_id}: {exc}")
        return [], False

    if not isinstance(payload, dict):
        _log(f"yt-dlp comment JSON payload was not an object for {video_id}")
        return [], False

    raw_comments = payload.get("comments")
    if not isinstance(raw_comments, list):
        raw_comments = []

    channel_id = str(payload.get("channel_id") or "")
    comments = []
    for c in raw_comments:
        if len(comments) >= max_comments:
            break
        if not isinstance(c, dict):
            continue
        parent = c.get("parent")
        if parent not in (None, "", "root"):
            continue
        raw_text = c.get("text")
        if not isinstance(raw_text, str):
            continue
        text = raw_text.strip()
        if not text:
            continue
        comment = {
            "author": c.get("author") or "",
            "text": text[:400],
            "likes": c.get("like_count") or 0,
            "date": c.get("_time_text") or "",
        }
        # Whether the channel itself wrote this. A channel's display name and
        # the handle on its comments can differ, so the name cannot say: yt-dlp
        # does (author_is_uploader), and failing that the channel ids do. The
        # key is left out when neither is known.
        if isinstance(c.get("author_is_uploader"), bool):
            comment["is_uploader"] = c["author_is_uploader"]
        elif channel_id and c.get("author_id"):
            comment["is_uploader"] = str(c["author_id"]) == channel_id
        comments.append(comment)
    return comments, True


def _fetch_video_comments_ytdlp(
    video_id: str,
    max_comments: int = 5,
) -> List[Dict[str, Any]]:
    """Comments for a video via yt-dlp (free, keyless), or [] on any failure.

    Thin list-returning wrapper over ``_ytdlp_comments_result`` for callers
    that don't need to tell a clean empty result from a failure.
    """
    return _ytdlp_comments_result(video_id, max_comments)[0]


def _fetch_video_comments(
    video_id: str,
    token: str,
    max_comments: int = 5,
) -> List[Dict[str, Any]]:
    """Fetch comments for one video, preferring the free yt-dlp path.

    yt-dlp is tried first because it is keyless and costs nothing.
    ScrapeCreators stays as the backstop for when yt-dlp is absent or gets
    throttled, and is only called when a token is actually configured.

    Args:
        video_id: YouTube video ID
        token: ScrapeCreators API key (may be empty — yt-dlp needs none)
        max_comments: Maximum comments to return

    Returns:
        List of comment dicts with author, text, likes, date.
    """
    if not _is_valid_video_id(video_id):
        _log(f"Comment fetch: refused invalid video_id {video_id!r}")
        return []
    ytdlp_comments, ran_cleanly = _ytdlp_comments_result(video_id, max_comments)
    if ytdlp_comments:
        return ytdlp_comments
    # Clean run with no comments -> the video simply has none. Don't spend an
    # SC credit chasing comments that aren't there; only fall back on failure.
    if ran_cleanly:
        return []

    if not token or _sc_spend_blocked(f"comments for {video_id}"):
        return []

    video_url = _youtube_watch_url(video_id)
    try:
        data = http.get(
            f"{_sc_yt_base()}/video/comments",
            params={"url": video_url},
            headers=http.scrapecreators_headers(token),
            timeout=30,
            retries=2,
            **_sc_request_bounds(),
        )
    except Exception as exc:
        _log(f"Comment fetch error for {video_id}: {exc}")
        return []

    raw_comments = data.get("comments", data.get("data", []))
    comments = []
    for c in raw_comments[:max_comments]:
        text = c.get("text") or c.get("body") or c.get("content", "")
        if not text:
            continue

        # SC returns author as {"name": "@handle", ...}; legacy mocks may pass a string.
        author = c.get("author") or c.get("author_name", "")
        is_uploader = _sc_comment_is_uploader(c)
        if isinstance(author, dict):
            author = author.get("name") or author.get("handle") or ""

        # SC nests likes under engagement.likes; legacy shapes used top-level keys.
        engagement = c.get("engagement") or {}
        likes = c.get("likes")
        if likes is None:
            likes = engagement.get("likes", 0) if isinstance(engagement, dict) else 0
        if not likes:
            likes = c.get("vote_count", 0)

        date = (
            c.get("date")
            or c.get("published_at")
            or c.get("publishedTime")
            or c.get("publishedTimeText", "")
        )

        comment = {
            "author": author,
            "text": text[:400],
            "likes": likes,
            "date": date,
        }
        if is_uploader is not None:
            comment["is_uploader"] = is_uploader
        comments.append(comment)

    return comments


# Keys under which a comment payload may say its author is the video's
# channel. Read from the comment and from its author object; a payload with
# none of them leaves the comment's authorship unknown.
_SC_UPLOADER_FLAG_KEYS = (
    "author_is_uploader", "authorIsChannelOwner", "isChannelOwner", "isCreator",
    "is_creator",
)


def _sc_comment_is_uploader(comment: Dict[str, Any]) -> Optional[bool]:
    """The channel-owner flag a ScrapeCreators comment carries, or None."""
    author = comment.get("author")
    for holder in (comment, author if isinstance(author, dict) else {}):
        for key in _SC_UPLOADER_FLAG_KEYS:
            if isinstance(holder.get(key), bool):
                return holder[key]
    return None


def search_youtube_sc(
    topic: str,
    from_date: str,
    to_date: str,
    depth: str = "default",
    token: str = None,
    skip_transcript_ids: Optional[Set[str]] = None,
    freshness_mode: Optional[str] = None,
    entity_count: int = 1,
) -> Dict[str, Any]:
    """Search YouTube via ScrapeCreators when yt-dlp is absent, empty, or thin.

    Uses SC keyword search to find videos and SC transcript endpoint to
    fetch transcripts. The pipeline uses the configured thin-result floor.

    Args:
        topic: Search topic
        from_date: Start date (YYYY-MM-DD)
        to_date: End date (YYYY-MM-DD)
        depth: 'quick', 'default', or 'deep'
        token: ScrapeCreators API key
        skip_transcript_ids: Video IDs already transcribed by the free search
        freshness_mode: Plan freshness mode; scopes the out-of-window
            fallback (see _apply_date_window). None keeps the soft fallback.
        entity_count: Comparison entities; each pays for
            ``comparison_share`` of the transcript target.

    Returns:
        Dict with 'items' list of video metadata dicts.
    """
    if not token:
        return {"items": [], "error": "No SCRAPECREATORS_API_KEY configured"}

    count = DEPTH_CONFIG.get(depth, DEPTH_CONFIG["default"])
    core_topic = _extract_core_subject(topic)
    _log(f"Searching YouTube via ScrapeCreators for '{core_topic}' (depth={depth})")

    # Step 1: Search
    raw_items = _sc_youtube_search(core_topic, token)
    if not raw_items:
        _log("SC YouTube search returned 0 results")
        return {"items": []}

    # Parse into normalized items
    items = []
    for i, raw in enumerate(raw_items[:count]):
        video_id = (
            raw.get("id") or raw.get("video_id") or raw.get("videoId") or ""
        )
        if not isinstance(video_id, str):
            video_id = ""
        if video_id and not _is_valid_video_id(video_id):
            _log(f"Skipping SC YouTube item with invalid video_id: {video_id!r}")
            continue
        title = raw.get("title", "")
        # SC's /v1/youtube/search returns camelCase fields (viewCountInt,
        # publishedTime, lengthSeconds) and `channel` as an object; the
        # snake_case names stay as fallbacks.
        channel = raw.get("channel") or raw.get("channel_name") or raw.get("uploader", "")
        if isinstance(channel, dict):
            channel = channel.get("title") or channel.get("handle") or ""
        description = str(raw.get("description", ""))[:500]
        view_count = raw.get("view_count") or raw.get("viewCountInt") or raw.get("views", 0)
        like_count = raw.get("like_count") or raw.get("likes", 0)
        comment_count = raw.get("comment_count") or raw.get("comments", 0)

        # Date: try multiple field names
        date_str = (
            raw.get("upload_date") or raw.get("date") or raw.get("published_at")
            or raw.get("publishedTime") or ""
        )
        if date_str and len(date_str) == 8 and date_str.isdigit():
            date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
        elif date_str and "T" in date_str:
            date_str = date_str[:10]

        url = raw.get("url", "")
        if not url and video_id:
            url = _youtube_watch_url(video_id)

        items.append({
            "video_id": video_id,
            "title": title,
            "url": url,
            "channel_name": channel,
            "date": date_str if date_str else None,
            "engagement": {
                "views": view_count or 0,
                "likes": like_count or 0,
                "comments": comment_count or 0,
            },
            "duration": raw.get("duration") or raw.get("lengthSeconds"),
            "relevance": _compute_relevance(core_topic, f"{title} {description}"),
            "why_relevant": f"YouTube: {title[:60]}" if title else f"YouTube: {core_topic}",
            "description": description,
        })

    # Date filter (keep-all fallback scoped by freshness mode)
    items = _apply_date_window(items, from_date, to_date, freshness_mode)

    # Sort by views
    items.sort(key=lambda x: x["engagement"]["views"], reverse=True)

    # Step 2: Fetch transcripts for top videos
    transcript_limit = comparison_share(
        TRANSCRIPT_LIMITS.get(depth, TRANSCRIPT_LIMITS["default"]), entity_count,
    )
    if transcript_limit > 0 and items:
        # Same in-window-first ordering as search_and_transcribe(): don't let
        # an out-of-window back-catalog (kept by the soft date filter above)
        # consume the transcript budget of videos the freshness scorer keeps.
        in_window = [i for i in items if i.get("date") and i["date"] >= from_date]
        out_of_window = [i for i in items if not (i.get("date") and i["date"] >= from_date)]
        excluded_ids = skip_transcript_ids or set()
        transcript_candidates = [
            item for item in in_window + out_of_window
            if item["video_id"] not in excluded_ids
        ]
        attempt_count = min(len(transcript_candidates), transcript_limit * 3)
        _log(f"Fetching SC transcripts for up to {attempt_count} videos (target: {transcript_limit})")
        # Transcripts the free search already has count toward the target, so
        # a thin backfill tops up to it instead of paying for a full target
        # on top of them.
        got = len(excluded_ids)
        for item in transcript_candidates[:attempt_count]:
            # Each attempt is paid: stop once the target is met. The 3x
            # headroom is only for videos that come back without captions.
            if got >= transcript_limit:
                break
            vid = item["video_id"]
            if not vid:
                continue
            transcript = _sc_fetch_transcript(vid, token)
            if transcript:
                got += 1
            item["transcript_snippet"] = transcript or ""
            item["transcript_highlights"] = extract_transcript_highlights(
                transcript or "", core_topic,
            )
    else:
        for item in items:
            item["transcript_snippet"] = ""
            item["transcript_highlights"] = []

    _log(f"SC YouTube: {len(items)} videos returned")
    return {"items": items}


def _sc_youtube_search(keyword: str, token: str) -> List[Dict[str, Any]]:
    """Call ScrapeCreators YouTube search endpoint.

    Args:
        keyword: Search keyword
        token: ScrapeCreators API key

    Returns:
        List of raw video dicts from the API.
    """
    if _sc_spend_blocked(f"search for {keyword!r}"):
        return []
    try:
        # SC's /v1/youtube/search rejects ?keyword= with HTTP 400; the canonical
        # parameter for that endpoint is `query`. Other SC endpoints use their
        # own per-endpoint param names so this was the lone outlier.
        data = http.get(
            f"{_sc_yt_base()}/search",
            params={"query": keyword},
            headers=http.scrapecreators_headers(token),
            timeout=30,
            retries=2,
            **_sc_request_bounds(),
        )
        return data.get("videos", data.get("data", data.get("items", [])))
    except Exception as exc:
        _log(f"SC YouTube search error: {exc}")
        return []


def _sc_segment_text(seg: Any) -> str:
    """Extract caption text from a ScrapeCreators transcript segment.

    The transcript endpoint returns a list of segment dicts
    (``{text, startMs, endMs}``); older/simpler shapes return plain strings.
    Pull the ``text`` field for dicts so segment metadata is not stringified
    into the output (``{'text': ...}`` garbage).
    """
    if isinstance(seg, dict):
        # `or ""` (not a get default): a present-but-null `text` returns None,
        # which would stringify to the literal "None" for silent/music segments.
        return str(seg.get("text") or "")
    return str(seg)


def _warn_low_sc_credits(data: Dict[str, Any]) -> None:
    """Surface a low-credit warning from a ScrapeCreators response, if present."""
    credits = data.get("credits_remaining")
    if isinstance(credits, (int, float)) and not isinstance(credits, bool):
        if credits < _SC_LOW_CREDIT_THRESHOLD:
            _log(f"ScrapeCreators credits low: {int(credits)} remaining "
                 f"(below {_SC_LOW_CREDIT_THRESHOLD})")


def _sc_fetch_transcript(video_id: str, token: str) -> Optional[str]:
    """Fetch transcript for a YouTube video via ScrapeCreators.

    Args:
        video_id: YouTube video ID
        token: ScrapeCreators API key

    Returns:
        Plaintext transcript string, or None if unavailable.
    """
    if not _is_valid_video_id(video_id):
        _log(f"SC transcript: refused invalid video_id {video_id!r}")
        return None
    if _sc_spend_blocked(f"transcript for {video_id}"):
        return None
    video_url = _youtube_watch_url(video_id)
    transcript = None
    deadline = time.monotonic() + _SC_TRANSCRIPT_TIMEOUT
    # Without a language the endpoint may return an auto-dubbed track (#1169).
    # SC takes plain codes; a configured `en-orig` means `en` here (#1314).
    languages = list(dict.fromkeys(
        code.removesuffix("-orig") for code in _ytdlp_sub_langs().split(",")
    ))[:_SC_TRANSCRIPT_MAX_LANGUAGES]
    for language in languages:
        if time.monotonic() >= deadline:
            break
        # The run can end while an earlier language is in flight; don't
        # buy the next one.
        if language != languages[0] and _sc_spend_blocked(f"transcript for {video_id}"):
            return None
        try:
            # Isolate SC transcript fetch errors from the pipeline-level
            # capture_failures() context.
            with http.capture_failures() as _tf:
                data = http.get(
                    f"{_sc_yt_base()}/video/transcript",
                    params={"url": video_url, "language": language},
                    headers=http.scrapecreators_headers(token),
                    timeout=_SC_TRANSCRIPT_TIMEOUT,
                    retries=1,
                    max_429_retries=0,
                    owned_get=True,
                    **_sc_request_bounds(deadline),
                )
        except Exception as exc:
            _log(f"SC transcript error for {video_id} ({language}): {exc}")
            if getattr(exc, "status_code", None) == 404:
                continue
            return None

        _warn_low_sc_credits(data)

        transcript = data.get("transcript")
        if isinstance(transcript, list):
            transcript = " ".join(_sc_segment_text(seg) for seg in transcript).strip()
        if not isinstance(transcript, str):
            transcript = None
            continue
        transcript = _clean_vtt(transcript)
        if transcript:
            break
    if not transcript:
        return None

    # Truncate to max words
    words = transcript.split()
    if len(words) > TRANSCRIPT_MAX_WORDS:
        transcript = " ".join(words[:TRANSCRIPT_MAX_WORDS]) + "..."

    return transcript if transcript else None


# Backward-compat alias: internal call sites predate the public name.
_wrap_ytdlp_cmd = wrap_ytdlp_cmd
