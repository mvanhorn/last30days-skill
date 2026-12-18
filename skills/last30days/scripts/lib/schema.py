"""Core data model for the v3.0.0 last30days pipeline."""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
import sys
from typing import Any, Literal

from . import dates, health


def _drop_none(value: Any) -> Any:
    """Recursively remove None values from dataclass-derived structures."""
    if is_dataclass(value):
        return _drop_none(asdict(value))
    if isinstance(value, dict):
        return {
            key: _drop_none(item)
            for key, item in value.items()
            if item is not None
        }
    if isinstance(value, list):
        return [_drop_none(item) for item in value]
    return value


def _first_non_none(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


@dataclass(frozen=True)
class ProviderRuntime:
    """Resolved runtime provider selection."""

    reasoning_provider: Literal["gemini", "openai", "xai", "local"]
    planner_model: str
    rerank_model: str
    x_search_backend: Literal["xai", "grok", "bird", "xurl", "xquik", "xapi"] | None = None


@dataclass(frozen=True)
class SubQuery:
    """Planner-emitted retrieval unit."""

    label: str
    search_query: str
    ranking_query: str
    sources: list[str]
    weight: float = 1.0

    def __post_init__(self) -> None:
        if not self.sources:
            raise ValueError("SubQuery must have at least one source")
        if self.weight <= 0:
            raise ValueError(f"SubQuery weight must be positive, got {self.weight}")


@dataclass
class QueryPlan:
    """Planner output."""

    intent: str
    freshness_mode: str
    cluster_mode: str
    raw_topic: str
    subqueries: list[SubQuery]
    source_weights: dict[str, float]
    notes: list[str] = field(default_factory=list)
    person_identity_anchors: list[str] = field(default_factory=list)
    # The host's Polymarket subject hints: {kind, aliases, related[{name, relation}]}.
    polymarket_hints: dict[str, Any] | None = None
    # The run's own stories, which the jobs lane searches each board for.
    jobs_queries: list[str] = field(default_factory=list)
    # Optional YouTube podcast channel handles/IDs for targeted episode inspection.
    podcast_channels: list[str] = field(default_factory=list)
    # A person run: the identity gate fails closed even with no anchors.
    person_run: bool = False


@dataclass
class SourceItem:
    """Generic normalized evidence item."""

    item_id: str
    source: str
    title: str
    body: str
    url: str
    author: str | None = None
    container: str | None = None
    published_at: str | None = None
    date_confidence: Literal["high", "med", "low"] = "low"
    engagement: dict[str, float | int] = field(default_factory=dict)
    relevance_hint: float = 0.5
    why_relevant: str = ""
    snippet: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    # Signal fields populated by signals.annotate_stream (after construction)
    local_relevance: float | None = None
    freshness: int | None = None
    engagement_score: float | None = None
    source_quality: float | None = None
    local_rank_score: float | None = None


def github_repo_count_time(item: SourceItem) -> datetime | None:
    """UTC time of the GitHub metadata response, including older day-only receipts."""
    metadata = item.metadata or {}
    return (dates.parse_date(metadata.get("repo_counts_observed_at"))
            or dates.parse_date(metadata.get("repo_counts_observed_on")))


def github_repository_page(item: SourceItem) -> bool | None:
    """True for a repository root, False for other pages, None for an unrecognized GitHub-source URL."""
    if item.source != "github" or (item.metadata or {}).get("is_pr"):
        return False
    page = re.fullmatch(r"https?://(?:www\.)?github\.com(?:/([^?#]*))?(?:[?#][^\s]*)?", item.url or "", re.I)
    if page is None:
        return None
    return re.fullmatch(r"[\w-]+/[\w.-]+/?", page[1] or "", re.ASCII) is not None


def github_repo_counter_fields(item: SourceItem) -> tuple[str, ...]:
    """The counters requested for this kind of repository card."""
    labels = (item.metadata or {}).get("labels")
    if not isinstance(labels, (list, tuple)) or not github_repository_page(item):
        return ()
    if any(label in labels for label in ("project-mode", "own-repo", "recent-push")):
        return ("stars", "open_issues")
    return ("stars",) if "external-repo" in labels else ()


@dataclass
class Candidate:
    """Global candidate after fusion and reranking."""

    candidate_id: str
    item_id: str
    source: str
    title: str
    url: str
    snippet: str
    subquery_labels: list[str]
    native_ranks: dict[str, int]
    local_relevance: float
    freshness: int
    engagement: int | float | None
    source_quality: float
    rrf_score: float
    sources: list[str] = field(default_factory=list)
    source_items: list[SourceItem] = field(default_factory=list)
    rerank_score: float | None = None
    final_score: float = 0.0
    explanation: str | None = None
    fun_score: float | None = None
    fun_explanation: str | None = None
    cluster_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Cluster:
    """Ranked cluster of related candidates."""

    cluster_id: str
    title: str
    candidate_ids: list[str]
    representative_ids: list[str]
    sources: list[str]
    score: float
    uncertainty: Literal["single-source", "thin-evidence"] | None = None

    def __post_init__(self) -> None:
        if not set(self.representative_ids) <= set(self.candidate_ids):
            raise ValueError("representative_ids must be a subset of candidate_ids")


def is_amazon_only_cluster(cluster: Cluster) -> bool:
    """True when every source behind the cluster is Amazon."""
    return bool(cluster.sources) and set(cluster.sources) == {"amazon"}


RunOutcomeState = Literal[
    "ok",
    "no-results",
    "partial",
    "rate-limited",
    "auth-failed",
    "payment-required",
    "unreachable",
    "timeout",
    "schema-drift",
    "skipped-unconfigured",
    "error",
]

FreshnessVerdictState = Literal[
    "current",
    "stale",
    "contradicted",
    "unsupported",
]

NO_RESULTS = health.NO_RESULTS
PARTIAL = health.PARTIAL
RATE_LIMITED = health.RATE_LIMITED
AUTH_FAILED = health.AUTH_FAILED
PAYMENT_REQUIRED = health.PAYMENT_REQUIRED
UNREACHABLE = health.UNREACHABLE
SCHEMA_DRIFT = health.SCHEMA_DRIFT
SKIPPED_UNCONFIGURED = health.SKIPPED_UNCONFIGURED


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class SourceOutcome:
    """What happened to one source during this run.

    Doctor predicts whether a source is configured and healthy before a run;
    this records the observed retrieval result. Shared states reuse
    ``health.py`` values (``ok``, ``timeout``, ``error``), while the remaining
    states describe run-only outcomes.
    """

    source: str
    state: RunOutcomeState
    items_returned: int = 0
    attempted: bool = True
    detail: str | None = None
    at: str = field(default_factory=_utc_now)
    # Most specific state among sub-request failures the adapter swallowed
    # while still delivering items. Stays informational while items exist;
    # becomes the outcome state if post-retrieval filtering empties the source.
    lane_failure_state: RunOutcomeState | None = None
    fix_hint: str | None = None

    def __post_init__(self) -> None:
        valid_states = {
            health.OK,
            health.TIMEOUT,
            health.ERROR,
            NO_RESULTS,
            PARTIAL,
            RATE_LIMITED,
            AUTH_FAILED,
            PAYMENT_REQUIRED,
            UNREACHABLE,
            SCHEMA_DRIFT,
            SKIPPED_UNCONFIGURED,
        }
        if self.state not in valid_states:
            raise ValueError(f"Unknown source outcome state: {self.state}")
        if self.items_returned < 0:
            raise ValueError("items_returned cannot be negative")


@dataclass(frozen=True)
class FreshnessVerdict:
    """Act-time verification result for one source-grounded claim."""

    claim_id: str
    candidate_id: str
    claim: str
    source: str
    source_item_id: str
    verdict: FreshnessVerdictState
    checked_at: str
    source_url: str = ""
    source_timestamp: str | None = None
    evidence_url: str = ""
    evidence_timestamp: str | None = None
    original_value: Any = None
    current_value: Any = None
    detail: str | None = None


@dataclass(frozen=True)
class LibraryContext:
    """One prior research run relevant to the current report."""

    topic: str
    published_date: str
    headline: str
    summary: str
    source_kind: Literal["brief", "store"]


@dataclass
class Report:
    """Final pipeline output."""

    topic: str
    range_from: str
    range_to: str
    generated_at: str
    provider_runtime: ProviderRuntime
    query_plan: QueryPlan
    clusters: list[Cluster]
    ranked_candidates: list[Candidate]
    items_by_source: dict[str, list[SourceItem]]
    errors_by_source: dict[str, str]
    source_status: dict[str, SourceOutcome] = field(default_factory=dict)
    freshness_verdicts: list[FreshnessVerdict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    artifacts: dict[str, Any] = field(default_factory=dict)
    library_context: list[LibraryContext] = field(default_factory=list)
    drill_of: str | None = None


@dataclass(frozen=True)
class DiscoveryPlan:
    """Topic-less listing feeds selected for a domain sweep."""

    domain: str
    category: str | None
    subreddits: list[str]
    sources: list[str]


@dataclass(frozen=True)
class DiscoveryTopic:
    """One engagement-ranked topic produced by a discovery sweep.

    ``top_comment`` is the strongest verbatim community comment from the
    topic's enriched corpus (with attribution), present only on enriched runs.
    ``corroboration_count`` is the number of distinct sources confirming the
    topic - the floor's cross-source signal, surfaced for readers.

    ``podcast_angle`` and ``x_article_angle`` are engine-generated content
    hooks; ``None`` when no reasoning provider produced them.
    ``previously_surfaced_count``, ``last_surfaced``, and ``covered`` are
    topic-queue annotations; they keep their defaults when the queue is off.
    """

    rank: int
    name: str
    why_spiking: str
    momentum: Literal["new-this-week", "building"]
    velocity_score: float
    sources: list[str]
    engagement_by_source: dict[str, dict[str, float | int]]
    command: str
    evidence_urls: list[str] = field(default_factory=list)
    top_comment: str | None = None
    corroboration_count: int = 0
    podcast_angle: str | None = None
    x_article_angle: str | None = None
    previously_surfaced_count: int = 0
    last_surfaced: str | None = None
    covered: bool = False


@dataclass
class DiscoveryReport:
    """Versioned result of a domain-level listing sweep.

    ``outcome`` is "ok" when at least one topic cleared the confidence floor,
    "nothing-solid" when the window's evidence was all sub-floor - an honest
    empty result instead of ranked noise. ``weak_signal`` optionally names the
    strongest sub-floor topic so a nothing-solid brief can still say what came
    closest.
    """

    domain: str
    range_from: str
    range_to: str
    generated_at: str
    plan: DiscoveryPlan
    topics: list[DiscoveryTopic]
    source_status: dict[str, SourceOutcome] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    outcome: str = "ok"
    weak_signal: str | None = None


@dataclass
class RetrievalBundle:
    """Structured retrieval output before global ranking."""

    items_by_source_and_query: dict[tuple[str, str], list[SourceItem]] = field(default_factory=dict)
    items_by_source: dict[str, list[SourceItem]] = field(default_factory=dict)
    errors_by_source: dict[str, str] = field(default_factory=dict)
    source_status: dict[str, SourceOutcome] = field(default_factory=dict)
    artifacts: dict[str, Any] = field(default_factory=dict)
    # Swallowed sub-request failures on a source that still delivered items.
    # These never change the outcome state (the source succeeded); they ride
    # along as ``SourceOutcome.detail`` so ``doctor --postmortem`` can show
    # what a healthy-looking run lost without branding the source partial.
    detail_by_source: dict[str, str] = field(default_factory=dict)
    lane_state_by_source: dict[str, RunOutcomeState] = field(default_factory=dict)
    # Hard failures recorded via record_failure, kept separate from promoted
    # lane_state_by_source entries so a sibling stream delivering items can
    # revert a promoted lane state back to OK while hard failures stick.
    failed_sources: set[str] = field(default_factory=set)
    # Most specific raw failure state recorded via record_failure per source,
    # preserved even when items_by_source causes source_status to show PARTIAL.
    failure_state_by_source: dict[str, RunOutcomeState] = field(default_factory=dict)
    # The raw rows of the company's job board, kept until ranking is done so
    # the Jobs Digest can add the roles the run ranked highest. Never rendered.
    jobs_board_rows: list[dict[str, Any]] = field(default_factory=list)

    def mark_attempted(self, source: str) -> None:
        """Register a planned source before its first retrieval starts."""
        self.source_status.setdefault(
            source,
            SourceOutcome(source=source, state=NO_RESULTS),
        )

    def record_failure(
        self,
        source: str,
        state: RunOutcomeState,
        detail: str,
        *,
        attempted: bool = True,
    ) -> None:
        """Record a failure, preserving already-returned items as partial.

        AUTH_FAILED is preserved even when items exist, since the re-login
        signal shouldn't be downgraded to generic PARTIAL guidance. Repeat
        calls never downgrade an existing AUTH_FAILED or more-specific failure
        state per ``health.FAILURE_SPECIFICITY``.
        """
        count = len(self.items_by_source.get(source, []))
        previous = self.source_status.get(source)
        prev_is_hard = (
            source in self.failed_sources
            or (
                previous is not None
                and previous.state not in (health.OK, NO_RESULTS)
                and previous.fix_hint is not None
            )
        )
        prev_raw = self.failure_state_by_source.get(source)
        if prev_raw is None and prev_is_hard and previous is not None:
            prev_raw = previous.state

        if prev_is_hard and prev_raw is not None:
            prev_rank = health.FAILURE_SPECIFICITY.get(prev_raw, 9)
            new_rank = health.FAILURE_SPECIFICITY.get(state, 9)
            if prev_raw == AUTH_FAILED or prev_rank <= new_rank:
                winning_raw = prev_raw
                winning_detail = (
                    (previous.detail if previous and previous.detail else None)
                    or detail
                )
                winning_attempted = (
                    (previous.attempted if previous is not None else False)
                    or attempted
                )
            else:
                winning_raw = state
                winning_detail = detail
                winning_attempted = attempted
        else:
            winning_raw = state
            winning_detail = detail
            winning_attempted = attempted

        self.failed_sources.add(source)
        self.failure_state_by_source[source] = winning_raw
        # Preserve AUTH_FAILED even when items exist: it's an actionable signal
        # (re-login needed) that shouldn't be downgraded to PARTIAL.
        if winning_raw == AUTH_FAILED:
            outcome_state: RunOutcomeState = AUTH_FAILED
        else:
            outcome_state = PARTIAL if count else winning_raw
        if prev_is_hard:
            self.errors_by_source[source] = winning_detail
        else:
            self.errors_by_source.setdefault(source, winning_detail)
        self.source_status[source] = SourceOutcome(
            source=source,
            state=outcome_state,
            items_returned=count,
            attempted=winning_attempted,
            detail=winning_detail,
            fix_hint="doctor",
        )

    def record_detail(
        self,
        source: str,
        detail: str,
        state: RunOutcomeState | None = None,
    ) -> None:
        """Note a swallowed lane failure on a source that still delivered items.

        Unlike :meth:`record_failure`, this never changes the outcome state and
        sets no ``fix_hint``. The note is merged into the ``ok`` outcome on the
        next :meth:`add_items` and survives later clean subqueries.
        """
        detail = " ".join((detail or "").split())
        if not detail:
            return
        existing = self.detail_by_source.get(source)
        if existing:
            existing_clauses = [clause.strip() for clause in existing.split(";") if clause.strip()]
            incoming_clauses = [clause.strip() for clause in detail.split(";") if clause.strip()]
            if set(incoming_clauses).issubset(existing_clauses):
                detail = existing
            elif set(existing_clauses).issubset(incoming_clauses):
                detail = "; ".join(dict.fromkeys(incoming_clauses))
            else:
                # Order merged clauses longest-first (Python's stable sort
                # preserves arrival order on ties) so concurrent subqueries
                # produce a deterministic leading detail regardless of finish order.
                detail = "; ".join(
                    sorted(
                        dict.fromkeys(existing_clauses + incoming_clauses),
                        key=lambda clause: -len(clause),
                    )
                )
        self.detail_by_source[source] = detail
        if state:
            prev_lane_state = self.lane_state_by_source.get(source)
            if (
                prev_lane_state is None
                or health.FAILURE_SPECIFICITY.get(state, 9)
                < health.FAILURE_SPECIFICITY.get(prev_lane_state, 9)
            ):
                self.lane_state_by_source[source] = state
        current = self.source_status.get(source)
        if current and (
            current.state in (health.OK, NO_RESULTS)
            or source not in self.failed_sources
        ):
            current.detail = detail
            current.lane_failure_state = self.lane_state_by_source.get(source)

    def add_items(self, label: str, source: str, items: list[SourceItem]) -> None:
        """Atomically append items to both items_by_source_and_query and items_by_source."""
        self.items_by_source_and_query.setdefault((label, source), []).extend(items)
        self.items_by_source.setdefault(source, []).extend(items)
        previous = self.source_status.get(source)
        has_items = bool(self.items_by_source[source])
        state: RunOutcomeState = health.OK if (items or has_items) else NO_RESULTS
        detail = None
        fix_hint = None
        if previous and previous.state == health.OK and not items:
            # A later empty subquery must not downgrade a source that already
            # delivered items to no-results.
            state = health.OK
        lane_state = None
        if state in (health.OK, NO_RESULTS):
            detail = self.detail_by_source.get(source)
            lane_state = self.lane_state_by_source.get(source)
            if state == NO_RESULTS and lane_state and not has_items:
                # Nothing delivered and sub-requests failed: that is the
                # failure, not a clean empty result.
                state = lane_state
        prev_is_hard = (
            source in self.failed_sources
            or (
                previous is not None
                and previous.state not in (health.OK, NO_RESULTS)
                and previous.fix_hint is not None
            )
        )
        if prev_is_hard and previous is not None and previous.state not in (health.OK, NO_RESULTS):
            # Preserve AUTH_FAILED state even when items are added: it's an
            # actionable signal (re-login needed) that shouldn't be downgraded
            # to PARTIAL. Other hard failure states become PARTIAL when items
            # exist. Promoted lane_state values are not hard failures and
            # revert to OK as soon as any sibling stream delivers items.
            if previous.state == AUTH_FAILED:
                state = AUTH_FAILED
            else:
                state = PARTIAL if has_items else previous.state
            detail = previous.detail
            fix_hint = previous.fix_hint
        self.source_status[source] = SourceOutcome(
            source=source,
            state=state,
            items_returned=len(self.items_by_source[source]),
            attempted=True,
            detail=detail,
            fix_hint=fix_hint,
            lane_failure_state=lane_state,
        )


def to_dict(value: Any) -> Any:
    """Serialize dataclasses and nested containers."""
    return _drop_none(value)


def provider_runtime_from_dict(payload: dict[str, Any]) -> ProviderRuntime:
    return ProviderRuntime(
        reasoning_provider=payload["reasoning_provider"],
        planner_model=payload["planner_model"],
        rerank_model=payload["rerank_model"],
        x_search_backend=payload.get("x_search_backend"),
    )


def subquery_from_dict(payload: dict[str, Any]) -> SubQuery:
    return SubQuery(
        label=payload["label"],
        search_query=payload["search_query"],
        ranking_query=payload["ranking_query"],
        sources=list(payload.get("sources") or []),
        weight=float(payload.get("weight") or 1.0),
    )


def query_plan_from_dict(payload: dict[str, Any]) -> QueryPlan:
    return QueryPlan(
        intent=payload["intent"],
        freshness_mode=payload["freshness_mode"],
        cluster_mode=payload["cluster_mode"],
        raw_topic=payload["raw_topic"],
        subqueries=[subquery_from_dict(item) for item in payload.get("subqueries") or []],
        source_weights=dict(payload.get("source_weights") or {}),
        notes=list(payload.get("notes") or []),
        person_identity_anchors=list(payload.get("person_identity_anchors") or []),
        polymarket_hints=copy.deepcopy(payload.get("polymarket_hints")),
        jobs_queries=list(payload.get("jobs_queries") or []),
        podcast_channels=list(payload.get("podcast_channels") or []),
        person_run=bool(payload.get("person_run", False)),
    )


GITHUB_REPO_COUNTERS = frozenset({"stars", "open_issues"})
_MAX_REPORT_COUNT = int(sys.float_info.max)


def _saved_repo_count(value: object) -> int | Decimal | None:
    """Parse a whole count without rounding older string or float encodings."""
    if type(value) is int:
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value >= 0 and value.is_integer() else None
    if not isinstance(value, str):
        return None
    try:
        count = Decimal(value)
    except InvalidOperation:
        return None
    if count.is_finite() and count >= 0 and count == count.to_integral_value():
        return count
    return None


def github_repo_count(value: object) -> int | None:
    """Return an exact count within the range supported by numeric report consumers."""
    count = _saved_repo_count(value)
    if count is None or count > _MAX_REPORT_COUNT:
        return None
    return int(count)


def engagement_value(item: SourceItem, field: str) -> Any:
    """Read a metric for reporting while preserving its original archive representation."""
    value = item.engagement.get(field) if isinstance(item.engagement, dict) else None
    if item.source == "github" and field in GITHUB_REPO_COUNTERS:
        return github_repo_count(value)
    return value


def source_item_from_dict(payload: dict[str, Any]) -> SourceItem:
    meta = dict(payload.get("metadata") or {})
    engagement = dict(payload.get("engagement") or {})
    if payload["source"] == "github":
        for key in GITHUB_REPO_COUNTERS.intersection(engagement):
            if _saved_repo_count(engagement[key]) is None:
                del engagement[key]
        if GITHUB_REPO_COUNTERS.isdisjoint(engagement):
            meta.pop("repo_counts_observed_at", None)
            meta.pop("repo_counts_observed_on", None)
    return SourceItem(
        item_id=payload["item_id"],
        source=payload["source"],
        title=payload["title"],
        body=payload.get("body") or "",
        url=payload.get("url") or "",
        author=payload.get("author"),
        container=payload.get("container"),
        published_at=payload.get("published_at"),
        date_confidence=payload.get("date_confidence") or "low",
        engagement=engagement,
        relevance_hint=float(_first_non_none(payload.get("relevance_hint"), 0.5)),
        why_relevant=payload.get("why_relevant") or "",
        snippet=payload.get("snippet") or "",
        metadata=meta,
        local_relevance=_first_non_none(payload.get("local_relevance"), meta.get("local_relevance")),
        freshness=_first_non_none(payload.get("freshness"), meta.get("freshness")),
        engagement_score=_first_non_none(payload.get("engagement_score"), meta.get("engagement_score")),
        source_quality=_first_non_none(payload.get("source_quality"), meta.get("source_quality")),
        local_rank_score=_first_non_none(payload.get("local_rank_score"), meta.get("local_rank_score")),
    )


def candidate_from_dict(payload: dict[str, Any]) -> Candidate:
    meta = dict(payload.get("metadata") or {})
    stars = meta.get("github_stars")
    if isinstance(stars, dict):
        meta["github_stars"] = {
            repo: count for repo, count in stars.items() if _saved_repo_count(count) is not None
        }
    return Candidate(
        candidate_id=payload["candidate_id"],
        item_id=payload["item_id"],
        source=payload["source"],
        title=payload["title"],
        url=payload.get("url") or "",
        snippet=payload.get("snippet") or "",
        subquery_labels=list(payload.get("subquery_labels") or []),
        native_ranks={key: int(value) for key, value in (payload.get("native_ranks") or {}).items()},
        local_relevance=float(_first_non_none(payload.get("local_relevance"), 0.0)),
        freshness=int(_first_non_none(payload.get("freshness"), 0)),
        engagement=payload.get("engagement"),
        source_quality=float(_first_non_none(payload.get("source_quality"), 0.0)),
        rrf_score=float(_first_non_none(payload.get("rrf_score"), 0.0)),
        sources=list(payload.get("sources") or []),
        source_items=[source_item_from_dict(item) for item in payload.get("source_items") or []],
        rerank_score=float(payload["rerank_score"]) if payload.get("rerank_score") is not None else None,
        final_score=float(_first_non_none(payload.get("final_score"), 0.0)),
        explanation=payload.get("explanation"),
        fun_score=float(payload["fun_score"]) if payload.get("fun_score") is not None else None,
        fun_explanation=payload.get("fun_explanation"),
        cluster_id=payload.get("cluster_id"),
        metadata=meta,
    )


def cluster_from_dict(payload: dict[str, Any]) -> Cluster:
    return Cluster(
        cluster_id=payload["cluster_id"],
        title=payload["title"],
        candidate_ids=list(payload.get("candidate_ids") or []),
        representative_ids=list(payload.get("representative_ids") or []),
        sources=list(payload.get("sources") or []),
        score=float(_first_non_none(payload.get("score"), 0.0)),
        uncertainty=payload.get("uncertainty"),
    )


def _source_status_from_dict(payload: dict[str, Any]) -> dict[str, "SourceOutcome"]:
    """Rebuild the per-source outcome map shared by every report
    deserializer, so the SourceOutcome reconstruction cannot drift between
    them."""
    return {
        source: SourceOutcome(
            source=outcome.get("source") or source,
            state=outcome["state"],
            items_returned=int(outcome.get("items_returned") or 0),
            attempted=bool(outcome.get("attempted", True)),
            detail=outcome.get("detail"),
            lane_failure_state=outcome.get("lane_failure_state"),
            at=outcome.get("at") or _utc_now(),
            fix_hint=outcome.get("fix_hint"),
        )
        for source, outcome in (payload.get("source_status") or {}).items()
    }


def report_from_dict(payload: dict[str, Any]) -> Report:
    return Report(
        topic=payload["topic"],
        range_from=payload["range_from"],
        range_to=payload["range_to"],
        generated_at=payload["generated_at"],
        provider_runtime=provider_runtime_from_dict(payload["provider_runtime"]),
        query_plan=query_plan_from_dict(payload["query_plan"]),
        clusters=[cluster_from_dict(item) for item in payload.get("clusters") or []],
        ranked_candidates=[candidate_from_dict(item) for item in payload.get("ranked_candidates") or []],
        items_by_source={
            source: [source_item_from_dict(item) for item in items]
            for source, items in (payload.get("items_by_source") or {}).items()
        },
        errors_by_source=dict(payload.get("errors_by_source") or {}),
        source_status=_source_status_from_dict(payload),
        freshness_verdicts=[
            FreshnessVerdict(
                claim_id=item["claim_id"],
                candidate_id=item["candidate_id"],
                claim=item["claim"],
                source=item["source"],
                source_item_id=item["source_item_id"],
                verdict=item["verdict"],
                checked_at=item["checked_at"],
                source_url=item.get("source_url") or "",
                source_timestamp=item.get("source_timestamp"),
                evidence_url=item.get("evidence_url") or "",
                evidence_timestamp=item.get("evidence_timestamp"),
                original_value=item.get("original_value"),
                current_value=item.get("current_value"),
                detail=item.get("detail"),
            )
            for item in (payload.get("freshness_verdicts") or [])
            if isinstance(item, dict)
        ],
        warnings=list(payload.get("warnings") or []),
        artifacts=dict(payload.get("artifacts") or {}),
        library_context=[
            LibraryContext(
                topic=str(item.get("topic") or ""),
                published_date=str(item.get("published_date") or ""),
                headline=str(item.get("headline") or ""),
                summary=str(item.get("summary") or ""),
                source_kind=(
                    "store" if item.get("source_kind") == "store" else "brief"
                ),
            )
            for item in (payload.get("library_context") or [])
            if isinstance(item, dict)
        ],
        drill_of=payload.get("drill_of"),
    )


def candidate_sources(candidate: Candidate) -> list[str]:
    if candidate.sources:
        return candidate.sources
    return [candidate.source] if candidate.source else []


def candidate_has_corpus(candidate: Candidate) -> bool:
    return (
        candidate.source == "corpus"
        or "corpus" in candidate.sources
        or any(item.source == "corpus" for item in candidate.source_items)
    )


def report_has_corpus(report: Report) -> bool:
    return (
        "corpus" in report.source_status
        or bool(report.items_by_source.get("corpus"))
        or any(candidate_has_corpus(candidate) for candidate in report.ranked_candidates)
        or any("corpus" in cluster.sources for cluster in report.clusters)
        or bool(partition_freshness_verdicts(report, {"corpus"})[1])
    )


def drill_has_corpus_context(report: Report) -> bool:
    return bool(
        (report.drill_of or "drill_context" in report.artifacts or "drill_history" in report.artifacts)
        and report_has_corpus(report)
    )


def candidate_source_label(candidate: Candidate) -> str:
    sources = candidate_sources(candidate)
    return ", ".join(sources) if sources else "unknown"


def candidate_out_of_window(candidate: Candidate) -> bool:
    """True when every dated item behind this candidate falls outside the window.

    Window membership is derived from the actual ``published_at`` date compared
    to the run's ``range_from``/``range_to`` (stored in candidate.metadata by
    fusion.weighted_rrf). Some adapters provide ``date_confidence="high"`` for
    old dates, so relying solely on adapter-provided confidence is insufficient.

    Candidates with no dated item at all are not treated as out of window — an
    unknown date is a coverage gap, not a stale item.
    """
    start = dates.parse_date(candidate.metadata.get("range_from"))
    end = dates.parse_date(candidate.metadata.get("range_to"))
    if start is not None and end is not None:
        start_day, end_day = start.date(), end.date()
        has_dated_evidence = False
        for item in candidate.source_items:
            # Comment search can date the evidence even when the thread has no date.
            for value in (item.published_at, (item.metadata or {}).get("matched_comment_date")):
                parsed = dates.parse_date(value)
                if parsed is not None:
                    has_dated_evidence = True
                    if start_day <= parsed.date() <= end_day:
                        return False
        return has_dated_evidence

    dated = [item for item in candidate.source_items if item.published_at]
    return bool(dated) and all(item.date_confidence != "high" for item in dated)


def candidate_best_published_at(candidate: Candidate) -> str | None:
    return max(
        (item.published_at for item in candidate.source_items if item.published_at),
        default=None,
    )


def candidate_primary_item(candidate: Candidate) -> SourceItem | None:
    if not candidate.source_items:
        return None
    for item in candidate.source_items:
        if item.source == candidate.source:
            return item
    return candidate.source_items[0]


AGENT_EXPORT_SCHEMA_VERSION = "1.4"


def partition_freshness_verdicts(
    report: Report, excluded: set[str],
) -> tuple[list[FreshnessVerdict], list[FreshnessVerdict]]:
    if not report.freshness_verdicts:
        return [], []
    excluded_urls = {
        item.url
        for items in report.items_by_source.values()
        for item in items
        if item.url and item.source.lower() in excluded
    }
    excluded_urls.update(
        item.url
        for candidate in report.ranked_candidates
        for item in candidate.source_items
        if item.url and item.source.lower() in excluded
    )
    public, private = [], []
    for verdict in report.freshness_verdicts:
        urls = (verdict.source_url, verdict.evidence_url)
        if verdict.source.lower() in excluded or any(url in excluded_urls for url in urls):
            private.append(verdict)
        elif "corpus" in excluded and (
            any(url.lower().startswith("corpus://") for url in urls)
            or verdict.detail == "Newer corpus item disagrees"
        ):
            private.append(verdict)
        else:
            public.append(verdict)
    return public, private


def _artifact_matches_source(key: str, source: str) -> bool:
    """Match artifact keys by exact name or delimiter-bounded token segment."""
    return re.search(rf"(?:^|[_\-]){re.escape(source)}(?:$|[_\-])", key.lower()) is not None


def without_sources(report: Report, excluded_sources: set[str]) -> Report:
    """Return a deep-copied report with private source evidence removed.

    This is the publication boundary used by agent JSON, hosted HTML, and
    future outbound surfaces. Cluster titles are rebuilt when a removed item
    participated so text derived from a private representative cannot survive
    after its candidate is gone.
    """
    excluded = {source.lower() for source in excluded_sources}
    if not excluded:
        return copy.deepcopy(report)
    private_drill = "corpus" in excluded and drill_has_corpus_context(report)
    clean = copy.deepcopy(report)
    public_verdicts, _ = partition_freshness_verdicts(clean, excluded)
    clean.items_by_source = {
        source: items
        for source, items in clean.items_by_source.items()
        if source.lower() not in excluded
    }
    clean.errors_by_source = {
        source: detail
        for source, detail in clean.errors_by_source.items()
        if source.lower() not in excluded
    }
    clean.source_status = {
        source: outcome
        for source, outcome in clean.source_status.items()
        if source.lower() not in excluded
    }
    clean.query_plan.source_weights = {
        source: weight
        for source, weight in clean.query_plan.source_weights.items()
        if source.lower() not in excluded
    }
    rebuilt_subqueries: list[SubQuery] = []
    for subquery in clean.query_plan.subqueries:
        remaining_sources = [
            source for source in subquery.sources if source.lower() not in excluded
        ]
        if remaining_sources:
            rebuilt_subqueries.append(
                SubQuery(
                    label=subquery.label,
                    search_query=subquery.search_query,
                    ranking_query=subquery.ranking_query,
                    sources=remaining_sources,
                    weight=subquery.weight,
                )
            )
    clean.query_plan.subqueries = rebuilt_subqueries

    kept_candidates: list[Candidate] = []
    removed_candidate_ids: set[str] = set()
    rehomed_candidate_ids: set[str] = set()
    for candidate in clean.ranked_candidates:
        had_source_items = bool(candidate.source_items)
        removed_items = [
            item for item in candidate.source_items if item.source.lower() in excluded
        ]
        surviving_items = [
            item for item in candidate.source_items if item.source.lower() not in excluded
        ]
        if (had_source_items and not surviving_items) or (
            not had_source_items and candidate.source.lower() in excluded
        ):
            removed_candidate_ids.add(candidate.candidate_id)
            continue

        candidate.source_items = surviving_items
        if candidate.source.lower() in excluded:
            primary = surviving_items[0]
            candidate.item_id = primary.item_id
            candidate.source = primary.source
            candidate.title = primary.title
            candidate.url = primary.url
            candidate.snippet = primary.snippet or primary.body
            candidate.explanation = None
            candidate.fun_explanation = None
            rehomed_candidate_ids.add(candidate.candidate_id)
        elif removed_items and surviving_items and candidate.snippet:
            removed_texts = {
                text
                for item in removed_items
                for text in (item.snippet, item.body)
                if text
            }
            if candidate.snippet in removed_texts:
                primary = candidate_primary_item(candidate)
                candidate.snippet = (primary.snippet or primary.body) if primary else ""

        filtered_sources = [
            source for source in candidate.sources if source.lower() not in excluded
        ]
        if not filtered_sources and surviving_items:
            filtered_sources = list(dict.fromkeys(item.source for item in surviving_items))
        elif (
            (surviving_items or candidate.sources)
            and candidate.source
            and candidate.source.lower() not in {s.lower() for s in filtered_sources}
        ):
            filtered_sources = [candidate.source, *filtered_sources]
        candidate.sources = filtered_sources
        candidate.native_ranks = {
            key: rank
            for key, rank in candidate.native_ranks.items()
            if key.rsplit(":", 1)[-1].lower() not in excluded
        }
        provenance = candidate.metadata.get("provenance")
        if isinstance(provenance, list):
            candidate.metadata["provenance"] = [
                entry
                for entry in provenance
                if not (
                    isinstance(entry, dict)
                    and str(entry.get("source") or "").lower() in excluded
                )
            ]
        kept_candidates.append(candidate)
    clean.ranked_candidates = kept_candidates
    candidate_by_id = {
        candidate.candidate_id: candidate for candidate in clean.ranked_candidates
    }

    kept_clusters: list[Cluster] = []
    title_invalidated_ids = removed_candidate_ids | rehomed_candidate_ids
    for cluster in clean.clusters:
        original_ids = list(cluster.candidate_ids)
        cluster.candidate_ids = [
            candidate_id for candidate_id in original_ids if candidate_id in candidate_by_id
        ]
        if not cluster.candidate_ids:
            continue
        cluster.representative_ids = [
            candidate_id
            for candidate_id in cluster.representative_ids
            if candidate_id in candidate_by_id
        ] or [cluster.candidate_ids[0]]
        cluster.sources = sorted({
            source
            for candidate_id in cluster.candidate_ids
            for source in candidate_sources(candidate_by_id[candidate_id])
            if source.lower() not in excluded
        })
        if private_drill or any(candidate_id in title_invalidated_ids for candidate_id in original_ids):
            cluster.title = candidate_by_id[cluster.representative_ids[0]].title
        kept_clusters.append(cluster)
    clean.clusters = kept_clusters
    clean.freshness_verdicts = [
        verdict
        for verdict in public_verdicts
        if verdict.candidate_id in candidate_by_id
    ]
    for key in list(clean.artifacts):
        if any(_artifact_matches_source(key, source) for source in excluded):
            del clean.artifacts[key]
    if private_drill:
        clean.drill_of = None
        clean.artifacts.pop("drill_context", None)
        clean.artifacts.pop("drill_history", None)
        # Older cached drill plans can mix private titles into public queries.
        clean.query_plan.subqueries = []
    return clean


DISCOVERY_EXPORT_SCHEMA_VERSION = "1.1"


_GITHUB_OUTCOME_LABELS = {
    "merged": "PR merged",
    "closed_unmerged": "PR closed unmerged",
    "unmerged": "PR unmerged as of",
    "no_merge_recorded": "PR with no recorded merge",
    "issue_closed": "Issue closed",
    "issue": "Issue",
    "pull_request": "Pull request",
}


def github_search_item(candidate: Candidate) -> SourceItem | None:
    """Return the issue or PR whose URL the report actually cites."""
    if candidate.source != "github" or not candidate.url:
        return None
    return next((item for item in candidate.source_items
                 if item.source == "github" and item.url == candidate.url
                 and isinstance((item.metadata or {}).get("github_search_outcome"), dict)), None)


def github_search_status(item: SourceItem | None) -> str:
    outcome = (item.metadata or {}).get("github_search_outcome") if item else None
    if not isinstance(outcome, dict):
        return ""
    state = outcome.get("state")
    label = _GITHUB_OUTCOME_LABELS.get(state) if isinstance(state, str) else None
    if not label or state in ("issue", "pull_request", "no_merge_recorded"):
        return label or ""
    when = dates.parse_date(outcome.get("date"))
    if not when:
        return ""
    status = f"{label} {when.date()}"
    actor = item.metadata.get("github_merge_actor")
    if state == "merged" and isinstance(actor, dict) and actor.get("date") == when.date().isoformat():
        login = actor.get("login")
        if isinstance(login, str) and re.fullmatch(r"[A-Za-z0-9_-]+(?:\[bot\])?", login):
            bot_label = " (bot)" if actor.get("is_bot") and not login.endswith("[bot]") else ""
            return f"{status} by {login}{bot_label}"
    return status


def github_review_evidence(item: SourceItem | None) -> tuple[str, str, str] | None:
    """Return the review citation saved for this submission, including its original verdict."""
    review = (item.metadata or {}).get("github_review") if item else None
    if not isinstance(review, dict) or not all(
        isinstance(review.get(key), str) and review[key] for key in ("author", "date", "state", "excerpt", "url")
    ):
        return None
    if not re.fullmatch(re.escape(item.url) + r"#pullrequestreview-[0-9]+", review["url"]):
        return None
    label = f"Review by {review['author']} ({review['state']}, {review['date']})"
    return label, review["excerpt"], review["url"]


def _agent_summary(candidate: Candidate) -> str:
    search_item = github_search_item(candidate)
    primary = search_item or candidate_primary_item(candidate)
    summary = (
        candidate.snippet
        or (primary.snippet if primary else "")
        or candidate.explanation
        or (primary.body if primary else "")
    )
    if search_item:
        body = search_item.metadata.get("github_search_body")
        comments = search_item.metadata.get("top_comments")
        if isinstance(body, str) and isinstance(comments, (list, tuple)):
            discussion = []
            for comment in comments[:3]:
                if not isinstance(comment, dict):
                    continue
                excerpt = str(comment.get("excerpt") or "").strip()
                if not excerpt:
                    continue
                author = " ".join(str(comment.get("author") or "").split())
                label = f"Comment by {author}" if author else "Comment"
                url = comment.get("url")
                if isinstance(url, str) and re.fullmatch(
                    re.escape(search_item.url) + r"#issuecomment-[0-9]+", url
                ):
                    discussion.append(f"{label}: {excerpt} — {url}")
                else:
                    discussion.append(f"{label}: {excerpt}")
            if discussion:
                summary = "\n".join(part for part in [body, *discussion] if part)
        if review := github_review_evidence(search_item):
            label, excerpt, url = review
            summary = "\n".join(filter(None, [summary, f"{label}: {excerpt} — {url}"]))
    status = github_search_status(search_item)
    if status and summary:
        return f"{status}. {summary}"
    return status or summary


def _agent_engagement(candidate: Candidate) -> dict[str, float | int]:
    primary = candidate_primary_item(candidate)
    if primary is None:
        return {}
    engagement = dict(primary.engagement)
    if primary.source == "github":
        for field in GITHUB_REPO_COUNTERS.intersection(engagement):
            count = github_repo_count(engagement[field])
            if count is None:
                del engagement[field]
            else:
                engagement[field] = count
    return engagement


_HEADLINE_ENGAGEMENT_FIELDS_BY_SOURCE = {
    "digg": ("postCount",),
    "podcasts": ("views",),
    "reddit": ("score",),
    "stocktwits": ("likes", "reshares"),
    "youtube": ("views",),
}


def is_summable_engagement_field(source: str, field: str) -> bool:
    """True when ``field`` may be added up across a source's items.

    Counters are additive; a score or rank says something about one item
    and is not, except where it is the source's headline counter (Reddit's
    ``score`` is its upvote count).
    """
    return _is_counter_field(field) or field in _HEADLINE_ENGAGEMENT_FIELDS_BY_SOURCE.get(source, ())


def _is_counter_field(field: str) -> bool:
    normalized = field.lower()
    return not (
        # Author-reach and position/score metadata, not per-item engagement.
        normalized in {"rank", "rating", "score", "trustscore", "followers", "subscribers"}
        or normalized.endswith(("_rank", "_score", "_ratio", "_rate", "_followers"))
    )


def _headline_engagement(candidate: Candidate) -> int | float:
    """Return the primary item's largest native engagement counter."""
    engagement = _agent_engagement(candidate)
    preferred_fields = _HEADLINE_ENGAGEMENT_FIELDS_BY_SOURCE.get(candidate.source, ())
    preferred_values = [
        engagement[field]
        for field in preferred_fields
        if isinstance(engagement.get(field), (int, float))
        and not isinstance(engagement[field], bool)
    ]
    if preferred_values:
        return max(preferred_values)

    values = [
        value
        for field, value in engagement.items()
        if _is_counter_field(field)
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    ]
    return max(values, default=0)


def _window_days(report: Report) -> int:
    start = datetime.fromisoformat(report.range_from).date()
    end = datetime.fromisoformat(report.range_to).date()
    return max(0, (end - start).days)


def _agent_generated_at(value: str) -> str:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return value
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def to_agent_export(
    report: Report,
    *,
    corpus_in_export: bool | None = None,
) -> dict[str, Any]:
    """Serialize a report to the stable, versioned agent JSON contract.

    Local corpus evidence is private by default. Callers must opt in explicitly
    either with ``corpus_in_export=True`` or the CLI-populated report artifact.
    """
    if corpus_in_export is None:
        corpus_in_export = bool(report.artifacts.get("corpus_in_export"))
    if not corpus_in_export:
        report = without_sources(report, {"corpus"})
    candidates = {candidate.candidate_id: candidate for candidate in report.ranked_candidates}
    cluster_by_candidate: dict[str, int] = {}
    cluster_by_id: dict[str, int] = {}
    exported_clusters: list[dict[str, Any]] = []

    for index, cluster in enumerate(report.clusters):
        cluster_by_id[cluster.cluster_id] = index
        for candidate_id in cluster.candidate_ids:
            cluster_by_candidate.setdefault(candidate_id, index)
        representative = next(
            (candidates[candidate_id] for candidate_id in cluster.representative_ids if candidate_id in candidates),
            None,
        )
        engagement_total = sum(
            _headline_engagement(candidates[candidate_id])
            for candidate_id in cluster.candidate_ids
            if candidate_id in candidates
        )
        exported_clusters.append(
            {
                "title": cluster.title,
                "summary": _agent_summary(representative) if representative else "",
                "sources": list(cluster.sources),
                "engagement_total": (
                    int(engagement_total)
                    if isinstance(engagement_total, float) and engagement_total.is_integer()
                    else engagement_total
                ),
            }
        )

    results: list[dict[str, Any]] = []
    for candidate in report.ranked_candidates:
        primary = candidate_primary_item(candidate)
        cluster_index = cluster_by_id.get(candidate.cluster_id or "")
        if cluster_index is None:
            cluster_index = cluster_by_candidate.get(candidate.candidate_id)
        results.append(
            _drop_none(
                {
                    "candidate_id": candidate.candidate_id,
                    "title": candidate.title,
                    "source": candidate.source,
                    "url": candidate.url,
                    "published_at": primary.published_at if primary else None,
                    "summary": _agent_summary(candidate),
                    "engagement": _agent_engagement(candidate),
                    "relevance_score": round(
                        max(0.0, min(1.0, candidate.final_score / 100.0)),
                        4,
                    ),
                    "cluster": cluster_index,
                }
            )
        )

    return {
        "schema_version": AGENT_EXPORT_SCHEMA_VERSION,
        "query": report.topic,
        "generated_at": _agent_generated_at(report.generated_at),
        "window_days": _window_days(report),
        "source_status": {
            source: outcome.state
            for source, outcome in sorted(report.source_status.items())
        },
        "freshness_verdicts": [
            _drop_none(asdict(verdict)) for verdict in report.freshness_verdicts
        ],
        "clusters": exported_clusters,
        "results": results,
        "usage": report.artifacts.get("usage"),
    }


# Discovery nominations handoff bundle (leg 1 of the three-command
# host-judged protocol). The bundle serializes the FULL judge pool losslessly
# so leg 2 can recompute floor/velocity/entity-token disambiguation exactly
# as an in-memory run would. Bump the version on any incompatible change to
# the bundle shape; the handoff reader rejects other versions outright.
DISCOVERY_NOMINATIONS_SCHEMA_VERSION = "1.0"
DISCOVERY_NOMINATIONS_KIND = "discovery-nominations"

# Pending-report contract (leg 2 -> leg 3 of the host-judged protocol). Leg 2
# persists the floored/folded/ranked report plus the per-topic angle inputs;
# leg 3 rebuilds the report from it and never re-runs anything. Bump the
# version on any incompatible change; the handoff reader rejects others.
DISCOVERY_PENDING_SCHEMA_VERSION = "1.0"
DISCOVERY_PENDING_KIND = "discovery-pending"


def discovery_topic_from_dict(payload: dict[str, Any]) -> DiscoveryTopic:
    """Parse one serialized DiscoveryTopic back (to_dict drops None fields,
    so every optional field restores through its dataclass default)."""
    return DiscoveryTopic(
        rank=int(payload["rank"]),
        name=payload["name"],
        why_spiking=payload.get("why_spiking") or "",
        momentum=payload.get("momentum") or "building",
        velocity_score=float(_first_non_none(payload.get("velocity_score"), 0.0)),
        sources=list(payload.get("sources") or []),
        engagement_by_source={
            str(source): dict(metrics)
            for source, metrics in (payload.get("engagement_by_source") or {}).items()
            if isinstance(metrics, dict)
        },
        command=payload.get("command") or "",
        evidence_urls=list(payload.get("evidence_urls") or []),
        top_comment=payload.get("top_comment"),
        corroboration_count=int(payload.get("corroboration_count") or 0),
        podcast_angle=payload.get("podcast_angle"),
        x_article_angle=payload.get("x_article_angle"),
        previously_surfaced_count=int(payload.get("previously_surfaced_count") or 0),
        last_surfaced=payload.get("last_surfaced"),
        covered=bool(payload.get("covered")),
    )


def discovery_report_from_dict(payload: dict[str, Any]) -> DiscoveryReport:
    """Rebuild a DiscoveryReport from its ``to_dict`` form (the pending-report
    round trip the finalize leg performs; mirrors ``report_from_dict``)."""
    plan = payload.get("plan") or {}
    return DiscoveryReport(
        domain=payload.get("domain") or "",
        range_from=payload["range_from"],
        range_to=payload["range_to"],
        generated_at=payload["generated_at"],
        plan=DiscoveryPlan(
            domain=plan.get("domain") or "",
            category=plan.get("category"),
            subreddits=list(plan.get("subreddits") or []),
            sources=list(plan.get("sources") or []),
        ),
        topics=[
            discovery_topic_from_dict(topic)
            for topic in payload.get("topics") or []
        ],
        source_status=_source_status_from_dict(payload),
        warnings=list(payload.get("warnings") or []),
        outcome=payload.get("outcome") or "ok",
        weak_signal=payload.get("weak_signal"),
    )


def nomination_to_dict(nomination: Any) -> dict[str, Any]:
    """Serialize a nominate-stage Nomination to a plain dict.

    Duck-typed on the Nomination fields (name, seed_score, items, summary,
    junk_shape, worthiness) because the dataclass lives in ``pipeline``,
    which this module must not import. Seed items serialize through
    ``to_dict`` so the full evidence set round-trips losslessly.
    """
    return {
        "name": nomination.name,
        "seed_score": nomination.seed_score,
        "summary": nomination.summary,
        "junk_shape": bool(nomination.junk_shape),
        "worthiness": nomination.worthiness,
        "items": [to_dict(item) for item in nomination.items],
    }


def nomination_kwargs_from_dict(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse a serialized nomination back to Nomination constructor kwargs.

    Returns kwargs rather than an instance because the Nomination dataclass
    lives in ``pipeline``, which this module must not import; the caller
    (``discovery_handoff``) constructs ``pipeline.Nomination(**kwargs)``.
    """
    return {
        "name": payload["name"],
        "seed_score": float(_first_non_none(payload.get("seed_score"), 0.0)),
        "items": [source_item_from_dict(item) for item in payload.get("items") or []],
        "summary": payload.get("summary") or "",
        "junk_shape": bool(payload.get("junk_shape")),
        "worthiness": (
            float(payload["worthiness"])
            if payload.get("worthiness") is not None
            else None
        ),
    }


def to_discovery_export(report: DiscoveryReport) -> dict[str, Any]:
    """Serialize discovery output without changing the normal agent contract."""
    start = datetime.fromisoformat(report.range_from).date()
    end = datetime.fromisoformat(report.range_to).date()
    return {
        "schema_version": DISCOVERY_EXPORT_SCHEMA_VERSION,
        "kind": "discovery",
        "domain": report.domain,
        "generated_at": _agent_generated_at(report.generated_at),
        "window_days": max(0, (end - start).days),
        "source_status": {
            source: outcome.state
            for source, outcome in sorted(report.source_status.items())
        },
        "feeds": {
            "category": report.plan.category,
            "subreddits": list(report.plan.subreddits),
            "sources": list(report.plan.sources),
        },
        "results": [
            {
                "rank": topic.rank,
                "topic": topic.name,
                "why_spiking": topic.why_spiking,
                "momentum": topic.momentum,
                "velocity_score": topic.velocity_score,
                "sources": list(topic.sources),
                "engagement": topic.engagement_by_source,
                "command": topic.command,
                "evidence_urls": list(topic.evidence_urls),
                "top_comment": topic.top_comment,
                "corroboration_count": topic.corroboration_count,
                "podcast_angle": topic.podcast_angle,
                "x_article_angle": topic.x_article_angle,
                "previously_surfaced_count": topic.previously_surfaced_count,
                "last_surfaced": topic.last_surfaced,
                "covered": topic.covered,
            }
            for topic in report.topics
        ],
        "warnings": list(report.warnings),
        "outcome": report.outcome,
        "weak_signal": report.weak_signal,
    }
