"""v3.0.0 orchestration pipeline."""

from __future__ import annotations

import contextlib
import contextvars
import copy
import functools
from collections.abc import Callable, Iterable, Iterator, Mapping
import heapq
import math
import os
import queue
import re
import sqlite3
import sys
import threading
import time
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, Future, as_completed, wait as futures_wait
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from shutil import which
from typing import Any

_ORIGINAL_WHICH = which

from . import (
    amazon,
    arxiv,
    bird_x,
    bluesky,
    brightdata,
    company_resolve,
    corpus,
    dates,
    dedupe,
    deepline,
    devto,
    digg,
    dripstack,
    entity_extract,
    env,
    fetch_memo,
    github,
    grok_x,
    grounding,
    hackernews,
    health,
    hiring_signals,
    http,
    instagram,
    jobs,
    jobs_digest,
    jobs_story,
    juejin,
    linkedin,
    library,
    library_index,
    log,
    meta_ads,
    normalize,
    permission_preflight,
    perplexity,
    person,
    person_background,
    person_linkedin,
    pinterest,
    planner,
    podcasts,
    polymarket,
    providers,
    query,
    reddit,
    reddit_enrich,
    reddit_envelope,
    reddit_health,
    reddit_keyless,
    reddit_listing,
    reddit_public,
    reddit_session,
    relevance,
    rerank,
    schema,
    shortform_envelope,
    shortform_oss,
    signals,
    snippet,
    stocktwits,
    techmeme,
    news_rss,
    telegram,
    threads,
    tiktok,
    topic_shape,
    treg,
    truthsocial,
    trustpilot,
    v2ex,
    x_api,
    x_envelope,
    x_judge,
    xai_x,
    xiaohongshu_api,
    xquik,
    xurl_x,
    youtube_yt,
)
from .cluster import cluster_candidates
from .cluster_diversity import diversify_clusters
from . import fusion
from . import render
from .fusion import collapse_duplicate_urls, source_item_key, weighted_rrf

DISCOVERY_SOURCES = ("reddit", "hackernews", "digg", "x")
_DISCOVERY_GENERIC_DOMAIN_TERMS = {
    "ai", "artificial", "intelligence", "tech", "technology", "trending", "trend",
}

# ``digg_stream_limit`` is how many Digg stories one search keeps once the
# Digg bar has sorted them. It is higher than ``per_stream_limit`` because a
# Digg search now returns the highest-scored stories as well as the most
# relevant ones.
DEPTH_SETTINGS = {
    "quick": {"per_stream_limit": 6, "digg_stream_limit": 6, "pool_limit": 15, "rerank_limit": 12},
    "default": {"per_stream_limit": 12, "digg_stream_limit": 20, "pool_limit": 40, "rerank_limit": 40},
    "deep": {"per_stream_limit": 20, "digg_stream_limit": 30, "pool_limit": 60, "rerank_limit": 60},
}

SEARCH_ALIAS = {
    "hn": "hackernews",
    "dev.to": "devto",
    "bsky": "bluesky",
    "truth": "truthsocial",
    "web": "grounding",
    "xhs": "xiaohongshu",
    "meta": "meta_ads",
    "meta-ads": "meta_ads",
    "podcast": "podcasts",
    "xquik": "x",  # xquik is a backend of the single "x" source, not its own source
}

# trustpilot is capped at 1: every subquery would use the identical company
# identifier, so N streams are pure redundancy -- and each extra stream risks
# its own WAF-cookie Chrome harvest.
# amazon is capped at 1 for the same reason as trustpilot: the model supplies
# one product keyword for the run, so every subquery would issue the identical
# product search. Extra streams would be pure redundancy at one credit each.
# meta_ads is capped at 1 for the same reason as amazon: one advertiser page is
# resolved per run, so every subquery would issue the identical page fetch.
MAX_SOURCE_FETCHES: dict[str, int] = {
    "x": 2, "jobs": 1, "linkedin": 1, "stocktwits": 1, "trustpilot": 1, "amazon": 1,
    "telegram": 1, "meta_ads": 1, "devto": 1, "v2ex": 1,
    "juejin": 1, "podcasts": 1,
}

# Sources whose thin result is their normal success state, so the "<3 items"
# retry would re-fetch them after every success -- bypassing
# MAX_SOURCE_FETCHES and, for the resolved-entity sources, re-resolving
# WITHOUT the caller's override (a lookalike-misattribution path).
#   trustpilot returns at most ONE item by design.
#   perplexity answers once per run.
#   meta_ads resolves one advertiser page per run, so a brand that genuinely
#   ran two creatives this month is complete; a retry would re-resolve the
#   page and re-spend the discovery credit.
THIN_RETRY_EXEMPT: frozenset[str] = frozenset({"trustpilot", "perplexity", "meta_ads", "podcasts"})

# Stream-artifact keys promoted to named top-level report artifacts. A stream
# artifact only ever reaches the report as an anonymous entry in the grounding
# list, so anything the renderer needs by name has to be lifted out of it --
# most importantly on a zero-item run, which is exactly when naming the
# resolved advertiser and its counts matters most.
STREAM_ARTIFACT_LIFT_KEYS: tuple[str, ...] = ("meta_ads_page", "meta_ads_tally")

# Shared wall-clock bounds for fan-out waits (CR-012/CR-016). Each bounded
# fan-out waits with futures_wait(timeout=...) inside _abandoning_executor, so
# a hung lane degrades to a TIMEOUT partial instead of stalling run() forever.
# Worst case per stream is one timeout ceiling (+ one inline 5xx retry in the
# main fan-out, itself bounded by the lane's own timeouts); no new config knobs.
STREAM_FUTURE_TIMEOUT_SECONDS = 180.0
PLANNER_TIMEOUT_SECONDS = 30.0
_TRANSIENT_RETRY_DELAY_SECONDS = 3.0
# Leave time for the background adapter to return its final poll receipt.
DEEP_RESEARCH_RECEIPT_SECONDS = 1.0
# A job board lists the roles open today, so it cannot answer a window that
# ended in the past.
JOBS_PAST_WINDOW_SKIP = "skipped: a job board shows the roles open today, not those of a past window"
DISCOVERY_FUTURE_TIMEOUT_SECONDS = 60.0
# The keyless Reddit lane stops this long before the stream wait ends, which
# leaves time to return, normalize and score the threads it found.
REDDIT_LANE_RETURN_MARGIN_SECONDS = 20.0
# With a ScrapeCreators key the free lane stops this much earlier still, so a
# backfill of a thin or timed-out free result gets a turn inside the same wait.
REDDIT_SC_BACKFILL_RESERVE_SECONDS = 45.0
# A backfill is not started with less than this left, and is abandoned this
# long before the stream wait ends so the free threads are still returned.
REDDIT_SC_BACKFILL_MIN_SECONDS = 8.0
REDDIT_SC_BACKFILL_RETURN_MARGIN_SECONDS = 5.0
THIN_RETRY_FUTURE_TIMEOUT_SECONDS = 120.0
# Leave 20 seconds of the five-minute foreground window for report output.
FINALIZATION_WORK_CUTOFF_SECONDS = 280.0
DISCOVERY_FINALIZATION_RESERVE_SECONDS = 10.0
# One X source, ordered backends: grok (up to 240s/call) + xai (90-180s) would
# stack sequentially inside one unbounded future under MCP's kill. The chain
# owns a shared monotonic deadline (x_api's TIMEOUT 30/RETRIES 2/DEADLINE 90
# pattern); backends past the deadline are skipped.
X_CHAIN_DEADLINE_SECONDS = 90.0
# Ceiling for a user-set X chain budget. The measured grok call is 150-170s at
# the default depth, whose per-call ceiling is 240s (grok_x._TIMEOUT_SECONDS);
# a deep call can be bounded at 360s, but this chain knob only needs to cover
# the measured call plus headroom.
X_CHAIN_DEADLINE_MAX_SECONDS = 240.0
# Margin kept between the X chain budget and the stream wait that inherited it,
# so the lane can return, normalize and score the last call's items.
X_STREAM_WAIT_MARGIN_SECONDS = 10.0


def _research_stopped(config: dict[str, Any]) -> bool:
    cancel = config.get("_enrich_cancel")
    deadline = config.get("_research_deadline")
    return bool(
        (cancel is not None and cancel.is_set())
        or (deadline is not None and time.monotonic() >= deadline)
    )


def _research_deadline(config: dict[str, Any], seconds: float) -> float:
    deadline = time.monotonic() + seconds
    inherited = config.get("_research_deadline")
    return min(deadline, inherited) if inherited is not None else deadline


def _x_lane_deadline(config: dict[str, Any], seconds: float) -> float:
    """A supplemental X lane's own budget, never past the run's cutoff.

    ``run()`` records its finalization cutoff in ``_finalization_deadline`` when
    an explicit X budget raised the stream wait. The supplemental handle lanes
    start after the main collection, so left on ``_research_deadline`` alone
    their own budget can outlive that cutoff: a 200s X stream that uses most of
    the window leaves a fresh 150s lane (grok and the bird/xapi/xquik lanes
    share that constant) running past the host's finalization deadline. Clamp
    every supplemental lane to the recorded cutoff, and keep the previous
    behaviour when no cutoff was recorded.
    """
    deadline = _research_deadline(config, seconds)
    cutoff = config.get("_finalization_deadline")
    return min(deadline, cutoff) if cutoff is not None else deadline


def _configured_x_budget_seconds(config: dict[str, Any]) -> float | None:
    """The explicit LAST30DAYS_X_BUDGET_SECONDS value, or None when unusable."""
    raw = config.get("LAST30DAYS_X_BUDGET_SECONDS")
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return min(value, X_CHAIN_DEADLINE_MAX_SECONDS)


def _x_chain_budget_seconds(config: dict[str, Any]) -> float:
    """X chain budget: the explicit setting, else the fixed 90s default."""
    budget = _configured_x_budget_seconds(config)
    return X_CHAIN_DEADLINE_SECONDS if budget is None else budget


def _plan_includes_x(plan: schema.DiscoveryPlan, available: Any) -> bool:
    """Whether this plan schedules an X stream in the main fan-out."""
    return "x" in available and any(
        "x" in subquery.sources for subquery in plan.subqueries
    )


def _x_lane_scheduled(
    plan: schema.DiscoveryPlan, available: Any, config: dict[str, Any],
) -> bool:
    """Whether a configured X stream will actually be submitted."""
    if not _plan_includes_x(plan, available):
        return False
    cap = _source_fetch_cap("x", config)
    return cap is None or cap > 0


def _x_stream_wait_seconds(config: dict[str, Any]) -> float:
    """Stream wait that covers an explicitly configured X chain budget."""
    budget = _configured_x_budget_seconds(config)
    if budget is None:
        return STREAM_FUTURE_TIMEOUT_SECONDS
    return max(
        STREAM_FUTURE_TIMEOUT_SECONDS,
        budget + X_STREAM_WAIT_MARGIN_SECONDS,
    )


def _finalization_deadline(config: dict[str, Any], run_started: float) -> float:
    if config.get("_deep_research"):
        if "_finalization_deadline" in config:
            deadline = config["_finalization_deadline"]
        else:
            deadline = (
                run_started
                + perplexity.deep_timeout_seconds(config)
                + DEEP_RESEARCH_RECEIPT_SECONDS
                + FINALIZATION_WORK_CUTOFF_SECONDS
            )
    else:
        deadline = run_started + FINALIZATION_WORK_CUTOFF_SECONDS
        deadline = min(deadline, config.get("_finalization_deadline", deadline))
    inherited = config.get("_research_deadline")
    if inherited is not None:
        deadline = min(deadline, inherited - DISCOVERY_FINALIZATION_RESERVE_SECONDS)
    return deadline


def _check_research(config: dict[str, Any]) -> None:
    if _research_stopped(config):
        raise TimeoutError("research budget exhausted or cancelled")


def _wait_for_research(futures, config: dict[str, Any]):
    pending = set(futures)
    done = set()
    while pending and not _research_stopped(config):
        remaining = config["_research_deadline"] - time.monotonic()
        completed, pending = futures_wait(
            pending, timeout=max(0, min(0.1, remaining)), return_when=FIRST_COMPLETED,
        )
        done.update(completed)
    # Rescue any future that finished right as the deadline elapsed so
    # completed results are never dropped and misclassified as TIMEOUT.
    finished = {f for f in pending if f.done() and not f.cancelled()}
    if finished:
        done.update(finished)
        pending -= finished
    return done, pending


def _run_transient_retry(
    retry_config: dict[str, Any],
    fn: Callable[..., Any],
    kwargs: dict[str, Any],
) -> Any:
    _check_research(retry_config)
    return fn(**kwargs)


def _delayed_retry(
    retry_at: float,
    retry_config: dict[str, Any],
    fn: Callable[..., Any],
    kwargs: dict[str, Any],
) -> Any:
    cancel = retry_config.get("_enrich_cancel")
    deadline = retry_config.get("_research_deadline")
    wait_until = min(retry_at, deadline) if deadline is not None else retry_at
    wait_seconds = max(0.0, wait_until - time.monotonic())
    if wait_seconds > 0:
        if cancel is None:
            time.sleep(wait_seconds)
        else:
            cancel.wait(wait_seconds)
    return _run_transient_retry(retry_config, fn, kwargs)


def _completed_streams(
    batches,
    bundle: schema.RetrievalBundle,
    retry_origins: dict[Any, Exception] | None = None,
):
    for futures, wait_config, wait_deadline, _keep_ready in batches:
        # Every batch carries an absolute monotonic deadline fixed before
        # fan-out, so time spent submitting the streams cannot push the wait
        # past the run's finalization cutoff. The batch's own research
        # deadline can only shorten it further.
        deadline = wait_deadline
        inherited = wait_config.get("_research_deadline")
        if inherited is not None:
            deadline = min(deadline, inherited)
        collection_wait = max(0.0, deadline - time.monotonic())
        yielded: set[Any] = set()
        while not _research_stopped(wait_config):
            pending = {f for f in futures if f not in yielded}
            if not pending:
                break
            remaining = deadline - time.monotonic()
            completed, _ = futures_wait(
                pending,
                timeout=max(0, min(0.1, remaining)),
                return_when=FIRST_COMPLETED,
            )
            for future in completed:
                yielded.add(future)
                subquery, source = futures[future]
                yield future, subquery, source, False
        pending = {f for f in futures if f not in yielded}
        finished = {f for f in pending if f.done() and not f.cancelled()}
        timed_out_futures = pending - finished
        for future in timed_out_futures:
            _subquery, source = futures[future]
            future.cancel()
            if future.done() and not future.cancelled():
                finished.add(future)
                continue
            # Report the wait the collector actually had, not the pre-fan-out
            # budget, so a cutoff-clamped wait is never mislabelled.
            detail = f"{source} timed out after {collection_wait:g}s"
            if retry_origins is not None and future in retry_origins:
                detail = f"{retry_origins[future]} (retried once, still failed: {detail})"
            bundle.errors_by_source[source] = detail
            bundle.record_failure(source, health.TIMEOUT, detail, attempted=True)
        for future in finished:
            yielded.add(future)
            subquery, source = futures[future]
            yield future, subquery, source, True


class _DaemonExecutor:
    """Bounded daemon-thread executor returning standard ``Future`` objects.

    Unlike ``concurrent.futures.ThreadPoolExecutor``, worker threads are
    created as daemon threads and never register in
    ``concurrent.futures.thread._threads_queues``. Abandoned stragglers
    therefore cannot block Python interpreter shutdown.

    Supports :meth:`submit_delayed` for retries whose backoff consumes zero
    worker slots while waiting and whose ready work runs ahead of queued
    regular submissions. When all ``max_workers`` regular workers are busy and
    a delayed or priority retry needs to run, at most one bounded overflow
    daemon worker is spawned for priority retries only (never regular work).
    """

    def __init__(self, max_workers: int) -> None:
        self._max_workers = max(1, int(max_workers))
        self._cond = threading.Condition(threading.Lock())
        self._priority_pending: deque[
            tuple[Future, Callable[..., Any], tuple[Any, ...], dict[str, Any]]
        ] = deque()
        self._pending: deque[
            tuple[Future, Callable[..., Any], tuple[Any, ...], dict[str, Any]]
        ] = deque()
        self._delayed: list[
            tuple[float, int, Future, Callable[..., Any], tuple[Any, ...], dict[str, Any]]
        ] = []
        self._threads: set[threading.Thread] = set()
        self._overflow_worker: threading.Thread | None = None
        self._idle_workers = 0
        self._shutdown = False
        self._next_worker_id = 0
        self._next_seq = 0

    def _spawn_worker_locked(self) -> None:
        worker_id = self._next_worker_id
        self._next_worker_id += 1
        worker = threading.Thread(
            target=self._worker_loop,
            name=f"last30days-daemon-{worker_id}",
            daemon=True,
        )
        self._threads.add(worker)
        worker.start()

    def _ensure_workers_locked(self) -> None:
        ready_count = len(self._priority_pending) + len(self._pending)
        timer_slot = 1 if self._delayed else 0
        needed = (ready_count + timer_slot) - self._idle_workers
        while needed > 0 and len(self._threads) < self._max_workers:
            self._spawn_worker_locked()
            needed -= 1
        if (
            (self._delayed or self._priority_pending)
            and self._idle_workers == 0
            and len(self._threads) >= self._max_workers
            and self._overflow_worker is None
        ):
            worker = threading.Thread(
                target=self._overflow_worker_loop,
                name="last30days-daemon-retry-overflow",
                daemon=True,
            )
            self._overflow_worker = worker
            worker.start()

    def _execute_item(
        self,
        item: tuple[Future, Callable[..., Any], tuple[Any, ...], dict[str, Any]],
    ) -> None:
        future, fn, args, kwargs = item
        if not future.set_running_or_notify_cancel():
            return
        try:
            result = fn(*args, **kwargs)
        except BaseException as exc:
            future.set_exception(exc)
        else:
            future.set_result(result)

    def _promote_delayed_locked(self) -> int:
        promoted = 0
        now = time.monotonic()
        while self._delayed:
            ready_at, _seq, future, fn, args, kwargs = self._delayed[0]
            if future.cancelled():
                heapq.heappop(self._delayed)
                continue
            if ready_at > now:
                break
            heapq.heappop(self._delayed)
            self._priority_pending.append((future, fn, args, kwargs))
            promoted += 1
        return promoted

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        ctx = contextvars.copy_context()
        with self._cond:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            future: Future = Future()
            self._pending.append((future, ctx.run, (fn, *args), kwargs))
            self._ensure_workers_locked()
            self._cond.notify()
            return future

    def submit_delayed(
        self, ready_at: float, fn: Callable[..., Any], /, *args: Any, **kwargs: Any,
    ) -> Future:
        ctx = contextvars.copy_context()
        with self._cond:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            future: Future = Future()
            if ready_at <= time.monotonic():
                self._priority_pending.append((future, ctx.run, (fn, *args), kwargs))
                self._ensure_workers_locked()
                self._cond.notify()
            else:
                seq = self._next_seq
                self._next_seq += 1
                heapq.heappush(self._delayed, (ready_at, seq, future, ctx.run, (fn, *args), kwargs))
                self._ensure_workers_locked()
                self._cond.notify_all()
            return future

    def _worker_loop(self) -> None:
        try:
            while True:
                with self._cond:
                    while True:
                        self._promote_delayed_locked()
                        if self._priority_pending:
                            item = self._priority_pending.popleft()
                        elif self._pending:
                            item = self._pending.popleft()
                        else:
                            item = None
                        if item is not None:
                            self._ensure_workers_locked()
                            if (
                                self._priority_pending
                                or self._pending
                                or self._overflow_worker is not None
                            ):
                                self._cond.notify_all()
                            break
                        if self._shutdown and not self._delayed:
                            return
                        wait_timeout = (
                            max(0.0, self._delayed[0][0] - time.monotonic())
                            if self._delayed else None
                        )
                        self._idle_workers += 1
                        try:
                            self._cond.wait(timeout=wait_timeout)
                        finally:
                            self._idle_workers -= 1
                self._execute_item(item)
                item = None
        finally:
            with self._cond:
                self._threads.discard(threading.current_thread())

    def _overflow_worker_loop(self) -> None:
        try:
            while True:
                with self._cond:
                    while True:
                        self._promote_delayed_locked()
                        if self._priority_pending:
                            if self._idle_workers > 0:
                                self._cond.notify_all()
                                self._cond.wait(timeout=0.05)
                                continue
                            item = self._priority_pending.popleft()
                            if self._priority_pending:
                                self._cond.notify_all()
                            break
                        if self._delayed:
                            if self._idle_workers > 0:
                                self._cond.notify_all()
                                self._overflow_worker = None
                                return
                            wait_timeout = max(0.0, self._delayed[0][0] - time.monotonic())
                            self._cond.wait(timeout=wait_timeout)
                            continue
                        self._overflow_worker = None
                        return
                self._execute_item(item)
                item = None
        finally:
            with self._cond:
                if self._overflow_worker is threading.current_thread():
                    self._overflow_worker = None

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        with self._cond:
            self._shutdown = True
            if cancel_futures:
                while self._delayed:
                    _ready_at, _seq, future, _fn, _args, _kwargs = heapq.heappop(self._delayed)
                    future.cancel()
                while self._priority_pending:
                    future, _fn, _args, _kwargs = self._priority_pending.popleft()
                    future.cancel()
                while self._pending:
                    future, _fn, _args, _kwargs = self._pending.popleft()
                    future.cancel()
            self._cond.notify_all()
            threads = list(self._threads) if wait else []
            if wait and self._overflow_worker is not None:
                threads.append(self._overflow_worker)
        current = threading.current_thread()
        for thread in threads:
            if thread is not current:
                thread.join()

    def __enter__(self) -> _DaemonExecutor:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.shutdown(wait=True)


@contextlib.contextmanager
def _abandoning_executor(max_workers: int) -> Iterator[_DaemonExecutor]:
    """Bounded daemon-thread executor whose exit never joins running workers.

    Exiting with ``shutdown(wait=False, cancel_futures=True)`` cancels queued
    work and abandons any timed-out stragglers without registering threads in
    ``concurrent.futures.thread._threads_queues``, so stragglers cannot block
    either the caller or interpreter exit.
    """
    pool = _DaemonExecutor(max_workers=max_workers)
    try:
        yield pool
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _lift_stream_artifacts(bundle) -> None:
    """Promote per-stream artifacts the renderer reads by name."""
    for stream_artifact in bundle.artifacts.get("grounding", []):
        if not isinstance(stream_artifact, dict):
            continue
        for key in STREAM_ARTIFACT_LIFT_KEYS:
            value = stream_artifact.get(key)
            if value:
                bundle.artifacts[key] = value


_FAILURE_SPECIFICITY = health.FAILURE_SPECIFICITY
_JOBS_LANE_LOCK = threading.Lock()
_SINGLE_FETCH_ONLY_SOURCES: frozenset[str] = frozenset({
    "perplexity", "jobs", "trustpilot", "amazon", "meta_ads",
})


@dataclass
class PaidSourceBudget:
    """Command-wide, thread-safe budget for paid source adapter calls."""

    used: int = 0
    owner: str | None = None
    _lock: Any = field(default_factory=threading.Lock, repr=False)

    def try_consume(self, limit: int, *, claimant: str | None = None) -> bool:
        with self._lock:
            if self.owner is not None and claimant != self.owner:
                return False
            if self.used >= limit:
                return False
            self.used += 1
            return True


def _source_fetch_cap(source: str, config: dict[str, Any]) -> int | None:
    """Return the effective per-run cap for one source.

    Perplexity, jobs, trustpilot, amazon, and meta_ads are single-entity or
    shared-state sources (and/or paid per call). A generic fetch-cap override
    may lower their cap (e.g. to 0) but must not multiply them past 1 across
    planner subqueries.
    """
    override = config.get("_max_source_fetches")
    if source in _SINGLE_FETCH_ONLY_SOURCES:
        return 1 if override is None else max(0, min(1, int(override)))
    cap = MAX_SOURCE_FETCHES.get(source)
    if cap is not None and override is not None:
        return max(0, int(override))
    return cap


def _resolve_depth_settings(depth: str, config: dict[str, Any]) -> dict[str, int]:
    """Depth profile with optional CLI cap overrides applied (issue #716).

    Returns a copy so the module-level DEPTH_SETTINGS is never mutated. Overrides
    are applied as given (not max()'d against the default) so callers can also
    lower a cap; negative values are floored at 0. `--max-results`
    raises the final ranked pool (pool_limit/rerank_limit); `--max-per-source`
    raises the per-stream truncation applied before pooling, Digg's included. The per-source fetch
    cap (`--max-source-fetches`) is applied separately at the fetch site.
    """
    settings = dict(DEPTH_SETTINGS[depth])
    # `is not None` (not truthiness) so an explicit 0 is honored as a real lower
    # bound rather than ignored as "unset" — matches how main() stashes these.
    # The caps are used directly as slice bounds, where a negative value keeps
    # every item except the last |cap| instead of capping the stream, so floor
    # them at 0 (the documented lower bound, as `_source_fetch_cap` does).
    max_per_source = config.get("_max_per_source")
    if max_per_source is not None:
        per_stream_limit = max(0, int(max_per_source))
        settings["per_stream_limit"] = per_stream_limit
        settings["digg_stream_limit"] = per_stream_limit
    max_results = config.get("_max_results")
    if max_results is not None:
        pool_limit = max(0, int(max_results))
        settings["pool_limit"] = pool_limit
        settings["rerank_limit"] = pool_limit
    return settings

# Per-handle result caps for the X handle-search lanes. The FROM lane (the
# subject's own timeline) is the single best source for a person topic, so it
# gets the highest cap; the ABOUT (mention) and related-handle lanes stay
# modest so total volume and request budget don't balloon.
FROM_LANE_COUNT_PER = 8
MENTION_LANE_COUNT_PER = 5
RELATED_HANDLE_COUNT_PER = 3


def _has_perplexity_provider(config: dict[str, Any]) -> bool:
    # Prefer direct Agent/Search APIs, but preserve the synchronous OpenRouter
    # Sonar fallback for existing installs.
    return bool(
        config.get("PERPLEXITY_API_KEY") or config.get("OPENROUTER_API_KEY")
    )

MOCK_AVAILABLE_SOURCES = [
    "reddit",
    "x",
    "youtube",
    "podcasts",
    "tiktok",
    "instagram",
    "hackernews",
    "bluesky",
    "truthsocial",
    "polymarket",
    "grounding",
    "xiaohongshu",
    "github",
    "perplexity",
    "threads",
    "pinterest",
    "digg",
    "arxiv",
    "techmeme",
    "news_rss",
    "trustpilot",
    "amazon",
    "meta_ads",
    "jobs",
    "linkedin",
    "corpus",
    "dripstack",
    "telegram",
    "devto",
    "v2ex",
    "juejin",
]

# Full set of searchable source names accepted by --search /
# LAST30DAYS_DEFAULT_SEARCH. Superset of MOCK_AVAILABLE_SOURCES so live-only
# sources without mock fixtures (e.g. StockTwits) are accepted on the CLI
# without altering mock-mode source availability.
KNOWN_SEARCH_SOURCES: frozenset[str] = frozenset(MOCK_AVAILABLE_SOURCES) | {"stocktwits"}


def normalize_requested_sources(sources: list[str] | None) -> list[str] | None:
    if not sources:
        return None
    normalized = []
    for source in sources:
        key = SEARCH_ALIAS.get(source.lower(), source.lower())
        if key not in normalized:
            normalized.append(key)
    return normalized


def _excluded_sources(config: dict[str, Any]) -> set[str]:
    return env.exclude_sources(config)


def with_plan_source_omissions(
    config: dict[str, Any], plan: dict | None,
) -> dict[str, Any]:
    """Apply a validated plan's exclusions without changing shared configuration."""
    omissions = (plan or {}).get("omit_sources")
    if not omissions:
        return config
    excluded = _excluded_sources(config).union(omissions)
    return {**config, "EXCLUDE_SOURCES": ",".join(sorted(excluded))}


class NoRequestedSourceAvailable(RuntimeError):
    """None of the sources the user asked for with --search is configured."""


_ORIGINAL_IS_YTDLP_INSTALLED = youtube_yt.is_ytdlp_installed


def _resolve_ytdlp(config: Mapping[str, Any] | None = None) -> tuple[bool, str | None]:
    """Return ``(has_ytdlp, validated_ssh_host)``, validating the SSH alias once."""
    raw_ssh = (config or {}).get("LAST30DAYS_YOUTUBE_SSH_HOST")
    with youtube_yt.ssh_host_scope(raw_ssh):
        ssh_host = youtube_yt._ytdlp_ssh_host()
    if ssh_host:
        return True, ssh_host
    if which is not _ORIGINAL_WHICH:
        return bool(which("yt-dlp")), None
    # Clear any rejected config alias so is_ytdlp_installed() does not re-warn;
    # if an invalid alias lives in os.environ, bypass _ytdlp_ssh_host unless
    # is_ytdlp_installed was monkeypatched by a test.
    with youtube_yt.ssh_host_scope(None):
        if (
            "LAST30DAYS_YOUTUBE_SSH_HOST" in os.environ
            and youtube_yt.is_ytdlp_installed is _ORIGINAL_IS_YTDLP_INSTALLED
        ):
            return youtube_yt.shutil.which("yt-dlp") is not None, None
        return youtube_yt.is_ytdlp_installed(), None


def _has_ytdlp(config: Mapping[str, Any] | None = None) -> bool:
    """Return True when yt-dlp is available locally or via SSH routing."""
    return _resolve_ytdlp(config)[0]


def available_sources(
    config: dict[str, Any],
    requested_sources: list[str] | None = None,
    *,
    x_pending: bool | None = None,
    local_only: bool = False,
    x_envelope: bool = False,
    suppress_x_host_lane: bool = False,
) -> list[str]:
    """List the sources the next run can serve.

    ``local_only=True`` is the safe/diagnose flavor (doctor's permission
    block): availability is answered from local evidence only, so the X
    check never spawns xurl's live ``whoami`` network call. Research-time
    callers keep the default live semantics.

    X is listed when an engine backend is available, or browser auth is
    pending, or the hosting model declared the X connector lane
    (``env.x_host_lane_declared``), or a validated ``--x-posts`` envelope is
    present for this run (``x_envelope``), in every cookie mode.
    ``suppress_x_host_lane`` turns only the lane branch off (discovery
    enrichment passes); an envelope still counts.
    """
    available: list[str] = []
    # reddit_public needs no API key - always available
    available.append("reddit")
    if corpus.resolve_directories(
        config.get("_CORPUS_DIRS"), config.get("LAST30DAYS_CORPUS_DIRS")
    ):
        available.append("corpus")
    has_ytdlp, validated_ssh = _resolve_ytdlp(config)
    with youtube_yt.ssh_host_scope(validated_ssh):
        if env.is_tiktok_available(config):
            available.append("tiktok")
        if env.is_instagram_available(config):
            available.append("instagram")
        if env.get_x_source(config, local_only=local_only):
            available.append("x")
        elif x_envelope or (
            not suppress_x_host_lane and env.x_host_lane_declared(config)
        ):
            # Host-fetched X lane: the model passes connector results through
            # --x-posts, so X is served without an engine backend.
            available.append("x")
        else:
            # Safe inspection (--diagnose/--preflight) skips browser-cookie
            # extraction, so get_x_source is None even though a real run would
            # authenticate X via FROM_BROWSER. Report it as available so consumers
            # of available_sources (SKILL.md ACTIVE_SOURCES_LIST) don't under-report.
            # diagnose() precomputes the predicate and passes it via x_pending to
            # avoid evaluating it twice in one diagnose() call.
            if x_pending is None:
                x_pending = env.x_pending_browser_auth(config, local_only=local_only)
            if x_pending and health.probe_dependency("node").status == health.OK:
                available.append("x")
        if has_ytdlp or env.is_youtube_sc_available(config):
            available.append("youtube")
        # Podcasts requires yt-dlp (no ScrapeCreators chain). EXCLUDE_SOURCES=youtube
        # also suppresses podcasts unless explicitly requested via --search podcasts,
        # and Discovery Stage 2 internal subruns skip podcasts unless explicitly requested.
        podcasts_requested = bool(requested_sources and "podcasts" in requested_sources)
        youtube_excluded = "youtube" in _excluded_sources(config)
        internal_pod_suppressed = bool(config.get("_suppress_podcasts_internal"))
        if (
            has_ytdlp
            and (podcasts_requested or not youtube_excluded)
            and (podcasts_requested or not internal_pod_suppressed)
        ):
            available.append("podcasts")
    available.extend(["hackernews", "polymarket"])
    # StockTwits is gated to ticker/crypto topics only (flag set in run()).
    if config.get("_financial_topic"):
        available.append("stocktwits")
    # GitHub is reachable via the unauthenticated REST tier too, so it is
    # available even without a token/gh CLI (a token only raises rate limits).
    available.append("github")
    # DripStack is opt-in only (owner decision, #791): a commercial
    # third-party API must never receive default-run traffic. Opt in per run
    # (--search dripstack) or persistently (INCLUDE_SOURCES=dripstack in
    # .env, the LinkedIn/Perplexity pattern); the search API is free and
    # public (no key), so the opt-in itself is the gate.
    include_sources = {
        token.strip()
        for token in (config.get("INCLUDE_SOURCES") or "").lower().split(",")
        if token.strip()
    }
    if "dripstack" in include_sources or (
        requested_sources and "dripstack" in requested_sources
    ):
        available.append("dripstack")
    # dev.to follows the same default-off policy. Host-inferred tags
    # (--devto-tags) activate it for that run, the --trustpilot-domain idiom,
    # so tech topics get it without default runs sending every topic there.
    if (
        "devto" in include_sources
        or (requested_sources and "devto" in requested_sources)
        or config.get("_devto_tags")
    ):
        available.append("devto")
    # V2EX is opt-in for the same reason: SOV2EX is a community-run index
    # that should only see queries from users who asked for V2EX.
    if "v2ex" in include_sources or (
        requested_sources and "v2ex" in requested_sources
    ):
        available.append("v2ex")
    # Juejin is opt-in like dev.to and V2EX: its search API serves Juejin's
    # own web client and should only see queries from users who asked for it.
    if "juejin" in include_sources or (
        requested_sources and "juejin" in requested_sources
    ):
        available.append("juejin")
    if which("digg-pp-cli"):
        available.append("digg")
    # arXiv is default-on when its Printing Press CLI is installed (zero auth).
    # The adapter relevance-and-recency gates so it stays quiet off-topic.
    if which("arxiv-pp-cli"):
        available.append("arxiv")
    # Techmeme is default-on when its CLI is installed (zero auth; sub-second
    # local sync before each run's first search).
    if which("techmeme-pp-cli"):
        available.append("techmeme")
    # News RSS is default-on when its Printing Press CLI is installed (free,
    # keyless Google News + Bing News RSS + optional synced OPML feeds).
    if which("news-rss-pp-cli"):
        available.append("news_rss")
    if env.is_bluesky_available(config):
        available.append("bluesky")
    if env.is_truthsocial_available(config):
        available.append("truthsocial")
    # Grounding (general web) is available when a paid backend is configured OR
    # the keyless floor is permitted (i.e. the host has no native search). On a
    # native-search host with no paid key, keyless_web_allowed is False and the
    # engine leaves general web to the model's own search.
    if (config.get("BRAVE_API_KEY") or config.get("EXA_API_KEY")
            or config.get("SERPER_API_KEY") or config.get("PARALLEL_API_KEY")
            or env.keyless_web_allowed(config)):
        available.append("grounding")
    if requested_sources and "jobs" in requested_sources:
        available.append("jobs")
    # Perplexity Agent API: opt-in additive source via INCLUDE_SOURCES=perplexity
    if _has_perplexity_provider(config) and (
        "perplexity" in include_sources or (requested_sources and "perplexity" in requested_sources)
    ):
        available.append("perplexity")
    # LinkedIn: opt-in additive source via INCLUDE_SOURCES=linkedin (same
    # consent pattern as Perplexity). Unlike tiktok/instagram, which are
    # offered during SKILL.md Step 0 onboarding, LinkedIn is power-user-only
    # and must not silently activate for existing SCRAPECREATORS_API_KEY
    # holders. TREG_API_KEY runs it when no ScrapeCreators key is set. An
    # accepted treg disclosure is the consent that makes it default-on; a
    # ScrapeCreators key, when set, still serves the search.
    if (config.get("SCRAPECREATORS_API_KEY") or treg.is_available(config)) and (
        "linkedin" in include_sources
        or (requested_sources and "linkedin" in requested_sources)
        or treg.is_accepted(config)
    ):
        available.append("linkedin")
    # The person's own LinkedIn posts: a person run only, with a profile read
    # from an anchored URL. Never a keyword search, so no other run gets it.
    if _person_posts_mode(config, requested_sources):
        available.append(PERSON_POSTS_SOURCE)
    # Trustpilot: opt-in additive source via INCLUDE_SOURCES=trustpilot (same
    # consent pattern as Perplexity/LinkedIn). Off by default -- unlike arXiv and
    # Techmeme, which are zero-auth, it can spawn a one-time headless-Chrome WAF
    # cookie harvest on a brand topic, so activating it is the user's choice.
    if (
        which("trustpilot-pp-cli")
        and trustpilot._harvest_allowed(config)
        and (
            "trustpilot" in include_sources
            or (requested_sources and "trustpilot" in requested_sources)
        )
    ):
        available.append("trustpilot")
    # Amazon: opt-in additive source, dual-gated. A backend must be ready (the
    # Bright Data CLI on the agent subprocess PATH with a credential signal,
    # or else TREG_API_KEY on the amazon.com storefront), AND the run must ask
    # for it: the model per-run via --search, or the user durably via
    # INCLUDE_SOURCES=amazon. Never inferred from topic shape: the engine
    # misroutes most shopping phrasings, and auto-firing would spend a key
    # owner's credits on runs that have nothing to do with products. An
    # accepted treg disclosure does not change this: the host asks per run
    # for product topics, so planner and fallback runs never reach Amazon.
    if amazon.backend(config) is not None and (
        "amazon" in include_sources or (requested_sources and "amazon" in requested_sources)
    ):
        available.append("amazon")
    # Meta Ads: opt-in additive source on the Amazon precedent. The
    # ScrapeCreators key must be present AND the run must ask for it -- the
    # model per-run via --search, or the user durably via
    # INCLUDE_SOURCES=meta_ads. Never inferred from topic shape: keyword ad
    # search on a non-brand topic returns a wrong-entity advertiser, and
    # auto-firing would spend credits resolving it.
    if config.get("SCRAPECREATORS_API_KEY") and (
        "meta_ads" in include_sources
        or (requested_sources and "meta_ads" in requested_sources)
    ):
        available.append("meta_ads")
    exclude = _excluded_sources(config)
    if (
        "xiaohongshu" not in exclude
        and (
            "xiaohongshu" in include_sources
            or (requested_sources and "xiaohongshu" in requested_sources)
        )
        and env.is_xiaohongshu_available(config)
    ):
        available.append("xiaohongshu")
    # Threads: opt-in via INCLUDE_SOURCES (same pattern as perplexity/linkedin).
    # Was auto-on with the key; gated so the onboarding "Everything" tier is a
    # real choice vs the "Recommended" (TikTok/Instagram) tier.
    if env.is_threads_available(config) and (
        "threads" in include_sources or (requested_sources and "threads" in requested_sources)
    ):
        available.append("threads")
    # Pinterest: opt-in via INCLUDE_SOURCES. Previously read requested_sources
    # only, so a persisted INCLUDE_SOURCES=pinterest never activated it; now it
    # honors both the per-run --sources list and the saved config.
    if env.is_pinterest_available(config) and (
        "pinterest" in include_sources or (requested_sources and "pinterest" in requested_sources)
    ):
        available.append("pinterest")
    # Telegram: opt-in via INCLUDE_SOURCES AND requires a channel list. The
    # channel list (TELEGRAM_SOURCES env or --telegram-sources CLI) is the gate:
    # without named channels there is no discovery endpoint to call.
    if config.get("SCRAPECREATORS_API_KEY") and (
        "telegram" in include_sources or (requested_sources and "telegram" in requested_sources)
    ):
        if telegram.is_telegram_configured(config):
            available.append("telegram")
    # xquik is a backend of the single "x" source (see env.x_backend_chain),
    # not a separate parallel source — registered via the "x" entry above.
    if exclude:
        available = [s for s in available if s not in exclude]
    return available


def _mock_discovery_items(
    source: str,
    domain: str,
    to_date: str,
) -> list[dict[str, Any]]:
    """Deterministic listing fixtures for the public --mock CLI contract."""
    labels = [
        "Agent memory protocols",
        "Browser-using agents",
        "Local agent runtimes",
        "Multi-agent orchestration",
        "Agent security sandboxes",
        "Voice agent latency",
    ]
    end = datetime.fromisoformat(to_date).date()
    items: list[dict[str, Any]] = []
    for index, label in enumerate(labels, start=1):
        published = (end - timedelta(days=index)).isoformat()
        slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
        if source == "reddit":
            items.append({
                "id": f"discovery-r-{index}",
                "title": label,
                "url": f"https://reddit.com/r/example/comments/{slug}",
                "subreddit": "example",
                "date": published,
                "engagement": {"score": 180 - index * 10, "num_comments": 30 + index},
                "selftext": label,
                "relevance": 0.9,
                "why_relevant": "Mock discovery listing",
            })
        elif source == "hackernews":
            items.append({
                "id": f"discovery-hn-{index}",
                "title": label,
                "url": f"https://example.com/{slug}",
                "hn_url": f"https://news.ycombinator.com/item?id={index}",
                "author": f"example{index}",
                "date": published,
                "engagement": {"points": 120 - index * 8, "comments": 20 + index},
                "relevance": 0.88,
                "why_relevant": "Mock HN discovery listing",
            })
        elif source == "digg":
            items.append({
                "id": f"discovery-d-{index}",
                "title": label,
                "url": f"https://digg.com/ai/{slug}",
                "tldr": label,
                "date": published,
                "engagement": {"postCount": 30 - index, "uniqueAuthors": 12 - index},
                "relevance": 0.9,
                "why_relevant": "Mock Digg discovery cluster",
            })
        elif source == "x":
            items.append({
                "id": f"discovery-x-{index}",
                "text": label,
                "url": f"https://x.com/example{index}/status/{index}",
                "author_handle": f"example{index}",
                "date": published,
                "engagement": {"likes": 140 - index * 9, "reposts": 18 + index},
                "relevance": 0.9,
                "why_relevant": "Mock X discovery activity",
            })
    return items


def _matches_discovery_domain(domain: str, text: str) -> bool:
    """Require a distinctive domain term, not a generic token such as ``AI``."""
    def terms(value: str) -> set[str]:
        # Keep BOTH the surface form and the naive stem: replacing the token
        # broke non-plurals ("bias" -> "bia", "crisis" -> "crisi") so in-domain
        # listings stopped intersecting. The union preserves plural matching
        # without corrupting the anchor.
        words: set[str] = set()
        for word in relevance.tokenize(value):
            words.add(word)
            if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
                words.add(word[:-1])
        return words

    domain_terms = terms(domain)
    anchors = domain_terms - _DISCOVERY_GENERIC_DOMAIN_TERMS
    return bool((anchors or domain_terms) & terms(text))


def _fetch_discovery_source(
    source: str,
    plan: schema.DiscoveryPlan,
    *,
    from_date: str,
    to_date: str,
    depth: str,
    mock: bool,
    config: dict[str, Any],
    keyword_gate: bool = True,
    warnings: list[str] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch one listing/river source for the nominate stage.

    ``keyword_gate`` controls whether items are filtered to the domain by
    ``_matches_discovery_domain``. Domain-scoped discovery (``--discover X``)
    keeps the gate on; global trending (``--discover`` with no domain) turns it
    off, because there is no keyword to gate against - the river feeds ARE the
    "what is hot right now" signal, and the confidence floor downstream is what
    keeps junk out, not a keyword match. ``warnings``, when given, collects
    backend receipts that are not failures (xapi's truncated window).
    """
    if _research_stopped(config):
        return [], "discovery research cancelled or timed out"
    if mock:
        return _mock_discovery_items(source, plan.domain, to_date), None
    if source == "reddit":
        result = reddit_listing.fetch_discovery_listings(
            plan.subreddits, depth=depth, query=plan.domain,
        )
        items = result.get("items") or []
        if keyword_gate:
            items = [
                item for item in items
                if _matches_discovery_domain(
                    plan.domain,
                    f"{item.get('title') or ''} {item.get('selftext') or ''}",
                )
            ]
        return items, "; ".join(result.get("errors") or []) or None
    if source == "hackernews":
        result = hackernews.fetch_discovery_listings(from_date, to_date, depth=depth)
        items = result.get("items") or []
        for item in items:
            item["relevance"] = relevance.token_overlap_relevance(
                plan.domain,
                str(item.get("title") or ""),
            )
        # HN is a broad technology listing, so keep only domain-bearing stories
        # when a domain is in play; global trending keeps the whole front page.
        if keyword_gate:
            items = [
                item for item in items
                if _matches_discovery_domain(plan.domain, str(item.get("title") or ""))
            ]
        errors = result.get("errors") or []
        return items, "; ".join(errors) or None
    if source == "digg":
        if plan.domain.strip():
            result = digg.search_digg(plan.domain, from_date, to_date, depth=depth)
            items = digg.parse_digg_response(result, query=plan.domain, from_date=from_date)
        else:
            # Global trending has nothing to search for: Digg's own top
            # stories across every topic are its "what is hot" listing.
            result = digg.top_stories(depth=depth)
            items = digg.parse_top_response(result, from_date=from_date)
        # Digg is a broad listing, so keep only domain-bearing
        # clusters when scoped; global trending keeps the whole feed.
        if keyword_gate:
            items = [
                item for item in items
                if _matches_discovery_domain(plan.domain, str(item.get("title") or ""))
            ]
        return items, result.get("error")
    if source == "x":
        # Discovery uses domain directly as query (no planner search_query)
        query = plan.domain
        last_error = ""
        chain_deadline = _research_deadline(config, _x_chain_budget_seconds(config))
        cutoff = config.get("_finalization_deadline")
        if cutoff is not None:
            chain_deadline = min(chain_deadline, cutoff)
        x_warnings: list[str] = []
        for backend in env.x_backend_chain(config):
            if _research_stopped(config) or time.monotonic() >= chain_deadline:
                last_error = f"{last_error}; X chain budget exhausted (timed out or cancelled)".strip("; ")
                break
            items, error, _ = _attempt_x_backend(
                backend, query, from_date, to_date, depth, config,
                warnings=x_warnings, deadline=chain_deadline,
            )
            if items:
                # Earlier failed-over backends' errors are observability, not
                # degradation - but the producing backend's own error means
                # these items are partial and must surface as such.
                if last_error:
                    print(f"[x] earlier backend failed: {last_error}", file=sys.stderr)
                if warnings is not None:
                    warnings.extend(x_warnings)
                return items, error or None
            if error:
                last_error = f"{backend}: {error}"
        if warnings is not None:
            warnings.extend(x_warnings)
        return [], last_error or None
    raise ValueError(f"Unsupported discovery source: {source}")


def _discovery_engagement(
    items: list[schema.SourceItem],
) -> dict[str, dict[str, float | int]]:
    totals: dict[str, dict[str, float | int]] = {}
    for item in items:
        bucket = totals.setdefault(item.source, {})
        for field, value in item.engagement.items():
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            # Rank/score/reach metadata is not additive engagement: summing
            # Digg ranks across items fabricates a metric (agent-export uses
            # the same counter-field rule).
            if not schema._is_counter_field(field):
                continue
            bucket[field] = bucket.get(field, 0) + value
    return {
        source: dict(sorted(metrics.items()))
        for source, metrics in sorted(totals.items())
    }


def _discovery_momentum(items: list[schema.SourceItem], to_date: str) -> str:
    as_of = datetime.fromisoformat(to_date).date()
    ages: list[int] = []
    for item in items:
        try:
            published = datetime.fromisoformat((item.published_at or "").replace("Z", "+00:00")).date()
        except (TypeError, ValueError):
            continue
        ages.append(max(0, (as_of - published).days))
    return "new-this-week" if ages and max(ages) < 7 else "building"


def nominate_candidates(
    plan: schema.DiscoveryPlan,
    *,
    from_date: str,
    to_date: str,
    depth: str,
    mock: bool,
    config: dict[str, Any],
    lookback_days: int,
    keyword_gate: bool = True,
) -> schema.RetrievalBundle:
    """Stage 1 of discovery: fetch, normalize, and bundle candidate hot items
    from the river/listing feeds.

    This is the topic-nomination pass. For domain discovery ``keyword_gate`` is
    on and the feeds are filtered to the domain; for global trending it is off
    and the feeds' own hot ranking IS the signal. The returned bundle feeds the
    clustering + enrichment stages downstream. Every source's failure is
    recorded on the bundle (never raised) so a single dead feed cannot sink the
    run - the confidence floor decides whether the surviving evidence is enough.
    """
    bundle = schema.RetrievalBundle()
    config = dict(config)
    config["_research_deadline"] = _research_deadline(config, DISCOVERY_FUTURE_TIMEOUT_SECONDS)
    # Shared receipts sink: only X appends (xapi's truncated window); the
    # executor submit below passes it to every source, the rest ignore it.
    x_receipts: list[str] = []
    with _abandoning_executor(max_workers=max(1, len(plan.sources))) as executor:
        futures = {
            executor.submit(
                _fetch_discovery_source,
                source,
                plan,
                from_date=from_date,
                to_date=to_date,
                depth=depth,
                mock=mock,
                config=config,
                keyword_gate=keyword_gate,
                warnings=x_receipts,
            ): source
            for source in plan.sources
        }
        # Bounded wait (reddit-lane futures_wait pattern): a hung feed degrades
        # to a TIMEOUT partial instead of stalling nominate forever.
        done, not_done = _wait_for_research(futures, config)
        for future in not_done:
            source = futures[future]
            future.cancel()
            if future.done() and not future.cancelled():
                done.add(future)
                continue
            bundle.mark_attempted(source)
            detail = f"{source} timed out after {DISCOVERY_FUTURE_TIMEOUT_SECONDS:g}s"
            bundle.errors_by_source[source] = detail
            bundle.record_failure(
                source,
                health.TIMEOUT,
                detail,
                attempted=True,
            )
        for future in done:
            source = futures[future]
            bundle.mark_attempted(source)
            try:
                raw_items, partial_error = future.result(timeout=0)
            except Exception as exc:
                state, attempted = _classify_source_failure(exc)
                bundle.record_failure(source, state, str(exc), attempted=attempted)
                continue
            try:
                normalized = normalize.normalize_source_items(
                    source,
                    raw_items,
                    from_date,
                    to_date,
                    freshness_mode="breaking",
                )
                # Global trending has no domain; annotate against a neutral
                # phrase so snippet extraction still works without biasing
                # relevance toward any keyword.
                prepared = relevance.PreparedQuery(plan.domain or "trending now")
                normalized = signals.annotate_stream(
                    normalized,
                    prepared,
                    "breaking",
                    reference_date=to_date,
                    max_days=lookback_days,
                )
                normalized = dedupe.dedupe_items(normalized)
                for item in normalized:
                    item.snippet = snippet.extract_best_snippet(item, prepared)
                bundle.add_items("discovery-listings", source, normalized)
                if partial_error:
                    failure_state = (
                        bird_x.classify_run_failure(partial_error)
                        if source == "x" and partial_error.startswith("bird:")
                        else http.classify_failure(message=partial_error)
                    )
                    bundle.record_failure(
                        source,
                        failure_state,
                        partial_error,
                    )
            except Exception as exc:
                state, attempted = _classify_source_failure(exc)
                bundle.record_failure(source, state, str(exc), attempted=attempted)
    # Backend receipts that are not failures (xapi's truncated window): the
    # same x_partial_coverage key the main path uses. X extends the sink just
    # before returning, so a finished X future's receipts are complete. The
    # executor exit does not join stragglers: a timed-out X can still append
    # after the wait, and its receipts are dropped along with its items.
    x_finished = any(futures[future] == "x" for future in done)
    if x_finished and x_receipts:
        bundle.artifacts.setdefault("x_partial_coverage", []).extend(list(x_receipts))
    return bundle


@dataclass(frozen=True)
class Nomination:
    """A named candidate topic produced by the nominate stage.

    ``seed_score`` is the cheap pre-enrichment rank - seed velocity on the
    nominate stage, blended with the HOST judge's content-worthiness on the
    protocol resume leg (see ``rerank.judge_blended_score``). Enough to
    decide WHICH candidates deserve a full pipeline pass, but not the final
    ranking signal (that comes from enriched evidence downstream).
    ``junk_shape`` flags help-me/beginner/musing shapes that should not
    become content topics; ``worthiness`` is the host judge's 0-100 content
    score, None on the heuristic path.
    """

    name: str
    seed_score: float
    items: list[schema.SourceItem] = field(default_factory=list)
    summary: str = ""
    junk_shape: bool = False
    worthiness: float | None = None


def _cluster_entity_counts(
    cluster: schema.Cluster,
    candidate_map: dict[str, schema.Candidate],
) -> Counter:
    """Entity-token frequencies across a cluster's members (title + snippet)."""
    counts: Counter = Counter()
    for candidate_id in cluster.candidate_ids:
        candidate = candidate_map.get(candidate_id)
        if candidate:
            counts.update(entity_extract.extract_text_entities(
                f"{candidate.title} {candidate.snippet}"
            ))
    return counts


# Bound on how many distinguishing entity tokens a colliding cluster may try
# before it is treated as indistinguishable from the earlier story. Keeps a
# pathological cluster (dozens of unique tokens, every resulting name already
# taken) from scanning its whole vocabulary.
_DISAMBIGUATION_TOKEN_LIMIT = 5


def _disambiguated_topic_name(
    name: str,
    cluster: schema.Cluster,
    earlier_cluster: schema.Cluster,
    candidate_map: dict[str, schema.Candidate],
    entity_counts_cache: dict[str, Counter],
    taken_names: dict[str, schema.Cluster],
) -> str | None:
    """Disambiguate a colliding topic name by appending the later cluster's
    strongest entity token that the earlier cluster does not share.

    Distinguishing tokens are tried in descending strength order (bounded at
    ``_DISAMBIGUATION_TOKEN_LIMIT``) and the first resulting name not already
    present in ``taken_names`` (casefolded keys) wins: a first-choice suffix
    colliding with an already-taken name must not drop a distinct story while
    another distinguishing token remains.

    ``entity_counts_cache`` (keyed by cluster id, owned by the caller) memoizes
    per-cluster entity counts so repeated collisions against the same cluster
    never recompute them.

    Returns None when no distinguishing entity yields an unused name - the
    clusters cannot be told apart by content, so the caller treats them as the
    same story.
    """
    def cached_counts(target: schema.Cluster) -> Counter:
        counts = entity_counts_cache.get(target.cluster_id)
        if counts is None:
            counts = _cluster_entity_counts(target, candidate_map)
            entity_counts_cache[target.cluster_id] = counts
        return counts

    later_counts = cached_counts(cluster)
    earlier_entities = set(cached_counts(earlier_cluster))
    name_tokens = {token.casefold() for token in name.split()}
    choices = [
        (count, token) for token, count in later_counts.items()
        if token not in earlier_entities and token.casefold() not in name_tokens
    ]
    # Strongest first = most frequent across the cluster; alphabetical
    # tie-break keeps the result deterministic.
    ranked = sorted(choices, key=lambda entry: (-entry[0], entry[1]))
    for _, token in ranked[:_DISAMBIGUATION_TOKEN_LIMIT]:
        display = token
        for candidate_id in cluster.candidate_ids:
            candidate = candidate_map.get(candidate_id)
            if candidate is None:
                continue
            match = next(
                (
                    word.strip("\"'`()[]{}.,:;!?")
                    for word in f"{candidate.title} {candidate.snippet}".split()
                    if word.strip("\"'`()[]{}.,:;!?").lower() == token
                ),
                None,
            )
            if match:
                display = match
                break
        resolved = f"{name} {display}"
        if resolved.casefold() not in taken_names:
            return resolved
    return None


def nominate_topic_pool(
    bundle: schema.RetrievalBundle,
    query_plan: schema.QueryPlan,
    plan: schema.DiscoveryPlan,
    *,
    from_date: str,
    to_date: str,
    limit: int,
) -> list[tuple[Nomination, str]]:
    """Stage 1b of discovery: cluster nominated items into named candidate
    topics, rank them, and pair each with its source cluster id.

    This is the shared core behind ``nominate_topics`` (the one-shot path,
    which drops the cluster ids) and the leg-1 nominate-only sweep (which
    keys nominations-bundle rows on them, see ``run_discover_nominate``).

    Naming and junk classification are the deterministic ``topic_shape``
    heuristics and ranking is velocity-only - the engine runs no LLM here.
    Reasoning-model judgment lives in the host-judged protocol: the host
    renames, junk-filters, and worthiness-scores this pool from the leg-1
    bundle, and ``run_discover_resume`` applies those verdicts. The one-shot
    path ships the heuristic names as-is.

    Casefold name collisions are disambiguated (the later cluster's strongest
    non-shared entity token is appended, trying successive tokens when the
    first-choice suffix is itself already taken) rather than blindly dropped:
    short distilled names collide far more often than raw 96-char titles, and
    a silent drop hides a distinct story. A colliding cluster is dropped only
    when it shares a representative candidate with the earlier one (the same
    story surfacing twice) or when no distinguishing entity token yields an
    unused name.

    Returns at most ``limit`` ``(nomination, cluster_id)`` pairs, never
    padded - fewer clusters than ``limit`` means a shorter list, and the
    confidence floor downstream decides whether what survived is worth
    showing.
    """
    candidates = weighted_rrf(
        bundle.items_by_source_and_query,
        query_plan,
        pool_limit=80,
        range_from=from_date,
        range_to=to_date,
    )
    for candidate in candidates:
        velocity = rerank.discovery_velocity_score(candidate.source_items, as_of_date=to_date)
        candidate.final_score = min(100.0, 12.0 * math.log1p(velocity)) if velocity else 0.0
    candidates.sort(key=lambda candidate: (-candidate.final_score, candidate.title.lower()))
    clusters = cluster_candidates(candidates, query_plan)
    candidate_map = {candidate.candidate_id: candidate for candidate in candidates}

    ranked_clusters: list[tuple[float, schema.Cluster, list[schema.SourceItem]]] = []
    for cluster in clusters:
        cluster_items: list[schema.SourceItem] = []
        for candidate_id in cluster.candidate_ids:
            candidate = candidate_map.get(candidate_id)
            if candidate:
                cluster_items.extend(candidate.source_items)
        score = rerank.discovery_velocity_score(cluster_items, as_of_date=to_date)
        if score <= 0:
            continue
        ranked_clusters.append((score, cluster, cluster_items))
    ranked_clusters.sort(key=lambda entry: (-entry[0], entry[1].title.lower()))

    # Heuristic naming from each cluster's leader text (title + snippet).
    named: list[tuple[float, schema.Cluster, list[schema.SourceItem], str, bool]] = []
    for score, cluster, cluster_items in ranked_clusters:
        leader = candidate_map.get(cluster.representative_ids[0]) if cluster.representative_ids else None
        title = (leader.title if leader else cluster.title) or ""
        snip = (leader.snippet if leader else "") or ""
        name = topic_shape.distill_topic_name(title, snip) or plan.domain or title
        junk_shape = topic_shape.is_junk_shape(title, snip)
        named.append((score, cluster, cluster_items, name, junk_shape))
    named.sort(key=lambda entry: (-entry[0], entry[3].lower()))

    pool: list[tuple[Nomination, str]] = []
    taken_names: dict[str, schema.Cluster] = {}
    entity_counts_cache: dict[str, Counter] = {}
    for score, cluster, cluster_items, name, junk_shape in named:
        name_key = name.casefold()
        if name_key in taken_names:
            earlier_cluster = taken_names[name_key]
            if set(cluster.representative_ids) & set(earlier_cluster.representative_ids):
                continue  # same story surfacing twice
            resolved = _disambiguated_topic_name(
                name, cluster, earlier_cluster, candidate_map, entity_counts_cache,
                taken_names,
            )
            if resolved is None:
                continue  # indistinguishable by content: treat as the same story
            name = resolved
            name_key = name.casefold()
        taken_names[name_key] = cluster
        leader = candidate_map.get(cluster.representative_ids[0]) if cluster.representative_ids else None
        summary = (leader.snippet if leader else "") or (leader.title if leader else name)
        pool.append((Nomination(
            name=name,
            seed_score=score,
            items=cluster_items,
            summary=summary,
            junk_shape=junk_shape,
        ), cluster.cluster_id))
        if len(pool) >= limit:
            break
    return pool


def nominate_topics(
    bundle: schema.RetrievalBundle,
    query_plan: schema.QueryPlan,
    plan: schema.DiscoveryPlan,
    *,
    from_date: str,
    to_date: str,
    limit: int,
) -> list[Nomination]:
    """``nominate_topic_pool`` without the cluster ids: the one-shot
    discovery path's contract (see that function for the full semantics)."""
    return [
        nomination
        for nomination, _cluster_id in nominate_topic_pool(
            bundle, query_plan, plan, from_date=from_date, to_date=to_date, limit=limit,
        )
    ]


# Enrichment fan-out bounds. Sub-runs hit the same upstream APIs as a normal
# research pass, so parallelism stays low and the whole batch runs against a
# wall-clock budget - a slow topic is dropped, never fatal.
ENRICH_LIMIT = 6
ENRICH_DEPTH = "quick"
ENRICH_MAX_WORKERS = 3
ENRICH_BUDGET_SECONDS = 240.0


@dataclass
class EnrichedTopic:
    """A nomination plus the full-pipeline evidence gathered for it.

    ``report`` is None when enrichment for this topic failed or ran past the
    batch budget - the topic survives as nomination-only and the confidence
    floor downstream decides whether its seed evidence is enough to show.
    """

    nomination: Nomination
    report: schema.Report | None = None
    error: str | None = None


def enrich_nominations(
    nominations: list[Nomination],
    *,
    config: dict[str, Any],
    requested_sources: list[str] | None = None,
    mock: bool = False,
    depth: str = ENRICH_DEPTH,
    lookback_days: int = 30,
    as_of_date: str | None = None,
    max_workers: int = ENRICH_MAX_WORKERS,
    budget_seconds: float = ENRICH_BUDGET_SECONDS,
) -> list[EnrichedTopic]:
    """Stage 2 of discovery: run the real research pipeline on each nomination.

    Each nominated topic gets a full ``run()`` pass (``internal_subrun=True``,
    same lane as comparison-mode sub-runs), which buys the whole multi-source
    corpus - Reddit with comments, X, YouTube, Techmeme, arXiv, HN, Polymarket,
    web - plus clustering and ranking, with zero bespoke fetch code.

    Failure containment: a topic whose sub-run raises is returned with
    ``report=None`` and the error recorded; topics still unfinished when the
    batch budget expires are likewise dropped to nomination-only. The batch
    never raises and preserves nomination order.
    """
    if not nominations:
        return []

    # Cooperative cancel: not-yet-started sub-runs and streams skip new
    # network work once the batch budget expires. The event rides the
    # per-worker config copy into run() -> _retrieve_stream_impl, which exits
    # early when set; in-flight requests still run to their own timeouts.
    cancel = threading.Event()
    deadline = _research_deadline(config, max(1.0, budget_seconds))

    def _run_one(nomination: Nomination) -> schema.Report:
        worker_config = dict(config)
        worker_config["_enrich_cancel"] = cancel
        worker_config["_research_deadline"] = deadline
        if not (requested_sources and "podcasts" in normalize_requested_sources(requested_sources or [])):
            worker_config["_suppress_podcasts_internal"] = True
        _check_research(worker_config)
        return run(
            topic=nomination.name,
            config=worker_config,
            depth=depth,
            requested_sources=requested_sources,
            mock=mock,
            lookback_days=lookback_days,
            as_of_date=as_of_date,
            internal_subrun=True,
            # Enrichment passes never carry a connector envelope, so the
            # per-session lane signal must not plan X in and record a
            # spurious X error on every nominated topic.
            suppress_x_host_lane=True,
        )

    # Daemon threads + a semaphore instead of ThreadPoolExecutor: executor
    # threads are non-daemon and joined at interpreter shutdown, so one hung
    # sub-run could keep the whole process alive long after its topic was
    # downgraded to nomination-only. Daemon workers make the wall-clock budget
    # real - stragglers cannot delay process exit. Abandonment is safe because
    # internal_subrun passes write nothing to disk (no save, no library sync,
    # no store), and every fetch layer inside run() carries its own timeout.
    youtube_yt.reset_search_cache()
    podcasts.reset_search_cache()
    enriched: dict[str, EnrichedTopic] = {}
    results_queue: queue.Queue[tuple[Nomination, schema.Report | None, Exception | None]] = queue.Queue()
    slots = threading.Semaphore(max(1, max_workers))

    def _worker(nomination: Nomination) -> None:
        with slots:
            if cancel.is_set():
                results_queue.put((nomination, None, TimeoutError("enrichment budget exhausted")))
                return
            try:
                results_queue.put((nomination, _run_one(nomination), None))
            except Exception as exc:  # noqa: BLE001 - containment is the contract
                results_queue.put((nomination, None, exc))

    with fetch_memo.run_scope():
        for nomination in nominations:
            ctx = contextvars.copy_context()
            threading.Thread(
                target=ctx.run,
                args=(_worker, nomination),
                name=f"discover-enrich-{nomination.name[:32]}",
                daemon=True,
            ).start()

    def _record_result(
        nomination: Nomination,
        report: schema.Report | None,
        exc: Exception | None,
    ) -> None:
        if exc is None:
            enriched[nomination.name] = EnrichedTopic(
                nomination=nomination, report=report,
            )
            return
        if isinstance(exc, TimeoutError) and time.monotonic() >= deadline:
            # A sub-run's budget-exhaustion TimeoutError at/past the deadline
            # keeps the canonical "enrichment budget exhausted" downgrade below.
            return
        enriched[nomination.name] = EnrichedTopic(
            nomination=nomination,
            error=f"{type(exc).__name__}: {exc}",
        )
        print(
            f"[Discover] enrichment failed for {nomination.name!r}: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )

    pending = len(nominations)
    try:
        while pending and (remaining := deadline - time.monotonic()) > 0:
            try:
                nomination, report, exc = results_queue.get(timeout=min(remaining, 0.5))
            except queue.Empty:
                continue
            pending -= 1
            _record_result(nomination, report, exc)
        # Drain any additional reports that already landed in the queue before
        # or right at the deadline boundary so completed work is never dropped.
        while pending:
            try:
                nomination, report, exc = results_queue.get_nowait()
            except queue.Empty:
                break
            pending -= 1
            _record_result(nomination, report, exc)
    finally:
        # Budget expired (or all done, or the drain itself failed):
        # unfinished topics fall through below as nomination-only; their
        # daemon workers are abandoned and cannot block exit. Signal
        # cooperative cancel so queued workers skip new sub-runs and
        # not-yet-started streams exit early; in-flight spend continues to
        # its own timeout.
        cancel.set()

    results: list[EnrichedTopic] = []
    for nomination in nominations:
        entry = enriched.get(nomination.name)
        if entry is None:
            entry = EnrichedTopic(
                nomination=nomination,
                error="enrichment budget exhausted",
            )
            print(
                f"[Discover] enrichment budget exhausted before {nomination.name!r} "
                "finished; keeping nomination-only evidence",
                file=sys.stderr,
            )
        results.append(entry)
    return results


def _enriched_evidence_items(entry: EnrichedTopic) -> list[schema.SourceItem]:
    """The items a topic is judged on: the enriched corpus when the pipeline
    pass succeeded, the nomination's seed items otherwise."""
    if entry.report is not None:
        flattened: list[schema.SourceItem] = []
        for source_items in entry.report.items_by_source.values():
            flattened.extend(source_items)
        if flattened:
            return flattened
    return entry.nomination.items


def _best_community_comment(items: list[schema.SourceItem]) -> str | None:
    """The strongest verbatim community comment across a topic's evidence,
    formatted with attribution - the voice-of-the-people line on a trend card.

    Vote strength is per-platform-normalized (signals.normalized_comment_vote)
    so one viral platform's counts don't drown out the rest.
    """
    best: tuple[float, str, str | None, float | int | None] | None = None
    for item in items:
        comments = item.metadata.get("top_comments") or []
        for comment in comments:
            # A pending comment's score is withheld, so it has no vote strength.
            if not isinstance(comment, dict) or comment.get("score_pending"):
                continue
            body = (comment.get("excerpt") or comment.get("text") or comment.get("body") or "").strip()
            if len(body) < 12:
                continue
            strength = signals.normalized_comment_vote(item.source, comment.get("score"))
            if best is None or strength > best[0]:
                best = (strength, body, comment.get("author"), comment.get("score"))
    if best is None:
        return None
    _, body, author, score = best
    # Comment bodies that themselves start/end with quote characters would
    # render as doubled quotes inside our wrapping quotes.
    body = body.strip('"“”‘’\'').strip()
    if len(body) > 200:
        body = body[:197].rsplit(" ", 1)[0] + "..."
    attribution = f" - {author}" if author else ""
    votes = (
        f" ({int(score):,} votes)"
        if isinstance(score, (int, float)) and not isinstance(score, bool) and score > 0
        else ""
    )
    return f'"{body}"{attribution}{votes}'


@dataclass(frozen=True)
class _DiscoverySweep:
    """The shared front half of both discovery entry points: the resolved
    plan and window, the swept listing bundle, and finalized per-source
    status. Everything downstream (judging, enrichment, floor, queue)
    belongs to the caller's leg."""

    plan: schema.DiscoveryPlan
    query_plan: schema.QueryPlan
    from_date: str
    to_date: str
    bundle: schema.RetrievalBundle
    source_status: dict[str, schema.SourceOutcome]


def _discovery_sweep(
    *,
    domain: str,
    config: dict[str, Any],
    depth: str,
    requested_sources: list[str] | None,
    mock: bool,
    subreddits: list[str] | None,
    lookback_days: int,
    as_of_date: str | None,
) -> _DiscoverySweep:
    """Resolve the momentum window, validate/bound the listing sources, build
    the discovery plan, sweep the river feeds, and finalize source status.

    Shared verbatim by ``run_discover`` (one-shot) and
    ``run_discover_nominate`` (protocol leg 1) so the two paths can never
    drift on what a sweep means."""
    from_date, to_date = dates.get_date_range(lookback_days, as_of_date=as_of_date)
    requested = normalize_requested_sources(requested_sources)
    unsupported = sorted(set(requested or []) - set(DISCOVERY_SOURCES))
    if unsupported:
        raise ValueError(
            "Discovery supports listing sources only: reddit, hackernews, digg "
            f"(unsupported: {', '.join(unsupported)})"
        )
    available = list(DISCOVERY_SOURCES) if mock else [
        source for source in available_sources(config, requested, x_pending=False)
        if source in DISCOVERY_SOURCES
    ]
    if requested:
        available = [source for source in available if source in requested]
    plan = planner.build_discovery_plan(
        domain,
        available_sources=available,
        subreddits=subreddits,
    )

    global_mode = not plan.domain
    domain_label = plan.domain or "everything"
    query_plan = schema.QueryPlan(
        intent="breaking_news",
        freshness_mode="breaking",
        cluster_mode="story",
        raw_topic=plan.domain,
        subqueries=[schema.SubQuery(
            label="discovery-listings",
            search_query=plan.domain,
            ranking_query=f"What is accelerating in {domain_label}?",
            sources=list(plan.sources),
        )],
        source_weights={source: 1.0 for source in plan.sources},
        notes=["discover-mode", "listing-sweep"],
    )

    with fetch_memo.run_scope():
        bundle = nominate_candidates(
            plan,
            from_date=from_date,
            to_date=to_date,
            depth=depth,
            mock=mock,
            config=config,
            lookback_days=lookback_days,
            # Global trending has no keyword to gate against - the river feeds' own
            # hot ranking is the signal and the confidence floor culls the junk.
            keyword_gate=not global_mode,
        )

    source_status: dict[str, schema.SourceOutcome] = {}
    for source in DISCOVERY_SOURCES:
        if source in bundle.source_status:
            continue
        detail = (
            "Source is not configured for discovery."
        )
        source_status[source] = schema.SourceOutcome(
            source=source,
            state=schema.SKIPPED_UNCONFIGURED,
            attempted=False,
            detail=detail,
            fix_hint="doctor",
        )
    source_status.update(_finalize_source_status(bundle.source_status, bundle.items_by_source))
    return _DiscoverySweep(
        plan=plan,
        query_plan=query_plan,
        from_date=from_date,
        to_date=to_date,
        bundle=bundle,
        source_status=source_status,
    )


def _degraded_discovery_sources(
    source_status: dict[str, schema.SourceOutcome],
) -> list[str]:
    """Sources whose outcome is neither clean nor an expected skip."""
    return [
        source for source, outcome_state in source_status.items()
        if outcome_state.state not in {health.OK, schema.NO_RESULTS, schema.SKIPPED_UNCONFIGURED}
    ]


@dataclass(frozen=True)
class DiscoverNominateResult:
    """Leg 1 output of the host-judged discovery protocol: the ranked judge
    pool as ``(nomination, cluster_id)`` pairs plus the sweep context the CLI
    needs to write the nominations bundle - or to render the nothing-solid
    brief when the pool is empty."""

    plan: schema.DiscoveryPlan
    from_date: str
    to_date: str
    source_status: dict[str, schema.SourceOutcome]
    pool: list[tuple[Nomination, str]]
    warnings: list[str] = field(default_factory=list)


def run_discover_nominate(
    *,
    domain: str,
    config: dict[str, Any],
    depth: str = "default",
    requested_sources: list[str] | None = None,
    mock: bool = False,
    subreddits: list[str] | None = None,
    lookback_days: int = 30,
    as_of_date: str | None = None,
) -> DiscoverNominateResult:
    """Protocol leg 1: sweep the listings and build the FULL judge pool.

    Same sweep and clustering as ``run_discover``, but the pool is cut at
    ``rerank.JUDGE_POOL_LIMIT`` (not the enrichment limit). Like every
    discovery path it is deterministic-heuristic: no provider is ever
    resolved, so names and junk flags are the ``topic_shape`` baselines the
    host judges against. No enrichment, no confidence floor, no queue
    writes - those belong to legs 2 and 3.
    """
    sweep = _discovery_sweep(
        domain=domain,
        config=config,
        depth=depth,
        requested_sources=requested_sources,
        mock=mock,
        subreddits=subreddits,
        lookback_days=lookback_days,
        as_of_date=as_of_date,
    )
    pool = nominate_topic_pool(
        sweep.bundle, sweep.query_plan, sweep.plan,
        from_date=sweep.from_date,
        to_date=sweep.to_date,
        limit=rerank.JUDGE_POOL_LIMIT,
    )
    return DiscoverNominateResult(
        plan=sweep.plan,
        from_date=sweep.from_date,
        to_date=sweep.to_date,
        source_status=sweep.source_status,
        pool=pool,
        warnings=list(sweep.bundle.artifacts.get("x_partial_coverage", [])),
    )


def nominate_nothing_solid_report(result: DiscoverNominateResult) -> schema.DiscoveryReport:
    """The honest-empty leg-1 report: a zero-nomination sweep renders the
    same nothing-solid brief a one-shot run would (and writes no bundle)."""
    warnings = [
        "The listing sweep nominated no topics this window; reporting "
        "nothing solid instead of ranked noise."
    ]
    failed = _degraded_discovery_sources(result.source_status)
    if failed:
        warnings.append(f"Some discovery sources degraded: {', '.join(sorted(failed))}.")
    warnings.extend(result.warnings)
    return schema.DiscoveryReport(
        domain=result.plan.domain,
        range_from=result.from_date,
        range_to=result.to_date,
        generated_at=datetime.now(timezone.utc).isoformat(),
        plan=result.plan,
        topics=[],
        source_status=result.source_status,
        warnings=warnings,
        outcome="nothing-solid",
        weak_signal=None,
    )


def _floor_survivor_records(
    enriched_entries: list[EnrichedTopic],
    *,
    to_date: str,
    topic_limit: int,
) -> tuple[
    list[dict[str, Any]],
    tuple[float, str] | None,
    tuple[float, str] | None,
]:
    """Apply the discovery confidence floor to enriched entries in order,
    returning the survivor records plus the strongest non-junk and junk weak
    signals among the failures.

    Shared verbatim by ``run_discover`` (one-shot) and ``run_discover_resume``
    (protocol leg 2) so floor semantics can never drift between the paths.
    """
    survivors: list[dict[str, Any]] = []
    weak_signal: tuple[float, str] | None = None
    junk_weak_signal: tuple[float, str] | None = None
    for entry in enriched_entries:
        nomination = entry.nomination
        evidence_items = _enriched_evidence_items(entry)
        sources = sorted({item.source for item in evidence_items})
        native_total = sum(
            rerank.discovery_engagement_total(item) for item in evidence_items
        )
        score = rerank.discovery_velocity_score(evidence_items, as_of_date=to_date)
        if not rerank.passes_discovery_floor(
            source_count=len(sources),
            engagement_total=native_total,
            item_count=len(evidence_items),
            junk_shape=nomination.junk_shape,
            # Junk corroboration counts distinct SEED listing sources, never
            # the enriched corpus - a successful enrichment pass is
            # multi-source for almost any topic, so it would never bind.
            seed_source_count=len({item.source for item in nomination.items}),
        ):
            # Sub-floor evidence never ranks; remember what came closest so a
            # nothing-solid brief can still name the strongest weak signal.
            # Junk-shaped failures are tracked separately: the brief prefers
            # the strongest NON-junk failure and names a junk one only when
            # every failure is junk-shaped (never empty when failures exist).
            if nomination.junk_shape:
                if junk_weak_signal is None or score > junk_weak_signal[0]:
                    junk_weak_signal = (score, nomination.name)
            elif weak_signal is None or score > weak_signal[0]:
                weak_signal = (score, nomination.name)
            continue
        if len(survivors) >= topic_limit:
            break
        source_phrase = ", ".join(sources[:-1]) + (
            f" and {sources[-1]}" if len(sources) > 1 else (sources[0] if sources else "the listings")
        )
        noun = "evidence item" if entry.report is not None else "listing item"
        why = (
            f"{len(evidence_items)} {noun}{'s' if len(evidence_items) != 1 else ''} on "
            f"{source_phrase} generated {native_total:,.0f} native interactions. "
            f"{nomination.summary[:220]}"
        )
        top_comment = _best_community_comment(evidence_items) if entry.report is not None else None
        # Stage-2 angle input: the survivor's strongest evidence, enriched
        # corpus when the pipeline pass succeeded, seed items otherwise
        # (evidence_items already resolves that).
        top_titles = [
            item.title.strip()
            for item in sorted(
                evidence_items,
                key=rerank.discovery_engagement_total,
                reverse=True,
            )
            if item.title and item.title.strip()
        ][:3]
        survivors.append({
            "name": nomination.name,
            "why": why,
            "momentum": _discovery_momentum(evidence_items, to_date),
            "velocity_score": round(score, 2),
            "sources": sources,
            "engagement_by_source": _discovery_engagement(evidence_items),
            "evidence_urls": list(dict.fromkeys(item.url for item in evidence_items if item.url))[:5],
            "top_comment": top_comment,
            "titles": "; ".join(top_titles),
            "engagement_phrase": f"{native_total:,.0f} native interactions across {source_phrase}",
        })
    return survivors, weak_signal, junk_weak_signal


def _fold_same_story_records(survivors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Same-story fold + velocity ordering over floor-survivor records.

    Floor survivors that share enriched evidence are the SAME story wearing
    two judged names (the real-run failure: two topics quoting the identical
    1,635-vote comment). Duplicates = identical non-None top comment OR >= 2
    shared evidence URLs; the lower-velocity twin is dropped, and a winning
    replacement re-scans the kept list to a fixpoint so chained overlap
    (A~C~B) still collapses to one survivor. Selection stays seed-ordered
    upstream; this only prunes, then sorts by displayed velocity (stable) so
    rank 1 is the highest velocity_score.
    """
    def _same_story(a: dict[str, Any], b: dict[str, Any]) -> bool:
        if a["top_comment"] is not None and a["top_comment"] == b["top_comment"]:
            return True
        return len(set(a["evidence_urls"]) & set(b["evidence_urls"])) >= 2

    folded: list[dict[str, Any]] = []
    for record in survivors:
        # Fold to a fixpoint: when the incoming record REPLACES a kept one,
        # the replacement may share evidence with entries the dropped record
        # never matched (three-way chains: A kept, C shares the comment with
        # A and URLs with B). The winner re-scans the remaining kept entries
        # until nothing matches, so one story always yields one survivor.
        incoming: dict[str, Any] | None = record
        while incoming is not None:
            dup_index = next(
                (index for index, kept in enumerate(folded) if _same_story(incoming, kept)),
                None,
            )
            if dup_index is None:
                folded.append(incoming)
                break
            kept = folded[dup_index]
            if incoming["velocity_score"] > kept["velocity_score"]:
                folded.pop(dup_index)
                dropped_name, kept_name = kept["name"], incoming["name"]
            else:
                dropped_name, kept_name = incoming["name"], kept["name"]
                incoming = None  # dropped; the kept entry stays in place
            log.source_log(
                "Discover",
                f"folded duplicate story {dropped_name!r} into {kept_name!r} (shared evidence)",
                tty_only=False,
            )

    folded.sort(key=lambda record: record["velocity_score"], reverse=True)
    return folded


def _records_to_discovery_topics(
    folded: list[dict[str, Any]],
) -> list[schema.DiscoveryTopic]:
    """Folded survivor records to ranked topics (ranks = 1-based positions)."""
    return [
        schema.DiscoveryTopic(
            rank=position,
            name=record["name"],
            why_spiking=record["why"],
            momentum=record["momentum"],
            velocity_score=record["velocity_score"],
            sources=record["sources"],
            engagement_by_source=record["engagement_by_source"],
            command=f'/last30days "{record["name"].replace(chr(34), chr(39))}"',
            evidence_urls=record["evidence_urls"],
            top_comment=record["top_comment"],
            corroboration_count=len(record["sources"]),
        )
        for position, record in enumerate(folded, start=1)
    ]


def _discovery_report_warnings(
    topics: list[schema.DiscoveryTopic],
    outcome: str,
    source_status: dict[str, schema.SourceOutcome],
) -> list[str]:
    """Coverage warnings shared by the one-shot and resume discovery paths.
    The resume leg never re-sweeps: it passes the bundle's RESTORED leg-1
    sweep status, so a degraded feed from the sweep still reaches the leg-2
    report exactly as the one-shot reports it."""
    warnings: list[str] = []
    if outcome == "nothing-solid":
        warnings.append(
            "No topic cleared the discovery confidence floor this window; "
            "reporting nothing solid instead of ranked noise."
        )
    elif len(topics) < 5:
        warnings.append("Fewer than five topic clusters cleared the confidence floor this window.")
    if topics and all(len(topic.sources) == 1 for topic in topics):
        warnings.append("Discovery evidence is single-source; configure Digg for broader confirmation.")
    failed = _degraded_discovery_sources(source_status)
    if failed:
        warnings.append(f"Some discovery sources degraded: {', '.join(sorted(failed))}.")
    return warnings


def run_discover(
    *,
    domain: str,
    config: dict[str, Any],
    depth: str = "default",
    requested_sources: list[str] | None = None,
    mock: bool = False,
    subreddits: list[str] | None = None,
    lookback_days: int = 30,
    as_of_date: str | None = None,
    limit: int = 10,
    enrich: bool = False,
    enrich_requested_sources: list[str] | None = None,
) -> schema.DiscoveryReport:
    """Sweep category listings and rank the topics gaining velocity.

    ``requested_sources`` bounds the listing sweep (discovery-capable feeds
    only). ``enrich_requested_sources`` bounds the per-topic research passes:
    None means every available source - which is what lets Techmeme, arXiv,
    YouTube, Polymarket, and community comments reach discovery despite having
    no river feed of their own. Pass the user's original --search list here so
    an explicit source boundary holds through enrichment too.
    """
    sweep = _discovery_sweep(
        domain=domain,
        config=config,
        depth=depth,
        requested_sources=requested_sources,
        mock=mock,
        subreddits=subreddits,
        lookback_days=lookback_days,
        as_of_date=as_of_date,
    )
    plan = sweep.plan
    from_date, to_date = sweep.from_date, sweep.to_date
    source_status = sweep.source_status

    # The engine never names or angles topics with an LLM: the one-shot path
    # is deterministic-heuristic by design, and reasoning-model judgment
    # lives in the host-judged SKILL.md protocol. Say so loudly once per live
    # run; --mock stays silent (a deliberate mock run is not a degraded run).
    if not mock:
        log.source_log(
            "Discover",
            "one-shot run: topic names use deterministic heuristics and no "
            "content angles are generated - a reasoning-model host running "
            "the SKILL.md discovery protocol gets host-judged names, junk "
            "filtering, and podcast/X angles",
            tty_only=False,
        )

    topic_limit = max(5, min(10, limit))
    nominations = nominate_topics(
        sweep.bundle, sweep.query_plan, plan,
        from_date=from_date,
        to_date=to_date,
        limit=ENRICH_LIMIT if enrich else topic_limit,
    )

    if enrich and nominations:
        enriched_entries = enrich_nominations(
            nominations,
            config=config,
            requested_sources=enrich_requested_sources,
            mock=mock,
            lookback_days=lookback_days,
            as_of_date=as_of_date,
        )
    else:
        enriched_entries = [
            EnrichedTopic(nomination=nomination) for nomination in nominations
        ]

    survivors, weak_signal, junk_weak_signal = _floor_survivor_records(
        enriched_entries, to_date=to_date, topic_limit=topic_limit,
    )
    folded = _fold_same_story_records(survivors)
    # One-shot topics ship without angles (podcast_angle / x_article_angle
    # stay None and the renderer omits those lines): content angles are a
    # host-judged protocol deliverable, written on the finalize leg.
    topics = _records_to_discovery_topics(folded)

    if weak_signal is None:
        weak_signal = junk_weak_signal

    outcome = "ok" if topics else "nothing-solid"

    return schema.DiscoveryReport(
        domain=plan.domain,
        range_from=from_date,
        range_to=to_date,
        generated_at=datetime.now(timezone.utc).isoformat(),
        plan=plan,
        topics=topics,
        source_status=source_status,
        warnings=(
            _discovery_report_warnings(topics, outcome, source_status)
            + sweep.bundle.artifacts.get("x_partial_coverage", [])
        ),
        outcome=outcome,
        weak_signal=weak_signal[1] if weak_signal and not topics else None,
    )


# Protocol leg 2 (resume) deep-tier enrichment bounds. The module-level
# ENRICH_* constants above stay the one-shot --discover contract (quick depth,
# 240s budget, 3 workers); a deep-tier bundle upgrades its per-topic sub-runs
# to the default research depth with a wider wall-clock budget and one more
# worker, because leg 2 is the protocol's only research pass. Shallow-tier
# bundles keep the one-shot quick constants. Both tiers flow through
# enrich_nominations' PARAMETERS - the constants themselves are never edited,
# so neither tier can leak into the other path.
RESUME_DEEP_ENRICH_DEPTH = "default"
RESUME_DEEP_ENRICH_MAX_WORKERS = 4
RESUME_DEEP_ENRICH_BUDGET_SECONDS = 450.0


def _resume_enrich_budget_seconds(config: dict[str, Any]) -> float:
    """Deep-tier batch budget: LAST30DAYS_ENRICH_BUDGET_SECONDS from the
    RESOLVED config dict only (env.get_config already layers the process env
    over the .env files) - never read from bare os.environ. Blank,
    non-numeric, or non-positive values fall back to the 450s default."""
    raw = config.get("LAST30DAYS_ENRICH_BUDGET_SECONDS")
    if raw is None or str(raw).strip() == "":
        return RESUME_DEEP_ENRICH_BUDGET_SECONDS
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return RESUME_DEEP_ENRICH_BUDGET_SECONDS
    return value if value > 0 else RESUME_DEEP_ENRICH_BUDGET_SECONDS


@dataclass(frozen=True)
class DiscoverResumeResult:
    """Leg 2 output of the host-judged discovery protocol: the floored,
    folded, velocity-ranked report plus the per-topic angle inputs (keyed by
    surviving nomination id) that the host writes leg-3 angles from.
    ``report.source_status`` is the bundle's restored leg-1 sweep status -
    leg 2 never re-sweeps the listing feeds, so the sweep's degraded-coverage
    signal must survive the handoff instead of reading as clean."""

    report: schema.DiscoveryReport
    angle_inputs: dict[str, dict[str, str]]


def run_discover_resume(
    bundle: Any,
    judgments: dict[str, Any],
    *,
    config: dict[str, Any],
    mock: bool = False,
) -> DiscoverResumeResult:
    """Protocol leg 2: apply host judgments to the leg-1 bundle, enrich the
    slot winners, and floor/fold/rank on the same code path as the one-shot
    run.

    ``bundle`` is a ``discovery_handoff.NominationsBundle`` and ``judgments``
    the mapping ``discovery_handoff.read_judgments`` returns (annotated
    loosely because discovery_handoff imports this module at load time).

    Judgment application is per field: an absent host name falls back to the
    bundle's heuristic name, an absent junk flag to the heuristic junk flag,
    and absent worthiness to the neutral blend default (None -> 50 inside
    ``rerank.judge_blended_score`` - the same treatment the judge-absent path
    always used). Applied names are collision-resolved over the whole pool
    before anything keys on them, and the applied name IS the enrichment
    sub-run topic.

    Slot selection: host-junk rows never contend for enrichment slots, and a
    heuristic-junk fallback row with fewer than ``rerank.FLOOR_MIN_SOURCES``
    distinct seed sources is skipped pre-enrichment (it structurally cannot
    pass the floor's seed-corroboration rule). Both stay eligible to be the
    junk-tracked weak signal of a nothing-solid brief, and the brief prefers
    a non-junk weak signal exactly like the one-shot path. At the floor,
    host-judged rows pass ``junk_shape=False`` (host-junk never earned a
    slot) while heuristic-fallback rows keep their heuristic flag with the
    existing seed-source corroboration.

    Velocity, momentum, and the enrichment window all score against the
    bundle's momentum window (from_date/to_date), never the resume-time
    clock: the host may judge up to the handoff TTL after the sweep, and the
    numbers must describe the window the sweep captured.
    """
    # Runtime-only import: discovery_handoff imports pipeline at module load,
    # so the reverse import must happen at call time (no import-time cycle).
    from . import discovery_handoff

    to_date = bundle.to_date
    verdicts = [
        discovery_handoff.judgment_for(judgments, entry.nomination_id)
        for entry in bundle.nominations
    ]
    applied_names = discovery_handoff.resolve_name_collisions([
        (
            entry.nomination,
            verdict.name or entry.heuristic_name or entry.nomination.name,
        )
        for entry, verdict in zip(bundle.nominations, verdicts)
    ])

    ranked: list[tuple[float, str, Nomination]] = []
    junk_weak_signal: tuple[float, str] | None = None
    for entry, verdict, name in zip(bundle.nominations, verdicts, applied_names):
        items = entry.nomination.items
        velocity = rerank.discovery_velocity_score(items, as_of_date=to_date)
        seed_source_count = len({item.source for item in items})
        host_junk = verdict.junk is True
        fallback_junk = verdict.junk is None and entry.heuristic_junk
        if host_junk or (
            fallback_junk and seed_source_count < rerank.FLOOR_MIN_SOURCES
        ):
            if junk_weak_signal is None or velocity > junk_weak_signal[0]:
                junk_weak_signal = (velocity, name)
            continue
        worthiness = (
            float(verdict.worthiness) if verdict.worthiness is not None else None
        )
        blended = rerank.judge_blended_score(velocity, worthiness)
        ranked.append((
            blended,
            entry.nomination_id,
            replace(
                entry.nomination,
                name=name,
                seed_score=blended,
                junk_shape=(
                    False if verdict.junk is not None else entry.heuristic_junk
                ),
                worthiness=worthiness,
            ),
        ))

    ranked.sort(key=lambda row: (-row[0], row[2].name.lower()))
    selected = ranked[:ENRICH_LIMIT]
    nominations = [nomination for _blended, _nomination_id, nomination in selected]

    if bundle.tier == "shallow":
        depth, max_workers, budget_seconds = (
            ENRICH_DEPTH, ENRICH_MAX_WORKERS, ENRICH_BUDGET_SECONDS,
        )
    else:
        depth = RESUME_DEEP_ENRICH_DEPTH
        max_workers = RESUME_DEEP_ENRICH_MAX_WORKERS
        budget_seconds = _resume_enrich_budget_seconds(config)

    enriched_entries = enrich_nominations(
        nominations,
        config=config,
        requested_sources=bundle.enrichment_source_boundary,
        mock=mock,
        depth=depth,
        lookback_days=bundle.lookback_days,
        as_of_date=to_date,
        max_workers=max_workers,
        budget_seconds=budget_seconds,
    ) if nominations else []

    # topic_limit mirrors the one-shot default cap (limit=10); the slot cut
    # above already bounds the pool at ENRICH_LIMIT.
    survivors, weak_signal, floor_junk_weak_signal = _floor_survivor_records(
        enriched_entries, to_date=to_date, topic_limit=10,
    )
    if floor_junk_weak_signal is not None and (
        junk_weak_signal is None
        or floor_junk_weak_signal[0] > junk_weak_signal[0]
    ):
        junk_weak_signal = floor_junk_weak_signal
    folded = _fold_same_story_records(survivors)
    topics = _records_to_discovery_topics(folded)

    nomination_id_by_name = {
        nomination.name: nomination_id
        for _blended, nomination_id, nomination in selected
    }
    angle_inputs = {
        nomination_id_by_name[record["name"]]: {
            "name": record["name"],
            "titles": record["titles"],
            "top_comment": record["top_comment"] or "",
            "engagement": record["engagement_phrase"],
        }
        for record in folded
    }

    if weak_signal is None:
        weak_signal = junk_weak_signal
    outcome = "ok" if topics else "nothing-solid"
    plan = schema.DiscoveryPlan(
        domain=bundle.domain,
        category=None,
        subreddits=[],
        sources=(
            list(bundle.requested_sources)
            if bundle.requested_sources
            else sorted({
                item.source
                for entry in bundle.nominations
                for item in entry.nomination.items
            })
        ),
    )
    # The bundle's restored leg-1 sweep status (empty for pre-field bundles):
    # degraded sweep coverage must reach this report's status map and its
    # degraded-sources warning exactly as the one-shot reports it.
    source_status = dict(getattr(bundle, "source_status", None) or {})
    report = schema.DiscoveryReport(
        domain=bundle.domain,
        range_from=bundle.from_date,
        range_to=to_date,
        generated_at=datetime.now(timezone.utc).isoformat(),
        plan=plan,
        topics=topics,
        source_status=source_status,
        warnings=(
            _discovery_report_warnings(topics, outcome, source_status)
            + list(getattr(bundle, "warnings", None) or [])
        ),
        outcome=outcome,
        weak_signal=weak_signal[1] if weak_signal and not topics else None,
    )
    return DiscoverResumeResult(report=report, angle_inputs=angle_inputs)


def diagnose(
    config: dict[str, Any],
    requested_sources: list[str] | None = None,
    *,
    safe: bool = False,
    x_envelope: bool = False,
    probe_x: bool = True,
) -> dict[str, Any]:
    # ``x_envelope`` is True when a validated --x-posts envelope is present for
    # this invocation, so available_sources lists x even without a backend
    # and the optional-source omission note does not fire.
    requested_sources = normalize_requested_sources(requested_sources)
    probe_x = (
        probe_x and not safe and not x_envelope
        and not env.x_host_lane_declared(config)
        and (requested_sources is None or "x" in requested_sources)
        and "x" not in _excluded_sources(config)
    )
    google_key = _google_key(config)
    x_status = env.get_x_source_status(config, probe=probe_x)
    # Compute once and reuse for both the diag flag and available_sources below.
    # safe=True (doctor/--diagnose/--preflight) must stay network-free.
    x_pending = (
        env.x_pending_browser_auth(config, local_only=not probe_x)
        and health.probe_dependency("node").status == health.OK
    )
    native_web_backend = None
    if config.get("BRAVE_API_KEY"):
        native_web_backend = "brave"
    elif config.get("EXA_API_KEY"):
        native_web_backend = "exa"
    elif config.get("SERPER_API_KEY"):
        native_web_backend = "serper"
    elif config.get("PARALLEL_API_KEY"):
        native_web_backend = "parallel"
    providers_status = {
        "google": bool(google_key),
        "openai": bool(config.get("OPENAI_API_KEY")) and config.get("OPENAI_AUTH_STATUS") == env.AUTH_STATUS_OK,
        "xai": bool(config.get("XAI_API_KEY")),
        "openrouter": bool(config.get("OPENROUTER_API_KEY")),
        "perplexity": bool(config.get("PERPLEXITY_API_KEY")),
    }
    reasoning_provider_available = any(
        providers_status[name] for name in ("google", "openai", "xai", "openrouter")
    )
    external_commands = {
        "yt-dlp": bool(which("yt-dlp")),
        "digg-pp-cli": bool(which("digg-pp-cli")),
        "arxiv-pp-cli": bool(which("arxiv-pp-cli")),
        "techmeme-pp-cli": bool(which("techmeme-pp-cli")),
        "trustpilot-pp-cli": bool(which("trustpilot-pp-cli")),
        "brightdata": bool(which("brightdata")),
        "gh": bool(which("gh")),
    }
    # Network-free two-field probe (bird_installed/bird_authenticated
    # precedent): "installed" is PATH resolution, "authenticated" is a
    # presence-only credential signal that never reads the secret.
    brightdata_status = brightdata.gate_status(config)
    credential_destinations = {
        "global_env": str(env.CONFIG_FILE) if env.CONFIG_FILE else None,
    }
    browser_cookies = {
        "mode": config.get("_BROWSER_COOKIE_MODE", "off"),
        "browsers": list(config.get("_BROWSER_COOKIE_BROWSERS") or []),
        "reads_values": False if safe else config.get("_BROWSER_COOKIE_MODE") == "read",
    }
    ignored_project_keys = list(config.get("_IGNORED_PROJECT_CONFIG_KEYS") or [])
    ignored_endpoint_overrides = [
        key for key in ignored_project_keys if key in permission_preflight.ENDPOINT_OVERRIDE_KEYS
    ]
    local_writes: list[dict[str, str]] = []
    if config.get("LAST30DAYS_MEMORY_DIR"):
        local_writes.append({"kind": "report", "path": str(config.get("LAST30DAYS_MEMORY_DIR"))})
    reasoning_provider_cfg = (config.get("LAST30DAYS_REASONING_PROVIDER") or "auto").strip().lower()
    reasoning_provider_forced_local = reasoning_provider_cfg in {"local", "off", "none"}
    diag = {
        "providers": providers_status,
        "local_mode": not reasoning_provider_available or reasoning_provider_forced_local,
        "reasoning_provider": reasoning_provider_cfg,
        # The host-fetched connector lane serves X when no engine backend
        # exists and the model declared the lane.
        "x_backend": x_status["source"] or (
            "connector" if env.x_host_lane_declared(config) else None
        ),
        "bird_installed": x_status["bird_installed"],
        "bird_authenticated": x_status["bird_authenticated"],
        "bird_username": x_status["bird_username"],
        "x_pending_browser_auth": x_pending,
        "xquik_available": x_status.get("xquik_available", False),
        "xquik_working": x_status.get("xquik_working"),
        "xquik_status": x_status.get("xquik_status", ""),
        "native_web_backend": native_web_backend,
        "native_search": env.is_native_search(config),
        "has_scrapecreators": bool(config.get("SCRAPECREATORS_API_KEY")),
        "has_github": bool(config.get("GITHUB_TOKEN") or which("gh")),
        "brightdata_installed": brightdata_status["brightdata_installed"],
        "brightdata_authenticated": brightdata_status["brightdata_authenticated"],
        # Which backend would serve the amazon source: "brightdata" when its
        # CLI is ready, else "treg" when TREG_API_KEY is set and the store is
        # amazon.com, else None. Opt-in is reported by available_sources.
        "amazon_backend": amazon.backend(config),
        # Fresh browser session or a cached company record: the host resolves
        # a --trustpilot-domain only then. Local reads; never opens a browser.
        "trustpilot_can_run": (
            "trustpilot" not in _excluded_sources(config)
            and trustpilot.can_run_now(config)["can_run"]
        ),
        # safe=True (doctor/--diagnose/--preflight) must stay network-free:
        # answer X availability from local evidence only. x_pending is
        # precomputed by diagnose() to avoid double evaluation.
        "available_sources": available_sources(
            config, requested_sources, x_pending=x_pending, local_only=not probe_x,
            x_envelope=x_envelope,
        ),
        "safe": safe,
        "config_source": config.get("_CONFIG_SOURCE"),
        "ignored_project_config": config.get("_IGNORED_PROJECT_CONFIG"),
        "ignored_project_config_keys": ignored_project_keys,
        "ignored_endpoint_overrides": ignored_endpoint_overrides,
        "browser_cookies": browser_cookies,
        "external_commands": external_commands,
        "credential_destinations": credential_destinations,
        "local_writes": local_writes,
    }
    diag["permission_preflight"] = permission_preflight.build(
        config, diag, requested_sources=requested_sources,
    )
    return diag


def _inner_max_workers(stream_count: int, *, internal_subrun: bool) -> int:
    """Worker-pool size for the per-stream fanout inside a single pipeline run.

    Top-level runs use up to 16 workers. Subruns of ``run_competitor_fanout``
    cap the inner pool to 4 so a six-way competitor fan-out stays below
    roughly 30 worker threads in aggregate instead of ~96.
    """
    if internal_subrun:
        return max(2, min(4, stream_count or 1))
    return max(4, min(16, stream_count or 1))


def is_blank_save_dir(save_dir: Path | str | None) -> bool:
    """True when ``save_dir`` is a non-empty whitespace-only path string."""
    if save_dir is None:
        return False
    text = str(save_dir)
    return text != "" and not text.strip()


def is_scoped_save_dir(save_dir: Path | str | None) -> bool:
    """True when ``save_dir`` points to a directory other than DEFAULT_MEMORY_DIR.

    Preserves non-empty paths verbatim (never strips leading/trailing spaces).
    Whitespace-only inputs and resolution failures fail closed as scoped (True)
    so they never select the shared default library or global briefing archive.
    """
    if save_dir is None or str(save_dir) == "":
        return False
    if is_blank_save_dir(save_dir):
        return True
    try:
        return (
            Path(save_dir).expanduser().resolve()
            != Path(library.DEFAULT_MEMORY_DIR).expanduser().resolve()
        )
    except (OSError, ValueError, TypeError, RuntimeError):
        return True


def scoped_store_db_path(save_dir: Path | str | None) -> Path | None:
    """Return the scoped research.db path, or None to use the shared default store.

    Preserves non-empty paths verbatim and preserves an existing legacy
    ``DEFAULT_MEMORY_DIR/research.db`` created by earlier builds rather than
    abandoning its saved findings and discovery queue.
    """
    if save_dir is None or str(save_dir) == "":
        return None
    if is_blank_save_dir(save_dir):
        raise ValueError("--save-dir / LAST30DAYS_MEMORY_DIR cannot be whitespace-only.")
    try:
        resolved = Path(save_dir).expanduser().resolve()
    except (OSError, ValueError, TypeError, RuntimeError):
        return Path(save_dir).expanduser() / "research.db"
    candidate = resolved / "research.db"
    if is_scoped_save_dir(resolved):
        return candidate
    if candidate.is_file():
        return candidate
    return None


def library_context_index_path(
    config: dict[str, Any], save_dir: Path | str | None,
) -> Path | None:
    setting = str(config.get("LAST30DAYS_LIBRARY_CONTEXT") or "off").strip().lower()
    if (
        setting in {"0", "false", "no", "off"}
        or save_dir == ""
        or is_blank_save_dir(save_dir)
        or (save_dir is None and is_blank_save_dir(config.get("LAST30DAYS_MEMORY_DIR")))
    ):
        return None
    if path := config.get("_LAST30DAYS_LIBRARY_DB"):
        return Path(path).expanduser()
    if is_scoped_save_dir(save_dir):
        assert save_dir is not None
        return Path(save_dir).expanduser().resolve() / ".last30days-library.db"
    return library_index.DEFAULT_LIBRARY_DB


def _load_library_context(
    *,
    topic: str,
    config: dict[str, Any],
    mock: bool,
    internal_subrun: bool,
    x_handle: str | None,
    github_user: str | None,
    github_repos: list[str] | None,
    save_dir: Path | str | None = None,
) -> tuple[list[schema.LibraryContext], str | None]:
    """Resolve compact prior-run context without making a research run depend on it."""
    if mock or internal_subrun:
        return [], None
    db_path = library_context_index_path(config, save_dir)
    if db_path is None:
        return [], None

    scoped = is_scoped_save_dir(save_dir)
    memory_dir = (
        save_dir
        if save_dir is not None
        else config.get("LAST30DAYS_MEMORY_DIR") or library.DEFAULT_MEMORY_DIR
    )
    briefs_dir = config.get("_LAST30DAYS_LIBRARY_BRIEFS_DIR") or (
        Path(memory_dir).expanduser() / "briefings"
        if scoped
        else library.DEFAULT_BRIEFS_DIR
    )
    store_db = config.get("_LAST30DAYS_STORE_DB")
    if not store_db:
        # Scoped runs read only a store inside the save dir (usually absent);
        # the shared store would leak other scopes' sightings into this one.
        store_db = (
            scoped_store_db_path(save_dir)
            or library_index.DEFAULT_STORE_DB
        )
    queries = [topic, x_handle or "", github_user or "", *(github_repos or [])]
    queries = list(dict.fromkeys(value.strip() for value in queries if value and value.strip()))
    try:
        library_index.sync_library(memory_dir, briefs_dir, db_path=db_path)
        matches: list[library_index.LibrarySearchMatch] = []
        for query_text in queries:
            matches.extend(
                library_index.search(
                    query_text,
                    limit=6,
                    db_path=db_path,
                    store_db_path=store_db,
                )
            )
    except (library_index.LibrarySearchUnavailable, OSError, sqlite3.DatabaseError) as exc:
        return [], f"Library context unavailable: {exc}"

    contexts: list[schema.LibraryContext] = []
    seen_runs: set[tuple[str, date]] = set()
    for match in sorted(
        matches,
        key=lambda item: (-item.published_date.toordinal(), item.rank, item.topic.casefold()),
    ):
        if match.run_key in seen_runs:
            continue
        seen_runs.add(match.run_key)
        contexts.append(
            schema.LibraryContext(
                topic=match.topic,
                published_date=match.published_date.isoformat(),
                headline=match.headline,
                summary=match.snippet or match.headline,
                source_kind=match.source_kind,
            )
        )
        if len(contexts) == 3:
            break
    return contexts, None


def _scoped_fetch_memo(fn: Callable[..., schema.Report]) -> Callable[..., schema.Report]:
    """Isolate top-level ``pipeline.run`` calls in their own ``fetch_memo.run_scope()``."""
    @functools.wraps(fn)
    def _wrapped(*args: Any, **kwargs: Any) -> schema.Report:
        if kwargs.get("internal_subrun"):
            return fn(*args, **kwargs)
        with fetch_memo.run_scope():
            return fn(*args, **kwargs)
    return _wrapped


def _subquery_stream_topic(
    topic: str,
    subquery: schema.SubQuery,
    plan: schema.QueryPlan,
    person_ctx: Any = None,
) -> str:
    """The topic a source searches for one subquery.

    Most sources search the run topic, not the subquery's search text, so
    their query expanders see the user's own words. In a person run that
    topic is the person's name, which turned a planned company subquery
    ("Weber grills company news") into one more search for the name, and a
    pre-meeting brief came back with no company news at all. A person-run
    subquery that does not name the person searches its own text instead;
    the person-identity gate still decides what is kept.
    """
    if not getattr(plan, "person_run", False):
        return topic
    query = " ".join(str(subquery.search_query or "").split())
    if not query:
        return topic
    name = str(getattr(person_ctx, "full_name", "") or topic)
    name_tokens = re.findall(r"\w+", name.casefold())
    if not name_tokens:
        return topic
    query_tokens = set(re.findall(r"\w+", query.casefold()))
    # A person subquery names the whole person ("Heston Liebowitz Weber").
    # The surname alone is not enough: a company can share it ("Dyson
    # vacuum review" on a James Dyson run).
    if all(token in query_tokens for token in name_tokens):
        return topic
    return query


@_scoped_fetch_memo
def run(
    *,
    topic: str,
    config: dict[str, Any],
    depth: str,
    requested_sources: list[str] | None = None,
    mock: bool = False,
    x_handle: str | None = None,
    x_related: list[str] | None = None,
    web_backend: str | None = None,
    external_plan: dict | None = None,
    subreddits: list[str] | None = None,
    tiktok_hashtags: list[str] | None = None,
    tiktok_creators: list[str] | None = None,
    ig_creators: list[str] | None = None,
    ig_creator_feed: bool = False,
    lookback_days: int = 30,
    as_of_date: str | None = None,
    github_user: str | None = None,
    github_repos: list[str] | None = None,
    trustpilot_domain: str | None = None,
    trustpilot_domain_is_hint: bool = False,
    hiring_signals_mode: bool = False,
    internal_subrun: bool = False,
    suppress_x_host_lane: bool = False,
    save_dir: Path | str | None = None,
    corpus_dirs: list[str] | None = None,
    corpus_all_time: bool = False,
    x_posts: x_envelope.Envelope | None = None,
    reddit_threads: reddit_envelope.Envelope | None = None,
    shortform_urls: shortform_envelope.Envelope | None = None,
) -> schema.Report:
    _check_research(config)
    # Isolate run-scoped mutations (_financial_topic, envelopes, resolved
    # endpoints, lane budgets) from the caller's dict so concurrent callers
    # (comparison fan-out, discovery enrichment) never race or leak state.
    config = dict(config)
    web_backend = env.web_backend(config, web_backend)
    config['_web_backend_override'] = web_backend
    if external_plan is not None:
        planner.validate_external_plan(external_plan)
        config = with_plan_source_omissions(config, external_plan)
    excluded_sources = _excluded_sources(config)
    # ``suppress_x_host_lane`` is distinct from ``internal_subrun``: comparison
    # entities share the latter and must still honor the connector lane;
    # only discovery enrichment passes set the former.
    # ``x_posts`` is a validated ``--x-posts`` envelope: when present
    # it replaces the engine's X fetch for this run and is served once.
    # Standalone runs (not competitor/discover sub-runs) own the YouTube
    # search-cache lifecycle. Comparison fan-out clears once before submit so
    # parallel entity sub-runs can still share in-run hits.
    if not internal_subrun:
        youtube_yt.reset_search_cache()
        podcasts.reset_search_cache()
    settings = _resolve_depth_settings(depth, config)
    requested_sources = normalize_requested_sources(requested_sources)
    local_corpus_drill = config.get("_drill_mode") and requested_sources == ["corpus"]
    if local_corpus_drill:
        web_backend = "none"
    # Wall-clock origin for budget-aware enrichment lanes. Amazon review
    # enrichment starts at search time (inside _retrieve_stream_impl) so it
    # overlaps other sources instead of waiting for them all to finish.
    run_started = time.monotonic()
    from_date, to_date = dates.get_date_range(lookback_days, as_of_date=as_of_date)
    jobs_past_window = to_date < dates.get_date_range(0)[1]
    resolved_corpus_dirs = corpus.resolve_directories(
        corpus_dirs or config.get("_CORPUS_DIRS"),
        config.get("LAST30DAYS_CORPUS_DIRS"),
    )
    corpus_enabled = bool(resolved_corpus_dirs) and "corpus" not in excluded_sources
    corpus_requested = bool(requested_sources and "corpus" in requested_sources)
    if corpus_enabled and requested_sources and "corpus" not in requested_sources:
        requested_sources = [*requested_sources, "corpus"]
    # The --search list as the user gave it, before the engine attaches its
    # own lanes, so the dropped-source warning can tell what it would drop.
    search_list = list(requested_sources or [])
    # A run about a company keeps the jobs lane under a --search list that
    # omits it: hosts routinely pass full source lists and would silently
    # lose the lane. EXCLUDE_SOURCES=jobs is the opt-out; quick runs keep
    # their small source budget.
    company_signal = str(config.get("_company_signal") or "")
    company_jobs_attached = bool(
        requested_sources
        and company_signal
        and depth != "quick"
        and "jobs" not in requested_sources
        and "jobs" not in excluded_sources
    )
    if company_jobs_attached:
        requested_sources = [*requested_sources, "jobs"]

    # Host-fetched X lane. EXCLUDE_SOURCES=x or a --search list without
    # x wins: the envelope is ignored with a receipt line and stays unconsumed.
    envelope = x_posts
    if envelope is not None and (
        "x" in excluded_sources
        or (requested_sources and "x" not in requested_sources)
    ):
        log.source_log(
            "x", "host-fetched X: envelope ignored (x is excluded from this run)",
            tty_only=False,
        )
        envelope = None
    # The lane signal without an envelope is a broken handoff, not a reason to
    # spend a backup backend: X records the fixed not-passed outcome.
    x_lane_missing = (
        envelope is None
        and not mock
        and not local_corpus_drill
        and not suppress_x_host_lane
        and env.x_host_lane_declared(config)
    )
    if envelope is not None or x_lane_missing:
        # Ride the config dict (the _polymarket_keywords idiom) so the stream
        # workers and the handle-lane section see it without widening their
        # signatures. Copy first: comparison entities shallow-copy the shared
        # config and must never inherit another entity's envelope.
        config = dict(config)
        config["_x_envelope"] = envelope
        config["_x_lane_missing"] = x_lane_missing

    # Host-found Reddit thread refs (--reddit-threads). They serve every
    # Reddit stream of the run; a run that excludes Reddit ignores them.
    reddit_refs_envelope = reddit_threads
    if reddit_refs_envelope is not None and (
        "reddit" in excluded_sources
        or (requested_sources and "reddit" not in requested_sources)
    ):
        log.source_log(
            "reddit", "host Reddit threads: envelope ignored (reddit is excluded from this run)",
            tty_only=False,
        )
        reddit_refs_envelope = None
    if reddit_refs_envelope is not None:
        config = dict(config)
        config["_reddit_envelope"] = reddit_refs_envelope

    # Host-found TikTok / Instagram URLs (--shortform-urls). Only the keyless
    # short-form lane reads them; a run searching neither platform ignores them.
    if shortform_urls is not None and not any(
        name not in excluded_sources
        and (not requested_sources or name in requested_sources)
        for name in ("tiktok", "instagram")
    ):
        log.source_log(
            "TikTok", "host short-form URLs: envelope ignored (TikTok and Instagram are excluded from this run)",
            tty_only=False,
        )
        shortform_urls = None
    if shortform_urls is not None:
        config = dict(config)
        config["_shortform_envelope"] = shortform_urls

    # Gate StockTwits to ticker/crypto topics. Single chokepoint: when False,
    # available_sources() never registers stocktwits, so the planner can't
    # assign it (eligible_sources = available ∩ capabilities).
    config["_financial_topic"] = stocktwits.is_financial_topic(topic)

    # A host-supplied plan's source lists are final: company-topic jobs is an
    # automatic lane only for engine-planned runs.
    host_plan = external_plan is not None
    auto_company_jobs = not host_plan and _company_topic_likely(topic)
    if local_corpus_drill:
        runtime = schema.ProviderRuntime("local", "deterministic", "local-score")
        reasoning_provider = None
        available_before_search = available = ["corpus"]
    elif mock:
        runtime = providers.mock_runtime(config, depth)
        reasoning_provider = None
        available_before_search = list(MOCK_AVAILABLE_SOURCES)
        available = list(requested_sources or MOCK_AVAILABLE_SOURCES)
        if corpus_enabled and "corpus" not in available:
            available.append("corpus")
        if not corpus_enabled and not corpus_requested:
            available = [source for source in available if source != "corpus"]
        if not requested_sources and not hiring_signals_mode and not auto_company_jobs:
            available = [source for source in available if source != "jobs"]
    else:
        runtime, reasoning_provider = providers.resolve_runtime(config, depth)
        available = available_sources(
            config, requested_sources,
            suppress_x_host_lane=suppress_x_host_lane,
            x_envelope=envelope is not None,
        )
        available_before_search = list(available)
        if requested_sources:
            available = [source for source in available if source in requested_sources]
    # Keep an explicitly requested but unconfigured corpus in the plan long
    # enough to record its skipped-unconfigured source outcome. It is never
    # submitted to the network executor below.
    if corpus_requested and "corpus" not in excluded_sources and "corpus" not in available:
        available.append("corpus")
    if (
        ig_creator_feed and "instagram" not in available
        and (not requested_sources or "instagram" in requested_sources)
    ):
        # Let the named feed report its direct-key requirement on a keyless install.
        available.append("instagram")
    if web_backend == "none":
        available = [s for s in available if s != "grounding"]
    elif web_backend in ("brave", "exa", "serper", "parallel", "parallel-mcp", "keyless") and "grounding" not in available:
        available.append("grounding")
    if (
        hiring_signals_mode
        or (not requested_sources and auto_company_jobs)
    ) and "jobs" not in available:
        available.append("jobs")
    # A host plan about a company gets the jobs lane whether or not the plan
    # names it: the lane is free and bounded, and a host that forgets one
    # word must not cost the run a working board. Quick runs keep the
    # sanitizer's two-source budget, as for the installed lanes below.
    if (
        host_plan
        and not requested_sources
        and "jobs" not in available
        and "jobs" not in excluded_sources
        and (
            _external_plan_names_source(external_plan, "jobs")
            or (company_signal and depth != "quick")
        )
    ):
        available.append("jobs")
    if hiring_signals_mode:
        config = dict(config)
        config["_hiring_signals_mode"] = True
        if not requested_sources:
            available = ["jobs"]
    available = [source for source in available if source not in excluded_sources]
    if not available:
        if requested_sources:
            raise NoRequestedSourceAvailable(
                "None of the sources in --search can run here: "
                + ", ".join(requested_sources)
                + ". Run `last30days.py doctor` to see what each one needs."
            )
        raise RuntimeError("No sources are available for this run.")
    # A person run's own posts are not a source the host names in --search:
    # keep the lane whatever the list says. EXCLUDE_SOURCES still opts out.
    if (
        PERSON_POSTS_SOURCE in available_before_search
        and PERSON_POSTS_SOURCE not in available
        and PERSON_POSTS_SOURCE not in excluded_sources
    ):
        available.append(PERSON_POSTS_SOURCE)

    planner_requested_sources = (
        [source for source in requested_sources if source not in excluded_sources]
        if requested_sources else None
    )
    if hiring_signals_mode and not planner_requested_sources:
        planner_requested_sources = ["jobs"]

    if external_plan is not None:
        # External plan provided (e.g., from Claude Code via --plan flag).
        if hiring_signals_mode:
            # Hiring-signals mode always runs the jobs lane. Add it before
            # sanitizing: with a jobs-only source set, sanitize would drop every
            # subquery that does not already name jobs.
            external_plan = copy.deepcopy(external_plan)
            for subquery in external_plan["subqueries"]:
                sources = subquery.setdefault("sources", [])
                if isinstance(sources, list) and "jobs" not in sources:
                    sources.append("jobs")
        plan = planner._sanitize_plan(
            external_plan, topic, available, planner_requested_sources, depth,
            honor_plan_sources=True,
        )
        # Quick runs keep the sanitizer's two-source budget, plus any paid
        # lane this run asked for.
        _ensure_unplanned_lanes_in_host_plan(
            plan, available,
            asked=_paid_lanes_asked_for(planner_requested_sources, config),
            installed=depth != "quick",
            config=config,
            requested_sources=planner_requested_sources,
            trustpilot_domain=trustpilot_domain,
        )
        if depth != "quick" and not hiring_signals_mode:
            _ensure_company_jobs_in_host_plan(plan, available, company_signal)
        if search_list:
            _warn_search_dropped_plan_sources(
                external_plan,
                search_list,
                available_before_search,
                excluded_sources,
                jobs_attached=company_jobs_attached,
                jobs_past_window=jobs_past_window,
                company_signal=company_signal,
            )
        plan_source = "external"
    else:
        _check_research(config)
        plan = planner.plan_query(
            topic=topic,
            available_sources=available,
            requested_sources=planner_requested_sources,
            depth=depth,
            provider=None if mock else reasoning_provider,
            model=None if mock else runtime.planner_model,
            context=config.get("_auto_resolve_context", ""),
            internal_subrun=internal_subrun,
            deadline=_research_deadline(config, PLANNER_TIMEOUT_SECONDS),
            cancel=config.get("_enrich_cancel"),
        )
        # Source labelling: the fallback path annotates notes with "fallback-plan"
        # or "deterministic-comparison-plan"; anything else came from the LLM.
        if any("fallback" in note or "deterministic" in note for note in (plan.notes or [])):
            plan_source = "deterministic"
        elif not mock and reasoning_provider and runtime.planner_model:
            plan_source = "llm"
        else:
            plan_source = "deterministic"

    # A person run: the person's anchors join any the plan supplied, and the
    # identity gate fails closed even when no anchor is known.
    person_ctx = config.get("_person")
    if person_ctx is not None:
        plan.person_identity_anchors = _merged_person_anchors(
            plan.person_identity_anchors, person_ctx.anchors,
        )
        plan.person_run = True

    _check_research(config)
    # Safety net: ensure grounding appears in all subqueries even if the planner
    # omits it. This is redundant when the planner includes grounding via
    # SOURCE_CAPABILITIES, but kept as a fallback.
    if (
        web_backend != "none"
        and "grounding" in available
        and "drill-mode" not in plan.notes
    ):
        for sq in plan.subqueries:
            if "grounding" not in sq.sources:
                sq.sources.append("grounding")
    if "drill-mode" not in plan.notes and (not host_plan or hiring_signals_mode):
        # Drill plans re-fetch only the sources that contributed to the matched
        # cluster, and host plans name their final source set for these lanes;
        # the company-topic jobs injection must not widen either.
        _ensure_jobs_in_plan(
            plan, available,
            explicit=hiring_signals_mode or company_jobs_attached,
            topic=topic,
        )
        for opt_in_source in ("devto", "v2ex", "juejin"):
            _ensure_opt_in_source_in_plan(plan, available, opt_in_source)
    if ig_creator_feed and "drill-mode" not in plan.notes:
        _ensure_opt_in_source_in_plan(plan, available, "instagram")
    if "corpus" in available and plan.subqueries:
        # Corpus is deterministic and user-registered, so it always gets one
        # bounded stream even when a quick/LLM plan omits it. Reuse the primary
        # subquery instead of multiplying local scans across every subquery.
        if "corpus" not in plan.subqueries[0].sources:
            plan.subqueries[0].sources.append("corpus")
        if "corpus" not in plan.source_weights:
            plan.source_weights["corpus"] = _mean_source_weight(plan.source_weights)
            plan.source_weights = planner._normalize_weights(plan.source_weights)

    # Add the paid-only Perplexity lane after all normal-source safety nets.
    # This preserves the planner's primary subquery, gives the bounded paid
    # call the whole user topic, and prevents grounding, jobs, or corpus from
    # being attached to the dedicated lane.
    _ensure_perplexity_in_plan(
        plan,
        topic,
        available,
        force=bool(config.get("_deep_research")),
    )

    # Always-on planner trace. Emits one summary line plus one per subquery
    # so retrieval-breadth failures like the 2026-04-19 Hermes Agent Use Cases
    # disaster are visible without --debug. Stderr only; does not leak into
    # the user-facing stdout synthesis.
    print(
        f"[Planner] Plan: intent={plan.intent}, freshness={plan.freshness_mode}, "
        f"cluster_mode={plan.cluster_mode}, subqueries={len(plan.subqueries)}, "
        f"source={plan_source}",
        file=sys.stderr,
    )
    if plan.subqueries:
        for index, sq in enumerate(plan.subqueries, start=1):
            sources_str = ",".join(sq.sources) if sq.sources else "(none)"
            print(
                f"[Planner]   sq{index} label={sq.label} "
                f'search="{sq.search_query}" sources=[{sources_str}]',
                file=sys.stderr,
            )
    else:
        print("[Planner]   (no subqueries in plan)", file=sys.stderr)

    polymarket_hints = getattr(plan, "polymarket_hints", None)
    if polymarket_hints:
        config = dict(config)
        config["_polymarket_hints"] = polymarket_hints

    if reddit_refs_envelope is not None:
        # Each Reddit stream receives the host threads its terms match.
        reddit_refs_envelope.bind_subqueries(
            (sq.label, (sq.search_query, sq.ranking_query))
            for sq in plan.subqueries if "reddit" in sq.sources
        )

    bundle = schema.RetrievalBundle(artifacts={"grounding": []})
    deferred_retryable_failures: dict[str, dict[str, Any]] = {}
    out_of_time_sources: set[str] = set()
    # Searches an enablement plan runs for the capability alone. Their Digg
    # stories are not expected to name the run topic.
    capability_searches = fusion.capability_labels(plan)
    digg_bar_dropped = False
    if envelope is not None:
        # The footer names the X provenance (render._render_stats).
        bundle.artifacts["x_provenance"] = envelope.provenance
    # Handles the user named explicitly. Available before any retrieval, unlike
    # the entity-extracted set, so Phase 1 and quick-depth runs get first-party
    # protection too. Without this the exemption reached only the Phase 2
    # supplement path -- which quick runs skip entirely -- so a subject-authored
    # post retrieved in Phase 1 was still pruned before fusion, which is exactly
    # the evidence loss this change exists to prevent.
    explicit_first_party = {
        h.lstrip("@").strip().lower()
        for h in ([x_handle, github_user, *(x_related or [])])
        if h and h.strip()
    }
    # Creator accounts named via --ig-creators / --creators carry the same
    # explicit intent: the run is searching those accounts, and a creator's
    # caption rarely repeats the topic's literal tokens, so without an
    # exemption the relevance floor prunes them as third-party noise (issue
    # #1101: 36 creator reels fetched, 0 reported). The exemption is scoped
    # per platform, NOT merged into the global set: each flag names accounts
    # on one platform, and an unrelated same-name account elsewhere must not
    # bypass the floors.
    creator_first_party = _creator_first_party_by_source(tiktok_creators, ig_creators)
    if person_ctx is not None and person_ctx.full_name:
        # The person's own posts rarely repeat their name; scoped to the
        # posts lane, so no same-name account elsewhere is exempted.
        creator_first_party[PERSON_POSTS_SOURCE] = {person_ctx.full_name.lower()}
    # Real X handles: --x-handle, --x-related, or @mentions in the topic. These
    # determine whether the deferred X floor applies. Topic words like "peter"
    # are NOT real handles and should not trigger the floor — when no real
    # handle is identified, the floor is skipped entirely (policy: a noisier
    # report beats losing the subject's evidence).
    explicit_x_handles = {
        h.lstrip("@").strip().lower()
        for h in ([x_handle, *(x_related or [])])
        if h and h.strip()
    } | _topic_handle_mentions(topic)
    # Plus handle-shaped tokens from the topic. Phase 1 and quick-depth runs
    # never reach automatic handle resolution, so without this a quick search
    # naming a subject still discards everything that subject wrote.
    explicit_first_party |= _topic_first_party_candidates(topic)

    for source in (requested_sources or []):
        if source not in available:
            bundle.record_failure(
                source,
                schema.SKIPPED_UNCONFIGURED,
                "Source was requested but is not configured for this run.",
                attempted=False,
            )
    if corpus_requested and not corpus_enabled:
        bundle.record_failure(
            "corpus",
            schema.SKIPPED_UNCONFIGURED,
            "Corpus was requested but no readable directory was configured.",
            attempted=False,
        )
    # Expose plan_source to the renderer so render_compact can emit the
    # DEGRADED RUN banner when a named-entity topic was invoked bare
    # (source=deterministic AND no pre-research flags). LAW 7 backstop.
    bundle.artifacts["plan_source"] = plan_source
    bundle.artifacts["corpus_in_export"] = bool(config.get("_CORPUS_IN_EXPORT"))
    # Hiring-signals is deliberately jobs-only with no multi-source --plan, so
    # the LAW 7 degraded-run and Step 0.55 pre-research banners do not apply -
    # they would contradict the documented jobs-scoped flow. Suppress them.
    bundle.artifacts["hiring_signals_mode"] = hiring_signals_mode
    # Record the resolved Amazon keyword whenever the lane is planned, so the
    # footer can name it on an empty result. A search that matched nothing
    # still spent a credit, and the fix is almost always the keyword -- a
    # suppressed line means nobody ever learns it was wrong. A lane that is
    # available but in no subquery never searched, so it names no keyword.
    if any("amazon" in subquery.sources for subquery in plan.subqueries):
        bundle.artifacts["amazon_query"] = (
            str(config.get("_amazon_query") or "").strip() or topic
        )

    # Project-mode or person-mode GitHub: run once before the main subquery loop
    _github_custom_done = False
    _github_enriched_repos: set[str] = set()
    _github_in_plan = any("github" in sq.sources for sq in plan.subqueries)
    _github_pinned_allowed = (
        not mock
        and "github" in available
        and (
            _github_in_plan
            or (not host_plan and "drill-mode" not in plan.notes)
        )
    )
    _github_token = (
        github.resolve_token(config.get("GITHUB_TOKEN"))
        if _github_pinned_allowed and (github_repos or github_user)
        else None
    )

    # Project mode takes priority over person mode
    if github_repos and _github_pinned_allowed:
        _github_custom_done = True
        if not _github_token:
            bundle.record_failure(
                "github",
                schema.SKIPPED_UNCONFIGURED,
                f"Project mode could not check {', '.join(github_repos)}: "
                "no GitHub token or gh login available",
                attempted=False,
            )
        else:
            bundle.mark_attempted("github")
            try:
                project_failures = []
                project_items = github.search_github_project(
                    github_repos, from_date, to_date,
                    depth=depth, token=_github_token, failure_out=project_failures,
                )
                if project_items:
                    normalized = _normalize_score_dedupe(
                        "github", project_items, from_date, to_date,
                        freshness_mode=plan.freshness_mode,
                        ranking_query=f"What are {', '.join(github_repos)} doing on GitHub?",
                        first_party_handles=explicit_first_party,
                    )
                    primary_label = plan.subqueries[0].label if plan.subqueries else "primary"
                    bundle.add_items(primary_label, "github", normalized)
                    _github_enriched_repos = {r.lower() for r in github_repos}
                elif not project_failures:
                    bundle.record_failure(
                        "github",
                        schema.NO_RESULTS,
                        f"Project mode found no activity for {', '.join(github_repos)} in the window",
                    )
                if project_failures:
                    failures = sorted(set(project_failures))
                    state = min(
                        (http.classify_failure(message=reason) for _, reason in failures),
                        key=lambda value: health.FAILURE_SPECIFICITY.get(value, 9),
                    )
                    detail = " | ".join(f"{repo}: {reason}" for repo, reason in failures)
                    bundle.record_failure("github", state, detail)
            except Exception as exc:
                bundle.errors_by_source["github"] = f"Project-mode failed: {exc}"
                state, attempted = _classify_source_failure(exc)
                bundle.record_failure("github", state, str(exc), attempted=attempted)

    _github_person_done = False
    if github_user and _github_pinned_allowed and not _github_custom_done:
        _github_person_done = True
        if not _github_token:
            bundle.record_failure(
                "github",
                schema.SKIPPED_UNCONFIGURED,
                f"Person mode could not check @{github_user}: "
                "no GitHub token or gh login available",
                attempted=False,
            )
        else:
            bundle.mark_attempted("github")
            try:
                person_items = github.search_github_person(
                    github_user, from_date, to_date,
                    depth=depth, token=_github_token,
                    deadline=_research_deadline(config, STREAM_FUTURE_TIMEOUT_SECONDS),
                )
                if person_items:
                    normalized = _normalize_score_dedupe(
                        "github", person_items, from_date, to_date,
                        freshness_mode=plan.freshness_mode,
                        ranking_query=f"What is @{github_user} doing on GitHub?",
                        first_party_handles=explicit_first_party,
                    )
                    if person_ctx is not None:
                        # Authored by the person's resolved account.
                        for item in normalized:
                            item.metadata["identity_anchor"] = True
                    # Use the first subquery's label so RRF can look up the weight
                    primary_label = plan.subqueries[0].label if plan.subqueries else "primary"
                    bundle.add_items(primary_label, "github", normalized)
                else:
                    # A pinned --github-user that yields nothing must not be
                    # silently backfilled by generic keyword search: the report
                    # would then present unrelated repos as this person's work.
                    bundle.record_failure(
                        "github",
                        schema.NO_RESULTS,
                        f"Person mode found no activity for @{github_user} in the window",
                    )
            except Exception as exc:
                bundle.errors_by_source["github"] = f"Person-mode failed: {exc}"
                state, attempted = _classify_source_failure(exc)
                bundle.record_failure("github", state, str(exc), attempted=attempted)

    # Trustpilot session warm-up happens inside search_trustpilot at the
    # first (capped, single) fetch -- lazily, so it never delays the other
    # sources' streams and never fires for runs whose plan fetches no
    # Trustpilot. The module-level lock in lib/trustpilot.py serializes
    # concurrent vs-mode sub-runs so they never race Chrome harvests.

    # Thread-safe set prevents redundant fetches after a source returns 429
    rate_limited_sources: set[str] = set()
    rate_limit_lock = threading.Lock()

    # Local corpus retrieval is intentionally outside the network executor and
    # retry budget. One bounded stream participates in the same signal scoring,
    # fusion, reranking, and per-source result cap as remote sources.
    if corpus_enabled and plan.subqueries:
        primary = plan.subqueries[0]
        bundle.mark_attempted("corpus")
        result = corpus.search(
            primary.search_query if local_corpus_drill else topic,
            resolved_corpus_dirs,
            from_date=from_date,
            to_date=to_date,
            all_time=corpus_all_time,
            limit=settings["per_stream_limit"],
            cache_dir=None if config.get("_no_research_persistence") else env.CONFIG_DIR,
        )
        prepared_query = relevance.PreparedQuery(primary.ranking_query)
        lookback_window_days = (
            datetime.strptime(to_date, "%Y-%m-%d").date()
            - datetime.strptime(from_date, "%Y-%m-%d").date()
        ).days
        corpus_items = signals.annotate_stream(
            result.items,
            prepared_query,
            plan.freshness_mode,
            reference_date=to_date,
            max_days=lookback_window_days,
        )
        corpus_items = signals.prune_low_relevance(corpus_items)
        corpus_items = dedupe.dedupe_items(corpus_items)
        for item in corpus_items:
            item.snippet = snippet.extract_best_snippet(item, prepared_query)
        bundle.add_items(primary.label, "corpus", corpus_items)
        if result.notes:
            outcome = bundle.source_status["corpus"]
            bundle.source_status["corpus"] = schema.SourceOutcome(
                source="corpus",
                state=outcome.state,
                items_returned=outcome.items_returned,
                attempted=True,
                detail="; ".join(result.notes),
            )
        bundle.artifacts["corpus"] = {
            "files_scanned": result.files_scanned,
            "cache_hits": result.cache_hits,
            "all_time": corpus_all_time,
        }

    futures = {}
    # Per-source fetch budget prevents redundant API calls
    source_fetch_count: dict[str, int] = {}
    stream_count = sum(
        1
        for subquery in plan.subqueries
        for source in subquery.sources
        if source in available and source != "corpus"
    )
    max_workers = _inner_max_workers(stream_count, internal_subrun=internal_subrun)
    # One holder, shared by every copy of the config made below: the jobs
    # lane's time budget for this topic (see ``_jobs_lane_budget``).
    # It goes into a copy, so the caller's config is left as it was.
    config = {**config, "_jobs_lane": {}}
    # One treg client per run, made before the per-stream and thin-retry
    # copies, so every lane shares its call caps and its 402 stop.
    treg.shared(config)
    if "amazon" in available:
        # Pick the Amazon backend once, before the config is copied per
        # stream, so retrieval, thin retry and finalize agree and a treg run
        # shares one capped client.
        amazon.run_backend(config)
    if "linkedin" in available:
        # Same for LinkedIn: whether a proxied ScrapeCreators key or treg
        # serves depends on the run's --search list, known only here.
        linkedin.run_search_backend(config, requested_sources)
    if not jobs_past_window and "jobs" in available and any(
        "jobs" in subquery.sources for subquery in plan.subqueries
    ):
        # The stories the jobs lane searches each board for, fixed before
        # the first jobs stream starts because that stream settles the
        # lane's budget.
        config["_jobs_story_terms"] = _jobs_story_terms(plan, topic, config)
    # Only an explicit, usable budget raises the wait; without one the run keeps
    # exactly the base behaviour (fixed 180s shared wait, no cutoff clamp). When
    # it is set and X will be submitted, the raise is capped by this run's
    # finalization cutoff: if less time remains, the worker gets exactly the
    # cutoff as its deadline. The cutoff is recorded in the run config so later
    # X work — the supplemental handle lanes and the thin-result retries'
    # chain calls — clamps to that same bound.
    # The batch takes the absolute deadline, never the relative budget, so any
    # time spent submitting the streams cannot extend the collector's wait.
    stream_wait = STREAM_FUTURE_TIMEOUT_SECONDS
    finalization_cutoff = None
    if (
        _configured_x_budget_seconds(config) is not None
        and _x_lane_scheduled(plan, available, config)
    ):
        finalization_cutoff = _finalization_deadline(config, run_started)
        config["_finalization_deadline"] = finalization_cutoff
        stream_wait = min(
            _x_stream_wait_seconds(config),
            max(0.0, finalization_cutoff - time.monotonic()),
        )
    stream_deadline = _research_deadline(config, stream_wait)
    if finalization_cutoff is not None:
        stream_deadline = min(stream_deadline, finalization_cutoff)
    stream_config = dict(config)
    stream_config["_research_deadline"] = stream_deadline
    cli_pod_channels = list(config.get("_podcast_channels") or [])
    plan_pod_channels = list(getattr(plan, "podcast_channels", None) or [])
    merged_pod_channels, _ = podcasts.parse_podcast_channels(
        [*cli_pod_channels, *plan_pod_channels],
        cap=podcasts.MAX_PODCAST_CHANNELS,
    )
    if merged_pod_channels:
        stream_config["_podcast_channels"] = merged_pod_channels
    stream_config["_podcast_person_run"] = bool(getattr(plan, "person_run", False))
    stream_config["_podcast_has_anchors"] = bool(plan.person_identity_anchors)
    stream_config["_podcast_person_employer"] = (
        getattr(person_ctx, "employer_name", None) if person_ctx is not None else None
    )
    batches = [(futures, stream_config, stream_deadline, False)]
    background_futures = {}
    missing_ig_feed_key = (
        ig_creator_feed and not mock
        and not instagram.creator_feed_available(env.get_instagram_token(config))
    )
    with contextlib.ExitStack() as stack:
        stack.enter_context(podcasts.vtt_fast_fail_scope())
        executor = stack.enter_context(_abandoning_executor(max_workers=max_workers))
        for subquery in plan.subqueries:
            stream_topic = _subquery_stream_topic(topic, subquery, plan, person_ctx)
            for source in subquery.sources:
                if source not in available:
                    continue
                if source == "corpus":
                    continue
                if source == "instagram" and missing_ig_feed_key:
                    bundle.record_failure(
                        source, schema.SKIPPED_UNCONFIGURED, instagram.CREATOR_FEED_KEY_REQUIRED,
                        attempted=False,
                    )
                    continue
                # Skip GitHub keyword search if person-mode already ran
                if source == "github" and (_github_person_done or _github_custom_done):
                    continue
                # The person's posts run once, below, never per subquery.
                if source == PERSON_POSTS_SOURCE:
                    continue
                if source == "jobs" and jobs_past_window:
                    bundle.source_status["jobs"] = schema.SourceOutcome(
                        source="jobs",
                        state=schema.NO_RESULTS,
                        attempted=False,
                        detail=JOBS_PAST_WINDOW_SKIP,
                    )
                    continue
                if (
                    source == "podcasts"
                    and getattr(plan, "person_run", False)
                    and not plan.person_identity_anchors
                ):
                    bundle.source_status["podcasts"] = schema.SourceOutcome(
                        source="podcasts",
                        state=schema.NO_RESULTS,
                        attempted=False,
                        detail="skipped: person run has no identity anchors",
                    )
                    continue
                # Enforce per-source fetch cap. A CLI override (issue #716) raises
                # the cap for capped sources so every X subquery in a multi-angle
                # --plan fetches, instead of only the first two. A host-fetched X
                # envelope is single-serve, so submit only the first planned X
                # subquery deterministically (its combined stream_limit still uses
                # _source_fetch_cap("x", config) below).
                cap = _source_fetch_cap(source, config)
                if source == "x" and config.get("_x_envelope") is not None:
                    cap = 1 if cap is None else min(1, cap)
                if cap is not None:
                    if cap <= 0:
                        continue
                    current = source_fetch_count.get(source, 0)
                    if current >= cap:
                        continue
                    shared_paid_budget = config.get("_perplexity_paid_budget")
                    if (
                        source == "perplexity"
                        and isinstance(shared_paid_budget, PaidSourceBudget)
                        and not shared_paid_budget.try_consume(
                            cap,
                            claimant=topic,
                        )
                    ):
                        bundle.artifacts.setdefault("paid_source_budget", {})[
                            "perplexity"
                        ] = {
                            "state": "skipped-budget",
                            "attempted": False,
                            "owner": shared_paid_budget.owner,
                            "claimant": topic,
                        }
                        continue
                    source_fetch_count[source] = current + 1
                bundle.mark_attempted(source)
                active_futures, active_executor, active_config = futures, executor, stream_config
                if (
                    source == "perplexity"
                    and config.get("_deep_research")
                    and str(config.get("PERPLEXITY_API_KEY") or "").strip()
                ):
                    background_timeout = perplexity.deep_timeout_seconds(config)
                    active_config = {
                        **config,
                        "_research_deadline": _research_deadline(config, background_timeout),
                    }
                    background_wait_config = {
                        **active_config,
                        "_research_deadline": _research_deadline(
                            config, background_timeout + DEEP_RESEARCH_RECEIPT_SECONDS,
                        ),
                    }
                    active_executor = stack.enter_context(_abandoning_executor(max_workers=1))
                    active_futures = background_futures
                    batches.append((
                        background_futures,
                        background_wait_config,
                        background_wait_config["_research_deadline"],
                        True,
                    ))
                active_futures[
                    active_executor.submit(
                        _retrieve_stream,
                        topic=topic,
                        subquery=subquery,
                        source=source,
                        config=active_config,
                        depth=depth,
                        date_range=(from_date, to_date),
                        runtime=runtime,
                        mock=mock,
                        rate_limited_sources=rate_limited_sources,
                        rate_limit_lock=rate_limit_lock,
                        web_backend=web_backend,
                        raw_topic=stream_topic,
                        subreddits=subreddits,
                        tiktok_hashtags=tiktok_hashtags,
                        tiktok_creators=tiktok_creators,
                        ig_creators=ig_creators,
                        ig_creator_feed=ig_creator_feed,
                        trustpilot_domain=trustpilot_domain,
                        trustpilot_domain_is_hint=trustpilot_domain_is_hint,
                        run_started=run_started,
                        freshness_mode=plan.freshness_mode,
                    )
                ] = (subquery, source)

        # The person's own LinkedIn posts: one read, in the same executor and
        # under the same deadline as every other stream.
        person_posts_mode = _person_posts_mode(config, requested_sources)
        if (
            person_posts_mode
            and not mock
            and plan.subqueries
            and PERSON_POSTS_SOURCE in available
        ):
            bundle.mark_attempted(PERSON_POSTS_SOURCE)
            futures[
                executor.submit(
                    _fetch_person_posts,
                    mode=person_posts_mode,
                    profile_url=person_ctx.linkedin_url,
                    stored_posts=list((person_ctx.profile or {}).get("posts") or []),
                    author=person_ctx.full_name,
                    config=stream_config,
                    from_date=from_date,
                    to_date=to_date,
                )
            ] = (plan.subqueries[0], PERSON_POSTS_SOURCE)

        # Collect ordinary streams and any asynchronous 5xx retries as each
        # future completes, before waiting on the longer background request.
        retry_origins: dict[Any, Exception] = {}
        for future, subquery, source, budget_expired in _completed_streams(
            batches, bundle, retry_origins=retry_origins,
        ):
            try:
                raw_items, artifact = future.result(timeout=0)
            except Exception as exc:
                _record_reddit_exception_notes(bundle, source, exc)
                # Share 429 signal immediately (even if it came from a 5xx retry)
                # so pending futures skip this source.
                if _is_rate_limit_error(exc):
                    with rate_limit_lock:
                        rate_limited_sources.add(source)
                if future in retry_origins:
                    orig_exc = retry_origins[future]
                    detail = f"{orig_exc} (retried once, still failed: {exc})"
                    bundle.errors_by_source[source] = detail
                    state, attempted = _classify_source_failure(exc)
                    bundle.record_failure(source, state, detail, attempted=attempted)
                    continue
                if _is_rate_limit_error(exc):
                    bundle.errors_by_source[source] = str(exc)
                    state, attempted = _classify_source_failure(exc)
                    bundle.record_failure(source, state, str(exc), attempted=attempted)
                    continue
                # Schedule one asynchronous retry for transient 5xx errors so
                # a slow sibling stream neither starves retries nor serializes
                # backoff sleeps on the collection thread. Never retry once the
                # budget expired, cancel fired, or remaining time cannot cover
                # the backoff delay.
                if (
                    future not in background_futures
                    and source != PERSON_POSTS_SOURCE
                    and _is_transient_error(exc)
                ):
                    now = time.monotonic()
                    remaining = stream_config["_research_deadline"] - now
                    if (
                        budget_expired
                        or _research_stopped(stream_config)
                        or remaining <= _TRANSIENT_RETRY_DELAY_SECONDS
                    ):
                        bundle.errors_by_source[source] = str(exc)
                        state, attempted = _classify_source_failure(exc)
                        bundle.record_failure(source, state, str(exc), attempted=attempted)
                        continue
                    retry_at = now + _TRANSIENT_RETRY_DELAY_SECONDS
                    retry_kwargs = dict(
                        topic=topic, subquery=subquery, source=source,
                        config=stream_config, depth=depth, date_range=(from_date, to_date),
                        runtime=runtime, mock=mock,
                        rate_limited_sources=rate_limited_sources,
                        rate_limit_lock=rate_limit_lock,
                        web_backend=web_backend,
                        raw_topic=_subquery_stream_topic(topic, subquery, plan, person_ctx),
                        subreddits=subreddits,
                        tiktok_hashtags=tiktok_hashtags,
                        tiktok_creators=tiktok_creators,
                        ig_creators=ig_creators,
                        ig_creator_feed=ig_creator_feed,
                        trustpilot_domain=trustpilot_domain,
                        trustpilot_domain_is_hint=trustpilot_domain_is_hint,
                        run_started=run_started,
                        freshness_mode=plan.freshness_mode,
                    )
                    if hasattr(executor, "submit_delayed"):
                        retry_future = executor.submit_delayed(
                            retry_at,
                            _run_transient_retry,
                            stream_config,
                            _retrieve_stream,
                            retry_kwargs,
                        )
                    else:
                        retry_future = executor.submit(
                            _delayed_retry,
                            retry_at,
                            stream_config,
                            _retrieve_stream,
                            retry_kwargs,
                        )
                    retry_origins[retry_future] = exc
                    futures[retry_future] = (subquery, source)
                    continue
                bundle.errors_by_source[source] = str(exc)
                state, attempted = _classify_source_failure(exc)
                bundle.record_failure(source, state, str(exc), attempted=attempted)
                continue
            try:
                if source == PERSON_POSTS_SOURCE and isinstance(artifact, dict):
                    artifact = dict(artifact)
                    person_ctx.older_posts = list(artifact.pop("_person_older_posts", None) or [])
                    person_ctx.posts_read = bool(artifact.pop("_person_posts_read", False))
                if isinstance(artifact, dict) and artifact.get("_source_skipped"):
                    # The lane chose not to run (jobs' past-window skip is the
                    # precedent): not attempted, so it is no failure, no degraded
                    # source and no warning.
                    bundle.source_status[source] = schema.SourceOutcome(
                        source=source,
                        state=schema.NO_RESULTS,
                        attempted=False,
                        detail=artifact["_source_skipped"],
                    )
                    continue
                outcome_note = None
                if isinstance(artifact, dict) and artifact.get("_source_outcome"):
                    artifact = dict(artifact)
                    outcome_note = artifact.pop("_source_outcome")
                    if (
                        source == "youtube"
                        and not raw_items
                        and _retryable_youtube_outcome(outcome_note)
                        and not artifact.get("_source_out_of_time")
                    ):
                        deferred_retryable_failures.setdefault(source, outcome_note)
                    else:
                        bundle.record_failure(
                            source,
                            outcome_note["state"],
                            outcome_note["detail"],
                            attempted=outcome_note.get("attempted", True),
                        )
                    # A lane that already ran out of time would only run out
                    # again in the thin-results retry or the transcript backfill.
                    if artifact.pop("_source_out_of_time", False):
                        out_of_time_sources.add(source)
                if isinstance(artifact, dict) and artifact.get("_source_outcome_detail"):
                    artifact = dict(artifact)
                    detail_rate_limited = _detail_rate_limits_source(source, artifact)
                    lane_state = artifact.pop("_source_outcome_detail_state", None)
                    detail_note = artifact.pop("_source_outcome_detail")
                    bundle.record_detail(
                        source, detail_note, state=lane_state
                    )
                    if detail_rate_limited:
                        # Do not re-fan-out against a host still inside its window.
                        with rate_limit_lock:
                            rate_limited_sources.add(source)
                if isinstance(artifact, dict) and artifact.get("_source_outcome_deferred"):
                    artifact = dict(artifact)
                    deferred_retryable_failures.setdefault(
                        source, artifact.pop("_source_outcome_deferred")
                    )
                if isinstance(artifact, dict):
                    artifact.pop("_x_backup_not_rate_limited", None)
                bar_notes: list[str] = []
                normalized = _normalize_score_dedupe(
                    source, raw_items, from_date, to_date,
                    freshness_mode=plan.freshness_mode,
                    ranking_query=subquery.ranking_query,
                    first_party_handles=explicit_first_party,
                    first_party_by_source=creator_first_party,
                    # X defers its relevance floor until resolved_handles exists.
                    # Everything else prunes here as before.
                    defer_relevance_prune=(source == "x"),
                    before_dedupe=_digg_bar_before_dedupe(
                        settings, topic, subquery.label, bar_notes,
                        judged=subquery.label not in capability_searches,
                    ) if source == "digg" else None,
                )
                # Jobs is exempt from per_stream_limit: a careers board is a complete
                # snapshot of open roles, and truncating it to the default 12 drops
                # strategic postings (the whole point of hiring-signals coverage).
                # A host-fetched envelope serves every topic row to the first X
                # stream, so that one stream carries what the backend's X streams
                # together would have (per_stream_limit x the X fetch cap).
                if source == "digg":
                    # The bar already ran before de-duplication; this pass only
                    # applies the limits to what is left.
                    normalized, _ = _apply_digg_bar(
                        normalized, settings, topic, subquery.label,
                        judged=subquery.label not in capability_searches,
                    )
                    for bar_note in bar_notes:
                        digg_bar_dropped = True
                        bundle.record_detail(source, bar_note)
                elif source != "jobs":
                    if source == "polymarket":
                        # The parser already ranked these markets for the subject;
                        # a related player's award race shares no words with the
                        # topic, so token relevance would cut it first.
                        normalized = polymarket.by_selection(normalized)
                    stream_limit = settings["per_stream_limit"]
                    host_fetched_x = source == "x" and config.get("_x_envelope") is not None
                    if host_fetched_x:
                        stream_limit *= _source_fetch_cap("x", config) or 1
                    normalized = _apply_reddit_stream_keepers(
                        source, normalized, stream_limit, topic,
                        host_fetched_x=host_fetched_x, protected_authors=explicit_first_party,
                    )
                if isinstance(artifact, dict) and artifact.get("_source_outcome_if_empty"):
                    artifact = dict(artifact)
                    deferred_outcome = artifact.pop("_source_outcome_if_empty")
                    if not normalized:
                        if _retryable_youtube_outcome(deferred_outcome):
                            deferred_retryable_failures.setdefault(source, deferred_outcome)
                        else:
                            bundle.record_failure(
                                source,
                                deferred_outcome["state"],
                                deferred_outcome["detail"],
                                attempted=deferred_outcome.get("attempted", True),
                            )
                bundle.add_items(subquery.label, source, normalized)
                if _is_jobs_board(source, artifact):
                    # The board's own counts and digest are read by name, and stay
                    # whatever happens to the board's items below.
                    bundle.artifacts["jobs"] = _jobs_board_artifact(artifact)
                    bundle.jobs_board_rows = list(raw_items)
                    artifact = {key: value for key, value in artifact.items() if key != "digest"}
                elif (
                    source == "jobs" and isinstance(artifact, dict)
                    and artifact.get("job_site_unreadable") and "jobs" not in bundle.artifacts
                ):
                    # The company's job site is known and cannot be read: the
                    # footer says so rather than printing nothing.
                    bundle.artifacts["jobs_site_unreadable"] = str(artifact["job_site_unreadable"])
                    if artifact.get("job_site_unreadable_reason"):
                        bundle.artifacts["jobs_site_unreadable_reason"] = str(
                            artifact["job_site_unreadable_reason"]
                        )
                if artifact:
                    bundle.artifacts.setdefault("grounding", []).append(artifact)
            except Exception as exc:
                bundle.errors_by_source[source] = str(exc)
                state, attempted = _classify_source_failure(exc)
                bundle.record_failure(source, state, str(exc), attempted=attempted)
                continue

    # Sources of the prominent Digg stories, fetched once per run and before the
    # supplemental searches add their own calls. The quotes land on the
    # stories now; the match keys mark confirmed candidates after fusion.
    _check_research(config)
    digg_sources_spent = _DiggSourcesSpent()
    digg_story_by_key = _digg_story_sources(
        bundle, topic=topic, depth=depth, config=config, spent=digg_sources_spent,
    )

    # Phase 2: supplemental entity-based searches
    _check_research(config)
    supplemental_handles: list[str] = []
    _run_supplemental_searches(
        topic=topic,
        bundle=bundle,
        plan=plan,
        config=config,
        depth=depth,
        date_range=(from_date, to_date),
        runtime=runtime,
        mock=mock,
        rate_limited_sources=rate_limited_sources,
        rate_limit_lock=rate_limit_lock,
        x_handle=x_handle,
        x_related=x_related,
        resolved_handles_out=supplemental_handles,
    )

    # Phase 2b: retry thin sources with simplified query
    # Note: _github_skip_sources tells the retry to not re-run GitHub keyword search
    # when project-mode or person-mode already provided authoritative data.
    _github_skip_retry = {"corpus"}
    if _github_person_done or _github_custom_done:
        _github_skip_retry.add("github")
    if jobs_past_window:
        _github_skip_retry.add("jobs")
    if digg_bar_dropped and not bundle.items_by_source.get("digg"):
        # Digg returned stories and none named the topic. It has shown it
        # does not cover this topic, so a second search would only repeat that.
        _github_skip_retry.add("digg")
    pre_retry_counts = {
        source: len(bundle.items_by_source.get(source, []))
        for source in deferred_retryable_failures
    }
    _retry_thin_sources(
        topic=topic,
        bundle=bundle,
        plan=plan,
        config=config,
        depth=depth,
        date_range=(from_date, to_date),
        runtime=runtime,
        mock=mock,
        rate_limited_sources=rate_limited_sources,
        rate_limit_lock=rate_limit_lock,
        settings=settings,
        web_backend=web_backend,
        skip_sources=_github_skip_retry,
        subreddits=subreddits,
        tiktok_hashtags=tiktok_hashtags,
        tiktok_creators=tiktok_creators,
        ig_creators=ig_creators,
        ig_creator_feed=ig_creator_feed,
        first_party_handles=explicit_first_party,
        first_party_by_source=creator_first_party,
        run_started=run_started,
        out_of_time_sources=out_of_time_sources,
    )
    # Digg stories the retry found get their sources too, out of whatever
    # story budget and time the first pass left. Without this they carry no
    # quotes and cannot confirm other results.
    digg.merge_stories(digg_story_by_key, _digg_story_sources(
        bundle, topic=topic, depth=depth, config=config, spent=digg_sources_spent,
    ))
    for source, outcome in deferred_retryable_failures.items():
        if (
            source in bundle.errors_by_source
            or len(bundle.items_by_source.get(source, [])) > pre_retry_counts[source]
        ):
            continue
        bundle.record_failure(
            source, outcome["state"], outcome["detail"],
            attempted=outcome.get("attempted", True),
        )

    # Reclassify partial failures as DEGRADED instead of silently dropping them.
    # A source that 429'd on one subquery but succeeded on another is not a hard
    # failure, but it is not healthy either: it likely returned fewer results
    # than it should have. Move it out of errors_by_source (so it isn't reported
    # as "failed") and into degraded_by_source (so it survives into warnings),
    # rather than deleting the signal outright as the engine used to.
    degraded_by_source: dict[str, str] = {}
    for source in list(bundle.errors_by_source):
        if bundle.items_by_source.get(source):
            degraded_by_source[source] = bundle.errors_by_source[source]
            del bundle.errors_by_source[source]

    hiring_summary = _apply_hiring_signal_gate(
        bundle,
        explicit=hiring_signals_mode,
        topic=topic,
    )
    if hiring_summary:
        bundle.artifacts["hiring_signals"] = hiring_summary

    _check_research(config)
    # Normalized set of handles this run resolved for the topic. A candidate
    # authored by one of these is first-party and is exempted from the
    # entity-miss demotion in rerank (a post never repeats its own author's
    # name, so the body-text grounding check would otherwise zero out the
    # subject's own highest-signal posts). Built before fusion so the
    # per-author cap can give the topic's subject a higher allowance than an
    # incidental third-party account.
    resolved_handles = explicit_first_party | {
        h.lstrip("@").strip().lower()
        for h in supplemental_handles
        if h and h.strip()
    } | {h for handles in creator_first_party.values() for h in handles}
    # resolved_handles feeds rerank/fusion, where the first-party marks only
    # resist demotion of items that already passed the inclusion floors and a
    # named account is treated as the subject across surfaces. The inclusion
    # gate (prune_low_relevance) instead gets the platform-scoped
    # creator_first_party map so a cross-platform name collision cannot
    # bypass the floors.
    # Real X handles from explicit flags, @mentions in topic, or Phase 2 discovery.
    # When no real handle is identified, skip the X floor entirely — a noisier
    # report beats losing the subject's evidence. Topic tokens like "peter" are
    # NOT real handles: they populate resolved_handles for downstream first-party
    # protection but should NOT trigger the floor.
    real_x_handles = explicit_x_handles | {
        h.lstrip("@").strip().lower()
        for h in supplemental_handles
        if h and h.strip()
    }
    # Deferred X relevance floor. Phase 1 skipped it so this could run with the
    # run's actual resolved handles rather than a guess made before anyone knew
    # who the subject was. Applied per subquery stream so fusion sees the same
    # shape it always has. Only applied when we have real X handles — topic
    # tokens alone cannot identify the subject.
    if real_x_handles:
        # IG/TikTok creator exemptions stay on their own platforms: a creator
        # handle must not exempt a same-name X account from this floor. Only
        # creator-ONLY handles are subtracted, where X provenance means
        # real_x_handles (explicit X flags, @mentions in the topic, Phase 2
        # discovery) - a plain topic token or --github-user match is NOT X
        # provenance and does not preserve the exemption.
        x_floor_handles = resolved_handles - _creator_only_handles(
            creator_first_party, real_x_handles
        )
        # Prune once on the merged X stream, then sync each per-query X stream
        # to the exact surviving items so an all-fail rescue on one weak
        # subquery cannot diverge fusion inputs from report/source_status.
        x_stream = bundle.items_by_source.get("x")
        if x_stream:
            pruned = signals.prune_low_relevance(
                x_stream,
                first_party_handles=x_floor_handles,
                first_party_by_source=creator_first_party,
            )
            _log_prune_drop("x", len(x_stream), len(pruned), scope="merged stream")
            bundle.items_by_source["x"] = pruned
            all_x_ids = {id(item) for item in x_stream}
            kept_x_ids = {id(item) for item in pruned}
            kept_x_keys = {source_item_key(item) for item in pruned}
            for key, stream in list(bundle.items_by_source_and_query.items()):
                if key[1] != "x" or not stream:
                    continue
                filtered = [
                    item for item in stream
                    if (
                        id(item) in kept_x_ids
                        if id(item) in all_x_ids
                        else source_item_key(item) in kept_x_keys
                    )
                ]
                _log_prune_drop("x", len(stream), len(filtered), scope="per-query stream")
                bundle.items_by_source_and_query[key] = filtered

    # Pre-finalization cross-source video_id ownership dedup: when both youtube
    # and podcasts return the same YouTube video, podcasts owns it (merging any
    # YouTube comments/transcripts/max engagement) and youtube drops it BEFORE
    # _finalize_items_by_source so youtube never wastes backfill_transcripts
    # slots, double-counts footer stats, or fakes multi-source corroboration.
    _dedupe_youtube_and_podcasts(bundle)

    # Finalize after the deferred floor so the report's per-source view and the
    # source_status counts describe the same post-floor evidence set fusion sees.
    finalization_deadline = _finalization_deadline(config, run_started)
    items_by_source = _finalize_items_by_source(
        bundle.items_by_source, topic=topic, config=config, depth=depth, mock=mock,
        elapsed=time.monotonic() - run_started, out_of_time=out_of_time_sources,
        finalization_deadline=finalization_deadline, to_date=to_date,
    )
    # Fusion gates on identity too, but the footer counts and Top voices read
    # this per-source view, so a namesake left here still reaches the report.
    # Gated after enrichment so a backfilled transcript can supply the anchor.
    gated_items_by_source: dict[str, list[schema.SourceItem]] = {}
    dropped_by_identity: dict[str, int] = {}
    for source, items in items_by_source.items():
        kept = [
            item for item in items
            if entity_extract.matches_person_identity(
                item, plan.person_identity_anchors, x_handle,
                person_run=getattr(plan, "person_run", False),
            )
        ]
        if len(kept) < len(items):
            dropped_by_identity[source] = len(items) - len(kept)
        gated_items_by_source[source] = kept
    items_by_source = gated_items_by_source
    if person_ctx is not None:
        person_ctx.dropped_counts = dropped_by_identity
        person_ctx.in_window_posts = len(items_by_source.get(PERSON_POSTS_SOURCE, []))
        person_ctx.first_party_in_window = _first_party_in_window(
            items_by_source, x_handle=x_handle, github_person=_github_person_done,
            from_date=from_date, to_date=to_date,
        ) + _settle_feed_posts(
            person_ctx, items_by_source.get(PERSON_POSTS_SOURCE, []),
            from_date=from_date, to_date=to_date,
        )
    retained_poly = items_by_source.get("polymarket", [])
    poly_eids = fusion.polymarket_event_ids_by_url(
        (
            *retained_poly,
            *(
                item
                for key, stream in bundle.items_by_source_and_query.items()
                if key[1] == "polymarket"
                for item in stream
            ),
        )
    )
    retained_markets = {
        source_item_key(item, polymarket_eids_by_url=poly_eids)
        for item in retained_poly
    }
    for key, stream in bundle.items_by_source_and_query.items():
        if key[1] == "polymarket":
            bundle.items_by_source_and_query[key] = [
                item
                for item in stream
                if source_item_key(item, polymarket_eids_by_url=poly_eids) in retained_markets
            ]
    source_status = _finalize_source_status(bundle.source_status, items_by_source)
    _attach_reddit_lane_notes(bundle, source_status)

    candidates = weighted_rrf(
        bundle.items_by_source_and_query,
        plan,
        pool_limit=settings["pool_limit"],
        range_from=from_date,
        range_to=to_date,
        first_party_handles=resolved_handles,
        primary_handle=x_handle,
    )
    # Only a Digg story that is certain to stay in the report may confirm
    # another result: one the filters above kept, and that the subject prune
    # after reranking cannot remove. The confirmation feeds the rerank score,
    # so it has to be settled here, before that prune runs.
    digg_prunable = {
        item.url
        for candidate in candidates
        if not rerank.escapes_entity_miss_prune(candidate, topic=topic)
        for item in candidate.source_items
        if item.source == "digg"
    }
    digg.tag_confirmed_candidates(
        candidates,
        digg.surviving_stories(digg_story_by_key, [
            item for item in items_by_source.get("digg", [])
            if item.url not in digg_prunable
        ]),
    )
    private_candidates = [
        candidate
        for candidate in candidates
        if schema.candidate_has_corpus(candidate)
    ]
    private_candidate_ids = {id(candidate) for candidate in private_candidates}
    public_candidates = [
        candidate for candidate in candidates if id(candidate) not in private_candidate_ids
    ]
    _check_research(config)
    if reasoning_provider is not None:
        reasoning_provider.set_request_budget(finalization_deadline, config.get("_enrich_cancel"))
    ranked_public = rerank.rerank_candidates(
        topic=topic,
        plan=plan,
        candidates=public_candidates,
        provider=None if mock else reasoning_provider,
        model=None if mock else runtime.rerank_model,
        shortlist_size=settings["rerank_limit"],
        resolved_handles=resolved_handles,
        primary_handle=x_handle,
    )
    # Corpus titles/snippets must never enter a hosted reasoning prompt. Score
    # every candidate carrying corpus evidence with the deterministic fallback,
    # even when the rest of the run uses a remote reranker.
    ranked_private = rerank.rerank_candidates(
        topic=topic,
        plan=plan,
        candidates=private_candidates,
        provider=None,
        model=None,
        shortlist_size=settings["rerank_limit"],
        resolved_handles=resolved_handles,
        primary_handle=x_handle,
    )
    reranked_public = ranked_public
    ranked_public = rerank.prune_fallback_entity_misses(ranked_public, topic=topic)
    # The footer leaves these out of its totals; an item that merely has no
    # candidate (author cap, pool size) is not among them and still counts.
    rejected_items = rerank.rejected_item_keys(reranked_public, ranked_public)
    if rejected_items:
        bundle.artifacts[rerank.REJECTED_ITEMS_ARTIFACT] = rejected_items
    if hiring_summary:
        # The diagnostic source dump retains pruned jobs; hiring aggregation
        # needs their rejection identities after they leave the ranked pool.
        hiring_summary["rejected_job_keys"] = _rejected_job_keys(
            public_candidates, ranked_public, bundle.artifacts.get("jobs"), topic,
        )
    # Private corpus already cleared a body-aware retrieval floor; do not apply
    # the public title/snippet visibility gate (filenames often omit the head
    # token even when the document body matched).
    ranked_candidates = sorted(
        [*ranked_public, *ranked_private],
        key=rerank.candidate_sort_key,
    )
    _add_ranked_roles_to_jobs_digest(bundle, ranked_candidates, hiring_summary)
    _check_research(config)
    rerank.score_fun(
        topic=topic,
        candidates=ranked_public,
        provider=None if mock else reasoning_provider,
        model=None if mock else runtime.rerank_model,
    )
    rerank.score_fun(
        topic=topic,
        candidates=ranked_private,
        provider=None,
        model=None,
    )

    # Phase 3: post-rerank GitHub star enrichment. Record/replay-aware so the
    # eval harness stays fully offline: this path calls the GitHub API (and the
    # gh-credential fallback) outside the _retrieve_stream seam, so it gets its
    # own fixture exchange keyed by phase.
    if "github" in available and not mock:
        _check_research(config)
        star_request = {
            "source": "github",
            "phase": "post_rerank_star_enrichment",
            "topic": topic,
            "depth": depth,
        }
        star_matched, star_replayed = http.fixture_source_replay(star_request)
        if star_matched:
            star_map = star_replayed if isinstance(star_replayed, dict) else {}
            github.apply_star_map(ranked_candidates, star_map)
        else:
            collected_snapshots: dict[str, dict[str, Any]] = {}
            github.enrich_candidates_with_stars(
                ranked_candidates,
                token=config.get("GITHUB_TOKEN"),
                already_enriched=_github_enriched_repos,
                collect_snapshots=collected_snapshots,
            )
            http.fixture_source_record(star_request, collected_snapshots)

    # Reorder here, not in render, so chat numbering, the saved file and
    # --drill N (report.clusters[N - 1]) agree on which cluster is which.
    clusters = diversify_clusters(
        cluster_candidates(ranked_candidates, plan), ranked_candidates, plan,
    )
    if getattr(plan, "person_run", False):
        clusters = _cap_person_amazon_clusters(clusters)
    if person_ctx is not None:
        # Background runs after ranking, so a page it keeps is never ranked,
        # and the person artifact is written only once it has finished.
        if not mock and person_background.should_run(
            person_ctx, person_background.window_items(ranked_candidates),
        ):
            try:
                person_ctx.background = person_background.read_background(
                    person_ctx, config=config, to_date=to_date,
                    deadline=person_background.allowance_deadline(config, finalization_deadline),
                )
            except Exception as exc:  # noqa: BLE001 - the background lane never fails the run
                log.source_log(
                    "Person", f"background lane failed: {type(exc).__name__}", tty_only=False,
                )
                person_ctx.background = {"status": person_background.NOT_CHECKED, "pages": []}
        bundle.artifacts["person_profile"] = person_ctx.to_dict()
    warnings = _warnings(items_by_source, ranked_candidates, bundle.errors_by_source, degraded_by_source)
    # One-sided entity coverage is a reporting warning, not a source failure:
    # marking the source PARTIAL would trip LAST30DAYS_STRICT_EXIT on runs that
    # returned good X results.
    warnings.extend(bundle.artifacts.get("x_partial_coverage", []))
    # Backend receipts that are not failures (xapi's truncated window), and
    # the Meta Ads footer inputs. A stream artifact only ever reaches the
    # report as an anonymous entry in this list, so the advertiser and the
    # pre-truncation counts have to be lifted to named top-level artifacts or
    # the footer cannot render them -- least of all on a zero-item run, which
    # is exactly when naming the advertiser matters most.
    for stream_artifact in bundle.artifacts.get("grounding", []):
        if isinstance(stream_artifact, dict):
            warnings.extend(stream_artifact.get("x_receipts", []))
    # The free treg calls ran out mid-run: later ones were paid.
    treg_notice = treg.free_notice(config)
    if treg_notice:
        warnings.append(treg_notice)
    _lift_stream_artifacts(bundle)
    library_context, library_warning = _load_library_context(
        topic=topic,
        config=config,
        mock=mock,
        internal_subrun=internal_subrun,
        x_handle=x_handle,
        github_user=github_user,
        github_repos=github_repos,
        save_dir=save_dir,
    )
    if library_warning:
        warnings.append(library_warning)
    bundle.artifacts["usage"] = reasoning_provider.total_usage if reasoning_provider else None

    return schema.Report(
        topic=topic,
        range_from=from_date,
        range_to=to_date,
        generated_at=datetime.now(timezone.utc).isoformat(),
        provider_runtime=runtime,
        query_plan=plan,
        clusters=clusters,
        ranked_candidates=ranked_candidates,
        items_by_source=items_by_source,
        errors_by_source=bundle.errors_by_source,
        source_status=source_status,
        warnings=warnings,
        artifacts=bundle.artifacts,
        library_context=library_context,
    )


def _candidate_polymarket_items(candidate: schema.Candidate) -> list[schema.SourceItem]:
    items = [
        item for item in (candidate.source_items or ())
        if item.source == "polymarket"
    ]
    if items:
        return items
    if candidate.source == "polymarket":
        return [
            schema.SourceItem(
                item_id=candidate.item_id,
                source="polymarket",
                title=candidate.title,
                body="",
                url=candidate.url,
                snippet=candidate.snippet,
                metadata=dict(candidate.metadata or {}),
            )
        ]
    return []


def _candidate_polymarket_event_id(candidate: schema.Candidate) -> str:
    for item in _candidate_polymarket_items(candidate):
        eid = fusion._polymarket_event_id(item)
        if eid:
            return eid
    if candidate.source == "polymarket":
        return str((candidate.metadata or {}).get("event_id") or "").strip()
    return ""


def _polymarket_candidates_conflict(
    a: schema.Candidate,
    b: schema.Candidate,
) -> bool:
    id_a = _candidate_polymarket_event_id(a)
    id_b = _candidate_polymarket_event_id(b)
    return bool(id_a and id_b and id_a != id_b)


def _candidate_is_duplicate(
    candidate: schema.Candidate,
    kept: list[schema.Candidate],
    *,
    conflicted_poly_urls: set[str] | None = None,
) -> bool:
    cand_eid = _candidate_polymarket_event_id(candidate)
    cand_is_poly = bool(_candidate_polymarket_items(candidate))
    cand_norm_url = fusion._normalize_url(candidate.url) if candidate.url else ""
    cand_text = " ".join((candidate.title, candidate.snippet)).strip()
    for existing in kept:
        existing_eid = _candidate_polymarket_event_id(existing)
        if cand_eid and existing_eid:
            if cand_eid == existing_eid:
                return True
            continue
        existing_norm_url = fusion._normalize_url(existing.url) if existing.url else ""
        existing_is_poly = bool(_candidate_polymarket_items(existing))
        if (
            conflicted_poly_urls
            and cand_norm_url
            and cand_norm_url in conflicted_poly_urls
            and cand_norm_url == existing_norm_url
        ):
            if bool(cand_eid) != bool(existing_eid):
                continue
            if cand_is_poly != existing_is_poly:
                continue
            if cand_is_poly and existing_is_poly:
                if not cand_eid and not existing_eid:
                    return True
                continue
        if existing.candidate_id == candidate.candidate_id:
            return True
        if candidate.url and existing.url == candidate.url:
            return True
        if (
            not cand_is_poly
            and not existing_is_poly
            and cand_norm_url
            and existing_norm_url == cand_norm_url
            and candidate.source == existing.source
        ):
            return True
        if cand_text:
            existing_text = " ".join((existing.title, existing.snippet)).strip()
            if existing_text and dedupe.hybrid_similarity(cand_text, existing_text) >= 0.7:
                return True
    return False


def merge_drill_report(
    report: schema.Report,
    drill_report: schema.Report,
    matched_clusters: list[schema.Cluster],
    *,
    target: str,
) -> schema.Report:
    """Merge a narrow follow-up into its cached report while preserving other clusters."""
    merged = copy.deepcopy(report)
    selected_cluster_ids = {cluster.cluster_id for cluster in matched_clusters}
    selected_candidate_ids = {
        candidate_id
        for cluster in matched_clusters
        for candidate_id in cluster.candidate_ids
    }
    original_candidates = {
        candidate.candidate_id: candidate for candidate in merged.ranked_candidates
    }
    unrelated_candidates = [
        candidate for candidate in merged.ranked_candidates
        if candidate.candidate_id not in selected_candidate_ids
    ]
    original_summary = ""
    for cluster in matched_clusters:
        for candidate_id in cluster.representative_ids:
            candidate = original_candidates.get(candidate_id)
            if candidate:
                original_summary = candidate.snippet or candidate.explanation or candidate.title
                if original_summary:
                    break
        if original_summary:
            break

    all_poly_eids = fusion.polymarket_event_ids_by_url(
        item
        for cand in (*merged.ranked_candidates, *drill_report.ranked_candidates)
        for item in _candidate_polymarket_items(cand)
    )
    conflicted_poly_urls = {
        url for url, eids in all_poly_eids.items() if len(eids) > 1
    }
    unrelated_candidate_indexes = {
        candidate.candidate_id: index
        for index, candidate in enumerate(unrelated_candidates)
    }
    unrelated_poly_event_indexes: dict[str, int] = {}
    unrelated_poly_idless_url_indexes: dict[str, int] = {}
    unrelated_source_url_indexes: dict[tuple[str, str], int] = {}
    for index, candidate in enumerate(unrelated_candidates):
        eid = _candidate_polymarket_event_id(candidate)
        is_poly = bool(_candidate_polymarket_items(candidate))
        norm = fusion._normalize_url(candidate.url) if candidate.url else ""
        if eid:
            unrelated_poly_event_indexes.setdefault(eid, index)
        elif is_poly:
            if norm:
                unrelated_poly_idless_url_indexes.setdefault(norm, index)
        elif norm:
            unrelated_source_url_indexes.setdefault((candidate.source, norm), index)
    selected_base_candidates = [
        copy.deepcopy(candidate)
        for candidate in merged.ranked_candidates
        if candidate.candidate_id in selected_candidate_ids
    ]
    selected_base_by_id = {
        candidate.candidate_id: candidate for candidate in selected_base_candidates
    }
    used_candidate_ids = {candidate.candidate_id for candidate in unrelated_candidates}

    def _disambiguate_candidate_id(
        candidate: schema.Candidate,
        cand_eid: str,
        reserved_ids: set[str],
    ) -> None:
        base_id = candidate.candidate_id
        poly_items = _candidate_polymarket_items(candidate)
        if poly_items:
            disambiguated = fusion.polymarket_url_key(poly_items[0], all_poly_eids)
            if disambiguated and disambiguated not in reserved_ids:
                candidate.candidate_id = disambiguated
                return
        if cand_eid:
            with_eid = f"{base_id}\x1fevent={cand_eid}"
            if with_eid not in reserved_ids:
                candidate.candidate_id = with_eid
                return
        source_tag = (candidate.source or "item").strip() or "item"
        with_source = f"{base_id}\x1fsource={source_tag}"
        if with_source not in reserved_ids:
            candidate.candidate_id = with_source
            return
        suffix = 2
        while f"{with_source}:{suffix}" in reserved_ids:
            suffix += 1
        candidate.candidate_id = f"{with_source}:{suffix}"

    focused_candidates: list[schema.Candidate] = []
    for from_drill, candidate in [
        *((True, copy.deepcopy(c)) for c in drill_report.ranked_candidates),
        *((False, c) for c in selected_base_candidates),
    ]:
        cand_eid = _candidate_polymarket_event_id(candidate)
        cand_is_poly = bool(_candidate_polymarket_items(candidate))
        cand_norm_url = fusion._normalize_url(candidate.url) if candidate.url else ""
        unrelated_index = unrelated_poly_event_indexes.get(cand_eid) if cand_eid else None
        if unrelated_index is None:
            by_id = unrelated_candidate_indexes.get(candidate.candidate_id)
            if by_id is not None:
                unrelated_cand = unrelated_candidates[by_id]
                unrelated_eid = _candidate_polymarket_event_id(unrelated_cand)
                unrelated_is_poly = bool(_candidate_polymarket_items(unrelated_cand))
                if not _polymarket_candidates_conflict(candidate, unrelated_cand) and not (
                    cand_norm_url in conflicted_poly_urls
                    and (
                        bool(cand_eid) != bool(unrelated_eid)
                        or cand_is_poly != unrelated_is_poly
                    )
                ):
                    unrelated_index = by_id
        if unrelated_index is None and cand_norm_url:
            if not cand_is_poly:
                unrelated_index = unrelated_source_url_indexes.get(
                    (candidate.source, cand_norm_url)
                )
            elif not cand_eid:
                unrelated_index = unrelated_poly_idless_url_indexes.get(cand_norm_url)
        if unrelated_index is not None:
            existing_unrelated = unrelated_candidates[unrelated_index]
            if candidate.source == "podcasts" and existing_unrelated.source == "youtube":
                _merge_youtube_into_podcast_candidate(candidate, existing_unrelated)
            elif candidate.source == "youtube" and existing_unrelated.source == "podcasts":
                _merge_youtube_into_podcast_candidate(existing_unrelated, candidate)
                continue
            candidate.candidate_id = existing_unrelated.candidate_id
            candidate.cluster_id = existing_unrelated.cluster_id
            unrelated_candidates[unrelated_index] = candidate
            continue
        if not _candidate_is_duplicate(
            candidate,
            focused_candidates,
            conflicted_poly_urls=conflicted_poly_urls,
        ):
            reserved_ids = (
                used_candidate_ids
                | {
                    base_cand.candidate_id
                    for base_cand in selected_base_candidates
                    if not _candidate_is_duplicate(
                        base_cand,
                        [candidate],
                        conflicted_poly_urls=conflicted_poly_urls,
                    )
                }
                if from_drill
                else used_candidate_ids
            )
            base_collision = selected_base_by_id.get(candidate.candidate_id) if from_drill else None
            if base_collision is not None and (
                _polymarket_candidates_conflict(candidate, base_collision)
                or (
                    cand_norm_url in conflicted_poly_urls
                    and (
                        bool(cand_eid) != bool(_candidate_polymarket_event_id(base_collision))
                        or cand_is_poly != bool(_candidate_polymarket_items(base_collision))
                    )
                )
            ):
                _disambiguate_candidate_id(candidate, cand_eid, reserved_ids)
            if candidate.candidate_id in used_candidate_ids:
                _disambiguate_candidate_id(candidate, cand_eid, reserved_ids)
            used_candidate_ids.add(candidate.candidate_id)
            focused_candidates.append(candidate)
        else:
            cand_vid = fusion.youtube_video_id_from_url(candidate.url or "")
            for idx_fc, existing_fc in enumerate(focused_candidates):
                existing_vid = fusion.youtube_video_id_from_url(existing_fc.url or "")
                same_video = bool(cand_vid and existing_vid and cand_vid == existing_vid)
                same_id = existing_fc.candidate_id == candidate.candidate_id
                if not (same_video or same_id):
                    continue
                if existing_fc.source == "podcasts" and candidate.source == "youtube":
                    _merge_youtube_into_podcast_candidate(existing_fc, candidate)
                    break
                if existing_fc.source == "youtube" and candidate.source == "podcasts":
                    _merge_youtube_into_podcast_candidate(candidate, existing_fc)
                    candidate.candidate_id = existing_fc.candidate_id
                    focused_candidates[idx_fc] = candidate
                    break

    primary_cluster = matched_clusters[0]
    for candidate in focused_candidates:
        candidate.cluster_id = primary_cluster.cluster_id
    focused_ids = [candidate.candidate_id for candidate in focused_candidates]
    focused_sources = sorted({
        source
        for candidate in focused_candidates
        for source in schema.candidate_sources(candidate)
    })
    replacement_cluster = schema.Cluster(
        cluster_id=primary_cluster.cluster_id,
        title=primary_cluster.title,
        candidate_ids=focused_ids,
        representative_ids=focused_ids[:3],
        sources=focused_sources,
        score=max((candidate.final_score for candidate in focused_candidates), default=0.0),
        uncertainty="single-source" if len(focused_sources) == 1 else None,
    )

    first_selected_index = min(
        index
        for index, cluster in enumerate(merged.clusters)
        if cluster.cluster_id in selected_cluster_ids
    )
    remaining_clusters = [
        cluster for cluster in merged.clusters
        if cluster.cluster_id not in selected_cluster_ids
    ]
    remaining_clusters.insert(first_selected_index, replacement_cluster)
    merged.clusters = remaining_clusters

    merged.ranked_candidates = focused_candidates + unrelated_candidates

    all_sources = set(merged.items_by_source) | set(drill_report.items_by_source)
    new_item_count = 0
    merged_items: dict[str, list[schema.SourceItem]] = {}
    for source in sorted(all_sources):
        old_items = merged.items_by_source.get(source, [])
        new_items = drill_report.items_by_source.get(source, [])
        # Collapse exact URL matches first, preferring the drill's copy (it
        # carries fresh transcripts/comments); fuzzy dedupe alone keeps both
        # when enrichment changed the text substantially. For Polymarket,
        # delegate to dedupe_items so distinct event_ids sharing a reused slug
        # stay separate while same-event matched bundles merge coherently.
        if source == "polymarket":
            combined = dedupe.dedupe_items([*copy.deepcopy(new_items), *old_items])
        else:
            new_urls = {item.url for item in new_items if item.url}
            kept_old = [item for item in old_items if not (item.url and item.url in new_urls)]
            combined = dedupe.dedupe_items([*copy.deepcopy(new_items), *kept_old])
        old_unique = dedupe.dedupe_items(old_items)
        new_item_count += max(0, len(combined) - len(old_unique))
        merged_items[source] = combined
    merged.items_by_source = merged_items
    _dedupe_drill_youtube_and_podcasts(merged)

    merged.generated_at = drill_report.generated_at
    merged.query_plan = drill_report.query_plan
    # The drill's retrieval window is the report's window now (a --days/--as-of
    # override on the drill must not be mislabeled with the cached range).
    merged.range_from = drill_report.range_from
    merged.range_to = drill_report.range_to
    attempted_sources = {
        source
        for source, outcome in drill_report.source_status.items()
        if outcome.attempted or outcome.state == schema.SKIPPED_UNCONFIGURED
    }
    for source in attempted_sources:
        if source in drill_report.errors_by_source:
            merged.errors_by_source[source] = drill_report.errors_by_source[source]
        else:
            merged.errors_by_source.pop(source, None)
        merged.source_status[source] = drill_report.source_status[source]
    merged.source_status = _finalize_source_status(
        merged.source_status,
        merged.items_by_source,
    )
    degraded_by_source = {
        source: outcome.detail or "partial results"
        for source, outcome in merged.source_status.items()
        if outcome.state == schema.PARTIAL
    }
    merged.warnings = _warnings(
        merged.items_by_source,
        merged.ranked_candidates,
        merged.errors_by_source,
        degraded_by_source,
    )
    if treg.FREE_USED_UP_NOTICE in drill_report.warnings:
        merged.warnings.append(treg.FREE_USED_UP_NOTICE)
    merged.artifacts.update(copy.deepcopy(drill_report.artifacts))
    history = list(merged.artifacts.get("drill_history") or [])
    history.append({
        "target": target,
        "clusters": [cluster.title for cluster in matched_clusters],
        "new_items": new_item_count,
        "generated_at": drill_report.generated_at,
    })
    merged.artifacts["drill_history"] = history
    merged.artifacts["drill_context"] = {
        "target": target,
        "cluster_titles": [cluster.title for cluster in matched_clusters],
        "original_summary": original_summary,
        "new_items": new_item_count,
        "sources": focused_sources,
    }
    merged.drill_of = primary_cluster.title
    return merged


def _batch_subject_handles(raw_items: list[dict], *, top_n: int = 2) -> set[str]:
    """Most-mentioned handles in a batch of X items, as first-party candidates.

    Mirrors entity_extract's ranking but runs before pruning rather than after,
    and keys on *mentions only* rather than mentions plus authors. That
    distinction is the safety property: a prolific commentator inflates the
    author count, but being mentioned by other accounts is what identifies the
    subject of a topic. Capped at the top few so a busy thread cannot exempt
    the whole batch.
    """
    counts: Counter = Counter()
    for item in raw_items or []:
        text = str((item or {}).get("text") or "")
        for mention in re.findall(r"@([A-Za-z0-9_]{1,15})", text):
            counts[mention.lower()] += 1
    if not counts:
        return set()
    return {handle for handle, _ in counts.most_common(top_n)}


# Reddit engagement keepers: per stream, the top-N threads by upvotes plus
# comments that clear the relevance floor and name the primary entity survive
# per_stream_limit truncation even when their local rank score is low. The
# stream order is 65% title relevance, so the month's most-discussed on-topic
# thread (16K upvotes, 0.19 relevance) was otherwise cut behind one-upvote
# posts with better title overlap.
REDDIT_STREAM_KEEPERS = 3


def _x_raw_engagement(item: schema.SourceItem) -> float:
    """Likes, reposts, replies, and quotes as a plain number."""
    eng = item.engagement or {}
    return float(sum(
        value for key in ("likes", "reposts", "replies", "quotes")
        if isinstance(value := eng.get(key), (int, float)) and not isinstance(value, bool)
    ))


def _x_post_qualifies(item: schema.SourceItem, entity: str, floor: float) -> bool:
    """On-topic enough for an engagement slot: clears the floor and names the entity."""
    if (item.local_relevance or 0.0) < floor or _x_raw_engagement(item) <= 0:
        return False
    if not entity:
        return True
    return rerank._entity_grounded(f"{item.title or ''} {item.body or ''}", entity)


def _apply_reddit_stream_keepers(
    source: str,
    items: list[schema.SourceItem],
    limit: int,
    topic: str,
    *,
    host_fetched_x: bool = False,
    protected_authors: Iterable[str] = (),
) -> list[schema.SourceItem]:
    """Truncate a stream to *limit*, holding slots for engagement keepers.

    Reddit holds a few slots for its most-engaged on-topic threads. A
    host-fetched X stream holds half its slots for its most-engaged on-topic
    posts, because its popular pass reaches back across the whole window and
    those posts would otherwise lose to fresher low-engagement ones. Posts by
    ``protected_authors`` (the run's explicitly named handles) are never
    displaced, because the first-party relevance exemption runs after this cut.
    """
    kept = list(items[:limit])
    if len(items) <= limit:
        return kept
    entity = rerank._primary_entity(topic or "") if topic else ""
    floor = fusion.relevance_floor_for_entity(entity)
    if source == "reddit":
        keepers = [
            item
            for item in sorted(items, key=fusion.raw_engagement, reverse=True)
            if fusion.reddit_thread_qualifies(item, entity, floor)
        ][:REDDIT_STREAM_KEEPERS]
    elif source == "x" and host_fetched_x:
        keepers = [
            item
            for item in sorted(items, key=_x_raw_engagement, reverse=True)
            if _x_post_qualifies(item, entity, floor)
        ][: max(1, limit // 2)]
    elif source == "amazon":
        # The review pull already chose (and paid for) these products, but
        # local ranking can sort a reviewed listing below the cut, losing
        # its buyer quotes. Hold their slots.
        keepers = [
            item for item in items
            if (item.metadata or {}).get("top_comments")
        ]
    else:
        return kept
    keeper_ids = {id(item) for item in keepers}
    protected = {author.lstrip("@").lower() for author in protected_authors if author}
    for keeper in keepers:
        if any(item is keeper for item in kept):
            continue
        # Displace the lowest-ranked non-keeper so the slice stays at limit;
        # when the slice is already all keepers or protected posts there is
        # nothing to trade.
        displaced = False
        for index in range(len(kept) - 1, -1, -1):
            if id(kept[index]) in keeper_ids:
                continue
            if (kept[index].author or "").lstrip("@").lower() in protected:
                continue
            del kept[index]
            displaced = True
            break
        if displaced or len(kept) < limit:
            kept.append(keeper)
    return kept[:limit]


def _apply_digg_bar(
    items: list[schema.SourceItem],
    settings: Mapping[str, Any],
    topic: str,
    label: str,
    *,
    judged: bool = True,
    capped: bool = True,
) -> tuple[list[schema.SourceItem], str | None]:
    """Cut one Digg search to the stories the Digg bar keeps, in its order.

    Prominent stories lead by Digg Score, ordinary ones follow in the order
    they ranked, and the stories that do not name the topic are removed. The
    second value is a note saying how many were removed, or None.

    ``judged=False`` is for a search that is deliberately not about the run
    topic: its stories keep their order and none is removed. Clusters from
    digg-pp-cli 2026.10.x are never judged and keep the shared limit.

    ``capped=False`` applies the bar without the limits. It is the pass made
    before near-duplicates are removed, so that a prominent story is the
    copy kept and a story the bar drops cannot displace one it keeps.
    """
    result = digg.apply_bar(topic if judged else "", items)
    stories = result.prominent + result.ordinary
    if capped:
        stories = stories[: settings["digg_stream_limit"]]
    note = None
    if result.dropped:
        note = (
            f"{len(result.dropped)} of {len(items) - len(result.legacy)} stories dropped "
            f"for not naming the topic ({label} search)"
        )
        digg._log(note)
    legacy = result.legacy[: settings["per_stream_limit"]] if capped else result.legacy
    return stories + legacy, note


def _digg_bar_before_dedupe(
    settings: Mapping[str, Any], topic: str, label: str, notes: list[str], *, judged: bool = True,
) -> Callable[[list[schema.SourceItem]], list[schema.SourceItem]]:
    """The Digg bar as the ``before_dedupe`` step of ``_normalize_score_dedupe``.

    Any note about dropped stories is appended to ``notes``.
    """
    def apply(items: list[schema.SourceItem]) -> list[schema.SourceItem]:
        kept, note = _apply_digg_bar(items, settings, topic, label, judged=judged, capped=False)
        if note:
            notes.append(note)
        return kept

    return apply


def _creator_first_party_by_source(
    tiktok_creators: Iterable[str] | None,
    ig_creators: Iterable[str] | None,
) -> dict[str, set[str]]:
    """Platform-scoped creator handles for the relevance prune.

    --ig-creators names Instagram accounts and --creators names TikTok
    accounts; each exemption applies only on its own platform. Merging both
    into one global handle set would let an unrelated same-name account on
    another platform bypass the relevance and engagement floors.
    """

    def _norm(handles: Iterable[str] | None) -> set[str]:
        return {
            h.lstrip("@").strip().lower()
            for h in (handles or [])
            if h and h.strip()
        }

    return {"instagram": _norm(ig_creators), "tiktok": _norm(tiktok_creators)}


def _creator_only_handles(
    creator_first_party: Mapping[str, set[str]],
    *x_provenance_sets: Iterable[str],
) -> set[str]:
    """Creator handles that carry no X provenance.

    A handle named ONLY via --ig-creators / --creators must not exempt a
    same-name X account from the deferred X floor. But the same person is
    often named on both surfaces (--x-handle foo --ig-creators foo): the
    normalized sets collapse that to one string, so subtracting the whole
    creator set would strip the explicitly requested X exemption too. The
    subtraction therefore covers only handles absent from every
    X-provenance set (explicit flags, topic mentions, Phase 2 discovery).
    """
    creator_flat = {h for handles in creator_first_party.values() for h in handles}
    x_provenance = {h for handles in x_provenance_sets for h in handles}
    return creator_flat - x_provenance


def _log_prune_drop(
    source: str, before: int, after: int, scope: str | None = None
) -> None:
    """Log when the relevance prune removes items from a stream.

    The prune is silent by design inside ``signals`` (a pure function), but a
    silent drop is invisible to the user: issue #1101 fetched 36 creator reels
    and reported zero with no line explaining why. Log the count and the reason
    class here, next to the other per-stream retrieval logs. The all-weak
    ``filtered or items`` rescue keeps the originals, so before == after and
    nothing is logged - a rescue is not a drop.
    """
    dropped = before - after
    if dropped <= 0:
        return
    scope_note = f" ({scope})" if scope else ""
    log.source_log(
        render.SOURCE_LABELS.get(source, source.capitalize()),
        f"relevance prune dropped {dropped} of {before} items below the "
        f"relevance/engagement floor{scope_note}",
        tty_only=False,
    )


def _normalize_score_dedupe(
    source: str,
    raw_items: list[dict],
    from_date: str,
    to_date: str,
    freshness_mode: str,
    ranking_query: str,
    first_party_handles: Iterable[str] | None = None,
    first_party_by_source: Mapping[str, Iterable[str]] | None = None,
    defer_relevance_prune: bool = False,
    before_dedupe: Callable[[list[schema.SourceItem]], list[schema.SourceItem]] | None = None,
) -> list[schema.SourceItem]:
    """Normalize, annotate, prune, dedupe, and extract snippets for a batch of raw items.

    ``before_dedupe`` filters and reorders the batch just before
    near-duplicates are removed. De-duplication keeps the earlier of two
    similar items, so a source that drops items by its own rule has to do it
    first: otherwise an item it would drop can displace a similar one it
    would keep.

    ``defer_relevance_prune`` skips the relevance floor here so the caller can
    apply it once the run has resolved who the topic's subject is. Pruning X
    before handle resolution is the ordering bug behind the whole first-party
    evidence loss: the floor cannot exempt an author nobody has identified yet,
    and no amount of guessing at prune time substitutes for knowing.

    ``first_party_handles`` names accounts this run is explicitly searching, so
    their own posts survive the relevance floor (see signals.prune_low_relevance).
    """
    normalized = normalize.normalize_source_items(
        source, raw_items, from_date, to_date,
        freshness_mode=freshness_mode,
    )
    prepared_query = relevance.PreparedQuery(ranking_query)
    lookback_window_days = (
        datetime.strptime(to_date, "%Y-%m-%d").date()
        - datetime.strptime(from_date, "%Y-%m-%d").date()
    ).days
    normalized = signals.annotate_stream(
        normalized,
        prepared_query,
        freshness_mode,
        reference_date=to_date,
        max_days=lookback_window_days,
    )
    if source != "jobs" and not defer_relevance_prune:
        floor_handles = set(first_party_handles or ())
        if source == "x":
            # Union, never a fallback. The caller's set is derived partly from
            # topic tokens, so it is non-empty for essentially every real topic
            # -- gating this on "no handles supplied" would make it dead code
            # and leave the name-only case exactly as broken as before.
            #
            # Reuses the engine's own resolution signal on the batch already in
            # hand: posts *about* a subject mention their handle, so the
            # most-mentioned account in a topic's own results is the subject.
            # Costs nothing extra -- no search, no network -- and closes the
            # case where the handle never appears in the topic at all
            # ("Peter Steinberger" -> @steipete).
            floor_handles |= _batch_subject_handles(raw_items)
        # A Digg story with a UUID is judged by the Digg bar at the stream
        # cut, not by this floor: the floor scores against the planner's
        # ranking query, whose filler words push a story that names the topic
        # in its title under it. Clusters from digg-pp-cli 2026.10.x have no
        # UUID and stay under the floor.
        bar_judged = [
            item for item in normalized
            if source == "digg" and item.metadata.get(digg.STORY_ID_KEY)
        ]
        if bar_judged:
            exempt = {id(item) for item in bar_judged}
            floor_judged = [item for item in normalized if id(item) not in exempt]
            kept = exempt | {
                id(item)
                for item in signals.prune_low_relevance(
                    floor_judged,
                    first_party_handles=floor_handles,
                    first_party_by_source=first_party_by_source,
                )
            }
            pre_prune_count = len(normalized)
            normalized = [item for item in normalized if id(item) in kept]
        else:
            pre_prune_count = len(normalized)
            normalized = signals.prune_low_relevance(
                normalized,
                first_party_handles=floor_handles,
                first_party_by_source=first_party_by_source,
            )
        _log_prune_drop(source, pre_prune_count, len(normalized))
    if before_dedupe is not None:
        normalized = before_dedupe(normalized)
    normalized = dedupe.dedupe_items(normalized)
    for item in normalized:
        item.snippet = snippet.extract_best_snippet(item, prepared_query)
    return normalized


def _item_youtube_video_id(item: schema.SourceItem) -> str | None:
    vid = fusion.youtube_video_id_from_url(item.url or "")
    if vid:
        return vid
    meta_vid = (item.metadata or {}).get("video_id")
    if isinstance(meta_vid, str) and meta_vid.strip():
        return meta_vid.strip()
    return None


def _merge_youtube_into_podcast_item(
    pod_item: schema.SourceItem,
    yt_item: schema.SourceItem,
) -> schema.SourceItem:
    merged = fusion.merge_source_items(pod_item, yt_item)
    merged.source = "podcasts"
    if pod_item.url:
        merged.url = pod_item.url
    if pod_item.snippet:
        merged.snippet = pod_item.snippet
    return merged


def _dedupe_youtube_and_podcasts(bundle: schema.RetrievalBundle) -> None:
    """Resolve cross-source YouTube/Podcasts video_id collisions before finalization.

    When both youtube and podcasts return the same YouTube video, podcasts owns
    it (merging any YouTube comments, transcript fallback, and max engagement),
    and the video is removed from youtube streams and items_by_source before
    _finalize_items_by_source so YouTube never wastes backfill_transcripts slots,
    double-counts footer stats, or creates fake multi-source corroboration.
    """
    pod_items = list(bundle.items_by_source.get("podcasts") or [])
    if not pod_items:
        return

    pod_by_vid: dict[str, schema.SourceItem] = {}
    for item in pod_items:
        vid = _item_youtube_video_id(item)
        if vid and vid not in pod_by_vid:
            pod_by_vid[vid] = item
    if not pod_by_vid:
        return

    # Collect all YouTube items matching a podcasts-owned video_id across both
    # items_by_source and per-query streams, merging enrichment onto podcasts.
    yt_before = list(bundle.items_by_source.get("youtube") or [])
    promoted_vids: set[str] = set()
    for yt_item in yt_before:
        vid = _item_youtube_video_id(yt_item)
        if vid and vid in pod_by_vid:
            pod_by_vid[vid] = _merge_youtube_into_podcast_item(pod_by_vid[vid], yt_item)
            promoted_vids.add(vid)
    for key, stream in list(bundle.items_by_source_and_query.items()):
        if key[1] != "youtube":
            continue
        kept_stream: list[schema.SourceItem] = []
        for yt_item in stream:
            vid = _item_youtube_video_id(yt_item)
            if vid and vid in pod_by_vid:
                pod_by_vid[vid] = _merge_youtube_into_podcast_item(pod_by_vid[vid], yt_item)
                promoted_vids.add(vid)
            else:
                kept_stream.append(yt_item)
        bundle.items_by_source_and_query[key] = kept_stream

    if not promoted_vids:
        return

    # Write merged podcasts items back to items_by_source and per-query streams.
    bundle.items_by_source["podcasts"] = [
        pod_by_vid.get(_item_youtube_video_id(it) or "", it) for it in pod_items
    ]
    for key, stream in list(bundle.items_by_source_and_query.items()):
        if key[1] == "podcasts":
            bundle.items_by_source_and_query[key] = [
                pod_by_vid.get(_item_youtube_video_id(it) or "", it) for it in stream
            ]

    # Drop claimed videos from youtube items_by_source.
    if yt_before:
        yt_after = [it for it in yt_before if (_item_youtube_video_id(it) or "") not in pod_by_vid]
        bundle.items_by_source["youtube"] = yt_after
        if not yt_after:
            prev_outcome = bundle.source_status.get("youtube")
            if prev_outcome is None or prev_outcome.state == health.OK:
                bundle.source_status["youtube"] = schema.SourceOutcome(
                    source="youtube",
                    state=schema.NO_RESULTS,
                    attempted=True,
                    items_returned=0,
                    detail=f"{len(promoted_vids)} video(s) promoted to Podcasts",
                )


def _merge_youtube_into_podcast_candidate(
    owner: schema.Candidate,
    yt_cand: schema.Candidate,
) -> None:
    """Merge YouTube candidate enrichment and score floor into a podcast candidate."""
    if owner.source_items:
        pod_si = owner.source_items[0]
        for yt_si in yt_cand.source_items:
            pod_si = _merge_youtube_into_podcast_item(pod_si, yt_si)
        owner.source_items[0] = pod_si
    elif yt_cand.source_items:
        owner.source_items = list(yt_cand.source_items)
    owner.rrf_score = max(owner.rrf_score, yt_cand.rrf_score)
    owner.final_score = max(owner.final_score, yt_cand.final_score)
    owner.source = "podcasts"
    owner.sources = [
        s for s in dict.fromkeys(["podcasts", *(owner.sources or []), *(yt_cand.sources or [])])
        if s != "youtube"
    ]


def _dedupe_drill_youtube_and_podcasts(merged: schema.Report) -> None:
    """Candidate- and item-level YouTube/Podcasts dedup after a --drill merge."""
    pod_items = list(merged.items_by_source.get("podcasts") or [])
    pod_item_by_vid: dict[str, schema.SourceItem] = {}
    for item in pod_items:
        vid = _item_youtube_video_id(item)
        if vid and vid not in pod_item_by_vid:
            pod_item_by_vid[vid] = item

    # Also index podcast candidates by video_id.
    pod_cand_by_vid: dict[str, schema.Candidate] = {}
    for cand in merged.ranked_candidates:
        if cand.source == "podcasts" or "podcasts" in (cand.sources or []):
            vid = fusion.youtube_video_id_from_url(cand.url or "")
            if not vid:
                for si in cand.source_items:
                    vid = _item_youtube_video_id(si)
                    if vid:
                        break
            if vid and vid not in pod_cand_by_vid:
                pod_cand_by_vid[vid] = cand

    owned_vids = set(pod_item_by_vid) | set(pod_cand_by_vid)
    if not owned_vids:
        return

    # Deduplicate items_by_source["youtube"] -> merge into podcasts.
    yt_items = list(merged.items_by_source.get("youtube") or [])
    if yt_items:
        kept_yt: list[schema.SourceItem] = []
        for yt_item in yt_items:
            vid = _item_youtube_video_id(yt_item)
            if vid and vid in owned_vids:
                if vid in pod_item_by_vid:
                    pod_item_by_vid[vid] = _merge_youtube_into_podcast_item(pod_item_by_vid[vid], yt_item)
            else:
                kept_yt.append(yt_item)
        merged.items_by_source["youtube"] = kept_yt
        if pod_items:
            merged.items_by_source["podcasts"] = [
                pod_item_by_vid.get(_item_youtube_video_id(it) or "", it) for it in pod_items
            ]

    # Candidate-level dedup: podcasts wins, merges youtube source_items, max(rrf_score).
    dropped_cand_ids: dict[str, str] = {}
    kept_candidates: list[schema.Candidate] = []
    for cand in merged.ranked_candidates:
        vid = fusion.youtube_video_id_from_url(cand.url or "")
        if not vid:
            for si in cand.source_items:
                vid = _item_youtube_video_id(si)
                if vid:
                    break
        owner = pod_cand_by_vid.get(vid) if vid else None
        if owner is not None and cand is not owner and cand.source == "youtube":
            _merge_youtube_into_podcast_candidate(owner, cand)
            dropped_cand_ids[cand.candidate_id] = owner.candidate_id
            continue
        kept_candidates.append(cand)

    if dropped_cand_ids:
        merged.ranked_candidates = kept_candidates
    cand_by_id = {c.candidate_id: c for c in merged.ranked_candidates}
    for cluster in merged.clusters:
        if dropped_cand_ids:
            new_ids: list[str] = []
            for cid in cluster.candidate_ids:
                mapped = dropped_cand_ids.get(cid, cid)
                if mapped in cand_by_id and mapped not in new_ids:
                    new_ids.append(mapped)
            cluster.candidate_ids = new_ids
            cluster.representative_ids = new_ids[:3]
        cluster.sources = sorted({
            src
            for cid in cluster.candidate_ids
            if cid in cand_by_id
            for src in schema.candidate_sources(cand_by_id[cid])
        })
        if len(cluster.sources) == 1:
            cluster.uncertainty = "single-source"
        elif len(cluster.sources) > 1 and cluster.uncertainty == "single-source":
            cluster.uncertainty = None


def _finalize_items_by_source(
    items_by_source_raw: dict[str, list[schema.SourceItem]],
    topic: str = "",
    config: dict | None = None,
    depth: str = "default",
    mock: bool = False,
    elapsed: float = 0.0,
    out_of_time: set[str] | None = None,
    finalization_deadline: float | None = None,
    to_date: str | None = None,
) -> dict[str, list[schema.SourceItem]]:
    config = config or {}
    run_started = time.monotonic() - elapsed
    if finalization_deadline is None:
        finalization_deadline = _finalization_deadline(config, run_started)
    cancel = config.get("_enrich_cancel")
    finalized = {}
    for source, items in items_by_source_raw.items():
        _check_research(config)
        items = sorted(items, key=lambda item: item.local_rank_score or 0.0, reverse=True)
        if source == "polymarket":
            items = polymarket.by_selection(items)
        if source == "digg":
            # De-duplication keeps the earlier of two similar stories. Two
            # searches can return the same event as a prominent story and as
            # a smaller one, so prominent stories go first here and the copy
            # kept is the one that carries the fetched quotes and can
            # confirm other results.
            prominent = digg.apply_bar(topic, items).prominent
            leading = {id(item) for item in prominent}
            items = prominent + [item for item in items if id(item) not in leading]
        # Same thread from two subquery streams: fold the enriched copy into
        # the first before the text-similarity dedupe, which would otherwise
        # keep whichever copy ranked higher and drop its comments.
        items = collapse_duplicate_urls(items)
        items = dedupe.dedupe_items(items)
        if source == "digg":
            items = sorted(items, key=lambda item: item.local_rank_score or 0.0, reverse=True)
        enrichment_request = {
            "source": source,
            "phase": "post_ranking_enrichment",
            "topic": topic,
            "depth": depth,
        }
        _key_youtube_fixture_by_entity_count(enrichment_request, source, config)
        if source == "youtube" and items and not mock and source not in (out_of_time or ()):
            # Same budget-at-the-survivors principle as the digg branch
            # below: retrieval-time transcripts go to each search's
            # top-by-views candidates, while final selection ranks by
            # relevance. Backfill survivors that arrived without one so the
            # transcript budget lands on videos the brief actually shows
            # (#542).
            matched, replayed = http.fixture_source_replay(enrichment_request)
            if matched:
                items = _merge_replayed_enrichment(items, replayed)
            elif time.monotonic() < finalization_deadline:
                sc_token = (
                    config.get("SCRAPECREATORS_API_KEY")
                    if config and env.is_youtube_sc_available(config) else None
                )
                with youtube_yt.ssh_host_scope(config.get("LAST30DAYS_YOUTUBE_SSH_HOST")), \
                     youtube_yt.sc_spend_until(
                    lambda: _research_stopped(config),
                    cancel=cancel,
                    deadline=finalization_deadline,
                    return_deadline=finalization_deadline,
                ):
                    youtube_yt.backfill_transcripts(
                        items, topic=topic, depth=depth, token=sc_token,
                        entity_count=_comparison_entity_count(config),
                    )
                http.fixture_source_record(enrichment_request, schema.to_dict(items))
            else:
                http.fixture_source_record(enrichment_request, [])
        # Post-merge topic bar for Polymarket: the entity matcher, with the
        # run's hints, over each item's matched market and event title. It
        # stands in for the generic relevance floor, which exempts matched
        # markets (signals.prune_low_relevance), and drops off-topic markets
        # (e.g., WTI crude oil, Elon tweet counts) before footer emission.
        if source == "polymarket" and topic:
            items = polymarket.filter_items_against_topic(
                topic, items, (config or {}).get("_polymarket_hints"),
            )
            # --polymarket-keywords (via config): additional keyword filter
            # for ambiguous single-token topics (e.g., "Warriors" → nba,gsw).
            keywords = config.get("_polymarket_keywords") if isinstance(config, dict) else None
            if keywords:
                items = polymarket.filter_items_against_keywords(items, keywords)
        if (
            source == "digg"
            and not mock
            and any(not item.metadata.get(digg.STORY_ID_KEY) for item in items)
        ):
            # Clusters from digg-pp-cli 2026.10.x only; all-topic stories got
            # their quotes from _digg_story_sources. Pull top-ranked X posts
            # only for the survivors that will appear in the brief. Spending
            # the enrichment budget here (rather than at retrieval time)
            # keeps the inline 'via Digg' quotes paired with the clusters
            # dedupe actually kept.
            matched, replayed = http.fixture_source_replay(enrichment_request)
            if matched:
                items = _merge_replayed_enrichment(items, replayed)
            elif time.monotonic() < finalization_deadline:
                digg.enrich_source_items(
                    items, top_k=3, deadline=finalization_deadline, cancel=cancel,
                )
                http.fixture_source_record(enrichment_request, schema.to_dict(items))
            else:
                http.fixture_source_record(enrichment_request, [])
        if source == "reddit" and items and not mock:
            # The lane enriched its own top picks before this ranking; give
            # the threads that survived their top comments too.
            matched, replayed = http.fixture_source_replay(enrichment_request)
            if matched:
                items = _merge_replayed_enrichment(items, replayed)
            elif time.monotonic() < finalization_deadline:
                reddit_keyless.enrich_source_items(
                    items, depth=depth, deadline=finalization_deadline,
                )
                http.fixture_source_record(enrichment_request, schema.to_dict(items))
            else:
                http.fixture_source_record(enrichment_request, [])
            for item in items:
                item.metadata = reddit_enrich.comments_through(item.metadata, to_date)
        if source == "devto" and items and not mock:
            matched, replayed = http.fixture_source_replay(enrichment_request)
            if matched:
                items = _merge_replayed_enrichment(items, replayed)
            elif time.monotonic() < finalization_deadline:
                devto.enrich_source_items(items, deadline=finalization_deadline)
                http.fixture_source_record(enrichment_request, schema.to_dict(items))
            else:
                http.fixture_source_record(enrichment_request, [])
        if source == "v2ex" and items and not mock:
            matched, replayed = http.fixture_source_replay(enrichment_request)
            if matched:
                items = _merge_replayed_enrichment(items, replayed)
            elif time.monotonic() < finalization_deadline:
                v2ex.enrich_source_items(items, deadline=finalization_deadline)
                http.fixture_source_record(enrichment_request, schema.to_dict(items))
            else:
                http.fixture_source_record(enrichment_request, [])
        if source == "juejin" and items and not mock:
            matched, replayed = http.fixture_source_replay(enrichment_request)
            if matched:
                items = _merge_replayed_enrichment(items, replayed)
            elif time.monotonic() < finalization_deadline:
                juejin.enrich_source_items(items, deadline=finalization_deadline)
                http.fixture_source_record(enrichment_request, schema.to_dict(items))
            else:
                http.fixture_source_record(enrichment_request, [])
        if source == "amazon" and items and not mock:
            # Attach-if-missing: review enrichment now runs at search time in
            # _retrieve_stream_impl, so items arriving here should already have
            # top_comments. enrich_source_items no-ops when top_comments is set.
            # This path handles fixture replay and any edge cases where retrieve
            # didn't enrich (e.g., run_started was not passed).
            matched, replayed = http.fixture_source_replay(enrichment_request)
            if matched:
                items = _merge_replayed_enrichment(items, replayed)
            elif time.monotonic() < finalization_deadline:
                amazon.enrich_source_items(
                    items,
                    depth=depth,
                    config=config,
                    keyword=str((config or {}).get("_amazon_query") or "").strip() or topic,
                    elapsed=max(0.0, time.monotonic() - run_started),
                    deadline=finalization_deadline,
                    backend=amazon.run_backend(config),
                )
                http.fixture_source_record(enrichment_request, schema.to_dict(items))
            else:
                http.fixture_source_record(enrichment_request, [])
        finalized[source] = items
    return finalized


@dataclass
class _DiggSourcesSpent:
    """What a run's story-source passes have used of their shared allowance.

    ``story_ids`` are the stories offered to the fetch, not every story seen.
    """

    story_ids: set[str] = field(default_factory=set)
    seconds: float = 0.0


def _digg_story_sources(
    bundle: schema.RetrievalBundle,
    *,
    topic: str,
    depth: str,
    config: dict[str, Any],
    spent: _DiggSourcesSpent | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch the prominent Digg stories' sources and attach their quotes.

    Returns the map from source match key to story that
    ``digg.tag_confirmed_candidates`` reads after fusion. Only the stories
    the Digg bar finds prominent for ``topic`` are offered to the fetch, so
    no other story has its sources read or confirms another result. The
    fetch is bounded by the run's deadline and cancel signal, and a
    comparison's runs share one story budget between them. Empty at quick
    depth, when the run holds no prominent Digg story, and when every fetch
    fails. Recorded and replayed as its own fixture exchange so the eval
    harness stays offline.

    ``spent`` holds the ids of the stories earlier calls in this run offered
    to the fetch and the seconds they used, and is updated in place. A call
    after the first offers only prominent stories that arrived since, and
    gets only the story budget and the time those earlier calls left, so the
    run's total stays within one budget and one
    ``digg.SOURCES_TOTAL_SECONDS``.
    """
    spent = spent if spent is not None else _DiggSourcesSpent()
    seen = spent.story_ids
    later_pass = bool(seen)
    entity_count = _comparison_entity_count(config)
    budget = digg.story_budget(depth, entity_count) - min(
        len(seen), digg.story_budget(depth, entity_count),
    )
    seconds_left = digg.SOURCES_TOTAL_SECONDS - spent.seconds
    # Asked again here because the bar writes nothing on the items.
    stories = [
        item for item in digg.apply_bar(topic, bundle.items_by_source.get("digg", [])).prominent
        if str(item.metadata[digg.STORY_ID_KEY]) not in seen
    ]
    seen.update(str(item.metadata[digg.STORY_ID_KEY]) for item in stories)
    if not stories or budget <= 0 or seconds_left <= 0:
        return {}
    request = {"source": "digg", "phase": "story_sources", "topic": topic, "depth": depth}
    if later_pass:
        # Its own exchange, so it never replays the first pass's recording.
        request["pass"] = "retry"
    if entity_count > 1:
        # A comparison run fetches fewer stories, so it never replays a
        # single-topic recording; those keep their original keys.
        request["comparison_entity_count"] = entity_count
    matched, replayed = http.fixture_source_replay(request)
    if matched:
        fetched = replayed if isinstance(replayed, dict) else {}
    else:
        started = time.monotonic()
        fetched = digg.fetch_story_sources(
            stories, depth, stopped=lambda: _research_stopped(config),
            # The time this run's passes have left, or the run's own
            # deadline when that comes first.
            deadline=_research_deadline(config, seconds_left),
            cancel=config.get("_enrich_cancel"),
            entity_count=entity_count,
            budget=budget,
        )
        spent.seconds += time.monotonic() - started
        http.fixture_source_record(request, fetched)
    return digg.apply_story_sources(stories, fetched)


def _merge_replayed_enrichment(
    items: list[schema.SourceItem],
    replayed: list[dict],
) -> list[schema.SourceItem]:
    """Apply recorded post-ranking enrichment onto freshly computed items.

    Enrichment (transcripts, Digg posts) only mutates ``metadata``. Merging by
    item_id instead of replacing the list keeps normalization, scoring, and
    dedupe regressions visible to the eval - fixture state must not overwrite
    what the current pipeline computed.
    """
    replayed_by_id = {
        entry.get("item_id"): entry for entry in replayed if isinstance(entry, dict)
    }
    for item in items:
        record = replayed_by_id.get(item.item_id)
        if record and record.get("metadata"):
            item.metadata.update(record["metadata"])
    return items


def _jobs_lane_budget(config: dict[str, Any]) -> jobs.LaneBudget:
    """The one time budget the jobs lane has for this topic's run.

    ``run`` puts a holder in the config before it copies it for its passes,
    so the first pass, a retry after a server error and the thin-results
    retry all draw on the same budget. A comparison gives each entity an
    equal share.
    """
    holder = config.get("_jobs_lane")
    if isinstance(holder, dict):
        with _JOBS_LANE_LOCK:
            budget = holder.get("budget")
            if budget is None:
                budget = jobs.LaneBudget(
                    jobs.JOBS_BUDGET_SECONDS / max(1, _comparison_entity_count(config)),
                )
                holder["budget"] = budget
            return budget
    return jobs.LaneBudget(
        jobs.JOBS_BUDGET_SECONDS / max(1, _comparison_entity_count(config)),
    )


def _jobs_story_terms(
    plan: schema.QueryPlan, topic: str, config: dict[str, Any],
) -> list[str]:
    """The run's story terms: the host plan's, else drawn from its subqueries.

    Drawn terms leave out the topic (the company, or the person it names),
    the company the topic resolved to and those the host named, and every
    entity of a comparison.
    """
    if plan.jobs_queries:
        terms, origin = list(plan.jobs_queries), "host plan"
    else:
        company = config.get("_company") or {}
        excluded = [
            topic,
            str(company.get("company") or ""),
            *_host_companies(company),
            *(config.get("_comparison_entities") or []),
            *planner._comparison_entities(topic),
        ]
        terms = jobs_story.derive_terms(
            (subquery.search_query for subquery in plan.subqueries), excluded,
        )
        origin = "drawn from the plan's subqueries"
    log.source_log(
        "Jobs",
        f"story terms ({origin}): {', '.join(terms) or 'none'}",
        tty_only=False,
    )
    return terms


def _host_companies(company: dict[str, Any]) -> list[str]:
    """The companies the host named (``--company``, then ``--ticker``), in order."""
    names = [str(name) for name in company.get("host_companies") or [] if name]
    single = str(company.get("host_company") or "")
    if single and single not in names:
        names.insert(0, single)
    return names


def _search_jobs_lane(
    company: dict[str, Any],
    topic: str,
    *,
    config: dict[str, Any],
    depth: str,
    date_range: tuple[str, str],
    web_backend: str,
) -> tuple[list[dict], dict]:
    """Search the board of the company the topic resolved to.

    A person's name searches the company they lead, starting from its
    official site. When the lookup named no company and the topic has no
    board of its own (a person, searched by name), each company the host
    named with ``--company`` or ``--ticker`` is tried in order and the first one with a board
    is used. Those come with no official site, so a board gives a digest only
    when it names that company itself. Every company tried draws on one
    budget, and a board that is not the topic's own says whose it is under
    ``board_of``.
    """
    budget = _jobs_lane_budget(config)
    if budget.settled or budget.spent():
        # This run's lane already has its answer, or no time left to look.
        return [], {}
    name = str(company.get("company") or topic)
    hosts = [] if company.get("company") else _host_companies(company)
    tries = 1 + len(hosts)
    site = str(company.get("company_site") or company.get("topic_site") or "")
    # The official site the resolver returned for a company the host named.
    host_sites = {
        str(key): str(value)
        for key, value in (company.get("host_company_sites") or {}).items() if value
    }

    def named(found: dict) -> dict:
        # A board that is not the topic's own says whose it is.
        of = str(found.get("company") or name)
        if not jobs._same_company(of, topic):
            found["board_of"] = of
        return found

    # The board the host found by web search is read first. One that is the
    # company's ends the lane; any other is kept only if the lane finds no
    # board itself.
    held: tuple[list[dict], dict] | None = None
    board_url = str(config.get("_jobs_board") or "").strip()
    if board_url:
        with http.tee_failures() as failures:
            host_items, host_artifact = jobs.search_board_url(
                board_url, [name, *hosts], date_range, config,
                site=site, sites=host_sites,
                explicit=bool(config.get("_hiring_signals_mode")), budget=budget,
                # Until the board is known to be the company's it has one
                # share of the budget, like each company still to be tried.
                discovery_seconds=budget.remaining() / (1 + tries),
            )
        if _is_jobs_board("jobs", host_artifact):
            if host_artifact.get("owned"):
                budget.settled = True
                return host_items, named(host_artifact)
            held = (host_items, host_artifact)

    def search(target: str, left: int, **where: Any) -> tuple[list[dict], dict]:
        return jobs.search_jobs(
            target,
            date_range,
            config,
            depth=depth,
            explicit=bool(config.get("_hiring_signals_mode")),
            entity_count=_comparison_entity_count(config),
            budget=budget,
            # Finding one company's board may use an equal share of what is
            # left, so the next company still gets its turn.
            discovery_seconds=budget.remaining() / left if left > 1 else None,
            **where,
        )

    with http.tee_failures() as failures:
        items, artifact = search(
            name,
            tries,
            web_backend=web_backend,
            site=site,
        )
        if _is_jobs_board("jobs", artifact):
            if not jobs._same_company(name, topic):
                artifact["board_of"] = name
        else:
            for index, host_company in enumerate(hosts):
                host_items, host_artifact = search(
                    host_company, tries - 1 - index, web_backend="none",
                    **({"site": host_sites[host_company]} if host_company in host_sites else {}),
                )
                if _is_jobs_board("jobs", host_artifact):
                    host_artifact["board_of"] = host_company
                    items, artifact = host_items, host_artifact
                    break
                # The topic's own result stands, with the reason the budget
                # ended the search when it did.
                for key in ("_source_outcome", "_source_out_of_time"):
                    if key in host_artifact and not items:
                        artifact = {**artifact, key: host_artifact[key]}
                # A named company whose job site is known and not read keeps
                # its footer line; the first such company is the one named.
                unreadable = host_artifact.get("job_site_unreadable")
                if unreadable and not artifact.get("job_site_unreadable"):
                    artifact = {
                        **artifact, "job_site_unreadable": unreadable,
                        "job_site_unreadable_reason": host_artifact.get("job_site_unreadable_reason", ""),
                    }
    if held and not _is_jobs_board("jobs", artifact):
        items, artifact = held[0], named(held[1])
        # A board tied to no company here is shown under the name it states.
        stated = str(artifact.get("board_company") or "")
        if stated and not jobs._same_company(stated, topic):
            artifact["board_of"] = stated
    if not items and not _is_jobs_board("jobs", artifact) and not (
        budget.stopped_at or budget.spent() or budget.has_unanswered()
        or artifact.get("job_site_unreadable")
    ):
        jobs.log_no_board([name, *hosts])
    # Nothing failed and time was left: the answer will not change on a
    # second pass. A failure or a spent budget leaves the retry its chance
    # within what is left of the budget.
    budget.settled = _is_jobs_board("jobs", artifact) or not (
        failures or budget.stopped_at or budget.spent() or budget.has_unanswered()
    )
    return items, artifact


def _is_jobs_board(source: str, artifact: Any) -> bool:
    """Whether a jobs fetch read the company's board directly."""
    return source == "jobs" and isinstance(artifact, dict) and artifact.get("tier") == "ats"


def _jobs_board_artifact(artifact: dict[str, Any]) -> dict[str, Any]:
    """The board data a run keeps, with no digest when the caller asked for none."""
    if env.jobs_digest_disabled():
        return {key: value for key, value in artifact.items() if key != "digest"}
    return artifact


# -- person runs ----------------------------------------------------------------

# The person's own LinkedIn posts, read once per person run.
PERSON_POSTS_SOURCE = "linkedin_profile"
# Older posts kept for the Person Profile, and each one's text cap.
PERSON_OLDER_POSTS_MAX = 6
PERSON_OLDER_POST_CHARS = 300
# How far back older posts reach.
PERSON_POSTS_LOOKBACK_DAYS = 365
PERSON_POSTS_PAGES = deepline.DEFAULT_CAPS[deepline.TOOL_POSTS]

_PERSON_POSTS_FAILURE_STATES: dict[str, str] = {
    deepline.AUTH_FAILED: schema.AUTH_FAILED,
    deepline.OUT_OF_CREDITS: schema.PAYMENT_REQUIRED,
    deepline.RATE_LIMITED: schema.RATE_LIMITED,
    deepline.TIMEOUT: health.TIMEOUT,
}


def _person_posts_mode(
    config: dict[str, Any], requested_sources: list[str] | None = None,
) -> str | None:
    """How this run reads the person's posts: "treg", "stored", "deepline", or None.

    Only a person run whose LinkedIn profile was read from an anchored URL
    qualifies, and never with linkedin in EXCLUDE_SOURCES (on any backend).
    treg goes first when its key is set and the treg consent rule holds
    (LinkedIn opted in, the URL supplied, or the treg disclosure accepted).
    Otherwise a ScrapeCreators profile read already returned the posts
    ("stored"), or a Deepline key reads them ("deepline").
    """
    ctx = config.get("_person")
    if ctx is None or ctx.linkedin_status != person.LINKEDIN_CHECKED or not ctx.linkedin_url:
        return None
    if person_linkedin.linkedin_excluded(config):
        return None
    profile = ctx.profile or {}
    if person_linkedin.treg_allowed(
        ctx, config, requested_sources,
        supplied=person_linkedin.SUPPLIED_BASIS in ctx.match_basis,
    ):
        return "treg"
    if profile.get("source") == "scrapecreators" and profile.get("posts"):
        return "stored"
    if deepline.is_available(config):
        return "deepline"
    return None


def _post_read_failure(status: str, detail: str, via: str) -> dict[str, Any]:
    state = _PERSON_POSTS_FAILURE_STATES.get(status, "error")
    text = f"LinkedIn posts read{via} failed: {status}"
    if detail:
        text += f" ({detail})"
    return {"state": state, "detail": text}


def _read_treg_person_posts(
    profile_url: str, config: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """One page of the person's posts from treg (it takes no limit and the
    run reads no second page), and the failure, or None when it worked."""
    client = treg.shared(config)
    if client is None:
        return [], {"state": schema.SKIPPED_UNCONFIGURED, "detail": "No treg key", "attempted": False}
    handle = treg.handle_from_url(profile_url)
    if not handle:
        return [], {"state": "error", "detail": "LinkedIn posts read via treg failed: no profile handle"}
    result = client.get_posts(handle, deadline_monotonic=config.get("_research_deadline"))
    if result["status"] != treg.OK:
        return [], _post_read_failure(result["status"], result.get("detail") or "", " via treg")
    return list((result["data"] or {}).get("posts") or []), None


def _read_person_posts(
    profile_url: str, config: dict[str, Any], from_date: str, mode: str = "deepline",
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """The person's posts (one treg page, or up to two Deepline pages), and
    the failure that ended the read before any post arrived (None when the
    read worked)."""
    if mode == "treg":
        return _read_treg_person_posts(profile_url, config)
    import uuid

    client = deepline.from_config(config, uuid.uuid4().hex)
    if client is None:
        return [], {"state": schema.SKIPPED_UNCONFIGURED, "detail": "No Deepline key", "attempted": False}
    cutoff = (
        date.fromisoformat(from_date) - timedelta(days=PERSON_POSTS_LOOKBACK_DAYS)
    ).isoformat()
    posts: list[dict[str, Any]] = []
    token = None
    for _page in range(PERSON_POSTS_PAGES):
        result = client.get_posts(
            profile_url,
            deadline_monotonic=config.get("_research_deadline"),
            posted_limit="year",
            pagination_token=token,
        )
        if result["status"] != deepline.OK:
            failure = _post_read_failure(result["status"], result.get("detail") or "", "")
            if posts:
                # A later page failed: keep the posts already read, but the
                # read is incomplete, so the count is a floor, not a total.
                return posts, {**failure, "partial": True}
            return [], failure
        page = result["data"] or {}
        posts.extend(page.get("posts") or [])
        token = page.get("next_token")
        days = [post.get("date") for post in posts if post.get("date")]
        # A second page only helps while this one still reaches inside the
        # year and the older-activity list is not yet full.
        older = [day for day in days if day < from_date]
        if not token or (days and min(days) < cutoff) or len(older) >= PERSON_OLDER_POSTS_MAX:
            break
    return posts, None


def _split_person_posts(
    posts: list[dict[str, Any]], *, author: str, from_date: str, to_date: str,
    owner_id: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(in-window raw items, older-activity entries newest first).

    Undated posts are dropped: older activity is shown by its real date, and
    the window cannot be checked without one. The upstream's own date limit is
    not trusted, so the year cutoff is applied here.
    """
    cutoff = (
        date.fromisoformat(from_date) - timedelta(days=PERSON_POSTS_LOOKBACK_DAYS)
    ).isoformat()
    in_window: list[dict[str, Any]] = []
    older: list[dict[str, Any]] = []
    seen: set[str] = set()
    for post in posts:
        day = str(post.get("date") or "")
        key = str(post.get("url") or post.get("id") or "")
        if not day or (key and key in seen):
            continue
        if key:
            seen.add(key)
        text = str(post.get("text") or "").strip()
        # A post another member wrote shows on the profile's activity because
        # the person shared it; it is not their own words.
        post_author = str(post.get("author_id") or "").lower()
        is_reshare = bool(post.get("is_reshare")) or bool(
            owner_id and post_author and post_author != owner_id.lower()
        )
        if from_date <= day <= to_date:
            in_window.append({
                "id": post.get("id"),
                "url": post.get("url"),
                "text": text,
                "date": day,
                "is_reshare": is_reshare,
                "author": author,
                "engagement": dict(post.get("engagement") or {}),
            })
        elif cutoff <= day < from_date:
            if len(text) > PERSON_OLDER_POST_CHARS:
                text = text[: PERSON_OLDER_POST_CHARS - 1].rstrip() + "\u2026"
            older.append({"date": day, "url": post.get("url"), "text": text, "is_reshare": is_reshare})
    older.sort(key=lambda entry: entry["date"], reverse=True)
    return in_window, older[:PERSON_OLDER_POSTS_MAX]


def _fetch_person_posts(
    *,
    mode: str,
    profile_url: str,
    stored_posts: list[dict[str, Any]],
    author: str,
    config: dict[str, Any],
    from_date: str,
    to_date: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The posts lane's stream result: in-window raw items, plus an artifact
    carrying the older posts and, on failure or an empty window, the outcome.

    Never raises: a failure is an outcome, and the generic transient retry
    must not re-run this lane through the keyword-search path.
    """
    fallback_note = ""
    try:
        if mode == "stored":
            posts, failure = list(stored_posts), None
        else:
            posts, failure = _read_person_posts(profile_url, config, from_date, mode)
            if mode == "treg" and stored_posts and (failure is not None or not posts):
                # The ScrapeCreators profile read already holds posts: use
                # them when treg failed or found none, and say which.
                reason = failure["detail"] if failure is not None else "treg found no posts"
                fallback_note = f"{reason}; used the posts from the profile read"
                posts, failure = list(stored_posts), None
        in_window, older = _split_person_posts(
            posts, author=author, from_date=from_date, to_date=to_date,
            owner_id=profile_url.rstrip("/").rsplit("/", 1)[-1],
        )
    except Exception as exc:  # noqa: BLE001 - a lane failure is an outcome
        return [], {
            "_person_older_posts": [],
            "_source_outcome": {"state": "error", "detail": f"LinkedIn posts lane failed: {type(exc).__name__}"},
        }
    artifact: dict[str, Any] = {"_person_older_posts": older, "_person_posts_read": failure is None}
    if failure is not None and failure.get("partial"):
        # The posts that arrived still count; only the total is unknown.
        log.source_log("LinkedIn profile", f"posts read incomplete: {failure['detail']}", tty_only=False)
    elif failure is not None:
        artifact["_source_outcome"] = failure
    elif not in_window:
        # Like a pinned GitHub user with no activity: recorded, never
        # backfilled with a keyword search for the name.
        detail = "No LinkedIn posts by the person in the window"
        artifact["_source_outcome"] = {
            "state": schema.NO_RESULTS,
            "detail": f"{detail}; {fallback_note}" if fallback_note else detail,
        }
    elif fallback_note:
        artifact["_source_outcome_detail"] = fallback_note
    log.source_log(
        "LinkedIn profile",
        f"{len(in_window)} post(s) in the window, {len(older)} older",
        tty_only=False,
    )
    return in_window, artifact


#: Most Amazon product clusters a person run ranks. Products are context for a
#: person brief, not the lead: the rest stay in the per-source evidence.
PERSON_AMAZON_CLUSTER_CAP = 2


def _cap_person_amazon_clusters(clusters: list[schema.Cluster]) -> list[schema.Cluster]:
    """In a person run, rank every other cluster first, then at most
    PERSON_AMAZON_CLUSTER_CAP Amazon-only clusters. Amazon items bypass the
    relevance check, so uncapped they outscore the person's own posts and
    their company's news. Non-person runs keep the full Amazon lane."""
    amazon = [c for c in clusters if schema.is_amazon_only_cluster(c)]
    if not amazon:
        return clusters
    others = [c for c in clusters if not schema.is_amazon_only_cluster(c)]
    return others + amazon[:PERSON_AMAZON_CLUSTER_CAP]


def _merged_person_anchors(plan_anchors: list[str], person_anchors: list[str]) -> list[str]:
    """The plan's anchors followed by the person's, each once, ignoring case."""
    merged: list[str] = []
    seen: set[str] = set()
    for anchor in [*plan_anchors, *person_anchors]:
        text = " ".join(str(anchor or "").split())
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            merged.append(text)
    return merged


def _first_party_in_window(
    items_by_source: dict[str, list[schema.SourceItem]],
    *,
    x_handle: str | None,
    github_person: bool,
    from_date: str,
    to_date: str,
) -> int:
    """Dated in-window items from the person's own accounts: their LinkedIn
    posts, posts by the resolved X handle, and GitHub person-mode activity."""

    def in_window(item: schema.SourceItem) -> bool:
        return bool(item.published_at) and from_date <= item.published_at[:10] <= to_date

    handle = (x_handle or "").lstrip("@").lower()
    count = sum(in_window(item) for item in items_by_source.get(PERSON_POSTS_SOURCE, []))
    if handle:
        count += sum(
            in_window(item) for item in items_by_source.get("x", [])
            if (item.author or "").lstrip("@").lower() == handle
        )
    if github_person:
        count += sum(in_window(item) for item in items_by_source.get("github", []))
    return count


def _settle_feed_posts(
    person_ctx: person.PersonContext,
    linkedin_items: list[schema.SourceItem],
    *,
    from_date: str,
    to_date: str,
) -> int:
    """Settle the person's authored feed posts once both post lanes are done.

    Each URL is kept once, and a feed post that is also one of the LinkedIn
    posts (in the window or older) is dropped. Every kept post is marked
    ``in_window`` against the requested window. Returns how many are in it.
    """
    taken = {item.url for item in linkedin_items if item.url}
    taken |= {str(post.get("url") or "") for post in person_ctx.older_posts if post.get("url")}
    settled: list[dict] = []
    for post in person_ctx.feed_posts:
        url = str(post.get("url") or "")
        day = str(post.get("date") or "")[:10]
        if not url or not day or url in taken:
            continue
        taken.add(url)
        settled.append({**post, "in_window": from_date <= day <= to_date})
    person_ctx.feed_posts = settled
    return sum(post["in_window"] for post in settled)


def _rejected_job_keys(
    candidates: list[schema.Candidate],
    ranked: list[schema.Candidate],
    board: Any,
    topic: str,
) -> list[str]:
    """The postings ranking dropped, which the hiring sections then leave out.

    Ranking judges a posting against the topic's name. On the company's own
    board that is a fair test of a stray posting when the topic is the
    company, whose postings name it. When the topic is the person who leads
    the company, no posting names the topic, so ranking drops every one it
    looks at: that says nothing about the roles, and none is recorded.
    """
    if (
        isinstance(board, dict)
        and board.get("owned")
        and not jobs._same_company(str(board.get("company") or ""), topic)
    ):
        return []
    retained_ids = {candidate.candidate_id for candidate in ranked}
    return sorted({
        fusion.candidate_key(item)
        for candidate in candidates
        if candidate.candidate_id not in retained_ids
        for item in candidate.source_items
        if item.source == "jobs"
    })


def _engine_ranked_job_urls(
    ranked: list[schema.Candidate],
    hiring_summary: dict[str, Any] | None,
) -> list[str]:
    """Posting URLs of the roles the run itself put highest, best first.

    Two lists, taken in turn: the job postings in ranking order, and the
    roles the Hiring Signals block names (its strategic single roles, then
    the evidence under each theme, as many of each as the block prints) when
    the run has that block. Postings the ranking rejected are left out.
    """
    summary = hiring_summary if isinstance(hiring_summary, dict) else {}
    rejected = set(summary.get("rejected_job_keys") or [])
    ranked_urls = [
        item.url
        for candidate in ranked
        for item in candidate.source_items
        if item.source == "jobs" and item.url and fusion.candidate_key(item) not in rejected
    ]
    named: list[str] = []
    if summary.get("include") or summary.get("mode") == "explicit":
        named.extend(
            str(role.get("url") or "") for role in (summary.get("strategic_candidates") or [])[:8]
        )
        for signal in (summary.get("signals") or [])[:4]:
            named.extend(str(role.get("url") or "") for role in (signal.get("evidence") or [])[:3])
    urls: list[str] = []
    for index in range(max(len(ranked_urls), len(named))):
        for source_urls in (ranked_urls, named):
            if index < len(source_urls) and source_urls[index] and source_urls[index] not in urls:
                urls.append(source_urls[index])
    return urls


def _add_ranked_roles_to_jobs_digest(
    bundle: schema.RetrievalBundle,
    ranked: list[schema.Candidate],
    hiring_summary: dict[str, Any] | None,
) -> None:
    """Give the Jobs Digest the roles this run ranked highest.

    The digest is chosen by rarity when the board is read, before anything is
    ranked, and the report's hiring section is written from the digest alone.
    Up to ``jobs_digest.ENGINE_ROLE_SLOTS`` of its places go to the ranked
    roles it left out. The board's rows are dropped afterwards.
    """
    rows, bundle.jobs_board_rows = bundle.jobs_board_rows, []
    board = bundle.artifacts.get("jobs")
    digest = board.get("digest") if isinstance(board, dict) else None
    if not rows or not isinstance(digest, dict) or not digest.get("roles"):
        return
    # Roles the board keeps out of the digest (Apple's retail store roles)
    # stay out however well they rank.
    rows = [row for row in rows if not row.get("digest_excluded")]
    # Ranking sees normalized items; the digest holds the board's own URLs.
    board_urls = {fusion._normalize_url(str(row.get("url") or "")): str(row["url"])
                  for row in rows if row.get("url")}
    urls = [
        board_urls[key]
        for key in (fusion._normalize_url(url) for url in _engine_ranked_job_urls(ranked, hiring_summary))
        if key in board_urls
    ]
    board["digest"] = jobs_digest.add_engine_roles(digest, rows, list(dict.fromkeys(urls)))


def _apply_hiring_signal_gate(
    bundle: schema.RetrievalBundle,
    *,
    explicit: bool,
    topic: str,
) -> dict[str, Any] | None:
    # On a standard run, a board whose titles cluster into no clear theme
    # leaves the evidence pool, so scattered postings are not ranked and
    # clustered beside what people said. The board's counts and digest live in
    # ``bundle.artifacts["jobs"]`` and are not touched here.
    jobs_items = bundle.items_by_source.get("jobs") or []
    if not jobs_items:
        if explicit:
            return hiring_signals.analyze([], explicit=True, topic=topic)
        return None

    summary = hiring_signals.analyze(jobs_items, explicit=explicit, topic=topic)
    if not explicit and not summary.get("include"):
        bundle.items_by_source.pop("jobs", None)
        for key in list(bundle.items_by_source_and_query):
            if key[1] == "jobs":
                del bundle.items_by_source_and_query[key]
    return summary


def _mean_source_weight(weights: Mapping[str, float]) -> float:
    """Return the mean positive weight in ``weights``, or 1.0 when empty.

    Post-plan source injectors add sources onto an already-normalized map whose
    values sum to 1.0; inserting at the mean prevents a raw 1.0 entry from
    halving every planned source on renormalization.
    """
    positive = [w for w in weights.values() if w > 0]
    return (sum(positive) / len(positive)) if positive else 1.0


def _ensure_opt_in_source_in_plan(
    plan: schema.QueryPlan, available: list[str], source: str,
) -> None:
    """Give an activated off-by-default source (dev.to, V2EX) the primary subquery.

    These sources are off by default, so a plan built from the default source
    list never names them. Once a flag or INCLUDE_SOURCES turns one on,
    activation must not be a no-op.
    """
    if source not in available or not plan.subqueries:
        return
    # A plan that already routes the source keeps its route: MAX_SOURCE_FETCHES
    # allows one fetch, and a second route would spend it first.
    if not any(source in subquery.sources for subquery in plan.subqueries):
        plan.subqueries[0].sources.append(source)
    if source not in plan.source_weights:
        plan.source_weights[source] = _mean_source_weight(plan.source_weights)
        plan.source_weights = planner._normalize_weights(plan.source_weights)


# Paid lanes the host requests per run outside the plan (runbook Step 0.5e /
# 0.5f): source -> (config key of its targeting flag, log label). They join a
# host plan only when this run asked: the source is in --search, or its
# targeting flag is set. INCLUDE_SOURCES alone makes the lane available but
# leaves the per-topic decision with the host.
HOST_PLAN_PAID_LANES = {
    "amazon": ("_amazon_query", "Amazon"),
    "meta_ads": ("_meta_ads_page", "Meta Ads"),
}


def _paid_lanes_asked_for(
    requested_sources: list[str] | None,
    config: dict[str, Any] | None,
) -> list[str]:
    requested = requested_sources or []
    return [
        source for source, (flag_key, _label) in HOST_PLAN_PAID_LANES.items()
        if source in requested or str((config or {}).get(flag_key) or "").strip()
    ]


def _linkedin_on_only_by_treg(
    config: dict[str, Any], requested_sources: list[str] | None,
) -> bool:
    """LinkedIn is available only because of an accepted treg disclosure:
    neither INCLUDE_SOURCES nor --search asked for it."""
    if "linkedin" in env.include_sources(config) or "linkedin" in (requested_sources or ()):
        return False
    return treg.is_accepted(config)


def _backfill_lane_can_run(
    source: str,
    config: dict[str, Any] | None,
    requested_sources: list[str] | None,
    trustpilot_domain: str | None,
) -> bool:
    """Whether a backfill candidate could return data in this session.

    Backfill exists for lanes the host forgot, so it must not add one the
    host was told to skip because it cannot run now. Trustpilot needs a
    browser session or a cached company record (``trustpilot_can_run`` in
    --diagnose); without one the lane is a guaranteed SESSION_NEEDED skip.
    An explicit ask (--search trustpilot, --trustpilot-domain) still adds it,
    so the user sees why it did not run. Local reads only."""
    if source != "trustpilot":
        return True
    if trustpilot_domain or "trustpilot" in (requested_sources or []):
        return True
    return bool(trustpilot.can_run_now(config).get("can_run"))


def _ensure_unplanned_lanes_in_host_plan(
    plan: schema.QueryPlan,
    available: list[str],
    *,
    asked: list[str] | tuple[str, ...] = (),
    installed: bool = True,
    config: dict[str, Any] | None = None,
    requested_sources: list[str] | None = None,
    trustpilot_domain: str | None = None,
) -> None:
    if not plan.subqueries:
        return
    planned = {source for subquery in plan.subqueries for source in subquery.sources}
    candidates = (*(planner.HOST_PLAN_BACKFILL_SOURCES if installed else ()), *asked)
    missing = []
    for source in candidates:
        if source not in available or source in planned or source in missing:
            continue
        if source == "linkedin" and source not in asked and _linkedin_on_only_by_treg(
            config or {}, requested_sources,
        ):
            # The host judges LinkedIn's relevance; an accepted treg key
            # alone never backfills it into a plan that left it out.
            continue
        if source in asked or _backfill_lane_can_run(
            source, config, requested_sources, trustpilot_domain,
        ):
            missing.append(source)
        else:
            log.source_log(
                "Planner",
                f"Not adding {source} to the --plan: it cannot run this session "
                "(no browser session or cached record; see trustpilot_can_run "
                "in --diagnose).",
                tty_only=False,
            )
    for source, (_flag_key, label) in HOST_PLAN_PAID_LANES.items():
        if source in available and source not in planned and source not in missing:
            log.source_log(
                label,
                "available but not requested for this run; not run "
                f"(add {source} to --search to run it).",
                tty_only=False,
            )
    if not missing:
        return
    plan.subqueries[0].sources.extend(missing)
    default_weight = _mean_source_weight(plan.source_weights)
    for source in missing:
        plan.source_weights.setdefault(source, default_weight)
    plan.source_weights = planner._normalize_weights(plan.source_weights)
    log.source_log(
        "Planner",
        "Added installed/opted-in/requested sources absent from every --plan subquery to "
        f"{plan.subqueries[0].label}: {', '.join(missing)} "
        "(use EXCLUDE_SOURCES or, for optional lanes, plan omit_sources to skip them).",
        tty_only=False,
    )


def _ensure_company_jobs_in_host_plan(
    plan: schema.QueryPlan,
    available: list[str],
    company_signal: str,
) -> None:
    """Give the jobs lane the primary subquery of a host plan about a company.

    ``company_signal`` says what makes the run about a company (the official
    site, a host ticker or company, the company the topic resolved to); with
    none the plan is left as it is, so a musician or a concept gets no jobs
    lane. ``available`` already leaves jobs out under EXCLUDE_SOURCES or a
    ``--search`` list without it.
    """
    if not company_signal or "jobs" not in available or not plan.subqueries:
        return
    if "drill-mode" in plan.notes:
        return
    if any("jobs" in subquery.sources for subquery in plan.subqueries):
        return
    plan.subqueries[0].sources.append("jobs")
    plan.source_weights.setdefault("jobs", _mean_source_weight(plan.source_weights))
    plan.source_weights = planner._normalize_weights(plan.source_weights)
    log.source_log(
        "Planner",
        f"Added jobs to {plan.subqueries[0].label}: the run is about a company "
        f"({company_signal}) and no --plan subquery names it "
        "(set EXCLUDE_SOURCES=jobs to skip it).",
        tty_only=False,
    )


# Lanes the engine attaches on its own. A --search list never drops them in
# the sense a host needs to hear about.
ENGINE_ATTACHED_SOURCES = frozenset(
    {"grounding", "corpus", "perplexity", "amazon", "meta_ads"}
)


def _warn_search_dropped_plan_sources(
    external_plan: dict,
    search_list: list[str],
    available_before_search: list[str],
    excluded_sources: set[str],
    *,
    jobs_attached: bool,
    jobs_past_window: bool,
    company_signal: str,
) -> None:
    """Name, once, each --plan source that only the --search list removed.

    A source counts when the plan names it, the run could serve it, and
    EXCLUDE_SOURCES does not list it. Engine-attached lanes never count, nor
    does jobs on a past window, where the lane is skipped whatever --search
    says. ``jobs_attached`` means the jobs lane survived the --search list
    because the run is about a company; the line then says so.
    """
    can_serve = set(available_before_search) - excluded_sources
    named: list[str] = []
    for subquery in external_plan.get("subqueries") or []:
        if not isinstance(subquery, dict):
            continue
        for source in subquery.get("sources") or []:
            if isinstance(source, str) and source not in named:
                named.append(source)
    dropped = [
        source for source in named
        if source in can_serve
        and source not in search_list
        and source not in ENGINE_ATTACHED_SOURCES
        and not (source == "jobs" and (jobs_attached or jobs_past_window))
    ]
    parts: list[str] = []
    if dropped:
        them = "it" if len(dropped) == 1 else "them"
        parts.append(
            f"--search dropped {', '.join(dropped)}: the --plan names {them} "
            f"and the run could search {them}, but --search does not list {them}."
        )
    if jobs_attached and not jobs_past_window and "jobs" in named:
        parts.append(
            "The --plan names jobs and --search would have dropped it; kept "
            f"because the run is about a company ({company_signal}) "
            "(set EXCLUDE_SOURCES=jobs to skip it)."
        )
    if parts:
        log.source_log("Planner", " ".join(parts), tty_only=False)


def _external_plan_names_source(external_plan: Any, source: str) -> bool:
    if not isinstance(external_plan, dict):
        return False
    subqueries = external_plan.get("subqueries")
    if not isinstance(subqueries, list):
        return False
    return any(
        isinstance(subquery, dict)
        and isinstance(subquery.get("sources"), list)
        and source in subquery["sources"]
        for subquery in subqueries
    )


def _ensure_jobs_in_plan(
    plan: schema.QueryPlan,
    available: list[str],
    *,
    explicit: bool,
    topic: str,
) -> None:
    if "jobs" not in available:
        return
    if not (explicit or _company_topic_likely(topic)):
        return
    if "jobs" not in plan.source_weights:
        plan.source_weights["jobs"] = _mean_source_weight(plan.source_weights)
        plan.source_weights = planner._normalize_weights(plan.source_weights)
    for subquery in plan.subqueries:
        if "jobs" not in subquery.sources:
            subquery.sources.append("jobs")


def _ensure_perplexity_in_plan(
    plan: schema.QueryPlan,
    topic: str,
    available: list[str],
    *,
    force: bool,
) -> None:
    """Route a bounded paid Perplexity action through the whole topic.

    Deep Research forces its explicit lane. Normal modes are rerouted only when
    the sanitized plan already selected Perplexity.
    """
    if "perplexity" not in available:
        return
    planned = any(
        "perplexity" in subquery.sources for subquery in plan.subqueries
    )
    if not force and not planned:
        return
    retained: list[schema.SubQuery] = []
    for subquery in plan.subqueries:
        sources = [
            source for source in subquery.sources if source != "perplexity"
        ]
        if sources:
            retained.append(replace(subquery, sources=sources))
    perplexity_weight = (
        sum(sq.weight for sq in retained) / len(retained)
        if retained else 1.0
    )
    retained.append(
        schema.SubQuery(
            label="deep-research" if force else "perplexity-whole-topic",
            search_query=topic,
            ranking_query=f"What current source-grounded evidence matters for {topic}?",
            sources=["perplexity"],
            weight=perplexity_weight,
        ),
    )
    plan.subqueries = planner._normalize_subquery_weights(retained)
    plan.source_weights.setdefault(
        "perplexity", _mean_source_weight(plan.source_weights),
    )
    plan.source_weights = planner._normalize_weights(plan.source_weights)


_company_topic_likely = company_resolve.company_topic_likely


def _warnings(
    items_by_source: dict[str, list[schema.SourceItem]],
    candidates: list[schema.Candidate],
    errors_by_source: dict[str, str],
    degraded_by_source: dict[str, str] | None = None,
) -> list[str]:
    warnings: list[str] = []
    if not candidates:
        warnings.append("No candidates survived retrieval and ranking.")
    if len(candidates) < 5:
        warnings.append("Evidence is thin for this topic.")
    top_sources = {
        source
        for candidate in candidates[:5]
        for source in schema.candidate_sources(candidate)
    }
    if len(top_sources) <= 1 and len(candidates) >= 3:
        warnings.append("Top evidence is highly concentrated in one source.")
    if errors_by_source:
        warnings.append(f"Some sources failed: {', '.join(sorted(errors_by_source))}")
    if degraded_by_source:
        # Partial failures: the source returned some items but errored/timed out
        # on at least one subquery, so its coverage is likely incomplete. Kept
        # distinct from hard failures so the signal is not silently dropped.
        warnings.append(
            f"Some sources returned partial results (degraded): {', '.join(sorted(degraded_by_source))}"
        )
    if not items_by_source:
        warnings.append("No source returned usable items.")
    return warnings


_STATUS_PREFIX = r"\b(?:https?(?:/\d(?:\.\d)?)?(?:\s+error)?|status(?:[\s_]*code)?|code)\s*[:=#]?\s*"


def _mentions_status(msg: str, code_pattern: str, phrases: tuple[str, ...]) -> bool:
    """True when ``msg`` names an HTTP status matching ``code_pattern``.

    A bare number is not enough (``"batch 429 failed"`` is not a rate
    limit): the code must follow an HTTP/status/code marker, or co-occur
    with one of ``phrases`` (``"rate limited (429)"``). Digit-aware
    boundaries keep ``"14293"`` from reading as a 429.
    """
    if not msg:
        return False
    code = r"(?:" + code_pattern + r")(?!\d)"
    if re.search(_STATUS_PREFIX + code, msg, re.IGNORECASE):
        return True
    lowered = msg.lower()
    return any(p in lowered for p in phrases) and re.search(r"(?<!\d)" + code, msg) is not None


_RATE_LIMIT_PHRASES = ("rate limit", "rate-limit", "ratelimit", "too many requests")
_SERVER_ERROR_PHRASES = (
    "server error",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "gateway time-out",
)


def _is_rate_limit_error(exc: Exception) -> bool:
    """Detect 429 rate-limit errors by status code or message text."""
    if hasattr(exc, "status_code") and getattr(exc, "status_code", None) == 429:
        return True
    return _mentions_status(str(exc), "429", _RATE_LIMIT_PHRASES)


class SourceRunError(RuntimeError):
    """Source-specific failure that survived a module's fallback logic."""

    def __init__(
        self,
        message: str,
        state: schema.RunOutcomeState | None = None,
        lane_notes: Iterable[str] = (),
    ):
        super().__init__(message)
        self.outcome_state = state or http.classify_failure(message=message)
        # Display notes the lane observed. They never decide the state or the reason.
        self.lane_notes = tuple(dict.fromkeys(lane_notes))


def _classify_source_failure(exc: Exception) -> tuple[schema.RunOutcomeState, bool]:
    """Classify HTTP, subprocess, and module-specific failures consistently."""
    detail = str(exc)
    lowered = detail.lower()
    if any(marker in lowered for marker in ("not configured", "no api key", "not installed")):
        return schema.SKIPPED_UNCONFIGURED, False
    if any(
        marker in lowered
        for marker in (
            "cookie expired",
            "expired cookie",
            "login required",
            "not logged in",
            "grok session expired",
            "session expired or was revoked",
            "invalid_grant",
            "not signed in",
        )
    ):
        return schema.AUTH_FAILED, True
    state = getattr(exc, "outcome_state", None) or http.classify_failure(
        status_code=getattr(exc, "status_code", None),
        message=detail,
    )
    return state, True


def _reddit_on_topic_count(
    items: list[dict],
    from_date: str,
    to_date: str,
    ranking_query: str,
    freshness_mode: str | None,
) -> int:
    """How many free Reddit threads will survive this stream's relevance prune.

    The ScrapeCreators floor is measured on this, not on the raw count: a run
    whose site search is refused still returns dozens of listing threads from
    the targeted subreddits, nearly all pruned as off topic a moment later
    ("relevance prune dropped 99 of 106"), so the raw count never fell under
    the floor and the backfill never ran. Same normalize, annotate and prune
    as ``_normalize_score_dedupe``; on any error the raw count is used.
    """
    if not items:
        return 0
    try:
        mode = freshness_mode or "balanced_recent"
        normalized = normalize.normalize_source_items(
            "reddit", copy.deepcopy(items), from_date, to_date, freshness_mode=mode,
        )
        days = (date.fromisoformat(to_date) - date.fromisoformat(from_date)).days
        annotated = signals.annotate_stream(
            normalized, relevance.PreparedQuery(ranking_query), mode,
            reference_date=to_date, max_days=days,
        )
        return len(signals.prune_low_relevance(annotated, passing_only=True))
    except Exception:
        return len(items)


def _run_reddit_backfill(config: dict[str, Any], call) -> Any:
    """Run the ScrapeCreators backfill, giving up shortly before the stream
    wait ends so a slow backfill cannot turn the free threads into a timeout.
    Raises ``TimeoutError`` when it does not finish in time."""
    research_deadline = config.get("_research_deadline")
    cancel = config.get("_enrich_cancel")
    if research_deadline is None and cancel is None:
        return call()
    if _research_stopped(config):
        raise TimeoutError("ScrapeCreators backfill timed out: research cancelled or timed out")
    if research_deadline is not None:
        remaining = research_deadline - REDDIT_SC_BACKFILL_RETURN_MARGIN_SECONDS - time.monotonic()
        if remaining < REDDIT_SC_BACKFILL_MIN_SECONDS:
            raise TimeoutError(
                "ScrapeCreators backfill timed out: no time left in the run's budget"
            )
        wait_deadline = time.monotonic() + remaining
        timeout_detail = f"ScrapeCreators backfill timed out: did not finish in {remaining:.0f}s"
    else:
        wait_deadline = time.monotonic() + STREAM_FUTURE_TIMEOUT_SECONDS
        timeout_detail = "ScrapeCreators backfill timed out: research cancelled or timed out"
    backfill_cancel = threading.Event()

    def _bounded_call():
        with reddit.sc_spend_until(deadline=wait_deadline, cancel=cancel), \
                reddit.sc_spend_until(deadline=wait_deadline, cancel=backfill_cancel):
            return call()

    with _abandoning_executor(max_workers=1) as executor:
        future = http.submit_with_context(executor, _bounded_call)
        wait_config = {**config, "_research_deadline": wait_deadline}
        done, _pending = _wait_for_research([future], wait_config)
        if future in done or (future.done() and not future.cancelled()):
            return future.result(timeout=0)
        future.cancel()
        if future.done() and not future.cancelled():
            return future.result(timeout=0)
        backfill_cancel.set()
        raise TimeoutError(timeout_detail)


def _reddit_served_artifact(
    items: list[dict], paths: dict[str, str], *, extra: tuple[str, ...] = (),
    count: int | None = None,
) -> dict[str, Any]:
    """The served-path detail for a Reddit lane that delivered items.

    The source stays ``ok`` whichever path served (#959, #1083): a refused
    site search with threads from the web floor reads
    ``web+arctic served 14; search blocked``, never partial. No detail
    state is set, so a failed path never lands in ``rate_limited_sources``.
    """
    if not items and not count:
        return {}
    return {
        "_source_outcome_detail": reddit_health.served_detail(
            items, paths, extra=extra, count=count,
        ),
    }


def _with_reddit_lane_notes(artifact: dict[str, Any], notes: list[str]) -> dict[str, Any]:
    """``artifact`` with the Reddit lane's notes appended to its detail."""
    if not notes:
        return artifact
    artifact = dict(artifact)
    prior = artifact.get("_source_outcome_detail")
    artifact["_source_outcome_detail"] = "; ".join([prior, *notes] if prior else notes)
    return artifact


def _record_reddit_exception_notes(
    bundle: schema.RetrievalBundle, source: str, exc: BaseException,
) -> None:
    """Keep the lane notes a failed Reddit stream carried, so the final report can show them."""
    if source != "reddit":
        return
    known = reddit_keyless.searxng_note_texts()
    for note in getattr(exc, "lane_notes", ()):
        if note in known:
            bundle.record_detail(source, note)


def _attach_reddit_lane_notes(
    bundle: schema.RetrievalBundle,
    source_status: dict[str, schema.SourceOutcome],
) -> None:
    """Show the run's observed SearXNG notes on Reddit's final failure detail.

    The bundle keeps a hard failure's own detail and drops the staged notes, and between
    streams it keeps whichever failure outranks the others. So the notes stay as separate
    data in ``detail_by_source`` until the winning outcome is chosen and classified. Only
    then are the missing ones added after the winner's own reason. The state, the reason
    and ``errors_by_source`` are never touched. A delivered or empty outcome already shows
    its notes and is left alone.
    """
    outcome = source_status.get("reddit")
    if outcome is None or not outcome.detail or outcome.state in (health.OK, schema.NO_RESULTS):
        return
    known = reddit_keyless.searxng_note_texts()
    seen = (bundle.detail_by_source.get("reddit") or "").split("; ")
    missing = [note for note in dict.fromkeys(seen) if note in known and note not in outcome.detail]
    if missing:
        outcome.detail = "; ".join([outcome.detail, *missing])


def _reddit_sc_incomplete_notes(result: Any) -> list[str]:
    """Extract deadline-incompleteness notes from a ScrapeCreators Reddit result."""
    if not isinstance(result, dict):
        return []
    notes: list[str] = []
    if result.get("incomplete"):
        notes.append(str(result.get("incomplete_note") or "Reddit search incomplete (deadline reached)"))
    if result.get("comments_incomplete"):
        notes.append(str(result.get("comments_note") or "Reddit comments incomplete (deadline reached)"))
    return notes


def _outcome_artifact(
    state: schema.RunOutcomeState,
    detail: str,
    *,
    attempted: bool = True,
) -> dict[str, Any]:
    return {
        "_source_outcome": {
            "state": state,
            "detail": detail,
            "attempted": attempted,
        }
    }


def _captured_failures_are_only_timeouts() -> bool:
    """True when nothing is captured, or every captured failure is a timeout.

    A timeout's own note is then the more specific account of the same failure. A failure of
    another kind, such as a 429, keeps its priority and its kind through the stream resolver.
    """
    return all(failure.outcome_state == health.TIMEOUT for failure in http.captured_failures())


def _reddit_timeout_artifact() -> dict[str, Any]:
    # Give the stream resolver first choice of any recorded transport failure.
    if http.has_captured_failures():
        return {}
    return _outcome_artifact(
        health.TIMEOUT, "Reddit ran out of search time before it found threads",
    )


def _pinned_person_profile(config: dict[str, Any] | None) -> str | None:
    """The LinkedIn profile a person run confirmed, "" for a person run
    without one, or None when this is not a person run."""
    person_ctx = (config or {}).get("_person")
    if person_ctx is None:
        return None
    if person_ctx.identity_usable:
        return person_ctx.linkedin_url or ""
    return ""


def _result_outcome_artifact(source: str, result: Any) -> dict[str, Any]:
    """Convert a legacy ``{"error": ...}`` source result into typed status."""
    if not isinstance(result, dict) or not result.get("error"):
        return {}
    detail = str(result["error"])
    if source == "reddit":
        state = reddit.classify_run_failure(detail)
        attempted = True
    elif source == "youtube":
        state = youtube_yt.classify_run_failure(detail)
        attempted = state != schema.SKIPPED_UNCONFIGURED
    elif source == "x":
        state = bird_x.classify_run_failure(detail)
        attempted = True
    elif source == "truthsocial" and detail == "Truth Social token expired":
        state = schema.AUTH_FAILED
        attempted = True
    elif source == "bluesky" and "network-level block" in detail.lower():
        state = schema.UNREACHABLE
        attempted = True
    else:
        state, attempted = _classify_source_failure(SourceRunError(detail))
    return _outcome_artifact(state, detail, attempted=attempted)


def _legacy_artifact_outcome(
    source: str,
    artifact: Any,
) -> dict[str, Any] | None:
    """Map known pre-outcome artifact contracts to a typed outcome note."""
    if not isinstance(artifact, dict):
        return None
    explicit = artifact.get("_source_outcome")
    if isinstance(explicit, dict):
        return explicit
    if source == "perplexity":
        candidates: list[tuple[str | None, dict[str, Any]]] = [(None, artifact)]
        if artifact.get("mode") == "both":
            for leg in ("search", "agent"):
                value = artifact.get(leg)
                if isinstance(value, dict):
                    candidates.append((leg, value))
        outcomes: list[dict[str, Any]] = []
        for leg, candidate in candidates:
            if not candidate.get("error"):
                continue
            error = str(candidate["error"])
            detail = str(
                candidate.get("backgroundErrorMessage")
                or candidate.get("backgroundPollError")
                or candidate.get("agentErrorMessage")
                or candidate.get("asyncErrorMessage")
                or candidate.get("message")
                or error
            )
            if leg:
                detail = f"{leg} leg: {detail}"
            status_code = candidate.get("statusCode")
            if status_code is None:
                status_code = candidate.get("backgroundPollStatusCode")
            state = (
                health.TIMEOUT
                if error.lower() == "timeout"
                else http.classify_failure(
                    status_code=status_code,
                    message=f"{error}: {detail}",
                )
            )
            outcomes.append(_outcome_artifact(state, detail)["_source_outcome"])
        if outcomes:
            return min(
                outcomes,
                key=lambda outcome: _FAILURE_SPECIFICITY.get(outcome["state"], 9),
            )
    if (
        source == "grounding"
        and artifact.get("reason") == "keyless-search-unavailable"
    ):
        return _outcome_artifact(
            schema.UNREACHABLE,
            "Keyless web search unavailable",
        )["_source_outcome"]
    return None


def _summarize_lane_failures(failures: list[http.HTTPError], source: str = "") -> str:
    """One line naming what a source lost to swallowed sub-request failures.

    ``"3 sub-requests rate-limited (HTTP 429); 1 sub-request blocked (HTTP 403)"``.
    Used as ``SourceOutcome.detail`` on a source that still delivered items,
    so the loss is visible to ``doctor --postmortem`` without branding the
    source partial (issue #985 wording; PR #959 semantics).
    """
    counts: dict[tuple[str, int | None], int] = {}
    for failure in failures:
        state = getattr(failure, "outcome_state", None) or health.ERROR
        code = getattr(failure, "status_code", None)
        counts[(state, code)] = counts.get((state, code), 0) + 1
    labels = {
        health.RATE_LIMITED: "rate-limited",
        health.AUTH_FAILED: "blocked",
        health.PAYMENT_REQUIRED: health.credits_exhausted_label(source),
        health.TIMEOUT: "timed out",
        health.UNREACHABLE: "unreachable",
        health.SCHEMA_DRIFT: "returned an unexpected shape",
    }
    parts = []
    for (state, code), n in sorted(counts.items(), key=lambda kv: -kv[1]):
        noun = "sub-request" if n == 1 else "sub-requests"
        label = labels.get(state, "failed")
        suffix = f" (HTTP {code})" if code else ""
        parts.append(f"{n} {noun} {label}{suffix}")
    return "; ".join(parts)


def _resolve_stream_outcome(
    source: str,
    artifact: Any,
    failures: list[http.HTTPError],
) -> dict[str, Any] | None:
    """Choose the most specific artifact or captured HTTP outcome."""
    artifact_outcome = _legacy_artifact_outcome(source, artifact)
    if not failures:
        return artifact_outcome
    # Pick the most specific failure rather than the last-appended one:
    # parallel workers append in nondeterministic order, and an auth failure
    # must not be masked by a later 429 (wrong doctor prescription).
    failure = min(
        failures,
        key=lambda f: _FAILURE_SPECIFICITY.get(f.outcome_state, 9),
    )
    captured_outcome = _outcome_artifact(
        failure.outcome_state,
        str(failure),
    )["_source_outcome"]
    if artifact_outcome is None:
        return captured_outcome
    if (
        artifact_outcome.get("state") == health.ERROR
        and failure.outcome_state != health.ERROR
    ):
        return captured_outcome
    return artifact_outcome


def _finalize_source_status(
    outcomes: dict[str, schema.SourceOutcome],
    items_by_source: dict[str, list[schema.SourceItem]],
) -> dict[str, schema.SourceOutcome]:
    """Sync outcome counts to the final post-filter evidence set."""
    finalized: dict[str, schema.SourceOutcome] = {}
    for source, outcome in outcomes.items():
        count = len(items_by_source.get(source, []))
        state = outcome.state
        detail = outcome.detail
        fix_hint = outcome.fix_hint
        if state == schema.NO_RESULTS and count:
            state = health.OK
            detail = None
            fix_hint = None
        elif state == health.OK and not count:
            state = outcome.lane_failure_state or schema.NO_RESULTS
        elif state == schema.PARTIAL and not count:
            if source == "digg" and digg.is_upgrade_note(detail):
                # An older Digg CLI that matched nothing is an empty answer
                # with an upgrade note, not a failed search.
                state = schema.NO_RESULTS
            else:
                state = http.classify_failure(message=detail or "")
        finalized[source] = schema.SourceOutcome(
            source=source,
            state=state,
            items_returned=count,
            attempted=outcome.attempted,
            detail=detail,
            at=outcome.at,
            fix_hint=fix_hint,
            lane_failure_state=outcome.lane_failure_state,
        )
    return finalized


def _is_transient_error(exc: Exception) -> bool:
    """Detect 5xx server errors that are worth retrying."""
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and 500 <= status < 600:
        return True
    return _mentions_status(str(exc), r"5\d\d", _SERVER_ERROR_PHRASES)


def _retryable_youtube_outcome(outcome: dict[str, Any]) -> bool:
    state = outcome.get("state")
    if state in (health.TIMEOUT, health.UNREACHABLE):
        return True
    return state == health.ERROR and _is_transient_error(
        SourceRunError(str(outcome.get("detail") or ""))
    )


def _retryable_youtube_error(message: str, state: str | None = None) -> bool:
    return _retryable_youtube_outcome({
        "state": state or youtube_yt.classify_run_failure(message),
        "detail": message,
    })


def _topic_handle_mentions(topic: str) -> set[str]:
    """@mentions in the topic, which are real X handles.

    These are used to determine whether the subject was identified: an
    @mention like "@steipete" is a real handle that can exempt its owner from
    the relevance floor. Regular words like "Peter" are not real handles.
    """
    return {
        mention.lower()
        for mention in re.findall(r"@([A-Za-z0-9_]{1,15})", topic or "")
    }


def _topic_first_party_candidates(topic: str) -> set[str]:
    """Handle-shaped tokens in the topic itself, usable before any retrieval.

    Phase 1 runs before automatic handle resolution, and a quick-depth run
    skips that resolution entirely, so neither has access to the extracted
    handle set. Without this a quick search for "Peter Steinberger steipete"
    still drops every post steipete wrote, which is the exact failure this
    branch exists to fix.

    Deliberately permissive about what looks like a handle and strict about
    what it does: a candidate only ever matters if a retrieved post's *author*
    matches it, so an ordinary word like "lunch" costs nothing -- no author is
    named "lunch". The realistic false positive is an account named after a
    topic word, which the frequency-ranked path could surface anyway.
    """
    tokens = set()
    for mention in re.findall(r"@([A-Za-z0-9_]{1,15})", topic or ""):
        tokens.add(mention.lower())
    for word in re.findall(r"[A-Za-z0-9_]{3,15}", topic or ""):
        lowered = word.lower()
        # Skip query scaffolding ("review", "news", "latest"): it describes the
        # search, not the subject, and rerank._handle_is_topic skips it too.
        if lowered not in relevance.STOPWORDS and lowered not in relevance.LOW_SIGNAL_QUERY_TOKENS:
            tokens.add(lowered)
    return tokens


def _handle_contains_topic_word(handle: str, topic: str) -> bool:
    """True when ``handle`` contains a whole topic word of three or more letters.

    Covers short subject names that sit inside a longer handle ("vuejs" for
    "Vue"), which rerank._handle_is_topic misses because it only counts
    containment for words of four or more letters. The containment runs one
    way only, so a short fragment of a longer topic word ("go" in "Google")
    never matches, and query scaffolding words ("review", "news") are skipped.
    """
    for word in re.findall(r"[a-z0-9]+", (topic or "").lower()):
        if len(word) < 3:
            continue
        if word in relevance.STOPWORDS or word in relevance.LOW_SIGNAL_QUERY_TOKENS:
            continue
        if word in handle:
            return True
    return False


def _name_lane_subject(topic: str) -> str:
    """Resolve the entity name to search for by name, not the whole topic.

    Phrase-quoting a raw topic ("Peter Steinberger steipete") matches nothing
    on X: nobody writes the handle and the display name together. Prefer a
    title-cased proper noun the way the planner's keyword query does, and fall
    back to the first compound term, then to the topic.
    """
    import re as _re
    compounds = query.extract_compound_terms(topic) or []
    title_cased = [
        term for term in compounds
        if _re.match(r"^(?:[A-Z][a-z]+\s+){1,}[A-Z][a-z]+$", term)
    ]
    if title_cased:
        return title_cased[0]
    if compounds:
        return compounds[0]
    return topic.strip()


def _run_supplemental_searches(
    *,
    topic: str,
    bundle: schema.RetrievalBundle,
    plan: schema.QueryPlan,
    config: dict[str, Any],
    depth: str,
    date_range: tuple[str, str],
    runtime: schema.ProviderRuntime,
    mock: bool,
    rate_limited_sources: set[str],
    rate_limit_lock: threading.Lock,
    x_handle: str | None = None,
    x_related: list[str] | None = None,
    resolved_handles_out: list[str] | None = None,
) -> None:
    """Phase 2: extract entities from Phase 1 results, run targeted supplemental searches."""
    if _research_stopped(config):
        return
    # The sanitized plan already intersects requested, available, and excluded
    # sources. A handle or host envelope must not expand that source boundary.
    if not any("x" in subquery.sources for subquery in plan.subqueries):
        return
    from_date, to_date = date_range

    # Host-fetched X lane: the envelope's lane calls replace the backend
    # lanes and are served at every depth (the host already paid for them),
    # before the quick/mock return and before the chain is recomputed.
    # Extracted-handle promotion is skipped on envelope runs; a declared lane
    # without an envelope runs no lane at all (the topic stream already
    # recorded the not-passed outcome).
    if config.get("_x_lane_missing"):
        return
    envelope = config.get("_x_envelope")
    if envelope is not None:
        _serve_envelope_lanes(
            envelope, bundle=bundle, plan=plan, x_handle=x_handle, x_related=x_related,
            from_date=from_date, to_date=to_date,
        )
        return

    if depth == "quick" or mock:
        return

    # Convert SourceItems to dicts for entity_extract. All X items (whatever
    # backend fetched them — bird, xai, xurl, xquik) land under the single "x"
    # slug, so this reads the whole X corpus.
    x_dicts = [
        {"author_handle": item.author or "", "text": item.body or ""}
        for item in bundle.items_by_source.get("x", [])
        if entity_extract.matches_person_identity(
            item, plan.person_identity_anchors, x_handle,
            person_run=getattr(plan, "person_run", False),
        )
    ]
    reddit_dicts = [
        {
            "subreddit": item.container or "",
            "comment_insights": item.metadata.get("comment_insights", []),
            "top_comments": [
                {"excerpt": c.get("excerpt", c.get("text", ""))}
                for c in (item.metadata.get("top_comments") or [])
                if isinstance(c, dict)
            ],
        }
        for item in bundle.items_by_source.get("reddit", [])
    ]

    if not x_dicts and not reddit_dicts and not x_handle and not x_related:
        return

    entities = entity_extract.extract_entities(
        reddit_dicts, x_dicts,
        max_handles=3, max_subreddits=3,
    )

    handles = entities.get("x_handles", [])

    # Add explicit --x-handle if provided
    if x_handle:
        handle_clean = x_handle.lstrip("@").lower()
        if handle_clean not in [h.lower() for h in handles]:
            handles.insert(0, handle_clean)

    # Collect related handles (searched separately with lower weight)
    related_handles = []
    if x_related:
        primary_lower = x_handle.lstrip("@").lower() if x_handle else ""
        for rh in x_related:
            rh_clean = rh.lstrip("@").lower().strip()
            if rh_clean and rh_clean != primary_lower and rh_clean not in [h.lower() for h in handles]:
                related_handles.append(rh_clean)

    # Surface every handle this run resolved back to the caller. resolved_handles
    # is built later from --x-handle / --github-user / --x-related only, so
    # without this an auto-discovered subject handle never reaches it and every
    # downstream first-party protection (entity-miss exemption, FIRST_PARTY_FLOOR,
    # interaction floor) stays inert on any run that did not pass --x-handle.
    # Populated before the early return below so a run whose lanes cannot execute
    # still contributes its resolved handles.
    if resolved_handles_out is not None:
        # Only corroborated handles get first-party status. The extracted set is
        # frequency-ranked over retrieved post text, so a prolific commentator --
        # or an engagement-farming account that posts on every topic -- lands in
        # it without being the subject. First-party status is strong: it exempts
        # an author from the relevance floor entirely and raises their per-author
        # cap, so granting it on frequency alone would let a spam account buy
        # immunity from filtering. Require the handle to look like the topic's
        # subject, or to have been named explicitly by the user.
        explicit = {
            h.lstrip("@").strip().lower()
            for h in ([x_handle] + list(x_related or []))
            if h and h.strip()
        }
        seen = {h.lower() for h in resolved_handles_out}
        for h in [*handles, *related_handles]:
            clean = h.lstrip("@").strip().lower()
            if not clean or clean in seen:
                continue
            # "Looks like the topic's subject" is rerank's test: a handle that
            # contains a topic word or is spelled from word prefixes. A bare
            # substring match either way admitted fragments ("go" for "Google")
            # and missed real subjects ("steipete" for "Peter Steinberger").
            # Rerank's containment needs a 4+ letter word, so a short subject
            # name inside a longer handle ("vuejs" for "Vue") is added here.
            corroborated = (
                clean in explicit
                or rerank._handle_is_topic(clean, topic)
                or _handle_contains_topic_word(clean, topic)
            )
            if corroborated:
                resolved_handles_out.append(clean)
                seen.add(clean)

    if not handles and not related_handles:
        return

    # Pick the X handle-search backend: the first handle-capable backend in the
    # chain (grok, bird, xapi, or xquik). These supplemental from:/mentions lanes are
    # complementary to the topic search, so when the topic primary can't run
    # them (xai/xurl have no handle-lane implementation) but a capable backend
    # is available, use it rather than skipping Phase 2. bird scrapes X GraphQL
    # with the user's browser cookies; xquik runs the same lanes over its REST
    # API. All items land under the single "x" slug.
    x_slug = "x"

    def _record_handle_lane_failures(lane: str, failures: list[str]) -> bool:
        """Surface handle-lane failures the adapter would otherwise swallow.

        bird and xquik report a per-handle failure by returning no items, so an
        empty lane is indistinguishable from a subject who simply did not post.
        Left unrecorded, the run reports the X source as a clean zero and the
        report states as fact that nothing was posted.

        Returns True when the failure is auth-shaped, so the caller's existing
        AUTH_FAILED branch owns the message and the fix hint. Everything else
        (timeout, spawn failure, non-zero exit, bad JSON) is recorded here.
        ``record_failure`` keeps already-returned items as partial.
        """
        if not failures:
            return False
        detail = "; ".join(failures[:3])
        if len(failures) > 3:
            detail += f" (+{len(failures) - 3} more)"
        # Only xquik reports an auth-shaped handle-lane failure; bird's are all
        # transport (timeout / spawn / exit / JSON). Match the two phrases
        # xquik._execute_search actually emits rather than adding a fifth
        # copy of this repo's auth-marker vocabulary.
        lowered = detail.lower()
        if "auth failed" in lowered or "key unpaid" in lowered:
            return True
        bundle.record_failure(
            x_slug,
            health.TIMEOUT if any(marker in lowered for marker in ("timed out", "cancelled")) else health.UNREACHABLE,
            f"Phase 2 {lane}-lane: {detail}",
            attempted=True,
        )
        return False

    chain = env.x_backend_chain(config)
    # Trust an explicit runtime backend as the head of the chain.
    pinned = runtime.x_search_backend
    if pinned:
        chain = [pinned] + [b for b in chain if b != pinned]
    primary = next((b for b in chain if b in ("grok", "bird", "xapi", "xquik")), None)

    # Name lane (posts naming the subject in plain text, no @-mention) is
    # grok-only for now: it needs phrase-quoting and negation operators the
    # other handle-capable backends do not expose uniformly. It is NOT a
    # fallback for the mention lane -- most discussion of a person or company
    # never @-mentions them, so the two lanes reach disjoint sets.
    _name_lane = None
    cancel = config.get("_enrich_cancel")
    # Both supplemental budgets clamp to the run's recorded finalization cutoff:
    # the lanes run after the main collection, so their own budget alone could
    # outlive the window the raised X stream wait was capped to.
    supplemental_deadline = _x_lane_deadline(config, x_api.LANE_BUDGET_SECONDS)

    if primary == "grok":
        # One budget shared by all three lanes, started here rather than per
        # lane: the point is to bound the total, not each part.
        lane_deadline = _x_lane_deadline(config, grok_x.LANE_BUDGET_SECONDS)

        def _from_lane(hs: list, count: int, and_topic: bool = False) -> tuple[list, bool]:
            items, revoked = grok_x.search_handles(
                hs, topic, from_date, to_date, count_per=count,
                deadline=lane_deadline, and_topic=and_topic, cancel=cancel,
            )
            return items, revoked

        def _about_lane(hs: list, count: int) -> tuple[list, bool]:
            items, revoked = grok_x.search_mentions(
                hs, from_date, to_date, topic=topic, count_per=count,
                deadline=lane_deadline, cancel=cancel,
            )
            return items, revoked

        def _name_lane(hs: list, count: int) -> tuple[list, bool]:
            # Use the resolved entity name, not the raw topic. Phrase-quoting
            # the whole topic ("Peter Steinberger steipete") matches nothing on
            # X; the subject's name is what other people actually write.
            subject = _name_lane_subject(topic)
            if not subject.strip():
                return [], False
            items, revoked = grok_x.search_name(
                subject, from_date, to_date, exclude_handles=hs, count_per=count,
                deadline=lane_deadline, cancel=cancel,
            )
            return items, revoked
    elif primary == "bird":
        def _from_lane(hs: list, count: int, and_topic: bool = False) -> tuple[list, bool]:
            # bird_x.search_handles doesn't support and_topic yet
            failures: list[str] = []
            items = bird_x.search_handles(
                hs, topic, from_date, count_per=count, failure_out=failures,
                to_date=to_date, deadline=supplemental_deadline, cancel=cancel,
            )
            return items, _record_handle_lane_failures("FROM", failures)

        def _about_lane(hs: list, count: int) -> tuple[list, bool]:
            failures: list[str] = []
            items = bird_x.search_mentions(
                hs, from_date, count_per=count, failure_out=failures,
                to_date=to_date, deadline=supplemental_deadline, cancel=cancel,
            )
            return items, _record_handle_lane_failures("ABOUT", failures)
    elif primary == "xapi":
        # Direct X API v2 with the app-only bearer: from:/@ lanes run over
        # search/all with the recent-search fallback. One budget shared by
        # every lane below (same shape as the grok lanes): a slow key bounds
        # the whole supplemental phase, not each call.
        xapi_token = config.get("X_BEARER_TOKEN") or ""
        xapi_deadline = supplemental_deadline

        xapi_fatal_payment = False

        def _xapi_lane_receipt(lane_warnings: list[str]) -> None:
            # A deadline stop is incomplete coverage, reported in
            # report.warnings (the x_partial_coverage artifact), never a
            # healthy-looking silence and never a source failure.
            sink = bundle.artifacts.setdefault("x_partial_coverage", [])
            for note in lane_warnings:
                line = f"X handle lanes: {note}"
                if line not in sink:
                    sink.append(line)

        def _record_xapi_lane_errors(lane: str, lane_errors: list[str]) -> bool:
            nonlocal xapi_fatal_payment
            if not lane_errors:
                return False
            detail = "; ".join(lane_errors[:3])
            if len(lane_errors) > 3:
                detail += f" (+{len(lane_errors) - 3} more)"
            winning_state = min(
                (http.classify_failure(message=err) for err in lane_errors),
                key=lambda st: _FAILURE_SPECIFICITY.get(st, 9),
            )
            if winning_state == health.AUTH_FAILED:
                return True
            if winning_state == health.PAYMENT_REQUIRED:
                xapi_fatal_payment = True
            bundle.record_failure(
                x_slug,
                winning_state,
                f"Phase 2 {lane}-lane: {detail}",
                attempted=True,
            )
            return False

        def _from_lane(hs: list, count: int, and_topic: bool = False) -> tuple[list, bool]:
            if xapi_fatal_payment:
                return [], False
            # x_api.search_handles doesn't support and_topic; topic ranks only
            lane_warnings: list[str] = []
            lane_errors: list[str] = []
            items = x_api.search_handles(
                hs, topic, from_date, to_date, count_per=count, token=xapi_token,
                deadline=xapi_deadline, warnings=lane_warnings, errors=lane_errors, cancel=cancel,
            )
            _xapi_lane_receipt(lane_warnings)
            return items, _record_xapi_lane_errors("FROM", lane_errors)

        def _about_lane(hs: list, count: int) -> tuple[list, bool]:
            if xapi_fatal_payment:
                return [], False
            lane_warnings: list[str] = []
            lane_errors: list[str] = []
            items = x_api.search_mentions(
                hs, from_date, to_date, topic=topic, count_per=count, token=xapi_token,
                deadline=xapi_deadline, warnings=lane_warnings, errors=lane_errors, cancel=cancel,
            )
            _xapi_lane_receipt(lane_warnings)
            return items, _record_xapi_lane_errors("ABOUT", lane_errors)
    elif primary == "xquik":
        xquik_token = env.get_xquik_token(config)

        def _from_lane(hs: list, count: int, and_topic: bool = False) -> tuple[list, bool]:
            # xquik.search_handles doesn't support and_topic yet
            failures: list[str] = []
            items = xquik.search_handles(
                hs, topic, from_date, to_date, count_per=count, token=xquik_token,
                failure_out=failures, deadline=supplemental_deadline, cancel=cancel,
            )
            return items, _record_handle_lane_failures("FROM", failures)

        def _about_lane(hs: list, count: int) -> tuple[list, bool]:
            failures: list[str] = []
            items = xquik.search_mentions(
                hs, from_date, to_date, topic=topic, count_per=count,
                token=xquik_token, failure_out=failures, deadline=supplemental_deadline, cancel=cancel,
            )
            return items, _record_handle_lane_failures("ABOUT", failures)
    else:
        return  # primary X backend has no handle-lane support (xai/xurl) or none configured

    def _guard_lane(lane):
        def guarded(*args, **kwargs):
            if _research_stopped(config) or time.monotonic() >= supplemental_deadline:
                if primary == "xapi":
                    _xapi_lane_receipt([x_api.DEADLINE_DETAIL])
                else:
                    bundle.record_failure(x_slug, health.TIMEOUT, "X supplemental research cancelled or timed out", attempted=True)
                return [], False
            return lane(*args, **kwargs)
        return guarded

    _from_lane = _guard_lane(_from_lane)
    _about_lane = _guard_lane(_about_lane)
    if _name_lane is not None:
        _name_lane = _guard_lane(_name_lane)

    # Skip if the X source is rate-limited.
    if x_slug in rate_limited_sources:
        return

    # Collect existing URLs for deduplication
    existing_urls = {
        item.url
        for items in bundle.items_by_source.values()
        for item in items
        if item.url
    }

    ranking_query = plan.subqueries[0].ranking_query if plan.subqueries else topic
    primary_label = plan.subqueries[0].label if plan.subqueries else "primary"

    # Split FROM promotion: determine which handles get FROM lane and how.
    # - Primary explicit handle (--x-handle): always FROM, no AND topic, full weight
    # - x_related handles: searched separately with lower weight (0.3), kept in
    #   related_handles variable for the supplemental-related section below
    # - Extracted handles: FROM only if ≥2 on-topic hits AND ratio ≥0.5,
    #   and those pulls DO AND the topic (from:handle Rome)
    primary_explicit = [x_handle] if x_handle else []

    explicit_promotable, extracted_promotable = x_judge.promotable_handles(
        x_dicts,  # Phase 1 X items for judging
        topic,
        handles,  # entity_extract handles
        explicit_handles=primary_explicit,
        ranking_query=ranking_query,
    )

    # All promotable handles for ABOUT and NAME lanes (primary only, not related)
    all_promotable = list(set(explicit_promotable + extracted_promotable))

    # Search primary handles (full weight): FROM lane (their own tweets) +
    # ABOUT lane (tweets mentioning them). Both engagement-weighted and deduped
    # by URL at normalize time.
    any_revoked = False  # Track auth revocation across lanes
    if all_promotable:
        # Independent try/except per lane so a failure in one does not discard
        # the other's already-computed results.
        from_items: list = []
        about_items: list = []
        about_revoked = False
        name_revoked = False

        # FROM lane: explicit handles without AND topic (person posts omit their own name)
        if explicit_promotable:
            try:
                explicit_items, explicit_revoked = _from_lane(explicit_promotable, FROM_LANE_COUNT_PER, and_topic=False)
                from_items.extend(explicit_items)
                if explicit_revoked:
                    any_revoked = True
                    bundle.record_failure(
                        x_slug, schema.AUTH_FAILED,
                        f"Phase 2 FROM-lane (explicit): {primary} authentication failed (session expired, revoked, or key unpaid)",
                        attempted=True,
                    )
            except Exception as exc:
                print(f"[Pipeline] Phase 2 FROM-lane (explicit) failed: {exc}", file=sys.stderr)
                state, attempted = _classify_source_failure(exc)
                if state == schema.AUTH_FAILED:
                    any_revoked = True
                bundle.record_failure(
                    x_slug, state, f"Phase 2 FROM-lane (explicit): {exc}", attempted=attempted,
                )

        # FROM lane: extracted handles WITH AND topic (from:handle Rome)
        if extracted_promotable and not any_revoked:
            try:
                extracted_items, extracted_revoked = _from_lane(extracted_promotable, FROM_LANE_COUNT_PER, and_topic=True)
                from_items.extend(extracted_items)
                if extracted_revoked:
                    any_revoked = True
                    bundle.record_failure(
                        x_slug, schema.AUTH_FAILED,
                        f"Phase 2 FROM-lane (extracted): {primary} authentication failed (session expired, revoked, or key unpaid)",
                        attempted=True,
                    )
            except Exception as exc:
                print(f"[Pipeline] Phase 2 FROM-lane (extracted) failed: {exc}", file=sys.stderr)
                state, attempted = _classify_source_failure(exc)
                if state == schema.AUTH_FAILED:
                    any_revoked = True
                bundle.record_failure(
                    x_slug, state, f"Phase 2 FROM-lane (extracted): {exc}", attempted=attempted,
                )

        if not any_revoked:
            try:
                about_items, about_revoked = _about_lane(all_promotable, MENTION_LANE_COUNT_PER)
                if about_revoked:
                    any_revoked = True
                    bundle.record_failure(
                        x_slug, schema.AUTH_FAILED,
                        f"Phase 2 ABOUT-lane: {primary} authentication failed (session expired, revoked, or key unpaid)",
                        attempted=True,
                    )
            except Exception as exc:
                print(f"[Pipeline] Phase 2 ABOUT-lane search failed: {exc}", file=sys.stderr)
                state, attempted = _classify_source_failure(exc)
                if state == schema.AUTH_FAILED:
                    any_revoked = True
                bundle.record_failure(
                    x_slug,
                    state,
                    f"Phase 2 ABOUT-lane: {exc}",
                    attempted=attempted,
                )
        name_items: list = []
        if _name_lane is not None and not any_revoked:
            try:
                name_items, name_revoked = _name_lane(all_promotable, MENTION_LANE_COUNT_PER)
                if name_revoked:
                    any_revoked = True
                    bundle.record_failure(
                        x_slug, schema.AUTH_FAILED,
                        f"Phase 2 NAME-lane: {primary} authentication failed (session expired, revoked, or key unpaid)",
                        attempted=True,
                    )
            except Exception as exc:
                print(f"[Pipeline] Phase 2 NAME-lane search failed: {exc}", file=sys.stderr)
                state, attempted = _classify_source_failure(exc)
                if state == schema.AUTH_FAILED:
                    any_revoked = True
                bundle.record_failure(
                    x_slug, state, f"Phase 2 NAME-lane: {exc}", attempted=attempted,
                )

        raw_items = from_items + about_items + name_items

        # Partial coverage is a reportable outcome, not a normal result: a
        # report carrying only one side of an entity topic is incomplete, and
        # without this it looks indistinguishable from genuinely thin
        # discussion.
        if _name_lane is not None and not any_revoked:
            empty = [
                label for label, items in
                (("by", from_items), ("mention", about_items), ("name", name_items))
                if not items
            ]
            if empty and len(empty) < 3:
                # A warning, not a source outcome. record_failure would set the
                # X source to PARTIAL, which is outside _STRICT_EXIT_OK_STATES
                # and would make wrappers using LAST30DAYS_STRICT_EXIT exit 3 on
                # runs that returned perfectly good X coverage. An empty lane is
                # common and legitimate: the name lane carries an engagement
                # floor and the mention lane is empty for most non-famous
                # handles.
                bundle.artifacts.setdefault("x_partial_coverage", []).append(
                    f"X partial coverage: {', '.join(empty)} lane(s) returned "
                    "nothing; the report may show only one side of this entity."
                )

        if raw_items:
            # First-party handles: only primary explicit handle, not promoted commentators
            # (first-party exempts from relevance floor; granting to commentators
            # would let junk become un-prunable)
            first_party_for_normalize = list(set(
                h.lower().lstrip("@") for h in primary_explicit if h
            ))
            normalized = _normalize_score_dedupe(
                x_slug, raw_items, from_date, to_date,
                freshness_mode=plan.freshness_mode,
                ranking_query=ranking_query,
                first_party_handles=first_party_for_normalize,
            )
            # Deduplicate against Phase 1 URLs
            normalized = [item for item in normalized if item.url not in existing_urls]
            if normalized:
                bundle.add_items(primary_label, x_slug, normalized)
                # Update existing URLs for related-handle dedup
                for item in normalized:
                    if item.url:
                        existing_urls.add(item.url)

    # Search related handles with lower weight (0.3)
    # Related handles are explicit (--x-related), so FROM without AND topic.
    if related_handles and not any_revoked:
        try:
            raw_items, rel_revoked = _from_lane(related_handles, RELATED_HANDLE_COUNT_PER, and_topic=False)
            if rel_revoked:
                any_revoked = True
                bundle.record_failure(
                    x_slug, schema.AUTH_FAILED,
                    f"Phase 2 related handle search: {primary} authentication failed (session expired, revoked, or key unpaid)",
                    attempted=True,
                )
        except Exception as exc:
            print(f"[Pipeline] Phase 2 related handle search failed: {exc}", file=sys.stderr)
            state, attempted = _classify_source_failure(exc)
            if state == schema.AUTH_FAILED:
                any_revoked = True
            bundle.record_failure(
                x_slug,
                state,
                f"Phase 2 related handle search: {exc}",
                attempted=attempted,
            )
            raw_items = []

        if raw_items:
            normalized = _normalize_score_dedupe(
                x_slug, raw_items, from_date, to_date,
                freshness_mode=plan.freshness_mode,
                ranking_query=ranking_query,
                first_party_handles=related_handles,
            )
            # Deduplicate against all existing URLs (Phase 1 + primary handles)
            normalized = [item for item in normalized if item.url not in existing_urls]
            if normalized:
                # Use a separate subquery label with lower weight so RRF
                # scores related-handle results below primary results.
                bundle.add_items("supplemental-related", x_slug, normalized)
                # Register the supplemental-related label in the plan for fusion
                if not any(sq.label == "supplemental-related" for sq in plan.subqueries):
                    plan.subqueries.append(
                        schema.SubQuery(
                            label="supplemental-related",
                            search_query=", ".join(related_handles),
                            ranking_query=ranking_query,
                            sources=[x_slug],
                            weight=0.3,
                        )
                    )


def _retry_thin_sources(
    *,
    topic: str,
    bundle: schema.RetrievalBundle,
    plan: schema.QueryPlan,
    config: dict[str, Any],
    depth: str,
    date_range: tuple[str, str],
    runtime: schema.ProviderRuntime,
    mock: bool,
    rate_limited_sources: set[str],
    rate_limit_lock: threading.Lock,
    settings: dict[str, Any],
    web_backend: str = "auto",
    skip_sources: set[str] | None = None,
    subreddits: list[str] | None = None,
    tiktok_hashtags: list[str] | None = None,
    tiktok_creators: list[str] | None = None,
    ig_creators: list[str] | None = None,
    ig_creator_feed: bool = False,
    first_party_handles: Iterable[str] | None = None,
    first_party_by_source: Mapping[str, Iterable[str]] | None = None,
    run_started: float | None = None,
    out_of_time_sources: set[str] | None = None,
) -> None:
    """Retry sources with thin results using simplified core subject query.

    Sources whose retry ran out of time are added to ``out_of_time_sources``.
    """
    if depth == "quick":
        return
    # No new paid/network work after the enrichment budget expired.
    if _research_stopped(config):
        return
    config = dict(config)
    config["_research_deadline"] = _research_deadline(config, THIN_RETRY_FUTURE_TIMEOUT_SECONDS)

    planned_sources: list[str] = []
    for subquery in plan.subqueries:
        for source in subquery.sources:
            if source not in planned_sources:
                planned_sources.append(source)
    _skip = (skip_sources or set()) | THIN_RETRY_EXEMPT
    if amazon.run_backend(config) == amazon.TREG:
        # treg allows one Amazon search per run, so a retry could only fail.
        _skip = _skip | {"amazon"}
    if ig_creator_feed:
        # Rephrasing a topic cannot change a named account's first feed page.
        _skip.add("instagram")
    thin_sources = [
        source
        for source in planned_sources
        if len(bundle.items_by_source.get(source, [])) < 3
        and source not in bundle.errors_by_source
        and source not in _skip
    ]

    if not thin_sources:
        return

    core = query.extract_core_subject(topic, max_words=3)
    if not core:
        return
    # Note: we intentionally do NOT skip when core == topic. For short topics
    # like "Kanye West", the 3-word core IS the topic — but the planner may
    # have sent a different (worse) query to the source. Retrying with the
    # raw core subject is still valuable.

    from_date, to_date = date_range

    # Create a retry subquery with the simplified core subject
    retry_subquery = schema.SubQuery(
        label="retry",
        search_query=core,
        ranking_query=f"What recent evidence from the last 30 days matters for {core}?",
        sources=thin_sources,
        weight=0.3,
    )

    def _retry_one_source(
        source: str,
    ) -> tuple[
        str, list[schema.SourceItem], dict[str, Any] | None, tuple, bool, dict[str, Any] | None,
    ]:
        raw_items, artifact = _retrieve_stream(
            topic=topic,
            subquery=retry_subquery,
            source=source,
            config=config,
            depth=depth,
            date_range=date_range,
            runtime=runtime,
            mock=mock,
            rate_limited_sources=rate_limited_sources,
            rate_limit_lock=rate_limit_lock,
            web_backend=web_backend,
            raw_topic=topic,
            subreddits=subreddits,
            tiktok_hashtags=tiktok_hashtags,
            tiktok_creators=tiktok_creators,
            ig_creators=ig_creators,
            run_started=run_started,
            # Skip Amazon review enrichment here to avoid duplicate Bright Data
            # pulls for ASINs already enriched in Phase 1. Finalize will enrich
            # any genuinely new products that weren't in Phase 1.
            skip_amazon_enrichment=True,
            freshness_mode=plan.freshness_mode,
        )
        outcome_note = artifact.get("_source_outcome") if isinstance(artifact, dict) else None
        detail_note = artifact.get("_source_outcome_detail") if isinstance(artifact, dict) else None
        detail_state = artifact.get("_source_outcome_detail_state") if isinstance(artifact, dict) else None
        out_of_time = isinstance(artifact, dict) and bool(artifact.get("_source_out_of_time"))
        bar_notes: list[str] = []
        normalized = _normalize_score_dedupe(
            source,
            raw_items,
            from_date,
            to_date,
            freshness_mode=plan.freshness_mode,
            ranking_query=retry_subquery.ranking_query,
            first_party_handles=first_party_handles,
            first_party_by_source=first_party_by_source,
            # Match Phase 1: X defers its relevance floor until the run has
            # resolved handles. Applying it here would discard a subject-
            # authored post that does not repeat the subject's name, and the
            # later resolved-handle floor cannot recover a post that never
            # entered the bundle.
            defer_relevance_prune=(source == "x"),
            before_dedupe=_digg_bar_before_dedupe(
                settings, topic, retry_subquery.label, bar_notes,
            ) if source == "digg" else None,
        )
        if source == "jobs":
            return (
                source, normalized, outcome_note, (detail_note, detail_state), out_of_time,
                (artifact, list(raw_items)) if _is_jobs_board(source, artifact) else None,
            )
        if source == "digg":
            normalized, _ = _apply_digg_bar(
                normalized, settings, topic, retry_subquery.label,
            )
            for bar_note in bar_notes:
                detail_note = f"{detail_note}; {bar_note}" if detail_note else bar_note
        else:
            normalized = _apply_reddit_stream_keepers(
                source, normalized, settings["per_stream_limit"], topic
            )
        if isinstance(artifact, dict) and artifact.get("_source_outcome_deferred"):
            outcome_note = outcome_note or artifact["_source_outcome_deferred"]
        if not normalized and isinstance(artifact, dict):
            outcome_note = outcome_note or artifact.get("_source_outcome_if_empty")
        return source, normalized, outcome_note, (detail_note, detail_state), out_of_time, None

    retryable = [s for s in thin_sources if s not in rate_limited_sources]

    with _abandoning_executor(max_workers=min(4, len(retryable) or 1)) as executor:
        futures = {executor.submit(_retry_one_source, s): s for s in retryable}
        done, not_done = _wait_for_research(futures, config)
        for future in not_done:
            source = futures[future]
            future.cancel()
            if future.done() and not future.cancelled():
                done.add(future)
                continue
            detail = f"{source} timed out after {THIN_RETRY_FUTURE_TIMEOUT_SECONDS:g}s"
            print(f"[Pipeline] Retry timed out for {source}: {detail}", file=sys.stderr)
            bundle.record_failure(source, health.TIMEOUT, f"Simplified-query retry failed: {detail}", attempted=True)
        for future in done:
            source = futures[future]
            try:
                (
                    source, normalized, outcome_note, (detail_note, detail_state), out_of_time,
                    jobs_board,
                ) = future.result(timeout=0)
            except Exception as exc:
                print(f"[Pipeline] Retry failed for {source}: {type(exc).__name__}: {exc}", file=sys.stderr)
                _record_reddit_exception_notes(bundle, source, exc)
                state, attempted = _classify_source_failure(exc)
                bundle.record_failure(
                    source,
                    state,
                    f"Simplified-query retry failed: {exc}",
                    attempted=attempted,
                )
                continue
            if out_of_time and out_of_time_sources is not None:
                out_of_time_sources.add(source)
            try:
                if outcome_note:
                    bundle.record_failure(
                        source,
                        outcome_note["state"],
                        outcome_note["detail"],
                        attempted=outcome_note.get("attempted", True),
                    )
                if detail_note:
                    bundle.record_detail(source, detail_note, state=detail_state)
                existing_urls = {item.url for item in bundle.items_by_source.get(source, []) if item.url}
                new_items = [item for item in normalized if item.url not in existing_urls]

                if new_items:
                    primary_label = plan.subqueries[0].label if plan.subqueries else "primary"
                    bundle.add_items(primary_label, source, new_items)
                # A board read only on this retry still gives the footer its
                # counts and the report its digest.
                if jobs_board and "jobs" not in bundle.artifacts:
                    bundle.artifacts["jobs"] = _jobs_board_artifact(jobs_board[0])
                    bundle.jobs_board_rows = jobs_board[1]
            except Exception as exc:
                print(f"[Pipeline] Retry failed for {source}: {type(exc).__name__}: {exc}", file=sys.stderr)
                state, attempted = _classify_source_failure(exc)
                bundle.record_failure(
                    source,
                    state,
                    f"Simplified-query retry failed: {exc}",
                    attempted=attempted,
                )


def _fetch_x_backend(backend, query, from_date, to_date, depth, config, warnings=None, deadline=None):
    """Fetch X items from a single backend. Returns (items, error_str).

    ``warnings``, when given, collects backend receipts that are not
    failures (Bird's skipped optional retries or xapi's recent-search window
    truncation) so the X branch can surface them as run artifacts.
    ``deadline`` is the chain's shared ``time.monotonic()`` budget; backends
    that accept one (bird/grok/xai/xurl/xquik/xapi) clamp their waits to the
    time left.

    Backends are tried in priority order by the caller (env.x_backend_chain);
    a non-empty error_str signals a hard failure (auth/payment/etc.) so the
    caller can fail over to the next backend or surface the error honestly.

    For grok, auth_revoked signals mid-run session revocation: the error
    string includes "grok session expired" so _classify_source_failure maps
    it to AUTH_FAILED with a proper fix hint, distinct from "never signed in".

    The ``query`` parameter is the compiled search query - typically
    ``raw_topic or topic`` (like Reddit/YouTube), NOT the planner's
    ``search_query`` which may contain operator strings like "Rome Italy".
    """
    if _research_stopped(config) or (deadline is not None and time.monotonic() >= deadline):
        return [], "X research cancelled or timed out"
    cancel = config.get("_enrich_cancel")
    if backend == "bird":
        result = bird_x.search_x(query, from_date, to_date, depth=depth, deadline=deadline, cancel=cancel)
        items = bird_x.parse_bird_response(result, query=query)
    elif backend == "grok":
        result = grok_x.search_x(
            query, from_date, to_date, depth=depth, deadline=deadline,
            cancel=config.get("_enrich_cancel"),
        )
        items = result.get("items", []) if isinstance(result, dict) else []
        if isinstance(result, dict) and result.get("auth_revoked"):
            err = result.get("error") or "grok session expired or was revoked"
            return items, f"grok: {err}"
    elif backend == "xai":
        model = config.get("LAST30DAYS_X_MODEL") or config.get("XAI_MODEL_PIN") or providers.XAI_DEFAULT
        result = xai_x.search_x(config["XAI_API_KEY"], model, query, from_date, to_date, depth=depth, deadline_monotonic=deadline, cancel=cancel)
        items = xai_x.parse_x_response(result, from_date=from_date, to_date=to_date)
    elif backend == "xurl":
        result = xurl_x.search_x(query, depth=depth, deadline=deadline)
        items = xurl_x.parse_x_response(result, topic=query)
    elif backend == "xquik":
        result = xquik.search_xquik(query, from_date, to_date, depth=depth, token=env.get_xquik_token(config), deadline=deadline, cancel=cancel)
        items = xquik.parse_xquik_response(result)
    elif backend == "xapi":
        result = x_api.search_x(config.get("X_BEARER_TOKEN") or "", query, from_date, to_date, depth=depth, deadline=deadline, cancel=cancel)
        items = result.get("items", []) if isinstance(result, dict) else []
    else:
        return [], f"unknown X backend: {backend}"
    warning = result.get("warning") if isinstance(result, dict) else None
    if warning:
        print(f"[X] {backend}: {warning}", file=sys.stderr)
        if warnings is not None:
            warnings.append(f"X: {backend} {warning}")
    err = result.get("error") if isinstance(result, dict) else ""
    return items, (err or "")


def _attempt_x_backend(backend, query, from_date, to_date, depth, config, warnings=None, deadline=None):
    try:
        items, error = _fetch_x_backend(
            backend, query, from_date, to_date, depth, config,
            warnings=warnings, deadline=deadline,
        )
    except http.HTTPError as exc:
        detail = str(exc)
        cause = (
            f"HTTP {exc.status_code}"
            if exc.status_code is not None
            else {
                health.AUTH_FAILED: "authentication failed",
                health.PAYMENT_REQUIRED: "payment required",
                health.RATE_LIMITED: "rate limited",
                health.TIMEOUT: "timed out",
                health.UNREACHABLE: "connection error",
                health.SCHEMA_DRIFT: "invalid JSON",
            }.get(exc.outcome_state)
        )
        if cause and cause.lower() not in detail.lower():
            detail = f"{cause}: {detail}"
        return [], detail, exc.outcome_state
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, TimeoutError):
            state = health.TIMEOUT
        elif backend == "bird":
            state = bird_x.classify_run_failure(detail)
        else:
            state = _classify_source_failure(exc)[0]
        return [], detail, state
    detail = str(error or "")
    if not detail:
        return items, "", None
    state = (
        bird_x.classify_run_failure(detail)
        if backend == "bird"
        else _classify_source_failure(SourceRunError(detail))[0]
    )
    return items, detail, state


def _reddit_post_key(item: dict) -> str:
    """Stable per-thread dedupe key (base36 post id from the url/permalink)."""
    url = item.get("url") or item.get("permalink") or ""
    m = re.search(r"/comments/([A-Za-z0-9]+)", url)
    return m.group(1) if m else url


def _merge_reddit_items(free: list[dict], sc: list[dict]) -> list[dict]:
    """Merge free + ScrapeCreators Reddit items, free first, deduped by post id.

    Used when the thinness-floor trigger backfills a thin free run with SC, so a
    thread present in both is never double-listed. A thread both hold keeps the
    free copy, with SC's live score and comments folded in field by field, so
    a pending or unknown archive score never hides the live one.
    """
    from . import reddit_hydrate

    merged = list(free)
    by_key = {_reddit_post_key(it): it for it in free}
    for it in sc:
        key = _reddit_post_key(it)
        if not key:
            continue
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = it
            merged.append(it)
            continue
        if existing is it:
            continue
        incoming = dict(it)
        engagement = dict(incoming.get("engagement") or {})
        engagement.setdefault("score", incoming.get("score"))
        engagement.setdefault("num_comments", incoming.get("num_comments"))
        incoming["engagement"] = engagement
        incoming.setdefault("engagement_source", reddit_hydrate.LIVE)
        if incoming.get("top_comments"):
            incoming["top_comments"] = reddit_hydrate._stamp_depth(incoming["top_comments"])
            incoming.setdefault("comments_source", "sc")
        reddit_hydrate.merge_post(existing, incoming)
    return merged


def _merge_youtube_items(free: list[dict], sc: list[dict]) -> list[dict]:
    merged = copy.deepcopy(free)
    by_id = {item.get("video_id"): item for item in merged if item.get("video_id")}
    for item in sc:
        video_id = item.get("video_id")
        if not video_id:
            continue
        existing = by_id.get(video_id)
        if existing is None:
            merged.append(item)
            by_id[video_id] = item
        elif not str(existing.get("transcript_snippet") or "").strip() and item.get("transcript_snippet"):
            existing["transcript_snippet"] = item["transcript_snippet"]
            existing["transcript_highlights"] = item.get("transcript_highlights", [])
    return merged


def _detail_rate_limits_source(source: str, artifact: dict) -> bool:
    if artifact.get("_source_outcome_detail_state") != health.RATE_LIMITED:
        return False
    if source == "reddit":
        # Reddit delivered items, so some path still serves: a throttled
        # path (site search, a web rung, a listing) skips only itself for the
        # run (reddit_health) and is a detail note, never a source skip.
        return False
    return source != "x" or not bool(artifact.get("_x_backup_not_rate_limited"))


# TikTok videos per run that get comments from the free public endpoint (the
# lane keeps about this many; ScrapeCreators comments cover three).
PUBLIC_COMMENT_POSTS = 12
# Most of the stream deadline the public attempt may use, and what it always
# leaves for the ScrapeCreators fallback.
PUBLIC_COMMENT_BUDGET_SECONDS = 15.0
SC_COMMENT_RESERVE_SECONDS = 10.0


def _comment_candidates(
    items: list[dict],
    from_date: str,
    to_date: str,
    creators: Iterable[str] | None = None,
    want: int = 3,
    topic: str = "",
) -> list[dict]:
    """The posts worth paying comment enrichment for.

    Search results arrive before the date and relevance filters run, and the
    loudest of them are often old or off-topic (a 2022 #bully video for "Kanye
    West"). Picking the top posts by engagement from the raw list spent every
    comment call on posts the report then dropped.

    Posts dated outside the window are never candidates (an undated post can
    still be kept). A post is preferred when it is on-topic the way the report
    judges it: by the early score, by its text plus fetched caption (the report
    rescores with the caption, so a spoken-caption match counts), or by being a
    requested creator's post (the platform-scoped exemption the relevance prune
    applies). Enrichment ranks its input by engagement and takes ``want``, so
    other posts only fill the slots preferred posts leave empty, loudest
    first, and never displace one. The dicts are shared, so comments attached
    here stay on the kept items.
    """
    handles = {h.lstrip("@").strip().lower() for h in (creators or []) if h and h.strip()}

    def in_window(item: dict) -> bool:
        day = str(item.get("date") or "")
        return not day or from_date <= day <= to_date

    def preferred(item: dict) -> bool:
        author = str(item.get("author_name") or "").lstrip("@").strip().lower()
        if author and author in handles:
            return True
        score = item.get("relevance")
        if score is None or float(score) >= relevance.RELEVANCE_FLOOR:
            return True
        body = " ".join(
            str(item.get(key) or "") for key in ("text", "caption_snippet")
        ).strip()
        return bool(topic and body) and (
            relevance.token_overlap_relevance(topic, body, item.get("hashtags") or None)
            >= relevance.RELEVANCE_FLOOR
        )

    def loudness(item: dict) -> int:
        eng = item.get("engagement") or {}
        return sum(int(eng.get(key) or 0) for key in ("views", "likes", "comments"))

    dated = [item for item in items if in_window(item)]
    first = [item for item in dated if preferred(item)]
    if len(first) >= want:
        return first
    rest = sorted((item for item in dated if not preferred(item)), key=loudness, reverse=True)
    return first + rest[: want - len(first)]


def _retrieve_stream(*args, **kwargs) -> tuple[list[dict], dict]:
    """Run one stream and retain HTTP failures swallowed by source adapters."""
    # run_started is passed through but not used here; it goes to _retrieve_stream_impl
    source = str(kwargs.get("source") or "")

    def publish_rate_limit(state):
        limited = kwargs.get("rate_limited_sources")
        if state == health.RATE_LIMITED and limited is not None:
            lock = kwargs.get("rate_limit_lock")
            with lock if lock is not None else contextlib.nullcontext():
                limited.add(source)

    fixture_request = {
        "source": source,
        "topic": kwargs.get("topic") or "",
        "search_query": getattr(kwargs.get("subquery"), "search_query", ""),
        "date_range": list(kwargs.get("date_range") or ()),
        "depth": kwargs.get("depth") or "",
    }
    _key_youtube_fixture_by_entity_count(fixture_request, source, kwargs.get("config"))
    module_backed = source in {
        "reddit",
        "x",
        "youtube",
        "stocktwits",
        "digg",
        "arxiv",
        "techmeme",
        "news_rss",
        "trustpilot",
        "github",
    }
    if module_backed:
        matched, replayed = http.fixture_source_replay(fixture_request)
        if matched:
            replay_artifact = replayed[1] or {}
            publish_rate_limit((replay_artifact.get("_source_outcome") or {}).get("state"))
            if _detail_rate_limits_source(source, replay_artifact):
                publish_rate_limit(health.RATE_LIMITED)
            return replayed[0], replayed[1]
    try:
        with http.capture_failures() as failures, \
             http.fixture_module_capture(module_backed):
            items, artifact = _retrieve_stream_impl(*args, **kwargs)
    except Exception as exc:
        recorded_exc = exc
        if failures and not getattr(exc, "outcome_state", None):
            failure = min(
                failures,
                key=lambda f: _FAILURE_SPECIFICITY.get(f.outcome_state, 9),
            )
            recorded_exc = SourceRunError(str(exc), failure.outcome_state)
        publish_rate_limit(_classify_source_failure(recorded_exc)[0])
        if module_backed:
            http.fixture_source_record_error(fixture_request, recorded_exc)
        if recorded_exc is not exc:
            raise recorded_exc from exc
        raise
    outcome_note = _resolve_stream_outcome(
        str(kwargs.get("source") or ""),
        artifact,
        failures,
    )
    if outcome_note:
        # Lane-level HTTP failures (e.g. a blocked shreddit partial on a
        # datacenter IP) are captured by the sink even when the source
        # delivered items. Only attach them when the run produced nothing,
        # or when the impl attached its own explicit outcome artifact (e.g.
        # "primary failed; fallback returned N items"). A swallowed lane
        # failure must not brand a successful source auth-failed/partial.
        # An adapter-declared outcome (typed ``_source_outcome`` or a legacy
        # ``{"error": ...}`` / per-leg artifact) is explicit and always
        # brands the source, even with items; only failures the adapter
        # swallowed into the capture sink are demoted to detail.
        explicit = isinstance(artifact, dict) and (
            bool(artifact.get("_source_outcome"))
            or _legacy_artifact_outcome(str(kwargs.get("source") or ""), artifact) is not None
        )
        if explicit or not items:
            artifact = dict(artifact or {})
            artifact["_source_outcome"] = outcome_note
        elif failures:
            # The source delivered items. Keep it ``ok`` but carry what the
            # swallowed sub-requests lost, so doctor can still show it, and
            # the most specific failure state so a later empty filter result
            # or the thin-source retry can act on it.
            # Append to any detail the impl already set (e.g. a Reddit
            # backfill note) rather than overwriting it.
            artifact = dict(artifact or {})
            summary = _summarize_lane_failures(failures, str(kwargs.get("source") or ""))
            prior = artifact.get("_source_outcome_detail")
            artifact["_source_outcome_detail"] = f"{prior}; {summary}" if prior else summary
            states = [f.outcome_state for f in failures]
            if artifact.get("_source_outcome_detail_state"):
                states.append(artifact["_source_outcome_detail_state"])
            artifact["_source_outcome_detail_state"] = min(
                states, key=lambda state: _FAILURE_SPECIFICITY.get(state, 9)
            )
    publish_rate_limit((artifact.get("_source_outcome") or {}).get("state"))
    if _detail_rate_limits_source(source, artifact):
        publish_rate_limit(health.RATE_LIMITED)
    if module_backed:
        http.fixture_source_record(fixture_request, [items, artifact])
    return items, artifact


def _serve_envelope_topic(envelope: x_envelope.Envelope) -> tuple[list[dict], dict]:
    """Serve the envelope's topic-lane rows once.

    The first X subquery takes the rows and the envelope-status outcome;
    every later call (a second planner subquery, judge-retry, thin-retry)
    gets no items and no error, and no backend is ever consulted.
    """
    items = envelope.take_topic()
    if items is None:
        return [], {}
    artifact: dict[str, Any] = {}
    if envelope.warnings:
        # A narrower host window is a receipt (report.warnings), not a failure.
        artifact["x_receipts"] = [f"X: {warning}" for warning in envelope.warnings]
    outcome = envelope.outcome()
    if outcome is not None:
        state, detail = outcome
        artifact.update(_outcome_artifact(state, detail))
    return items, artifact


def _serve_envelope_lanes(
    envelope: x_envelope.Envelope,
    *,
    bundle: schema.RetrievalBundle,
    plan: schema.QueryPlan,
    x_handle: str | None,
    x_related: list[str] | None,
    from_date: str,
    to_date: str,
) -> None:
    """Serve the envelope's from/mention/related calls into the lane merge.

    Mirrors the backend lanes: primary-handle rows (from + mention) join the
    primary subquery with first-party handling for the explicit handle and
    the per-handle lane counts; related rows join ``supplemental-related``
    at the 0.3 weight. Lane claims were already validated at read time.
    """
    calls = envelope.take_lanes()
    if not calls:
        return
    x_slug = "x"
    existing_urls = {
        item.url
        for items in bundle.items_by_source.values()
        for item in items
        if item.url
    }
    ranking_query = plan.subqueries[0].ranking_query if plan.subqueries else ""
    primary_label = plan.subqueries[0].label if plan.subqueries else "primary"
    primary_handles = sorted(
        {x_handle.lstrip("@").strip().lower()} if x_handle and x_handle.strip() else set()
    )
    related_handles = [
        h.lstrip("@").strip().lower()
        for h in (x_related or [])
        if h.strip() and h.lstrip("@").strip().lower() not in primary_handles
    ]

    def _cap_per_author(posts: list[dict], cap: int) -> list[dict]:
        seen: Counter[str] = Counter()
        kept: list[dict] = []
        for post in posts:
            author = str(post.get("author_handle") or "").lower()
            if seen[author] >= cap:
                continue
            seen[author] += 1
            kept.append(post)
        return kept

    primary_items: list[dict] = []
    related_items: list[dict] = []
    for call in calls:
        if call.lane == "from":
            primary_items.extend(_cap_per_author(call.posts, FROM_LANE_COUNT_PER))
        elif call.lane == "mention":
            primary_items.extend(
                call.posts[: MENTION_LANE_COUNT_PER * max(1, len(call.handles))]
            )
        elif call.lane == "related":
            related_items.extend(_cap_per_author(call.posts, RELATED_HANDLE_COUNT_PER))

    if primary_items:
        normalized = _normalize_score_dedupe(
            x_slug, primary_items, from_date, to_date,
            freshness_mode=plan.freshness_mode,
            ranking_query=ranking_query,
            first_party_handles=primary_handles,
        )
        normalized = [item for item in normalized if item.url not in existing_urls]
        if normalized:
            bundle.add_items(primary_label, x_slug, normalized)
            existing_urls.update(item.url for item in normalized if item.url)

    if related_items:
        normalized = _normalize_score_dedupe(
            x_slug, related_items, from_date, to_date,
            freshness_mode=plan.freshness_mode,
            ranking_query=ranking_query,
            first_party_handles=related_handles,
        )
        normalized = [item for item in normalized if item.url not in existing_urls]
        if normalized:
            bundle.add_items("supplemental-related", x_slug, normalized)
            if not any(sq.label == "supplemental-related" for sq in plan.subqueries):
                plan.subqueries.append(
                    schema.SubQuery(
                        label="supplemental-related",
                        search_query=", ".join(related_handles),
                        ranking_query=ranking_query,
                        sources=[x_slug],
                        weight=0.3,
                    )
                )


# Artifact keys that mark a stream result as a failure (or a deferred one).
# The fetch memo never caches such a result, so the thin-source retry and the
# next stream still make a real attempt after a transient failure.
_STREAM_FAILURE_ARTIFACT_KEYS = (
    "_source_outcome",
    "_source_outcome_deferred",
    "_source_outcome_if_empty",
    "_source_outcome_detail_state",
)


def _clean_stream_result(result: tuple[list[dict], dict]) -> bool:
    _items, artifact = result
    return not (
        isinstance(artifact, dict)
        and any(artifact.get(key) for key in _STREAM_FAILURE_ARTIFACT_KEYS)
    )


def _clean_search_result(result: Any) -> bool:
    """A legacy ``{"error": ...}`` search result is a failure and is not cached."""
    return not (isinstance(result, dict) and result.get("error"))


def _memo_wait_seconds(config: dict[str, Any]) -> float:
    """How long a stream may wait on an identical in-flight fetch: its own budget."""
    return max(
        0.0,
        _research_deadline(config, STREAM_FUTURE_TIMEOUT_SECONDS) - time.monotonic(),
    )


_X_MEMO_WAIT_GRACE_SECONDS = 5.0


def _attempt_x_backend_memo(
    backend, query, from_date, to_date, depth, config, warnings=None, deadline=None,
):
    """:func:`_attempt_x_backend`, once per backend and query per run.

    Only the backend call is shared: the judge and prune still run per
    subquery with that subquery's ranking query.
    """
    def _fetch():
        local_warnings: list[str] = []
        items, err, err_state = _attempt_x_backend(
            backend, query, from_date, to_date, depth, config,
            warnings=local_warnings, deadline=deadline,
        )
        return items, err, err_state, local_warnings

    # The owner is bounded by the same chain deadline, so a waiter allows a
    # short grace past it for the owner to publish instead of timing out first.
    wait = (
        max(0.0, deadline - time.monotonic()) + _X_MEMO_WAIT_GRACE_SECONDS
        if deadline is not None
        else _memo_wait_seconds(config)
    )
    try:
        items, err, err_state, backend_warnings = fetch_memo.fetch_once(
            ("x", backend, query, from_date, to_date, depth),
            _fetch,
            timeout=wait,
            cacheable=lambda outcome: not outcome[1],
            cancel=config.get("_enrich_cancel"),
        )
    except fetch_memo.MemoWaitTimeout as exc:
        # A chain error like any backend timeout, so the chain's own error
        # handling and outcome reporting apply.
        return [], str(exc), health.TIMEOUT
    if warnings is not None:
        warnings.extend(backend_warnings)
    return items, err, err_state


_SSH_HOST_UNSET: Any = object()


def _fetch_youtube_stream(
    yt_query: str,
    from_date: str,
    to_date: str,
    depth: str,
    config: dict[str, Any],
    *,
    has_ytdlp: bool,
    freshness_mode: str | None = None,
    ssh_host: Any = _SSH_HOST_UNSET,
) -> tuple[list[dict], dict]:
    """Search, backfill, transcribe, and comment-enrich one YouTube query."""
    # An abandoned lane keeps running after the report is saved; once the
    # run is over, every ScrapeCreators call in it is wasted credit (#1315).
    deadline = config.get("_research_deadline")
    scoped_ssh = (
        config.get("LAST30DAYS_YOUTUBE_SSH_HOST")
        if ssh_host is _SSH_HOST_UNSET
        else ssh_host
    )
    with youtube_yt.ssh_host_scope(scoped_ssh), \
         youtube_yt.sc_spend_until(
        lambda: _research_stopped(config),
        cancel=config.get("_enrich_cancel"),
        deadline=deadline,
        return_deadline=(
            deadline - youtube_yt._LANE_RETURN_MARGIN_SECONDS
            if deadline is not None else None
        ),
    ):
        return _fetch_youtube_stream_live(
            yt_query, from_date, to_date, depth, config,
            has_ytdlp=has_ytdlp, freshness_mode=freshness_mode,
        )


def _comparison_entity_count(config: dict[str, Any] | None) -> int:
    return int((config or {}).get("_comparison_entity_count") or 1)


def _key_youtube_fixture_by_entity_count(
    request: dict[str, Any], source: str, config: dict[str, Any] | None,
) -> None:
    # Only comparison runs carry the count, so fixtures already recorded for
    # single-topic runs keep their original keys.
    entity_count = _comparison_entity_count(config)
    if source in ("youtube", "podcasts") and entity_count > 1:
        request["comparison_entity_count"] = entity_count


def _interpreter_shutting_down(exc: BaseException) -> bool:
    """An abandoned lane outliving main() can no longer start thread pools."""
    return isinstance(exc, RuntimeError) and "interpreter shutdown" in str(exc)


def _fetch_youtube_stream_live(
    yt_query: str,
    from_date: str,
    to_date: str,
    depth: str,
    config: dict[str, Any],
    *,
    has_ytdlp: bool,
    freshness_mode: str | None,
) -> tuple[list[dict], dict]:
    result = None
    run_over = False
    youtube_failure: str | None = None
    recovered_failure: str | None = None
    # ScrapeCreators key (when present) is the default-on backup tier: it
    # powers the per-video transcript fallback, the SC search fallback, and
    # comment enrichment. None when no key, which keeps everything keyless.
    sc_token = (
        config.get("SCRAPECREATORS_API_KEY", "")
        if env.is_youtube_sc_available(config) else None
    )
    entity_count = _comparison_entity_count(config)
    # Try yt-dlp first; the SC transcript fallback covers per-video failures.
    if has_ytdlp:
        try:
            result = youtube_yt.search_and_transcribe(
                yt_query, from_date, to_date, depth=depth, token=sc_token,
                freshness_mode=freshness_mode, entity_count=entity_count,
            )
            if result.get("error"):
                youtube_failure = str(result["error"])
        except Exception as exc:
            youtube_failure = str(exc)
            result = None
            # Not an empty yt-dlp result: the process is exiting.
            run_over = _interpreter_shutting_down(exc)
    out_of_time = (result or {}).get("out_of_time")
    if not out_of_time and youtube_yt._lane_out_of_time():
        out_of_time = "lane deadline passed"
    run_over = run_over or bool(out_of_time) or _research_stopped(config)
    free_items = list((result or {}).get("items") or [])
    min_items = env.youtube_sc_min_items(config)
    backfill_thin = bool(free_items) and len(free_items) < min_items
    thin_detail: str | None = None
    thin_error = False
    thin_retryable = False
    if (not free_items or backfill_thin) and sc_token and not run_over:
        backfill_scope = (
            http.capture_failures() if free_items else contextlib.nullcontext([])
        )
        try:
            with backfill_scope as sc_failures:
                transcribed_free_ids = {
                    item["video_id"] for item in free_items
                    if item.get("video_id")
                    and str(item.get("transcript_snippet") or "").strip()
                }
                sc_result = youtube_yt.search_youtube_sc(
                    yt_query, from_date, to_date, depth=depth, token=sc_token,
                    skip_transcript_ids=transcribed_free_ids,
                    freshness_mode=freshness_mode, entity_count=entity_count,
                )
            sc_error = str(sc_result["error"]) if sc_result.get("error") else None
            if backfill_thin:
                merged = _merge_youtube_items(free_items, sc_result.get("items") or [])
                result = {"items": merged}
                thin_detail = (
                    f"yt-dlp returned {len(free_items)} videos below the "
                    f"{min_items}-video backfill floor; ScrapeCreators added "
                    f"{len(merged) - len(free_items)} videos"
                )
                if youtube_failure:
                    thin_detail += f"; yt-dlp search: {youtube_failure}"
                if sc_error:
                    thin_detail += f"; ScrapeCreators search: {sc_error}"
                if sc_failures:
                    thin_detail += f"; ScrapeCreators: {_summarize_lane_failures(sc_failures, 'youtube')}"
                thin_error = bool(youtube_failure or sc_error or sc_failures)
                thin_retryable = thin_error and (
                    len(merged) < min_items
                    and (not youtube_failure or _retryable_youtube_error(youtube_failure))
                    and (not sc_error or _retryable_youtube_error(sc_error))
                    and all(
                        _retryable_youtube_error(str(f), f.outcome_state)
                        for f in sc_failures
                    )
                )
                youtube_failure = None
                recovered_failure = None
            else:
                result = sc_result
                if sc_error:
                    youtube_failure = sc_error
                elif result.get("items") and youtube_failure:
                    recovered_failure = youtube_failure
                    youtube_failure = None
        except Exception as exc:
            prior_youtube_failure = youtube_failure
            youtube_failure = str(exc)
            result = {"items": free_items} if free_items else None
            if backfill_thin:
                thin_error = True
                thin_detail = (
                    f"yt-dlp returned {len(free_items)} videos below the "
                    f"{min_items}-video backfill floor; ScrapeCreators failed: {exc}"
                )
                if prior_youtube_failure:
                    thin_detail += f"; yt-dlp search: {prior_youtube_failure}"
                thin_retryable = (
                    _retryable_youtube_error(
                        str(exc), getattr(exc, "outcome_state", None)
                    )
                    and (not prior_youtube_failure or _retryable_youtube_error(prior_youtube_failure))
                )
    if result is None:
        result = {"items": []}
    # Enrich top videos with comments (default-on when a key is present).
    items = youtube_yt.parse_youtube_response(result)
    if not out_of_time and youtube_yt._lane_out_of_time():
        out_of_time = "lane deadline passed"
    if items and env.is_youtube_comments_available(config) and not out_of_time:
        youtube_yt.enrich_with_comments(
            items, token=sc_token or "", entity_count=entity_count,
        )
    if not out_of_time and youtube_yt._lane_out_of_time():
        out_of_time = "lane deadline passed"
    if out_of_time:
        detail = f"youtube timed out: {out_of_time}"
        if thin_detail or youtube_failure:
            detail += f"; {thin_detail or youtube_failure}"
        return items, {
            **_outcome_artifact(health.TIMEOUT, detail),
            "_source_out_of_time": True,
        }
    if thin_detail:
        if not thin_error:
            return items, {"_source_outcome_detail": thin_detail}
        outcome = _outcome_artifact(health.PARTIAL, thin_detail)
        if thin_retryable:
            return items, {
                "_source_outcome_detail": thin_detail,
                "_source_outcome_deferred": outcome["_source_outcome"],
            }
        return items, outcome
    if youtube_failure:
        state = youtube_yt.classify_run_failure(youtube_failure)
        attempted = state != schema.SKIPPED_UNCONFIGURED
        return items, _outcome_artifact(state, youtube_failure, attempted=attempted)
    if recovered_failure:
        state = youtube_yt.classify_run_failure(recovered_failure)
        attempted = state != schema.SKIPPED_UNCONFIGURED
        return items, {
            "_source_outcome_if_empty": _outcome_artifact(
                state, recovered_failure, attempted=attempted,
            )["_source_outcome"]
        }
    return items, {}


def _retrieve_stream_impl(
    *,
    topic: str,
    subquery: schema.SubQuery,
    source: str,
    config: dict[str, Any],
    depth: str,
    date_range: tuple[str, str],
    runtime: schema.ProviderRuntime,
    mock: bool,
    rate_limited_sources: set[str] | None = None,
    rate_limit_lock: threading.Lock | None = None,
    web_backend: str = "auto",
    raw_topic: str = "",
    subreddits: list[str] | None = None,
    tiktok_hashtags: list[str] | None = None,
    tiktok_creators: list[str] | None = None,
    ig_creators: list[str] | None = None,
    ig_creator_feed: bool = False,
    trustpilot_domain: str | None = None,
    trustpilot_domain_is_hint: bool = False,
    run_started: float | None = None,
    skip_amazon_enrichment: bool = False,
    freshness_mode: str | None = None,
) -> tuple[list[dict], dict]:
    # Early exit if source was rate-limited by a sibling future
    if rate_limited_sources is not None:
        if rate_limit_lock is not None:
            with rate_limit_lock:
                is_rate_limited = source in rate_limited_sources
        else:
            is_rate_limited = source in rate_limited_sources
        if is_rate_limited:
            return [], {}
    # Cooperative enrichment cancel: the batch budget expired, so skip new
    # network work instead of burning credits past the deadline.
    if _research_stopped(config):
        return [], {"_source_outcome": {
            "state": health.TIMEOUT, "detail": "research cancelled or timed out", "attempted": False,
        }}
    from_date, to_date = date_range
    if mock:
        return _mock_stream_results(source, subquery)
    if source == "grounding":
        return grounding.web_search(
            subquery.search_query, date_range, config, backend=web_backend,
            include_news=freshness_mode == "strict_recent",
        )
    if source == "jobs":
        # The company the topic resolved to, so a person's name searches the
        # board of the company they lead, starting from its official site.
        return _search_jobs_lane(
            config.get("_company") or {},
            raw_topic or topic or subquery.search_query,
            config=config,
            depth=depth,
            date_range=date_range,
            web_backend=web_backend,
        )
    if source == "reddit":
        # Use raw_topic so expand_reddit_queries() generates diverse variants
        # from the original user topic, not the planner's narrowed search_query.
        reddit_query = raw_topic or subquery.search_query
        dedicated_subreddits = config.get("_dedicated_subreddits") or None
        has_sc_key = bool(config.get("SCRAPECREATORS_API_KEY"))
        research_deadline = config.get("_research_deadline")
        if env.reddit_scrapecreators_primary(config):
            # env.REDDIT_BACKEND_PIN_VAR=scrapecreators: SC primary, public fallback
            if config.get("_reddit_envelope") is not None:
                log.source_log(
                    "reddit",
                    "host Reddit threads are not used while Reddit is pinned to ScrapeCreators",
                    tty_only=False,
                )
            primary_failure: Exception | None = None
            try:
                with http.tee_failures() as sc_primary_failures, reddit.sc_spend_until(
                    deadline=config.get("_research_deadline"),
                    cancel=config.get("_enrich_cancel"),
                ):
                    result = reddit.search_and_enrich_memo(
                        reddit_query, from_date, to_date, depth=depth,
                        token=config.get("SCRAPECREATORS_API_KEY"),
                        subreddits=subreddits,
                    )
                items = reddit.parse_reddit_response(result)
                if items:
                    sc_notes = _reddit_sc_incomplete_notes(result)
                    return items, (
                        {"_source_outcome_detail": "; ".join(sc_notes)} if sc_notes else {}
                    )
                if isinstance(result, dict) and result.get("incomplete"):
                    primary_failure = TimeoutError(
                        str(
                            result.get("incomplete_note")
                            or "Reddit ScrapeCreators search timed out before completing"
                        )
                    )
                    sys.stderr.write(
                        f"[Reddit] ScrapeCreators primary incomplete with no usable items "
                        f"({primary_failure}), using public fallback\n"
                    )
                elif sc_primary_failures:
                    primary_failure = min(
                        sc_primary_failures,
                        key=lambda f: _FAILURE_SPECIFICITY.get(f.outcome_state, 9),
                    )
                    sys.stderr.write(
                        f"[Reddit] ScrapeCreators primary failed with no usable items "
                        f"({primary_failure}), using public fallback\n"
                    )
                else:
                    sys.stderr.write(
                        "[Reddit] ScrapeCreators primary returned no items, "
                        "using public fallback\n"
                    )
            except Exception as exc:
                primary_failure = exc
                sys.stderr.write(
                    f"[Reddit] ScrapeCreators primary failed "
                    f"({type(exc).__name__}: {exc}), using public fallback\n"
                )
            # Leave time to hand back the public lane's partial results. The paid primary has
            # spent part of the budget, so size the margin from what is left now (as the
            # public-first lane does) rather than a flat 20s that can swallow a short budget.
            public_deadline = (
                research_deadline - min(
                    REDDIT_LANE_RETURN_MARGIN_SECONDS,
                    max(0.0, research_deadline - time.monotonic()) * 0.15,
                )
                if research_deadline is not None else None
            )
            public_failure: Exception | None = None
            fallback_notes: list[str] = []
            try:
                with reddit_keyless.lane_deadline(public_deadline), \
                        reddit_keyless.lane_notes() as fallback_notes, \
                        reddit_keyless.lane_paths() as lane_paths:
                    public_results = reddit_public.search_reddit_public(
                        reddit_query, from_date, to_date, depth=depth,
                        subreddits=subreddits, config=config,
                    )
                if public_results:
                    if primary_failure is not None:
                        state = (
                            getattr(primary_failure, "outcome_state", None)
                            or (
                                health.TIMEOUT
                                if isinstance(primary_failure, TimeoutError)
                                else reddit.classify_run_failure(str(primary_failure))
                            )
                        )
                        if state == health.RATE_LIMITED:
                            # ScrapeCreators 429 does not mean reddit.com's public
                            # fallback is rate-limited; reporting RATE_LIMITED here
                            # puts "reddit" in rate_limited_sources and skips later
                            # subqueries before they can use the working fallback.
                            state = health.PARTIAL
                        return public_results, _with_reddit_lane_notes(_outcome_artifact(
                            state,
                            f"Reddit primary failed; public fallback returned "
                            f"{len(public_results)} items: {primary_failure}",
                        ), fallback_notes)
                    return public_results, _with_reddit_lane_notes({}, fallback_notes)
                sys.stderr.write(
                    "[Reddit] Public fallback returned no items after "
                    "ScrapeCreators primary miss\n"
                )
            except Exception as exc:
                public_failure = exc
                sys.stderr.write(
                    f"[Reddit] Public fallback also failed "
                    f"({type(exc).__name__}: {exc})\n"
                )
            failure = public_failure or primary_failure
            if failure is not None:
                state = (
                    getattr(failure, "outcome_state", None)
                    or (
                        health.TIMEOUT
                        if isinstance(failure, TimeoutError)
                        else reddit.classify_run_failure(str(failure))
                    )
                )
                raise SourceRunError(
                    f"Reddit primary and fallback produced no results after failure: {failure}",
                    state,
                    lane_notes=fallback_notes,
                )
            if lane_paths.get("web") == health.TIMEOUT or reddit_keyless._out_of_time(public_deadline):
                return [], _with_reddit_lane_notes(_reddit_timeout_artifact(), fallback_notes)
            return [], _with_reddit_lane_notes({}, fallback_notes)

        # Default: public Reddit first (free). ScrapeCreators backfills when the
        # free path returns fewer than the thinness floor (env.reddit_sc_min_items:
        # unset -> env.REDDIT_SC_MIN_ITEMS_DEFAULT, explicit 0 -> empty-only,
        # malformed -> 0 so a typo never spends extra credits).
        min_items = env.reddit_sc_min_items(config)
        public_results: list[dict] = []
        public_failure: Exception | None = None
        # The lane returns what it has before the stream wait gives up on
        # it; a lane still running then is reported as a timeout with nothing.
        # Scale return margin and SC reserve proportionally to remaining budget
        # so tight budgets (<= 65s) still give the free lane a real turn.
        research_deadline = config.get("_research_deadline")
        if research_deadline is not None:
            rem = max(0.0, research_deadline - time.monotonic())
            margin = min(REDDIT_LANE_RETURN_MARGIN_SECONDS, rem * 0.15)
            reserve = (
                min(REDDIT_SC_BACKFILL_RESERVE_SECONDS, rem * 0.35)
                if has_sc_key else 0.0
            )
            lane_deadline: float | None = research_deadline - margin - reserve
        else:
            lane_deadline = None
        lane_notes: list[str] = []
        lane_paths: dict[str, str] = {}
        # The consented logged-in session, when its gate passes (read once per
        # run; None otherwise). Its budget is spent per entity.
        lane_topic = raw_topic or reddit_query
        lane_session = reddit_session.session_for(config, topic=lane_topic)
        if "_reddit_named_subreddits" in config:
            lane_named = reddit_session.named_subreddits("", config.get("_reddit_named_subreddits") or ())
        else:
            lane_named = reddit_session.named_subreddits(lane_topic, dedicated_subreddits or ())
        try:
            with reddit_keyless.lane_deadline(lane_deadline), \
                    reddit_keyless.lane_notes() as lane_notes, \
                    reddit_keyless.lane_paths() as lane_paths, \
                    reddit_session.lane(lane_session, lane_topic, named=lane_named), \
                    reddit_envelope.lane(config.get("_reddit_envelope"), subquery.label):
                public_results = reddit_public.search_reddit_public(
                    reddit_query, from_date, to_date, depth=depth,
                    subreddits=subreddits, dedicated_subreddits=dedicated_subreddits,
                    config=config,
                ) or []
        except Exception as exc:
            public_failure = exc
            sys.stderr.write(
                f"[Reddit] Public search failed ({type(exc).__name__}: {exc})"
            )
            if not has_sc_key:
                sys.stderr.write("\n")
                state = (
                    health.TIMEOUT
                    if isinstance(exc, TimeoutError)
                    else reddit.classify_run_failure(str(exc))
                )
                raise SourceRunError(
                    f"Reddit public search failed: {exc}", state, lane_notes=lane_notes,
                ) from exc
            sys.stderr.write(", using ScrapeCreators backup\n")
        # An actual web cutoff outranks completed failures; running inside the
        # return margin does not (every path may have finished and failed).
        free_cut_off = (
            not public_results and public_failure is None
            and lane_paths.get("web") == health.TIMEOUT
        )
        free_timed_out = free_cut_off or (
            not public_results and public_failure is None
            and reddit_keyless._out_of_time(lane_deadline)
        )
        if free_timed_out and not has_sc_key:
            return [], _with_reddit_lane_notes(_reddit_timeout_artifact(), lane_notes)
        free_failed = (
            not public_results and public_failure is None
            and reddit_health.every_path_failed(lane_paths)
        )
        if free_failed and not has_sc_key:
            # Every path Reddit was asked through refused or failed: a
            # transport failure, never a topic nobody posted about.
            return [], _with_reddit_lane_notes(
                _outcome_artifact(*reddit_health.failure_outcome(lane_paths)), lane_notes,
            )
        # The floor counts the free threads that are on topic for this stream,
        # the ones its relevance prune will keep. Enough of them, or no key to
        # backfill with -> done. max(min_items, 1) keeps the default
        # (min_items=0) as empty-only AND treats exactly `min_items` results
        # as acceptable (no backfill) for min_items > 0.
        on_topic = _reddit_on_topic_count(
            public_results, from_date, to_date,
            subquery.ranking_query or reddit_query, freshness_mode,
        ) if has_sc_key and min_items > 0 else len(public_results)
        if on_topic >= max(min_items, 1) or not has_sc_key:
            return public_results, _with_reddit_lane_notes(
                _reddit_served_artifact(public_results, lane_paths), lane_notes,
            )
        if public_results:
            sys.stderr.write(
                f"[Reddit] Free path returned {len(public_results)} "
                f"({on_topic} on topic, below the {min_items}-item floor); "
                "backfilling with ScrapeCreators\n"
            )
        elif free_timed_out:
            sys.stderr.write(
                "[Reddit] Free path ran out of time with no threads; "
                "backfilling with ScrapeCreators\n"
            )
        # With free items in hand, scope the backfill's own HTTP failures
        # away from the stream's capture sink: a ScrapeCreators 429 is not a
        # reddit.com rate limit, and a RATE_LIMITED lane state would put
        # 'reddit' in rate_limited_sources and skip later Reddit streams and
        # the thin-source retry. Its failures become the detail note instead.
        # With no free items the backfill IS the source, so failures reach
        # the stream sink as before.
        backfill_scope = (
            http.capture_failures() if public_results else contextlib.nullcontext([])
        )
        try:
            with backfill_scope as backfill_failures:
                result = _run_reddit_backfill(config, lambda: reddit.search_and_enrich_memo(
                    reddit_query, from_date, to_date, depth=depth,
                    token=config.get("SCRAPECREATORS_API_KEY"),
                    subreddits=subreddits,
                ))
            sc_items = reddit.parse_reddit_response(result)
        except Exception as exc:
            sys.stderr.write(
                f"[Reddit] ScrapeCreators backup also failed "
                f"({type(exc).__name__}: {exc})\n"
            )
            state = (
                health.TIMEOUT
                if isinstance(exc, TimeoutError)
                else reddit.classify_run_failure(str(exc))
            )
            if public_results:
                # The free path delivered: Reddit is working. The failed
                # backfill is a detail note, never the source's outcome.
                served = _reddit_served_artifact(public_results, lane_paths)
                artifact = {
                    "_source_outcome_detail": "; ".join(filter(None, [
                        served.get("_source_outcome_detail"),
                        f"ScrapeCreators backfill failed after "
                        f"{len(public_results)} free items: {exc}",
                    ])),
                }
                if state != health.RATE_LIMITED:
                    # A ScrapeCreators rate limit says nothing about
                    # reddit.com (and the run memo already stops a retry).
                    artifact["_source_outcome_detail_state"] = state
                return public_results, _with_reddit_lane_notes(artifact, lane_notes)
            failed_paths = reddit_health.failures(lane_paths)
            return public_results, _with_reddit_lane_notes(_outcome_artifact(
                state,
                f"Reddit backup failed after {len(public_results)} public items: {exc}"
                + "".join(f"; {failed}" for failed in failed_paths),
            ), lane_notes)
        merged = _merge_reddit_items(public_results, sc_items)
        sc_notes = _reddit_sc_incomplete_notes(result)
        backfill_timeout = (
            _outcome_artifact(
                health.TIMEOUT,
                str(
                    result.get("incomplete_note")
                    or "Reddit ScrapeCreators backfill timed out before completing"
                ),
            )
            if isinstance(result, dict) and result.get("incomplete") else None
        )
        if not merged and free_cut_off:
            # Both stages ran out of time, so the paid backfill's own note is the specific
            # one. Only a captured failure of another kind is left to the stream resolver.
            if backfill_timeout is not None and _captured_failures_are_only_timeouts():
                return [], _with_reddit_lane_notes(backfill_timeout, lane_notes)
            return [], _with_reddit_lane_notes(_reddit_timeout_artifact(), lane_notes)
        if not merged and free_failed:
            return [], _with_reddit_lane_notes(
                _outcome_artifact(*reddit_health.failure_outcome(lane_paths)), lane_notes,
            )
        if not merged and backfill_timeout is not None:
            return [], _with_reddit_lane_notes(backfill_timeout, lane_notes)
        if not merged and free_timed_out:
            return [], _with_reddit_lane_notes(_reddit_timeout_artifact(), lane_notes)
        if public_failure is not None:
            state = (
                health.TIMEOUT
                if isinstance(public_failure, TimeoutError)
                else reddit.classify_run_failure(str(public_failure))
            )
            detail = (
                f"Reddit public search failed; backup returned {len(sc_items)} items: "
                f"{public_failure}"
            )
            if sc_notes:
                detail = f"{detail}; {'; '.join(sc_notes)}"
            return merged, _outcome_artifact(state, detail)
        trigger = (
            f"below the {min_items}-item floor" if min_items > 0 else "free path empty"
        )
        backfill_detail = (
            f"ScrapeCreators backfill ran ({len(public_results)} free items, "
            f"{trigger}); added {len(merged) - len(public_results)} items"
        )
        if sc_notes:
            backfill_detail = f"{backfill_detail}; {'; '.join(sc_notes)}"
        if backfill_failures:
            summary = _summarize_lane_failures(backfill_failures, "reddit")
            backfill_detail = f"{backfill_detail}; ScrapeCreators backfill lost {summary}"
        added = len(merged) - len(public_results)
        served = _reddit_served_artifact(
            public_results, lane_paths, extra=("sc",) if added else (), count=len(merged),
        ).get("_source_outcome_detail")
        if served:
            backfill_detail = f"{served}; {backfill_detail}"
        return merged, _with_reddit_lane_notes({"_source_outcome_detail": backfill_detail}, lane_notes)
    if source == "x":
        if config.get("_x_lane_missing"):
            # The model declared the connector lane but passed no envelope.
            return [], _outcome_artifact(health.ERROR, x_envelope.DETAIL_NOT_PASSED)
        envelope = config.get("_x_envelope")
        if envelope is not None:
            # Host-fetched lane: the envelope replaces the backend chain and
            # is single-serve, so no backend runs and no judge-retry follows.
            return _serve_envelope_topic(envelope)

        # Compile X query from raw_topic (like Reddit/YouTube), not planner's
        # search_query which may contain operator strings like "Rome Italy".
        x_query = raw_topic or topic or subquery.search_query
        ranking_query = subquery.ranking_query

        # One X source, an ordered chain of interchangeable backends. Try the
        # primary; fall through to the next only if it returns nothing or errors.
        chain = env.x_backend_chain(config)
        # Trust an explicit runtime backend as the primary (already resolved as
        # available), keeping the rest of the chain as failover backups.
        pinned = runtime.x_search_backend
        if pinned:
            chain = [pinned] + [b for b in chain if b != pinned]
        if not chain:
            raise SourceRunError(
                "No X backend is available (not configured).",
                schema.SKIPPED_UNCONFIGURED,
            )
        last_error = ""
        chain_errors: list[tuple[str, schema.RunOutcomeState]] = []
        last_state = health.ERROR
        items = []
        used_backend = None
        used_backend_auth_failed = False
        x_warnings: list[str] = []
        artifact: dict[str, Any] = {}
        chain_deadline = _research_deadline(config, _x_chain_budget_seconds(config))
        cutoff = config.get("_finalization_deadline")
        if cutoff is not None:
            chain_deadline = min(chain_deadline, cutoff)
        for i, backend in enumerate(chain):
            if _research_stopped(config) or time.monotonic() >= chain_deadline:
                msg = "X chain budget exhausted (timed out or cancelled)"
                last_error = f"{last_error}; {msg}".strip("; ") if last_error else msg
                last_state = health.TIMEOUT
                chain_errors.append((msg, last_state))
                print("[X] chain budget exhausted; skipping remaining backends", file=sys.stderr)
                break
            with http.tee_failures() as backend_failures:
                items, err, err_state = _attempt_x_backend_memo(
                    backend, x_query, from_date, to_date, depth, config, warnings=x_warnings,
                    deadline=chain_deadline,
                )
            if items:
                if i > 0:
                    # xapi is metered: name the spend when it served as a backup.
                    spend = " (spends X API credits)" if backend == "xapi" else ""
                    print(
                        f"[X] primary backend(s) returned nothing; used fallback '{backend}'{spend}",
                        file=sys.stderr,
                    )
                # Record failover/error artifact metadata and break so x_receipts
                # and x_judge retry/pruning always run before returning.
                if chain_errors:
                    prior_error, prior_state = min(
                        chain_errors,
                        key=lambda entry: _FAILURE_SPECIFICITY.get(entry[1], 9),
                    )
                    backup_rate_limited = err_state == health.RATE_LIMITED or any(
                        failure.outcome_state == health.RATE_LIMITED for failure in backend_failures
                    )
                    detail = f"X served via {backend} after {prior_error}"
                    if err:
                        detail += f"; {backend}: {err}"
                    if backup_rate_limited and err_state != health.RATE_LIMITED:
                        detail += f"; {backend} also rate-limited"
                    if prior_state == schema.AUTH_FAILED:
                        repair = (
                            "; re-login needed for primary backend"
                            if prior_error.startswith(("grok:", "bird:")) else ""
                        )
                        artifact = _outcome_artifact(
                            schema.AUTH_FAILED,
                            f"{detail}{repair}",
                        )
                        if backup_rate_limited:
                            artifact["_source_outcome_detail"] = f"{backend} also rate-limited"
                            artifact["_source_outcome_detail_state"] = health.RATE_LIMITED
                    elif err and err_state == schema.AUTH_FAILED:
                        repair = "; re-login needed" if backend in ("grok", "bird") else ""
                        artifact = _outcome_artifact(
                            schema.AUTH_FAILED,
                            f"X served {len(items)} items via {backend} but also errored: {err}{repair}",
                        )
                    else:
                        artifact = {
                            "_source_outcome_detail": detail,
                            "_source_outcome_detail_state": health.RATE_LIMITED if backup_rate_limited else prior_state,
                            "_x_backup_not_rate_limited": not backup_rate_limited,
                        }
                elif err:
                    # Mixed result: backend returned items BUT also hit an error
                    # (e.g., grok got some posts then auth was revoked mid-fanout).
                    # Surface the error so the user gets re-login guidance.
                    artifact = _outcome_artifact(
                        err_state or health.ERROR,
                        f"X returned {len(items)} items but also errored: {err}",
                    )
                used_backend = backend
                used_backend_auth_failed = bool(err and err_state == schema.AUTH_FAILED)
                break
            if err:
                last_error = f"{backend}: {err}"
                last_state = err_state or health.ERROR
                chain_errors.append((last_error, last_state))
                print(f"[X] backend '{backend}' failed ({err}); trying next", file=sys.stderr)

        if not items and (last_error or chain_errors):
            candidates: list[tuple[str, schema.RunOutcomeState]] = [
                (
                    err_msg,
                    bird_x.classify_run_failure(err_msg)
                    if err_msg.startswith("bird:") and err_st == health.ERROR
                    else err_st,
                )
                for err_msg, err_st in chain_errors
            ]
            if not candidates and last_error:
                candidates.append((
                    last_error,
                    bird_x.classify_run_failure(last_error)
                    if last_error.startswith("bird:")
                    else last_state,
                ))
            if _research_stopped(config) or time.monotonic() >= chain_deadline:
                if not any(st == health.TIMEOUT for _, st in candidates):
                    candidates.append(
                        ("X search timed out before completing failover chain", health.TIMEOUT)
                    )
            winning_error, winning_state = min(
                candidates,
                key=lambda entry: _FAILURE_SPECIFICITY.get(entry[1], 9),
            )
            raise SourceRunError(f"All X backends failed — {winning_error}", winning_state)

        # Retrieve-judge-retry: judge corpus and retry if off-topic flood.
        # Skip retry on quick/mock (same as Phase 2).
        if x_warnings:
            # e.g. xapi's "window truncated to 7 days": a receipt that reaches
            # report.warnings (see the grounding artifacts walk in
            # _build_report), never a source failure.
            artifact["x_receipts"] = list(x_warnings)
        if items and depth != "quick" and not mock:
            items_for_judge = [
                {"author_handle": it.get("author_handle", ""), "text": it.get("text", "")}
                for it in items
            ]
            if (
                used_backend
                and not used_backend_auth_failed
                and x_judge.should_retry_x_search(items_for_judge, x_query, ranking_query=ranking_query, depth=depth)
            ):
                # Retry with cleaned query (1 retry, ≤2 extra grok calls)
                # Strip noise words but preserve all significant terms to avoid
                # losing disambiguating terms (e.g., "react server components")
                core_tokens = query.extract_core_subject(x_query)
                retry_query = core_tokens or x_query
                print(f"[X] corpus off-topic; retrying with '{retry_query}'", file=sys.stderr)

                if _research_stopped(config) or time.monotonic() >= chain_deadline:
                    print("[X] chain budget exhausted; skipping judge retry", file=sys.stderr)
                else:
                    retry_items, retry_err, retry_state = _attempt_x_backend_memo(
                        used_backend, retry_query, from_date, to_date, depth, config,
                        deadline=chain_deadline,
                    )
                    if retry_items:
                        # Judge retry corpus
                        retry_for_judge = [
                            {"author_handle": it.get("author_handle", ""), "text": it.get("text", "")}
                            for it in retry_items
                        ]
                        retry_judgment = x_judge.judge_x_corpus(
                            retry_for_judge, x_query, ranking_query=ranking_query
                        )
                        orig_judgment = x_judge.judge_x_corpus(
                            items_for_judge, x_query, ranking_query=ranking_query
                        )
                        # Use retry if better on-topic ratio
                        if retry_judgment["on_topic_ratio"] > orig_judgment["on_topic_ratio"]:
                            print(
                                f"[X] retry improved on-topic ratio: "
                                f"{orig_judgment['on_topic_ratio']:.0%} -> "
                                f"{retry_judgment['on_topic_ratio']:.0%}",
                                file=sys.stderr,
                            )
                            items = retry_items
                            if retry_err:
                                eff_retry_state = retry_state or health.ERROR
                                if (
                                    eff_retry_state == schema.AUTH_FAILED
                                    and (artifact.get("_source_outcome") or {}).get("state") != schema.AUTH_FAILED
                                ):
                                    repair = "; re-login needed" if used_backend in ("grok", "bird") else ""
                                    artifact.update(_outcome_artifact(
                                        schema.AUTH_FAILED,
                                        f"X retry via {used_backend} returned {len(retry_items)} items "
                                        f"but also errored: {retry_err}{repair}",
                                    ))
                                else:
                                    retry_note = f"X retry via {used_backend} returned partial results ({retry_err})"
                                    existing_detail = artifact.get("_source_outcome_detail")
                                    artifact["_source_outcome_detail"] = (
                                        f"{existing_detail}; {retry_note}"
                                        if existing_detail else retry_note
                                    )
                                    existing_state = artifact.get("_source_outcome_detail_state")
                                    if (
                                        existing_state is None
                                        or _FAILURE_SPECIFICITY.get(eff_retry_state, 9)
                                        < _FAILURE_SPECIFICITY.get(existing_state, 9)
                                    ):
                                        artifact["_source_outcome_detail_state"] = eff_retry_state
                                    if eff_retry_state == health.RATE_LIMITED:
                                        artifact["_x_backup_not_rate_limited"] = False

            # Prune off-topic items before the pool. Eight on-topic → ok with 8.
            # Zero on-topic after retry → no-results, not ok with 40 junk.
            # Only prune items that have text to judge; items without text pass through.
            original_count = len(items)
            items_with_text = [(i, it) for i, it in enumerate(items) if it.get("text", "").strip()]

            if items_with_text:
                items_for_prune = [
                    {"author_handle": it.get("author_handle", ""), "text": it.get("text", "")}
                    for _, it in items_with_text
                ]
                judgment = x_judge.judge_x_corpus(
                    items_for_prune, x_query, ranking_query=ranking_query
                )
                # Build set of indices for on-topic items
                on_topic_indices = set()
                for (orig_idx, _), pruned_item in zip(items_with_text, items_for_prune):
                    if pruned_item in judgment["on_topic_items"]:
                        on_topic_indices.add(orig_idx)

                # Keep items that are on-topic OR have no text (can't judge)
                items = [
                    it for i, it in enumerate(items)
                    if i in on_topic_indices or not it.get("text", "").strip()
                ]

                # Record warning if significant pruning occurred (artifact, not failure)
                if len(items) < original_count:
                    pruned = original_count - len(items)
                    artifact.setdefault("_warnings", []).append(
                        f"X: pruned {pruned} off-topic items; {len(items)} on-topic remain"
                    )

        return items, artifact
    if source == "youtube":
        # Use raw_topic so expand_youtube_queries() generates diverse variants
        # from the original user topic, not the planner's narrowed search_query.
        yt_query = raw_topic or subquery.search_query
        has_ytdlp, ssh_host = _resolve_ytdlp(config)
        with youtube_yt.ssh_host_scope(ssh_host):
            # One memo unit covers yt-dlp search, the ScrapeCreators fallback and
            # merge, transcripts, and comments, so subquery streams and the
            # thin-source retry share one fetch (hosts without yt-dlp included).
            return fetch_memo.fetch_once(
                (
                    "youtube", yt_query, from_date, to_date, depth, freshness_mode, has_ytdlp,
                    ssh_host,
                    env.is_youtube_sc_available(config),
                    env.is_youtube_comments_available(config),
                    env.youtube_sc_min_items(config),
                    _comparison_entity_count(config),
                ),
                lambda: _fetch_youtube_stream(
                    yt_query, from_date, to_date, depth, config, has_ytdlp=has_ytdlp,
                    freshness_mode=freshness_mode, ssh_host=ssh_host,
                ),
                timeout=_memo_wait_seconds(config),
                cacheable=_clean_stream_result,
                cancel=config.get("_enrich_cancel"),
            )
    if source == "podcasts":
        pod_query = raw_topic or subquery.search_query
        has_ytdlp, ssh_host = _resolve_ytdlp(config)
        pod_channels = tuple(config.get("_podcast_channels") or ())
        person_run = bool(config.get("_podcast_person_run"))
        has_anchors = bool(config.get("_podcast_has_anchors", True))
        person_employer = config.get("_podcast_person_employer")
        entity_count = _comparison_entity_count(config)

        def _fetch_podcasts_stream() -> tuple[list[dict], dict]:
            cancel = config.get("_enrich_cancel")
            deadline = _research_deadline(config, STREAM_FUTURE_TIMEOUT_SECONDS)
            return_deadline = deadline - youtube_yt._LANE_RETURN_MARGIN_SECONDS
            with youtube_yt.sc_spend_until(
                lambda: _research_stopped(config),
                cancel=cancel,
                deadline=deadline,
                return_deadline=return_deadline,
            ):
                res = podcasts.search_podcasts(
                    pod_query,
                    from_date,
                    to_date,
                    depth=depth,
                    freshness_mode=freshness_mode,
                    channels=pod_channels or None,
                    entity_count=entity_count,
                    person_run=person_run,
                    person_employer=person_employer,
                    has_person_anchors=has_anchors,
                )
            items = list(res.get("items") or [])
            meta = dict(res.get("meta") or {})
            err = res.get("error")
            artifact: dict[str, Any] = {"podcasts_meta": meta}
            if err and not items:
                state = youtube_yt.classify_run_failure(err)
                artifact["_error"] = err
                artifact["_outcome"] = {"state": state, "detail": err}
            elif meta.get("blocked") and items:
                artifact["_outcome"] = {
                    "state": schema.PARTIAL,
                    "detail": "YouTube bot-check/rate-limit hit mid-run; kept partial podcast episodes",
                }
            elif meta.get("partial_vtt") and items:
                artifact["_outcome"] = {
                    "state": schema.PARTIAL,
                    "detail": "Direct VTT caption fetches failed; kept chapter/description highlights",
                }
            elif not items and meta.get("reason"):
                artifact["_outcome"] = {
                    "state": schema.NO_RESULTS,
                    "detail": str(meta["reason"]),
                }
            return items, artifact

        with youtube_yt.ssh_host_scope(ssh_host):
            return fetch_memo.fetch_once(
                (
                    "podcasts", pod_query, from_date, to_date, depth, freshness_mode,
                    has_ytdlp, ssh_host, pod_channels, entity_count, person_run,
                    person_employer or "",
                ),
                _fetch_podcasts_stream,
                timeout=_memo_wait_seconds(config),
                cacheable=_clean_stream_result,
                cancel=config.get("_enrich_cancel"),
            )
    if source == "tiktok":
        # Use raw_topic so expand_tiktok_queries() generates diverse variants
        # from the original user topic, not the planner's narrowed search_query.
        tiktok_query = raw_topic or subquery.search_query
        has_ytdlp, ssh_host = _resolve_ytdlp(config)

        def _fetch_tiktok() -> tuple[list[dict], dict]:
            # Leave time to publish collected videos before the outer stream wait expires.
            deadline = _research_deadline(config, STREAM_FUTURE_TIMEOUT_SECONDS) - 1.0
            cancel = config.get("_enrich_cancel")
            result = tiktok.search_and_enrich(
                tiktok_query,
                from_date,
                to_date,
                depth=depth,
                token=env.get_tiktok_token(config),
                hashtags=tiktok_hashtags,
                creators=tiktok_creators,
                config=config,
                deadline=deadline,
                cancel=cancel,
            )
            items = tiktok.parse_tiktok_response(result)
            if (
                items
                and env.is_tiktok_comments_available(config)
                and not items[0].get("_oss_backend")
                and result.get("error") != tiktok.BUDGET_ERROR
            ):
                sc_token = config.get("SCRAPECREATORS_API_KEY", "")
                try:
                    public_got = 0
                    # The public attempt gets its own short budget and always
                    # leaves the fallback time, so a stalled endpoint cannot
                    # use up the deadline ScrapeCreators would answer within.
                    public_deadline = min(
                        time.monotonic() + PUBLIC_COMMENT_BUDGET_SECONDS,
                        deadline - SC_COMMENT_RESERVE_SECONDS,
                    )
                    if env.is_tiktok_public_comments_on(config) and public_deadline > time.monotonic():
                        # Free and keyless, so every kept-sized slate of videos
                        # gets comments, not just the three ScrapeCreators pays for.
                        slate = _comment_candidates(
                            items, from_date, to_date, tiktok_creators,
                            want=PUBLIC_COMMENT_POSTS, topic=tiktok_query,
                        )
                        try:
                            tiktok.enrich_with_comments(
                                slate, token="", max_posts=PUBLIC_COMMENT_POSTS,
                                deadline=public_deadline, cancel=cancel, public=True,
                            )
                        except http.DeadlineExceeded:
                            # Only the public budget ran out: keep what came
                            # back and let the fallback run on the real deadline.
                            if (cancel is not None and cancel.is_set()) or time.monotonic() >= deadline:
                                raise
                        public_got = sum(1 for item in slate if item.get("top_comments"))
                    if not public_got:
                        # Endpoint off, blocked or empty: ScrapeCreators as before.
                        tiktok.enrich_with_comments(
                            _comment_candidates(items, from_date, to_date, tiktok_creators, topic=tiktok_query),
                            token=sc_token, deadline=deadline, cancel=cancel,
                        )
                except http.DeadlineExceeded:
                    result["error"] = tiktok.BUDGET_ERROR
            elif (
                items
                and items[0].get("_oss_backend")
                and env.is_tiktok_public_comments_on(config)
                and result.get("error") != tiktok.BUDGET_ERROR
            ):
                # Keyless lane: the public endpoint is the only comment source,
                # and the lane already returns only in-window, on-topic videos.
                try:
                    tiktok.enrich_with_comments(
                        items, token="", max_posts=PUBLIC_COMMENT_POSTS,
                        deadline=deadline, cancel=cancel, public=True,
                    )
                except http.DeadlineExceeded:
                    result["error"] = tiktok.BUDGET_ERROR
            return items, _result_outcome_artifact(source, result)

        with youtube_yt.ssh_host_scope(ssh_host):
            return fetch_memo.fetch_once(
                (
                    "tiktok", tiktok_query, from_date, to_date, depth,
                    bool(env.get_tiktok_token(config)),
                    has_ytdlp, ssh_host,
                    tuple(tiktok_hashtags or ()), tuple(tiktok_creators or ()),
                    env.is_tiktok_comments_available(config),
                    env.is_tiktok_public_comments_on(config),
                ),
                _fetch_tiktok,
                timeout=_memo_wait_seconds(config),
                cacheable=_clean_stream_result,
                cancel=config.get("_enrich_cancel"),
            )
    if source == "instagram":
        # Use raw_topic so expand_instagram_queries() generates diverse variants
        # from the original user topic, not the planner's narrowed search_query.
        ig_query = raw_topic or subquery.search_query
        if ig_creator_feed:
            ig_query = raw_topic or topic
        has_ytdlp, ssh_host = (False, None) if ig_creator_feed else _resolve_ytdlp(config)
        ig_deadline = _research_deadline(config, STREAM_FUTURE_TIMEOUT_SECONDS)
        # Leave time to publish collected reels before the outer stream wait expires.
        remaining = max(0, ig_deadline - time.monotonic())
        ig_deadline -= min(1.0, remaining / 10)
        ig_cancel = config.get("_enrich_cancel")

        def _fetch_instagram() -> tuple[list[dict], dict]:
            token = env.get_instagram_token(config)
            if ig_creator_feed:
                result = instagram.search_creator_feed(
                    ig_query, ig_creators or [], from_date, to_date, depth, token,
                    deadline=ig_deadline, cancel=ig_cancel,
                )
            else:
                result = instagram.search_and_enrich(
                    ig_query, from_date, to_date, depth=depth, token=token,
                    ig_creators=ig_creators, config=config, deadline=ig_deadline, cancel=ig_cancel,
                )
            items = instagram.parse_instagram_response(result)
            if (
                items
                and env.is_instagram_comments_available(config)
                and not items[0].get("_oss_backend")
                and not result.get("_skip_comment_enrichment")
            ):
                instagram.enrich_with_comments(
                    _comment_candidates(items, from_date, to_date, ig_creators, topic=ig_query),
                    token=config.get("SCRAPECREATORS_API_KEY", ""),
                    deadline=ig_deadline, cancel=ig_cancel,
                    date_range=(from_date, to_date) if ig_creator_feed else None,
                )
            if (ig_cancel is not None and ig_cancel.is_set()) or time.monotonic() >= ig_deadline:
                return items, _outcome_artifact(
                    health.PARTIAL if items else health.TIMEOUT,
                    instagram.CREATOR_FEED_TIMEOUT if ig_creator_feed else instagram.RESEARCH_TIMEOUT,
                )
            if ig_creator_feed and result.get("_error_state"):
                state = result["_error_state"]
                return items, _outcome_artifact(state, result["error"], attempted=state != health.SKIPPED_UNCONFIGURED)
            return items, _result_outcome_artifact(source, result)

        def _fetch_named_instagram() -> tuple[list[dict], dict]:
            # A paid page may succeed before another account or a comment lookup fails.
            # Retain that outcome with the page so a sibling query cannot buy it again.
            with http.capture_failures() as failures:
                items, artifact = _fetch_instagram()
            outcome = _resolve_stream_outcome(source, artifact, failures)
            if outcome is not None:
                artifact = {**artifact, "_source_outcome": outcome}
            return items, artifact

        with youtube_yt.ssh_host_scope(ssh_host):
            return fetch_memo.fetch_once(
                (
                    "instagram", ig_query, from_date, to_date, depth,
                    bool(env.get_instagram_token(config)),
                    has_ytdlp, ssh_host,
                    tuple(ig_creators or ()),
                    ig_creator_feed,
                    env.is_instagram_comments_available(config),
                ),
                _fetch_named_instagram if ig_creator_feed else _fetch_instagram,
                timeout=_memo_wait_seconds(config),
                # The same named feeds would spend the same credits again on a sibling stream.
                cacheable=lambda result: ig_creator_feed or _clean_stream_result(result),
                cancel=ig_cancel,
            )
    if source == "linkedin":
        token = config.get("SCRAPECREATORS_API_KEY", "")
        if linkedin.run_search_backend(config) == linkedin.TREG:
            # No personal ScrapeCreators key (or only the proxy, with LinkedIn
            # on through the treg disclosure): search and enrich on treg.
            li_deadline = time.monotonic() + linkedin.SEARCH_BUDGET_SECONDS
            research_deadline = config.get("_research_deadline")
            if isinstance(research_deadline, (int, float)):
                li_deadline = min(li_deadline, float(research_deadline))
            result = linkedin.search_linkedin_treg(
                subquery.search_query, from_date, to_date, config,
                deadline_monotonic=li_deadline,
            )
            items = linkedin.parse_linkedin_response(
                result, from_date=from_date, to_date=to_date
            )
            items += linkedin.enrich_author_posts_treg(
                items, raw_topic or topic, config, from_date=from_date, to_date=to_date,
                deadline_monotonic=li_deadline, person_url=_pinned_person_profile(config),
            )
            return items, _result_outcome_artifact(source, result)
        result = linkedin.search_linkedin(
            subquery.search_query,
            from_date,
            to_date,
            depth=depth,
            token=token,
        )
        items = linkedin.parse_linkedin_response(
            result, from_date=from_date, to_date=to_date
        )
        # Articles never appear in post search — surface them (high signal)
        # via a bounded profile-enrichment lane on person topics.
        items += linkedin.enrich_articles(
            items, raw_topic or topic, token, from_date=from_date, to_date=to_date,
            person_url=_pinned_person_profile(config),
        )
        return items, _result_outcome_artifact(source, result)
    if source == "hackernews":
        result = hackernews.search_hackernews(subquery.search_query, from_date, to_date, depth=depth)
        items = hackernews.parse_hackernews_response(result, query=subquery.search_query)
        # Attach top-level comments to the highest-point stories (bounded by
        # hackernews.ENRICH_LIMITS per depth).
        items = hackernews.enrich_top_stories(items, depth=depth, to_date=to_date)
        return items, _result_outcome_artifact(source, result)
    if source == "devto":
        relevance_topic = raw_topic or topic or subquery.search_query
        result = devto.search_devto(
            relevance_topic, from_date, to_date, depth=depth,
            tags=(config or {}).get("_devto_tags"),
            search_query=subquery.search_query,
        )
        items = devto.parse_devto_response(result, query=relevance_topic)
        # Comment enrichment is deferred to _finalize_items_by_source so it
        # lands on the articles that survive relevance pruning.
        if detail := result.get("partial_error"):
            if items:
                return items, _outcome_artifact(schema.PARTIAL, detail)
            return items, _result_outcome_artifact(source, {"error": detail})
        return items, _result_outcome_artifact(source, result)
    if source == "v2ex":
        relevance_topic = raw_topic or topic or subquery.search_query
        result = v2ex.search_v2ex(
            relevance_topic, from_date, to_date, depth=depth,
            search_query=subquery.search_query,
        )
        items = v2ex.parse_v2ex_response(result, query=relevance_topic)
        # Reply enrichment is deferred to _finalize_items_by_source so it
        # lands on the topics that survive relevance pruning.
        return items, _result_outcome_artifact(source, result)
    if source == "juejin":
        relevance_topic = raw_topic or topic or subquery.search_query
        result = juejin.search_juejin(
            relevance_topic, from_date, to_date, depth=depth,
            search_query=subquery.search_query,
        )
        items = juejin.parse_juejin_response(result, query=relevance_topic)
        # Comment enrichment is deferred to _finalize_items_by_source so it
        # lands on the articles that survive relevance pruning.
        if detail := result.get("partial_error"):
            if items:
                return items, _outcome_artifact(schema.PARTIAL, detail)
            return items, _result_outcome_artifact(source, {"error": detail})
        return items, _result_outcome_artifact(source, result)
    if source == "stocktwits":
        # Pass raw_topic so symbol detection sees the full topic, not the
        # narrowed per-subquery search_query (same rationale as reddit).
        result = stocktwits.search_stocktwits(
            raw_topic or topic or subquery.search_query, from_date, to_date, depth=depth)
        return (
            stocktwits.parse_stocktwits_response(result, query=subquery.search_query),
            _result_outcome_artifact(source, result),
        )
    if source == "dripstack":
        result = dripstack.search_dripstack(
            subquery.search_query, from_date, to_date, depth=depth)
        relevance_topic = raw_topic or topic or subquery.search_query
        return (
            dripstack.parse_dripstack_response(result, query=relevance_topic),
            _result_outcome_artifact(source, result),
        )
    if source == "digg":
        # The thin-source retry's core subject often equals a planner
        # subquery's search, so share the identical CLI call within a run.
        result = fetch_memo.fetch_once(
            ("digg", subquery.search_query, from_date, to_date, depth),
            lambda: digg.search_digg(
                subquery.search_query, from_date, to_date, depth=depth,
                include_top_scored=True,
                deadline=config.get("_research_deadline"),
                cancel=config.get("_enrich_cancel"),
            ),
            timeout=_memo_wait_seconds(config),
            cacheable=_clean_search_result,
            cancel=config.get("_enrich_cancel"),
        )
        items = digg.parse_digg_response(
            result, query=subquery.search_query, from_date=from_date,
        )
        # Enrichment with attached X posts is deferred to
        # _finalize_items_by_source so it runs on the items that actually
        # survive dedupe rather than on top-K of the raw fanout.
        upgrade = digg.upgrade_note(result)
        if upgrade:
            return items, _outcome_artifact(health.PARTIAL, upgrade)
        score_pass = digg.score_pass_note(result)
        if score_pass:
            # The most relevant stories arrived, so Digg stays OK and the
            # lost highest-scored half is a note on its outcome.
            return items, {"_source_outcome_detail": score_pass}
        return items, _result_outcome_artifact(source, result)
    if source == "arxiv":
        result = arxiv.search_arxiv(subquery.search_query, from_date, to_date, depth=depth)
        # Relevance keys off the stable research topic, not the per-subquery
        # search_query, so off-topic narrowing does not let weak matches through.
        relevance_topic = raw_topic or topic or subquery.search_query
        return (
            arxiv.parse_arxiv_response(result, query=relevance_topic, to_date=to_date),
            _result_outcome_artifact(source, result),
        )
    if source == "techmeme":
        result = techmeme.search_techmeme(subquery.search_query, from_date, to_date, depth=depth)
        relevance_topic = raw_topic or topic or subquery.search_query
        return (
            techmeme.parse_techmeme_response(result, query=relevance_topic),
            _result_outcome_artifact(source, result),
        )
    if source == "news_rss":
        result = news_rss.search_news_rss(
            subquery.search_query, from_date, to_date, depth=depth, config=config,
        )
        relevance_topic = raw_topic or topic or subquery.search_query
        items = news_rss.parse_news_rss_response(result, query=relevance_topic)
        artifact = _result_outcome_artifact(source, result)
        if not artifact:
            failure_summary = news_rss.summarize_fetch_failures(result)
            if failure_summary:
                if items:
                    artifact = _outcome_artifact(schema.PARTIAL, failure_summary)
                else:
                    state, attempted = _classify_source_failure(SourceRunError(failure_summary))
                    artifact = _outcome_artifact(state, failure_summary, attempted=attempted)
        return items, artifact
    if source == "trustpilot":
        # Brand-shape gate keys off the stable research topic, not the narrowed
        # per-subquery search_query, so the company is detected consistently.
        relevance_topic = raw_topic or topic or subquery.search_query
        result = trustpilot.search_trustpilot(
            relevance_topic, from_date, to_date, depth=depth, config=config,
            explicit_domain=trustpilot_domain,
            domain_is_hint=trustpilot_domain_is_hint,
        )
        if result.get("needs_session"):
            # An expected skip (no browser is ever opened for a session), not
            # a failure: recorded like a board that cannot answer the window.
            return [], {"_source_skipped": str(result.get("skipped") or "")}
        return (
            trustpilot.parse_trustpilot_response(result, query=relevance_topic),
            _result_outcome_artifact(source, result),
        )
    if source == "amazon":
        # The search keyword is model-supplied and may differ from the topic
        # ("Matt Van Horn" searches "June Oven"), so it keys off the stable
        # research topic rather than the narrowed per-subquery search_query.
        explicit_keyword = str((config or {}).get("_amazon_query") or "").strip()
        keyword = explicit_keyword or raw_topic or topic or subquery.search_query
        domain = amazon.configured_domain(config)
        amazon_backend = amazon.run_backend(config)
        if amazon_backend == amazon.TREG:
            result = amazon.search_products_treg(
                keyword, config=config,
                deadline_monotonic=(config or {}).get("_research_deadline"),
            )
        else:
            result = amazon.search_products(keyword, domain=domain, config=config)
        products = amazon.parse_search_response(result, keyword, domain=domain)
        if explicit_keyword:
            # The caller named the product, so these listings are the
            # subject's buyer evidence even though they never name a person
            # or a parent company (Ninja listings under SharkNinja). The
            # person-identity gate reads this mark; a keyword derived from
            # the topic leaves it unset and the gate stays closed.
            for product in products:
                product["keyword_explicit"] = True
        artifact = _result_outcome_artifact(source, result)

        # Skip enrichment when called from thin retry (_retry_thin_sources) to
        # avoid duplicate Bright Data pulls for ASINs already enriched in Phase 1.
        # Finalize will enrich any NEW products (enrich_source_items no-ops when
        # top_comments is already set, so duplicates get skipped there too).
        if skip_amazon_enrichment:
            return products, artifact

        # Start review enrichment now, while other sources are still running.
        # Elapsed is measured from run_started so multi-source runs that finish
        # search quickly (30-90s) still have 190-250s of budget (clamped to 180).
        # This replaces the old deferred-to-finalize path which left only crumbs
        # (e.g. 11s) after long retrieval phases.
        elapsed = time.monotonic() - run_started if run_started else 0.0
        enriched, review_status = amazon.enrich_with_reviews(
            products,
            depth=depth,
            config=config,
            elapsed=elapsed,
            keyword=keyword,
            backend=amazon_backend,
        )

        # Record PARTIAL status if review lane was skipped or all pulls dropped
        if review_status:
            artifact = artifact or {}
            artifact = dict(artifact) if artifact else {}
            artifact["_source_outcome"] = {
                "state": schema.PARTIAL,
                "detail": amazon.outcome_detail(review_status),
                "attempted": True,
            }

        return enriched, artifact
    if source == "meta_ads":
        # The advertiser is resolved from the stable research topic, not the
        # narrowed per-subquery search_query: a subquery like "kettle reviews"
        # would resolve a different page than the brand the run is about.
        brand = raw_topic or topic or subquery.search_query
        result = meta_ads.search_meta_ads(
            brand,
            from_date,
            to_date,
            depth=depth,
            token=(config or {}).get("SCRAPECREATORS_API_KEY") or "",
            country=str(
                (config or {}).get("LAST30DAYS_META_ADS_COUNTRY")
                or meta_ads.DEFAULT_COUNTRY
            ),
            page_override=str((config or {}).get("_meta_ads_page") or "").strip(),
        )
        if result.get("partial"):
            # A partial lane carries `error` too, so the generic classifier
            # would run and have its verdict overwritten here regardless.
            artifact = {
                "_source_outcome": {
                    "state": schema.PARTIAL,
                    "detail": str(result.get("error") or "partial"),
                    "attempted": True,
                }
            }
        elif result.get("outcome_state") and result.get("error"):
            artifact = _outcome_artifact(
                result["outcome_state"], str(result["error"]), attempted=True
            )
        else:
            artifact = dict(_result_outcome_artifact(source, result) or {})
        # The footer needs the resolved advertiser and the pre-truncation
        # counts even on a run that produced zero items, and stream artifacts
        # only reach the report through the grounding list, so they ride here
        # and are lifted to top-level artifacts after retrieval.
        artifact["meta_ads_page"] = result.get("page") or {}
        artifact["meta_ads_tally"] = result.get("tally") or {}
        return result.get("ads") or [], artifact
    if source == "bluesky":
        result = bluesky.search_bluesky(subquery.search_query, from_date, to_date, depth=depth, config=config)
        return bluesky.parse_bluesky_response(result), _result_outcome_artifact(source, result)
    if source == "threads":
        result = threads.search_threads(
            subquery.search_query, from_date, to_date,
            depth=depth,
            token=config.get("SCRAPECREATORS_API_KEY"),
        )
        return threads.parse_threads_response(result), _result_outcome_artifact(source, result)
    if source == "telegram":
        result = telegram.search_telegram(
            subquery.search_query, from_date, to_date,
            depth=depth,
            token=config.get("SCRAPECREATORS_API_KEY"),
            config=config,
        )
        return telegram.parse_telegram_response(result), _result_outcome_artifact(source, result)
    if source == "truthsocial":
        result = truthsocial.search_truthsocial(subquery.search_query, from_date, to_date, depth=depth, config=config)
        return truthsocial.parse_truthsocial_response(result), _result_outcome_artifact(source, result)
    if source == "polymarket":
        # Polymarket searches the stable research topic (plus the host's
        # aliases and related names), not the per-subquery search_query, so
        # every subquery and the thin-source retry share one search. The same
        # topic judges relevance: a narrowed subquery would let off-topic
        # markets through on broad passes and drop everything on narrow ones.
        relevance_topic = raw_topic or topic or subquery.search_query
        hints = polymarket.PolymarketHints.coerce((config or {}).get("_polymarket_hints"))
        result = fetch_memo.fetch_once(
            ("polymarket", relevance_topic, hints, from_date, to_date, depth),
            lambda: polymarket.search_polymarket(
                relevance_topic, from_date, to_date, depth=depth, hints=hints,
                deadline=_research_deadline(config, STREAM_FUTURE_TIMEOUT_SECONDS),
            ),
            timeout=_memo_wait_seconds(config),
            cacheable=_clean_search_result,
            cancel=config.get("_enrich_cancel"),
        )
        if result.get("partial"):
            # Some term searches failed while others returned events: keep
            # what came back, report the lane partial, and (via `error`) keep
            # the incomplete result out of the fetch memo.
            artifact = {
                "_source_outcome": {
                    "state": schema.PARTIAL,
                    "detail": str(result.get("error") or "partial"),
                    "attempted": True,
                }
            }
        else:
            artifact = _result_outcome_artifact(source, result)
        return (
            polymarket.parse_polymarket_response(
                result, topic=relevance_topic, hints=hints, to_date=to_date,
            ),
            artifact,
        )
    if source == "github":
        token = github.resolve_token(config.get("GITHUB_TOKEN"))
        deadline = config.get("_research_deadline")
        stopped_fn = lambda: _research_stopped(config)
        response = github.search_github(
            subquery.search_query,
            from_date,
            to_date,
            depth=depth,
            token=token,
            deadline=deadline,
            stopped=stopped_fn,
        )
        # Judge results against the stable research topic, not the narrowed
        # per-subquery search_query, as polymarket does above.
        relevance_topic = raw_topic or topic or subquery.search_query
        items = github.parse_github_response(response, topic=relevance_topic)
        # Title-first search can return zero topical matches when the planner
        # added extra keywords that appear only in issue bodies. Retry once
        # across title and body only after a clean, non-error, non-empty core
        # search while the run still has budget left so rate-limited, cancelled,
        # or qualifier-only queries never double-fetch.
        if (
            not items
            and not response.get("error")
            and not _research_stopped(config)
            and github.strip_search_qualifiers(github.extract_core_subject(subquery.search_query))
        ):
            fallback_response = github.search_github(
                subquery.search_query,
                from_date,
                to_date,
                depth=depth,
                token=token,
                title_only=False,
                deadline=deadline,
                stopped=stopped_fn,
            )
            fallback_items = github.parse_github_response(
                fallback_response, topic=relevance_topic
            )
            if fallback_items or fallback_response.get("error"):
                response = fallback_response
                items = fallback_items
        # Note: an unauth rate-limit (response["error"]) is expected on the
        # tokenless anon tier and returns empty here rather than raising — github
        # is now always eligible, so raising would spam "github failed" on every
        # tokenless run. The condition is logged in github.search_github.
        # Reserve a short return margin before _research_deadline so slow comment
        # fetches never cause the stream collector to discard already-found issues.
        comment_deadline = (deadline - 1.0) if deadline is not None else None
        if token and items and not _research_stopped(config):
            items = github.enrich_with_comments(
                items, depth=depth, deadline=comment_deadline, stopped=stopped_fn, to_date=to_date,
            )
        if response.get("stopped_reason"):
            state = schema.PARTIAL if items else health.TIMEOUT
            detail = str(response.get("error") or response["stopped_reason"])
            return items, _outcome_artifact(state, detail, attempted=True)
        return items, _result_outcome_artifact(source, response)
    if source == "pinterest":
        result = pinterest.search_pinterest(
            subquery.search_query, from_date, to_date,
            depth=depth,
            token=env.get_pinterest_token(config),
        )
        return pinterest.parse_pinterest_response(result), _result_outcome_artifact(source, result)
    if source == "xiaohongshu":
        return xiaohongshu_api.search_feeds(
            subquery.search_query,
            from_date,
            to_date,
            env.get_xiaohongshu_api_base(config),
            depth=depth,
        ), {}
    if source == "perplexity":
        return perplexity.search(subquery.search_query, date_range, config, deep=config.get("_deep_research", False))
    raise RuntimeError(f"Unsupported source: {source}")


def _google_key(config: dict[str, Any]) -> str | None:
    return config.get("GOOGLE_API_KEY") or config.get("GEMINI_API_KEY") or config.get("GOOGLE_GENAI_API_KEY")




def _mock_stream_results(source: str, subquery: schema.SubQuery) -> tuple[list[dict], dict]:
    # Namespace URLs and the canned comment by topic: real runs never hand two
    # distinct stories byte-identical evidence, and discovery's same-story fold
    # (correctly) collapses topics that share it. Mock enrichment sub-runs feed
    # this fixture one topic per subquery, so the slug keeps them distinct.
    slug = re.sub(r"[^a-z0-9]+", "-", subquery.search_query.lower()).strip("-") or "topic"
    payloads = {
        "reddit": [
            {
                "id": "R1",
                "title": f"{subquery.search_query} discussion thread",
                "url": f"https://reddit.com/r/example/comments/{slug}-1",
                "subreddit": "example",
                "date": dates.get_date_range(5)[0],
                "engagement": {"score": 120, "num_comments": 48, "upvote_ratio": 0.91},
                "selftext": f"Community discussion about {subquery.search_query}.",
                "top_comments": [{"excerpt": f"Strong firsthand feedback from {subquery.search_query} users."}],
                "relevance": 0.82,
                "why_relevant": "Mock Reddit result",
            }
        ],
        "x": [
            {
                "id": "X1",
                "text": f"People on X are discussing {subquery.search_query} right now.",
                "url": f"https://x.com/example/status/{slug}-1",
                "author_handle": "example",
                "date": dates.get_date_range(2)[0],
                "engagement": {"likes": 200, "reposts": 35, "replies": 18, "quotes": 4},
                "relevance": 0.79,
                "why_relevant": "Mock X result",
            }
        ],
        "grounding": [
            {
                "id": "WB1",
                "title": f"{subquery.search_query} article",
                "url": f"https://example.com/article/{slug}",
                "source_domain": "example.com",
                "snippet": f"Recent web reporting about {subquery.search_query}.",
                "date": dates.get_date_range(7)[0],
                "relevance": 0.88,
                "why_relevant": "Brave web search",
            }
        ],
        "podcasts": [
            {
                "video_id": f"mockpod{slug[:7]}",
                "title": f"{subquery.search_query} deep-dive podcast",
                "url": f"https://www.youtube.com/watch?v=mockpod{slug[:7]}",
                "channel_name": "Example Podcast",
                "date": dates.get_date_range(3)[0],
                "duration": 3600,
                "chapters": [
                    {
                        "title": f"{subquery.search_query} strategy",
                        "start_seconds": 600,
                        "end_seconds": 1200,
                        "url": f"https://www.youtube.com/watch?v=mockpod{slug[:7]}&t=600s",
                    }
                ],
                "engagement": {"views": 42000, "likes": 1500, "comments": 140},
                "snippet": f"[10:00 - {subquery.search_query} strategy] Long-form discussion on {subquery.search_query}.",
                "transcript_snippet": f"Long-form discussion on {subquery.search_query} and what comes next.",
                "transcript_highlights": [f"Long-form discussion on {subquery.search_query} and what comes next."],
                "timestamped_highlights": [
                    {
                        "text": f"Long-form discussion on {subquery.search_query} and what comes next.",
                        "start_seconds": 600,
                        "timestamp": "10:00",
                        "chapter": f"{subquery.search_query} strategy",
                        "url": f"https://www.youtube.com/watch?v=mockpod{slug[:7]}&t=600s",
                    }
                ],
                "has_transcript": True,
                "relevance": 0.85,
                "why_relevant": "Mock Podcast result",
            }
        ],
        "digg": [
            {
                "id": "mock1abc",
                "title": f"Digg cluster about {subquery.search_query}",
                "url": f"https://digg.com/ai/mock1abc-{slug}",
                "tldr": f"Curated cluster summarizing recent {subquery.search_query} discussion across the AI 1000.",
                "author": "",
                "date": dates.get_date_range(3)[0],
                "engagement": {"postCount": 8, "uniqueAuthors": 5, "rank": 2, "rank_score": 49.0},
                "first_post_age": "3d",
                "posts": [
                    {
                        "username": "exampledev",
                        "display_name": "Example Dev",
                        "category": "Engineer",
                        "rank": 142,
                        "body": f"Quote from the AI 1000 about {subquery.search_query}.",
                        "post_type": "tweet",
                        "x_url": "https://x.com/exampledev/status/1",
                        "posted_at": dates.get_date_range(3)[0],
                    },
                ],
                "relevance": 0.84,
                "why_relevant": "Mock Digg cluster",
            },
            {
                "id": "mock2def",
                "title": f"Second Digg cluster on {subquery.search_query}",
                "url": f"https://digg.com/ai/mock2def-{slug}",
                "tldr": f"Another angle on {subquery.search_query}.",
                "author": "",
                "date": dates.get_date_range(8)[0],
                "engagement": {"postCount": 3, "uniqueAuthors": 2, "rank": 18, "rank_score": 33.0},
                "first_post_age": "8d",
                "posts": [],
                "relevance": 0.71,
                "why_relevant": "Mock Digg cluster",
            },
        ],
        "arxiv": [
            {
                "id": f"http://arxiv.org/abs/2606.00001v1-{slug}",
                "title": f"A Survey of {subquery.search_query}",
                "url": f"https://arxiv.org/abs/2606.00001v1-{slug}",
                "summary": f"We present a comprehensive study of {subquery.search_query} and its recent advances.",
                "author": "Ada Lovelace et al.",
                "authors": ["Ada Lovelace", "Alan Turing"],
                "date": dates.get_date_range(20)[0],
                "engagement": {},
                "relevance": 0.86,
                "why_relevant": "Mock arXiv paper",
            },
        ],
        "techmeme": [
            {
                "id": f"https://www.techmeme.com/260627/p1-{slug}",
                "title": f"Major development in {subquery.search_query} reshapes the industry",
                "url": f"https://www.techmeme.com/260627/p1-{slug}",
                "source_name": "techcrunch.com",
                "date": dates.get_date_range(1)[0],
                "engagement": {},
                "relevance": 0.83,
                "why_relevant": "Mock Techmeme headline",
            },
        ],
        "news_rss": [
            {
                "id": f"nr-{slug}-1",
                "title": f"Mainstream coverage highlights major developments around {subquery.search_query}",
                "summary": f"Reporting across multiple national outlets examines recent milestones for {subquery.search_query}.",
                "url": f"https://www.reuters.com/world/{slug}-developments",
                "publisher": "Reuters",
                "publisher_domain": "reuters.com",
                "date": dates.get_date_range(2)[0],
                "cluster_count": 3,
                "cluster_outlets": ["Reuters", "Bloomberg", "Associated Press"],
                "rss_source": "google-news+bing-news",
                "relevance": 0.86,
                "why_relevant": "Reuters · 3 outlets · google-news+bing-news",
            },
        ],
        "dripstack": [
            {
                "id": "DS1",
                "title": f"Deep dive: {subquery.search_query} from a paid newsletter",
                "url": f"https://newsletter.example.com/deep-dive-{slug}",
                "author": "newsletter.example.com",
                "date": dates.get_date_range(3)[0],
                "engagement": {},
                "relevance": 0.85,
                "why_relevant": "Mock DripStack newsletter result",
                "snippet": f"Professional analyst coverage of {subquery.search_query}.",
                "metadata": {
                    "publication_slug": "newsletter.example.com",
                    "post_slug": "deep-dive",
                    "relevance_score": 85,
                    "match_confidence": "strong",
                },
            },
        ],
        "trustpilot": [
            {
                "id": "example.com",
                "title": f"{subquery.search_query}: TrustScore 3.4",
                "url": f"https://www.trustpilot.com/review/{slug}.example.com",
                "summary": f"Across recent reviews, customers were split on {subquery.search_query}: some praised support, others cited delays.",
                "name": subquery.search_query,
                "trustScore": 3.4,
                "reviewCount": 128,
                "date": dates.get_date_range(1)[0],
                "engagement": {"reviews": 128, "trustScore": 3.4},
                "relevance": 0.8,
                "why_relevant": "Mock Trustpilot sentiment",
            },
        ],
        # Three products spanning the drift states the footer renders: one
        # sagging below its all-time average (with enough in-window reviews
        # to clear the arrow threshold), one steady, and one too new to have
        # a baseline. Mock runs exercise the full R1c line without a CLI.
        "amazon": [
            {
                "asin": "B0MOCK00X1",
                "date": dates.get_date_range(1)[1],
                "name": f"{subquery.search_query} Pro Model | Flagship Edition",
                "short_name": "Pro Model",
                "brand": subquery.search_query.split()[0].title() if subquery.search_query else "Example",
                "url": "https://www.amazon.com/dp/B0MOCK00X1",
                "rating": 4.4,
                "num_ratings": 459,
                "price": 39.99,
                "currency": "USD",
                "badge": "Best Seller",
                "sponsored": False,
                "relevance": 0.85,
                "why_relevant": "Mock Amazon product",
                "product_rating": 4.4,
                "product_rating_count": 459,
                "star_distribution": {
                    "one_star": 28, "two_star": 9, "three_star": 28,
                    "four_star": 60, "five_star": 335,
                },
                "top_comments": [
                    {
                        "score": 3, "rating": 2, "verified": True,
                        "date": dates.get_date_range(3)[1],
                        "excerpt": "The tray shifts in transit and the lid jams shut.",
                        "title": "Lid jams",
                    },
                    {
                        "score": 1, "rating": 4, "verified": True,
                        "date": dates.get_date_range(9)[1],
                        "excerpt": "Solid build, but arrived with a dented panel.",
                        "title": "Shipping dent",
                    },
                    {
                        "score": 0, "rating": 5, "verified": True,
                        "date": dates.get_date_range(14)[1],
                        "excerpt": "Keeps everything cold through a full school day.",
                        "title": "Works great",
                    },
                    {
                        "score": 0, "rating": 4, "verified": True,
                        "date": dates.get_date_range(19)[1],
                        "excerpt": "Good size for the price.",
                        "title": "Good value",
                    },
                    {
                        "score": 0, "rating": 4, "verified": False,
                        "date": dates.get_date_range(24)[1],
                        "excerpt": "Does the job, nothing fancy.",
                        "title": "Fine",
                    },
                ],
            },
            {
                "asin": "B0MOCK00X2",
                "date": dates.get_date_range(1)[1],
                "name": f"{subquery.search_query} Classic | Everyday Model",
                "short_name": "Classic",
                "brand": subquery.search_query.split()[0].title() if subquery.search_query else "Example",
                "url": "https://www.amazon.com/dp/B0MOCK00X2",
                "rating": 4.7,
                "num_ratings": 8446,
                "price": 24.99,
                "currency": "USD",
                "sponsored": False,
                "relevance": 0.8,
                "why_relevant": "Mock Amazon product",
                "product_rating": 4.7,
                "product_rating_count": 8446,
                "star_distribution": {
                    "one_star": 120, "two_star": 90, "three_star": 300,
                    "four_star": 1010, "five_star": 6926,
                },
                "top_comments": [
                    {
                        "score": 12, "rating": 5, "verified": True,
                        "date": dates.get_date_range(4)[1],
                        "excerpt": "Third one we've bought. They last.",
                        "title": "Repeat buyer",
                    },
                ],
            },
            {
                "asin": "B0MOCK00X3",
                "date": dates.get_date_range(1)[1],
                "name": f"{subquery.search_query} Mini | New Release",
                "short_name": "Mini",
                "brand": subquery.search_query.split()[0].title() if subquery.search_query else "Example",
                "url": "https://www.amazon.com/dp/B0MOCK00X3",
                "rating": None,
                "num_ratings": 57,
                "price": 19.99,
                "currency": "USD",
                "sponsored": False,
                "relevance": 0.72,
                "why_relevant": "Mock Amazon product",
            },
        ],
        "jobs": [
            {
                "id": "J1",
                "title": "Founding Enterprise Solutions Engineer",
                "url": f"https://boards.greenhouse.io/example/jobs/{slug}-1",
                "description": (
                    f"Work with enterprise customers on SSO, SOC 2, security, "
                    f"and procurement workflows for {subquery.search_query}."
                ),
                "department": "Sales",
                "location": "San Francisco, CA",
                "date": dates.get_date_range(4)[0],
                "provider": "mock",
                "relevance": 0.8,
                "why_relevant": "Mock public job posting",
            },
            {
                "id": "J2",
                "title": "Security Platform Engineer",
                "url": f"https://boards.greenhouse.io/example/jobs/{slug}-2",
                "description": "Build enterprise security, audit, and admin workflows.",
                "department": "Engineering",
                "location": "Remote",
                "date": dates.get_date_range(6)[0],
                "provider": "mock",
                "relevance": 0.78,
                "why_relevant": "Mock public job posting",
            },
        ],
    }
    if source == "grounding":
        return payloads.get(source, []), {
            "label": subquery.label,
            "mock": True,
            "webSearchQueries": [subquery.search_query],
            "resultCount": 1,
        }
    return payloads.get(source, []), {}
