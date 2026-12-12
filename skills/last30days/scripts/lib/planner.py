"""LLM-first query planning with deterministic guards for risky queries."""

from __future__ import annotations

import copy
import json
import math
import re
import unicodedata
from collections import Counter
from contextlib import nullcontext
from dataclasses import replace
from threading import Event

from . import (
    categories, competitors, entity_extract, http, jobs_story, log, podcasts, polymarket, providers, query, relevance,
    schema,
)

# Hebrew Unicode block: U+0590–U+05FF
_HEBREW_RE = re.compile(r'[\u0590-\u05FF]')

DISCOVERY_SOURCE_ORDER = ("reddit", "hackernews", "digg", "x")

# Installed/opted-in lanes that can be backfilled into a host plan.
HOST_PLAN_BACKFILL_SOURCES = (
    "podcasts",
    "digg",
    "arxiv",
    "techmeme",
    "news_rss",
    "bluesky",
    "truthsocial",
    "stocktwits",
    "linkedin",
    "dripstack",
    "devto",
    "v2ex",
    "juejin",
    "telegram",
    "trustpilot",
)


def detect_language(text: str) -> str | None:
    """Return 'he' if the text contains Hebrew characters, else None."""
    return 'he' if _HEBREW_RE.search(text) else None


def build_discovery_plan(
    domain: str,
    *,
    available_sources: list[str] | None = None,
    subreddits: list[str] | None = None,
) -> schema.DiscoveryPlan:
    """Resolve a domain to the existing category-peer community feeds.

    An empty domain is global trending: sweep every river feed's own hot list
    (r/all, HN front page, Digg) with no category scoping. Keyword-driven
    sources (X, Techmeme, arXiv - none of which expose a river/front-page
    lane) sit out of the global nominate stage and join per-topic at the
    enrichment pass, where every nomination gets a full research run.
    """
    normalized_domain = " ".join(domain.split())
    if not normalized_domain:
        resolved = [
            subreddit.removeprefix("r/").strip()
            for subreddit in (subreddits or ["all"])
            if subreddit.strip()
        ]
        allowed = set(DISCOVERY_SOURCE_ORDER if available_sources is None else available_sources)
        allowed.discard("x")
        sources = [source for source in DISCOVERY_SOURCE_ORDER if source in allowed]
        if not sources:
            raise ValueError("No listing sources are available for global trending")
        return schema.DiscoveryPlan(
            domain="",
            category=None,
            subreddits=resolved or ["all"],
            sources=sources,
        )

    category = categories.detect_category(normalized_domain)
    candidate_subreddits = list(subreddits or categories.peer_subs_for(category))
    seen_subreddits: set[str] = set()
    resolved_subreddits: list[str] = []
    for subreddit in candidate_subreddits:
        normalized_subreddit = subreddit.removeprefix("r/").strip()
        key = normalized_subreddit.lower()
        if not normalized_subreddit or key in seen_subreddits:
            continue
        seen_subreddits.add(key)
        resolved_subreddits.append(normalized_subreddit)
    # The curated map intentionally stays small. Keep discovery's keyless floor
    # for uncategorized domains by sweeping r/all and applying domain relevance
    # during normalization instead of inventing a second category resolver.
    if not resolved_subreddits:
        resolved_subreddits = ["all"]

    allowed = set(DISCOVERY_SOURCE_ORDER if available_sources is None else available_sources)
    sources = [source for source in DISCOVERY_SOURCE_ORDER if source in allowed]
    if not sources:
        raise ValueError(f"No listing sources are available for {normalized_domain!r}")

    return schema.DiscoveryPlan(
        domain=normalized_domain,
        category=category,
        subreddits=resolved_subreddits,
        sources=sources,
    )

ALLOWED_INTENTS = {
    "factual",
    "product",
    "concept",
    "opinion",
    "how_to",
    "comparison",
    "breaking_news",
    "prediction",
}
ALLOWED_CLUSTER_MODES = {"none", "story", "workflow", "market", "debate"}

QUICK_SOURCE_PRIORITY = {
    "factual": ["hackernews", "reddit", "x", "xquik", "youtube"],
    "product": ["jobs", "youtube", "reddit", "x", "xquik", "tiktok"],
    "concept": ["hackernews", "reddit", "x", "xquik", "youtube"],
    "opinion": ["reddit", "x", "xquik", "youtube", "hackernews"],
    "how_to": ["youtube", "reddit", "x", "xquik", "hackernews"],
    "comparison": ["reddit", "x", "xquik", "hackernews", "youtube"],
    "breaking_news": ["x", "xquik", "reddit", "hackernews", "youtube", "polymarket"],
    "prediction": ["polymarket", "x", "xquik", "hackernews", "reddit", "youtube"],
}
SOURCE_PRIORITY = {
    "factual": ["hackernews", "reddit", "x", "youtube", "podcasts"],
    "product": ["jobs", "youtube", "podcasts", "reddit", "x", "tiktok", "hackernews"],
    "concept": ["hackernews", "reddit", "x", "youtube", "podcasts"],
    "opinion": ["reddit", "x", "stocktwits", "dripstack", "youtube", "podcasts", "hackernews"],
    "how_to": ["youtube", "podcasts", "reddit", "x", "hackernews"],
    "comparison": ["reddit", "x", "hackernews", "youtube", "podcasts"],
    "breaking_news": ["x", "stocktwits", "reddit", "hackernews", "youtube", "podcasts", "polymarket"],
    "prediction": ["polymarket", "stocktwits", "dripstack", "x", "hackernews", "reddit", "youtube", "podcasts"],
}
SOURCE_LIMITS = {
    "quick": {
        "factual": 2,
        "product": 2,
        "concept": 2,
        "opinion": 2,
        "how_to": 2,
        "comparison": 2,
        "breaking_news": 2,
        "prediction": 2,
    },
    # "default" intentionally absent: all available sources are searched
    # at default depth. Fusion and reranking handle quality. quick mode
    # uses tight budgets above for latency.
}
INTENT_SOURCE_EXCLUSIONS: dict[str, set[str]] = {
    "concept": {"polymarket"},
    "how_to": {"polymarket"},
}
SOURCE_CAPABILITIES = {
    "reddit": {"discussion", "social"},
    "x": {"discussion", "social"},
    "xquik": {"discussion", "social"},
    "youtube": {"video", "video_longform", "discussion"},
    "podcasts": {"video", "video_longform", "discussion"},
    "tiktok": {"video", "video_shortform", "social"},
    "instagram": {"video", "video_shortform", "social"},
    "hackernews": {"discussion", "link"},
    "devto": {"discussion", "link", "reference"},
    "v2ex": {"discussion"},
    "juejin": {"discussion", "link", "reference"},
    "bluesky": {"discussion", "social"},
    "truthsocial": {"discussion", "social"},
    "linkedin": {"discussion", "social"},
    "polymarket": {"market"},
    "stocktwits": {"social", "market", "finance_social"},
    "dripstack": {"reference", "analysis", "link"},
    "digg": {"discussion", "social", "link"},
    "arxiv": {"reference", "analysis", "link"},
    "techmeme": {"discussion", "link", "reference"},
    "news_rss": {"discussion", "link", "reference"},
    "trustpilot": {"reference", "company_signal", "social"},
    "amazon": {"reference", "company_signal", "product_signal"},
    "meta_ads": {"reference", "company_signal", "product_signal"},
    "xiaohongshu": {"video", "video_shortform", "social"},
    "telegram": {"discussion", "social"},
    "github": {"discussion", "link"},
    "grounding": {"web", "reference", "link"},
    "perplexity": {"web", "reference", "analysis"},
    "jobs": {"jobs", "company_signal", "link"},
    "corpus": {"reference", "analysis"},
}
KNOWN_SOURCES: frozenset[str] = frozenset(SOURCE_CAPABILITIES) | {
    "threads",
    "pinterest",
    "linkedin_profile",
}


def _is_identity_anchor(anchor: object) -> bool:
    return isinstance(anchor, str) and re.search(r"\w", anchor) is not None


POLYMARKET_HINT_KINDS = ("team", "company", "person", "product", "other")
POLYMARKET_HINT_RELATIONS = ("player", "person", "product")
POLYMARKET_HINT_CAP = polymarket.HINT_CAP
POLYMARKET_HINT_NAME_MAX = 80


def _hint_name(value: object) -> str | None:
    if isinstance(value, str) and value.strip() and len(value.strip()) <= POLYMARKET_HINT_NAME_MAX:
        return value.strip()
    return None


def polymarket_hints(value: object) -> dict | None:
    """Validate and normalize a plan's ``polymarket_hints``.

    Returns None when absent; raises ValueError naming the bad part otherwise.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("polymarket_hints must be an object with kind, aliases, related")
    unknown = sorted(set(value) - {"kind", "aliases", "related"})
    if unknown:
        raise ValueError(f"polymarket_hints has unknown fields {unknown}")
    hints: dict = {}
    kind = value.get("kind")
    if kind is not None:
        if not isinstance(kind, str) or kind.strip().casefold() not in POLYMARKET_HINT_KINDS:
            raise ValueError(
                f"polymarket_hints.kind must be one of {', '.join(POLYMARKET_HINT_KINDS)}"
            )
        hints["kind"] = kind.strip().casefold()
    aliases = value.get("aliases", [])
    if (
        not isinstance(aliases, list)
        or len(aliases) > POLYMARKET_HINT_CAP
        or not all(_hint_name(alias) for alias in aliases)
    ):
        raise ValueError(
            f"polymarket_hints.aliases must be an array of at most {POLYMARKET_HINT_CAP} "
            f"non-empty strings of up to {POLYMARKET_HINT_NAME_MAX} characters"
        )
    hints["aliases"] = [_hint_name(alias) for alias in aliases]
    related = value.get("related", [])
    if (
        not isinstance(related, list)
        or len(related) > POLYMARKET_HINT_CAP
        or not all(
            isinstance(entry, dict)
            and set(entry) <= {"name", "relation"}
            and _hint_name(entry.get("name"))
            and isinstance(entry.get("relation"), str)
            and entry["relation"].strip().casefold() in POLYMARKET_HINT_RELATIONS
            for entry in related
        )
    ):
        raise ValueError(
            f"polymarket_hints.related must be an array of at most {POLYMARKET_HINT_CAP} "
            "{name, relation} objects with relation one of "
            + ", ".join(POLYMARKET_HINT_RELATIONS)
        )
    hints["related"] = [
        {"name": _hint_name(entry["name"]), "relation": entry["relation"].strip().casefold()}
        for entry in related
    ]
    return hints


def validate_external_plan(raw: dict) -> None:
    """Validate explicit-plan structure before permissive sanitization.

    Enum-like metadata stays permissive because direct pipeline callers rely on
    the sanitizer to canonicalize those values.
    """
    if not isinstance(raw, dict):
        raise ValueError("top-level plan must be an object")
    for field in ("intent", "freshness_mode", "cluster_mode", "subqueries"):
        if field not in raw:
            raise ValueError(f"missing required field '{field}'")
    for field in ("intent", "freshness_mode", "cluster_mode"):
        if not isinstance(raw[field], str) or not raw[field].strip():
            raise ValueError(f"field '{field}' must be a non-empty string")

    anchors = raw.get("person_identity_anchors", [])
    if not isinstance(anchors, list) or not all(_is_identity_anchor(a) for a in anchors):
        raise ValueError("person_identity_anchors must be an array of non-empty strings")
    polymarket_hints(raw.get("polymarket_hints"))

    raw_pod_channels = raw.get("podcast_channels")
    if raw_pod_channels is not None:
        if not isinstance(raw_pod_channels, list) or not all(
            isinstance(ch, str) and ch.strip() for ch in raw_pod_channels
        ):
            raise ValueError("podcast_channels must be an array of non-empty YouTube @handles or UC channel IDs")
        valid_pod_ch, invalid_pod_ch = podcasts.parse_podcast_channels(
            raw_pod_channels, cap=podcasts.MAX_PODCAST_CHANNELS + 1,
        )
        if invalid_pod_ch:
            raise ValueError(
                "podcast_channels contains invalid YouTube handle/channel ID(s): "
                + ", ".join(invalid_pod_ch)
            )
        if len(valid_pod_ch) > podcasts.MAX_PODCAST_CHANNELS:
            raise ValueError(
                f"podcast_channels accepts at most {podcasts.MAX_PODCAST_CHANNELS} entries"
            )

    omit_sources = raw.get("omit_sources", [])
    if not isinstance(omit_sources, list) or not all(
        isinstance(source, str) and source in HOST_PLAN_BACKFILL_SOURCES
        for source in omit_sources
    ):
        raise ValueError(
            "omit_sources must be an array of source names eligible for host-plan backfill: "
            + ", ".join(HOST_PLAN_BACKFILL_SOURCES)
        )
    omitted = set(omit_sources)

    source_weights = raw.get("source_weights")
    if source_weights is not None and not isinstance(source_weights, dict):
        raise ValueError("field 'source_weights' must be an object when provided")
    for source, weight in (source_weights or {}).items():
        if (
            not isinstance(source, str)
            or not source.strip()
            or isinstance(weight, bool)
            or not isinstance(weight, (int, float))
        ):
            raise ValueError("field 'source_weights' must map source names to numbers")
    subqueries = raw["subqueries"]
    if not isinstance(subqueries, list) or not subqueries:
        raise ValueError("field 'subqueries' must be a non-empty array")
    for index, subquery in enumerate(subqueries):
        if not isinstance(subquery, dict):
            raise ValueError(f"subqueries[{index}] must be an object")
        for field in ("search_query", "ranking_query"):
            if not isinstance(subquery.get(field), str) or not subquery[field].strip():
                raise ValueError(f"subqueries[{index}].{field} must be a non-empty string")
        sources = subquery.get("sources")
        if not isinstance(sources, list) or not sources or not all(
            isinstance(source, str) and source.strip() for source in sources
        ):
            raise ValueError(f"subqueries[{index}].sources must be a non-empty string array")
        if overlap := omitted.intersection(sources):
            raise ValueError(
                f"omit_sources conflicts with subqueries[{index}].sources: "
                + ", ".join(sorted(overlap))
            )
        weight = subquery.get("weight")
        if weight is not None and (
            isinstance(weight, bool) or not isinstance(weight, (int, float))
        ):
            raise ValueError(f"subqueries[{index}].weight must be a number when provided")


DEFAULT_INTENT_CAPABILITIES = {
    "comparison": {"discussion", "video", "web", "reference", "social", "link", "market"},
    "how_to": {"discussion", "video", "web", "reference", "link"},
}


class DrillTargetError(ValueError):
    """Raised when a follow-up target cannot be resolved to a report cluster."""

    def __init__(self, target: str, clusters: list[schema.Cluster]) -> None:
        candidates = ", ".join(
            f"{index}. {cluster.title}"
            for index, cluster in enumerate(clusters, start=1)
        ) or "(no clusters in the cached report)"
        super().__init__(f"No cluster matched {target!r}. Available clusters: {candidates}")


def _drill_cluster_text(report: schema.Report, cluster: schema.Cluster) -> str:
    candidates = {candidate.candidate_id: candidate for candidate in report.ranked_candidates}
    parts = [cluster.title]
    for candidate_id in cluster.candidate_ids:
        candidate = candidates.get(candidate_id)
        if candidate:
            parts.extend((candidate.title, candidate.snippet))
    return " ".join(part for part in parts if part)


def resolve_drill_clusters(report: schema.Report, target: str) -> list[schema.Cluster]:
    """Resolve a 1-based cluster index or fuzzy title/entity description."""
    cleaned = target.strip()
    numeric = re.fullmatch(r"(?:cluster\s*)?#?(\d+)", cleaned, flags=re.IGNORECASE)
    if numeric:
        index = int(numeric.group(1))
        if 1 <= index <= len(report.clusters):
            return [report.clusters[index - 1]]
        raise DrillTargetError(target, report.clusters)

    target_entities = entity_extract.extract_text_entities(cleaned)
    scored: list[tuple[float, schema.Cluster]] = []
    for cluster in report.clusters:
        cluster_text = _drill_cluster_text(report, cluster)
        title_score = relevance.token_overlap_relevance(cleaned, cluster.title)
        body_score = relevance.token_overlap_relevance(cleaned, cluster_text)
        entity_score = entity_extract.entity_overlap(
            target_entities,
            entity_extract.extract_text_entities(cluster_text),
        )
        score = max(title_score, (0.75 * body_score) + (0.25 * entity_score))
        scored.append((score, cluster))

    scored.sort(key=lambda entry: entry[0], reverse=True)
    if not scored or scored[0][0] < 0.35:
        raise DrillTargetError(target, report.clusters)
    return [scored[0][1]]


def build_drill_plan(
    report: schema.Report,
    target: str,
    *,
    clusters: list[schema.Cluster] | None = None,
) -> schema.QueryPlan:
    """Build a deep follow-up plan limited to the matched clusters' sources."""
    matched = clusters or resolve_drill_clusters(report, target)
    candidates = {candidate.candidate_id: candidate for candidate in report.ranked_candidates}

    sources: list[str] = []
    for cluster in matched:
        for source in cluster.sources:
            if source and source not in sources:
                sources.append(source)
        for candidate_id in cluster.candidate_ids:
            candidate = candidates.get(candidate_id)
            if not candidate:
                continue
            for source in schema.candidate_sources(candidate):
                if source and source not in sources:
                    sources.append(source)
    cluster_titles: list[str] = []
    representative_titles: list[str] = []
    for cluster in matched:
        cluster_titles.append(cluster.title)
        for candidate_id in cluster.representative_ids:
            candidate = candidates.get(candidate_id)
            if candidate:
                representative_titles.append(candidate.title)

    if schema.report_has_corpus(report):
        public_titles, public_sources = _public_drill_evidence(matched, candidates)
        if public_titles:
            # A cached cluster title may have come from a private representative.
            cluster_titles = public_titles[:1]
            representative_titles = public_titles[1:]
            sources = list(dict.fromkeys(
                [source for source in sources if source == "corpus" or source in public_sources]
                + public_sources
            ))
        else:
            sources = ["corpus"] if "corpus" in sources else []

    if not sources:
        raise DrillTargetError(target, report.clusters)

    entity_counts: Counter[str] = Counter()
    for title in [*cluster_titles, *representative_titles]:
        entity_counts.update(entity_extract.extract_text_entities(title))
    queries: list[str] = []
    for query_text in [
        " ".join(cluster_titles),
        " ".join(entity for entity, _ in entity_counts.most_common(8)),
        *representative_titles,
    ]:
        query_text = " ".join(query_text.split()).strip()
        if query_text and query_text.lower() not in {item.lower() for item in queries}:
            queries.append(query_text)
        if len(queries) == 3:
            break

    subqueries = [
        schema.SubQuery(
            label=f"drill-{index}",
            search_query=search_query,
            ranking_query=(
                "What deeper evidence, firsthand discussion, comments, and transcripts "
                f"explain {search_query}?"
            ),
            sources=list(sources),
            weight=1.0 if index == 1 else 0.85,
        )
        for index, search_query in enumerate(queries, start=1)
    ]
    return schema.QueryPlan(
        intent=report.query_plan.intent,
        freshness_mode=report.query_plan.freshness_mode,
        cluster_mode=report.query_plan.cluster_mode,
        raw_topic=report.topic,
        person_identity_anchors=list(report.query_plan.person_identity_anchors),
        person_run=report.query_plan.person_run,
        polymarket_hints=copy.deepcopy(report.query_plan.polymarket_hints),
        subqueries=subqueries,
        source_weights={
            source: report.query_plan.source_weights.get(source, 1.0)
            for source in sources
        },
        notes=[
            "drill-mode",
            "drill-targets:" + ",".join(cluster.cluster_id for cluster in matched),
        ],
    )


def _public_drill_evidence(
    clusters: list[schema.Cluster],
    candidates: dict[str, schema.Candidate],
) -> tuple[list[str], list[str]]:
    titles: list[str] = []
    sources: list[str] = []
    for cluster in clusters:
        for candidate_id in dict.fromkeys([*cluster.representative_ids, *cluster.candidate_ids]):
            candidate = candidates.get(candidate_id)
            if candidate is None:
                continue
            if schema.candidate_has_corpus(candidate):
                # A fused candidate can retain public members even when its
                # chosen title or snippet belongs to a local file.
                for item in candidate.source_items:
                    if item.source and item.source != "corpus" and item.title.strip():
                        titles.append(item.title)
                        sources.append(item.source)
            elif candidate.title.strip() and schema.candidate_sources(candidate):
                titles.append(candidate.title)
                sources.extend(schema.candidate_sources(candidate))
    return titles, list(dict.fromkeys(sources))


def plan_query(
    *,
    topic: str,
    available_sources: list[str],
    requested_sources: list[str] | None,
    depth: str,
    provider: providers.ReasoningClient | None,
    model: str | None,
    context: str = "",
    internal_subrun: bool = False,
    deadline: float | None = None,
    cancel: Event | None = None,
) -> schema.QueryPlan:
    """Create a query plan. Comparison queries with extractable entities use a
    deterministic plan; other intents prefer the configured reasoning provider.

    internal_subrun: when True, suppress the LAW 7 "No --plan passed" stderr
    warning. LAW 7 targets the hosting-reasoning-model path; competitor
    fan-out sub-runs are engine-internal and the warning is a false positive
    there. Default False preserves the warning on every user-facing invocation
    that ends on the deterministic fallback, including a failed internal
    planner. On a detected agent host the CLI stops a plan-less research run
    before this is reached, apart from its documented exemptions and the
    ``LAST30DAYS_ALLOW_ENGINE_PLAN`` override (``last30days._law7_host_plan_gate``).
    """
    if _should_force_deterministic_plan(topic):
        return _fallback_plan(
            topic,
            available_sources,
            requested_sources,
            depth,
            note="deterministic-comparison-plan",
        )
    prompt = _build_prompt(topic, available_sources, requested_sources, depth)
    if context:
        prompt += f"\n\nCurrent context (from web search): {context}"
    if provider and model:
        try:
            budget = (
                provider.request_budget(deadline, cancel, attempts=2)
                if deadline is not None else nullcontext()
            )
            with budget:
                raw = provider.generate_json(model, prompt)
            plan = _sanitize_plan(
                raw, topic, available_sources, requested_sources, depth,
            )
            if plan.subqueries:
                return plan
        except (ValueError, KeyError, json.JSONDecodeError, OSError, http.HTTPError) as exc:
            import sys
            print(f"[Planner] LLM planning failed, using deterministic fallback: {type(exc).__name__}: {exc}", file=sys.stderr)
            # A failed internal planner (e.g. HTTP 402, no credits) degrades
            # the run exactly like having none, and the host may not be
            # detectable, so the LAW 7 reminder applies here too.
            if not internal_subrun:
                _print_law7_reminder()
            return _fallback_plan(
                topic, available_sources, requested_sources, depth,
                note=f"fallback-plan (LLM error: {type(exc).__name__})",
            )
    # No --plan was passed and no engine-internal provider is configured.
    # The deterministic fallback path produces weaker plans than either the
    # --plan path or the engine-internal LLM planner path. Surface this so
    # the HOSTING reasoning model (Claude Code, Codex, Hermes, Gemini, etc.)
    # realizes it is supposed to generate the plan itself and pass --plan.
    # The word "provider" in engine messages refers to the engine's INTERNAL
    # planner credentials - NOT a prerequisite the caller needs. If you are
    # the hosting reasoning model, YOU are the provider. LAW 7 / 2026-04-19
    # Hermes Agent Use Cases failure mode.
    if not internal_subrun:
        _print_law7_reminder()
    return _fallback_plan(topic, available_sources, requested_sources, depth)


def _print_law7_reminder() -> None:
    import sys
    print(
        "[Planner] No --plan passed. If you are the reasoning model hosting "
        "this skill (Claude Code, Codex, Hermes, Gemini, or any agent runtime), "
        "YOU ARE the planner: generate a JSON query plan yourself and pass it "
        "via --plan. You do not need an API key or credentials; you ARE the "
        "LLM. The deterministic fallback below is the headless/cron path only. "
        "See LAW 7 in SKILL.md and Step 0.75 in references/research-runbook.md "
        "for the plan schema.",
        file=sys.stderr,
    )


def _build_prompt(
    topic: str,
    available_sources: list[str],
    requested_sources: list[str] | None,
    depth: str,
) -> str:
    requested = ", ".join(requested_sources or ["auto"])
    available = ", ".join(available_sources)
    return f"""
You are the query planner for a live last-30-days research pipeline.

Topic: {topic}
Depth: {depth}
Available sources: {available}
Requested sources: {requested}

Return JSON only with this shape:
{{
  "intent": "factual|product|concept|opinion|how_to|comparison|breaking_news|prediction",
  "freshness_mode": "strict_recent|balanced_recent|evergreen_ok",
  "cluster_mode": "none|story|workflow|market|debate",
  "source_weights": {{"source_name": 0.0}},
  "subqueries": [
    {{
      "label": "short label",
      "search_query": "keyword style query for search APIs",
      "ranking_query": "natural language rewrite for reranking",
      "sources": ["reddit", "x", "grounding"],
      "weight": 1.0
    }}
  ],
  "person_identity_anchors": [],
  "notes": ["optional short notes"]
}}

Rules:
- for a collision-prone person, preserve specific company/organization identity anchors explicitly supplied in the topic in person_identity_anchors; for an organization whose first word also names other people or things, use its full name (["Pace Capital"]), never a topic plus a search descriptor ("Stripe payments"); otherwise use []; never invent affiliations or use the shared name/generic role as an anchor
- emit 1 to 5 subqueries (how_to/opinion/product/breaking_news intents benefit from 4-5; factual/concept from 2)
- every subquery must include both search_query and ranking_query
- sources must be drawn from Available sources only
- use cluster_mode=none for factual or many how-to queries
- use strict_recent for breaking news and most predictions
- use debate for comparison/opinion, market for prediction, workflow for how_to, story for breaking_news
- ENABLEMENT: when the topic asks how to make a named tool or agent control, operate, drive, automate, or use a computer, browser, desktop, laptop, screen, or phone ("X control my computer", "get X to use my browser"), use intent=how_to and cluster_mode=workflow, never comparison. Emit 4-5 subqueries that find what gives the named tool that capability: its own built-in route, plus third-party MCP servers, CLIs, browser or desktop automation tools, and extensions it can use. Keep the named tool in two or three search_query strings, and make at least one search_query capability-only without the named tool (e.g. 'computer use MCP server', 'browser automation CLI agent').
- search_query should be concise and keyword-heavy
- ranking_query should read like a natural-language question
- preserve exact proper nouns and entity strings from the topic
- NEVER include temporal phrases in search_query: no 'last 30 days', 'recent', month names, year numbers
- NEVER include meta-research phrases: no 'news', 'updates', 'public appearances', 'latest developments'
- NO SEARCH SMUGGLING: never put a guessed answer, price, number, sentiment, verdict, or winner into search_query or ranking_query unless the topic states it. Search the topic, not the conclusion you expect (e.g. 'seattle therapist hourly rates', not 'seattle therapists $250').
- INTENT-MODIFIER HANDLING: when the topic contains one of {{use cases, use case, workflows, workflow, examples, tutorial, tutorials, review, reviews, comparison, applications, in practice, production, production use, how i use}}, STRIP that phrase from every search_query (keep its meaning in ranking_query). Emit 4-5 paraphrased subqueries that each express the intent differently (e.g., 'production', 'workflow OR pipeline', 'review OR experience', 'vs COMPETITOR', 'community discussion'). Broad retrieval, narrow ranking. This was the 2026-04-19 Hermes Agent Use Cases failure mode: the planner echoed "hermes agent use cases" as a literal search string and returned near-zero results because nobody posts that exact phrase.
- DO NOT quote the user's full topic verbatim in search_query. Quote only multi-word proper nouns like "Hermes Agent", "Claude Code", "Nous Research". Bare keywords OR'd together retrieve more than exact-phrase searches.
- search_query should match how content is TITLED on platforms
- GitHub (Issues/PRs) is best for engineering, developer tools, and open source topics: 'kanye west bully' not 'kanye west album news March 2026'
""".strip()


def _sanitize_source_weights(
    raw_weights: object,
    *,
    available: set[str],
    requested: set[str],
    eligible_sources: list[str],
    topic: str,
    intent_hint: str,
    depth: str,
) -> dict[str, float]:
    recognized_sources = KNOWN_SOURCES | available
    recognized_raw_positive: list[float] = []
    explicit_weights: dict[str, float] = {}
    if isinstance(raw_weights, dict):
        for source, weight in raw_weights.items():
            # Skip unknown/typo source keys so they neither join the plan nor
            # trigger normalized-weight detection; real disabled sources still
            # count in recognized_raw_positive.
            if source not in recognized_sources or isinstance(weight, bool):
                continue
            try:
                numeric = float(weight)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(numeric):
                continue
            if numeric > 0:
                recognized_raw_positive.append(numeric)
            if source in available and (not requested or source in requested):
                explicit_weights[source] = numeric
    source_weights = dict(explicit_weights)
    if not source_weights:
        source_weights = _default_source_weights(_infer_intent(topic), eligible_sources)
    # Preserve the base weight of 1.0 for raw unnormalized boost maps (e.g.
    # {"reddit": 3.0} keeps Reddit's 3:1 boost over an unweighted source), and
    # use the mean of the filtered eligible weights whenever either the filtered
    # weights or the recognized raw plan weights already sum to ~1.0 so omitted
    # or backfilled sources sit at the planned mean even when a real planned
    # source is disabled.
    basis_weights = explicit_weights if explicit_weights else source_weights
    positive_basis = [weight for weight in basis_weights.values() if weight > 0]
    normalized_filtered = (
        len(positive_basis) >= 2 and abs(sum(positive_basis) - 1.0) <= 0.05
    )
    normalized_recognized_raw = (
        bool(explicit_weights)
        and len(recognized_raw_positive) >= 2
        and abs(sum(recognized_raw_positive) - 1.0) <= 0.05
    )
    if positive_basis and (normalized_filtered or normalized_recognized_raw):
        default_weight = sum(positive_basis) / len(positive_basis)
    else:
        default_weight = 1.0
    for source in eligible_sources:
        weight = default_weight * 0.6 if source == "news_rss" else default_weight
        source_weights.setdefault(source, weight)
    if intent_hint in DEFAULT_INTENT_CAPABILITIES and depth != "quick":
        for source in _default_sources_for_intent(intent_hint, eligible_sources):
            weight = default_weight * 0.6 if source == "news_rss" else default_weight
            source_weights.setdefault(source, weight)
    return _normalize_weights(source_weights)


def _sanitize_plan(
    raw: dict,
    topic: str,
    available_sources: list[str],
    requested_sources: list[str] | None,
    depth: str,
    *,
    honor_plan_sources: bool = False,
) -> schema.QueryPlan:
    intent_hint = str(raw.get("intent") or _infer_intent(topic)).strip()
    if intent_hint not in ALLOWED_INTENTS:
        intent_hint = _infer_intent(topic)
    # The LLM planner reads "best X to control my computer" as a comparison
    # and plans a strict-recent debate about X. An enablement topic without an
    # explicit comparison is a how-to; an explicit --plan keeps its intent.
    enablement_override = (
        not honor_plan_sources
        and intent_hint != "how_to"
        and _is_enablement(topic)
        and _infer_intent(topic) == "how_to"
    )
    if enablement_override:
        intent_hint = "how_to"
    requested = set(requested_sources or [])
    available = set(available_sources)
    eligible_sources = [
        source for source in available_sources
        if (not requested or source in requested)
    ]
    source_weights = _sanitize_source_weights(
        raw.get("source_weights"),
        available=available,
        requested=requested,
        eligible_sources=eligible_sources,
        topic=topic,
        intent_hint=intent_hint,
        depth=depth,
    )

    subqueries: list[schema.SubQuery] = []
    raw_subqueries = raw.get("subqueries")
    if not isinstance(raw_subqueries, list):
        raw_subqueries = []
    max_subqueries = _max_subqueries(intent_hint, topic)
    # Only usable subqueries count against the cap; an external lane can be
    # unavailable under the current configuration or source selection.
    for index, subquery in enumerate(raw_subqueries, start=1):
        if not isinstance(subquery, dict):
            continue
        raw_sources = subquery.get("sources")
        sources = [
            source for source in raw_sources
            if isinstance(source, str) and source in source_weights
        ] if isinstance(raw_sources, list) else []
        if requested:
            sources = [source for source in sources if source in requested]
        sources = list(dict.fromkeys(sources))
        if not sources:
            if honor_plan_sources:
                label = str(subquery.get("label") or f"q{index}")
                log.source_log(
                    "Planner",
                    f"Skipping external-plan subquery {label}: none of its planned "
                    "sources are available under the current source configuration.",
                    tty_only=False,
                )
                continue
            sources = list(source_weights)
        if not sources:
            continue
        search_query = subquery.get("search_query")
        ranking_query = subquery.get("ranking_query")
        if not isinstance(search_query, str) or not isinstance(ranking_query, str):
            continue
        search_query = search_query.strip()
        ranking_query = ranking_query.strip()
        if not search_query or not ranking_query:
            continue
        raw_weight = subquery.get("weight")
        try:
            weight = float(raw_weight or 1.0)
        except (TypeError, ValueError, OverflowError):
            weight = 1.0
        if not math.isfinite(weight):
            weight = 1.0
        subqueries.append(
            schema.SubQuery(
                label=str(subquery.get("label") or f"q{index}").strip() or f"q{index}",
                search_query=search_query,
                ranking_query=ranking_query,
                sources=sources,
                weight=max(0.05, weight),
            )
        )
        if len(subqueries) == max_subqueries:
            break
    if (
        depth != "quick"
        and subqueries
        and not honor_plan_sources
        and intent_hint == "how_to"
        and _is_enablement(topic)
        and not _has_capability_subquery(subqueries, _enablement_host(topic))
    ):
        subqueries.extend(_enablement_subqueries(topic, list(source_weights), start=len(subqueries) + 1)[:1])
    if depth == "quick" and subqueries:
        subqueries = subqueries[:1]
    if not subqueries:
        if honor_plan_sources:
            raise ValueError(
                "No available planned sources remain. Enable a source named in "
                "--plan or revise the plan/source configuration; no retrieval was started."
            )
        return _fallback_plan(topic, available_sources, requested_sources, depth)

    intent = intent_hint
    freshness_mode = str(raw.get("freshness_mode") or _default_freshness(intent)).strip()
    if intent == "how_to" and not honor_plan_sources:
        freshness_mode = "evergreen_ok"
    cluster_mode = str(raw.get("cluster_mode") or _default_cluster_mode(intent)).strip()
    if enablement_override:
        cluster_mode = _default_cluster_mode(intent)
    if cluster_mode not in ALLOWED_CLUSTER_MODES:
        cluster_mode = _default_cluster_mode(intent)

    # --plan input was already validated strictly; a malformed field from the
    # internal LLM planner degrades to unscoped instead of discarding its plan.
    anchors = raw.get("person_identity_anchors")
    if not isinstance(anchors, list):
        anchors = []
    try:
        hints = polymarket_hints(raw.get("polymarket_hints"))
    except ValueError:
        hints = None
    notes = raw.get("notes")
    if not isinstance(notes, list):
        notes = []
    return schema.QueryPlan(
        intent=intent,
        freshness_mode=freshness_mode,
        cluster_mode=cluster_mode,
        raw_topic=topic,
        subqueries=_normalize_subquery_weights(_unique_subquery_labels(
            _trim_subqueries_for_depth(
                subqueries,
                intent,
                depth,
                eligible_sources,
                requested_sources=requested_sources,
                honor_plan_sources=honor_plan_sources,
            )
        )),
        source_weights=source_weights,
        notes=[note.strip() for note in notes if isinstance(note, str) and note.strip()]
        + (_enablement_notes(topic) if not honor_plan_sources and intent == "how_to" and _is_enablement(topic) else []),
        person_identity_anchors=[a.strip() for a in anchors if _is_identity_anchor(a)],
        polymarket_hints=hints,
        jobs_queries=jobs_story.clean_terms(raw.get("jobs_queries")),
        podcast_channels=podcasts.parse_podcast_channels(
            raw.get("podcast_channels") if isinstance(raw.get("podcast_channels"), list) else None,
            cap=podcasts.MAX_PODCAST_CHANNELS,
        )[0],
    )


def _unique_subquery_labels(subqueries: list[schema.SubQuery]) -> list[schema.SubQuery]:
    # Retrieval, ranking, and provenance use the label as a stream key.
    reserved = {query.label for query in subqueries}
    used: set[str] = set()
    out = []
    for query in subqueries:
        if query.label in used:
            suffix = 2
            while f"{query.label}-{suffix}" in reserved:
                suffix += 1
            query = replace(query, label=f"{query.label}-{suffix}")
            reserved.add(query.label)
        used.add(query.label)
        out.append(query)
    return out


def _normalize_subquery_weights(subqueries: list[schema.SubQuery]) -> list[schema.SubQuery]:
    total = sum(subquery.weight for subquery in subqueries) or 1.0
    return [
        schema.SubQuery(
            label=subquery.label,
            search_query=subquery.search_query,
            ranking_query=subquery.ranking_query,
            sources=subquery.sources,
            weight=subquery.weight / total,
        )
        for subquery in subqueries
    ]


def _normalize_weights(weights: dict[str, float]) -> dict[str, float]:
    total = sum(max(weight, 0.0) for weight in weights.values()) or 1.0
    return {
        source: max(weight, 0.0) / total
        for source, weight in weights.items()
    }


def _trim_subqueries_for_depth(
    subqueries: list[schema.SubQuery],
    intent: str,
    depth: str,
    available_sources: list[str],
    requested_sources: list[str] | None = None,
    honor_plan_sources: bool = False,
) -> list[schema.SubQuery]:
    # At non-quick depth, expand sources: use capability routing for intents
    # that define it, or all available sources otherwise. The LLM planner may
    # assign narrow source lists; we override to let fusion decide quality.
    # Operator-supplied --plan is a contract: keep per-subquery sources.
    if depth != "quick" and not honor_plan_sources:
        expanded_sources = _default_sources_for_intent(intent, available_sources)
        # Explicit --search sources are a user override: intent routing must not drop them.
        expanded_sources += [
            source for source in available_sources
            if source in (requested_sources or []) and source not in expanded_sources
        ]
        return [
            schema.SubQuery(
                label=subquery.label,
                search_query=subquery.search_query,
                ranking_query=subquery.ranking_query,
                sources=expanded_sources,
                weight=subquery.weight,
            )
            for subquery in subqueries
        ]
    limits = SOURCE_LIMITS.get(depth)
    if not limits:
        return subqueries
    priority_table = QUICK_SOURCE_PRIORITY
    priority = priority_table.get(intent, priority_table["breaking_news"])
    limit = limits.get(intent, 3)
    ranked_sources = [source for source in priority if source in available_sources]
    if not ranked_sources:
        ranked_sources = list(available_sources)
    trimmed = []
    for subquery in subqueries:
        # Quick depth only reaches this block. Honor the plan's explicit
        # per-subquery sources: prefer priority-ranked plan sources first, then
        # append any plan sources absent from the priority table (e.g.
        # instagram). Explicit --search sources are user overrides, so they get
        # first claim on the quick slots when present. The final list remains
        # capped to the quick-depth limit.
        plan_sources = [s for s in ranked_sources if s in subquery.sources]
        for source in subquery.sources:
            if source not in plan_sources:
                plan_sources.append(source)
        if not plan_sources:
            plan_sources = ranked_sources[:limit]
        preferred_sources: list[str] = []
        if requested_sources:
            for source in requested_sources:
                if (
                    source in available_sources
                    and source in subquery.sources
                    and source not in preferred_sources
                ):
                    preferred_sources.append(source)
                    if len(preferred_sources) >= limit:
                        break
        for source in plan_sources:
            if len(preferred_sources) >= limit:
                break
            if source not in preferred_sources:
                preferred_sources.append(source)
        trimmed.append(
            schema.SubQuery(
                label=subquery.label,
                search_query=subquery.search_query,
                ranking_query=subquery.ranking_query,
                sources=preferred_sources,
                weight=subquery.weight,
            )
        )
    return trimmed


def _fallback_plan(
    topic: str,
    available_sources: list[str],
    requested_sources: list[str] | None,
    depth: str,
    note: str = "fallback-plan",
) -> schema.QueryPlan:
    intent = _infer_intent(topic)
    available_set = set(available_sources)
    if requested_sources:
        eligible = list(dict.fromkeys(
            s for s in requested_sources if s in available_set
        ))
        effective_requested: list[str] | None = eligible
    else:
        eligible = list(dict.fromkeys(available_sources))
        effective_requested = None

    # Hebrew-language topics: elevate web search (grounding) to the front of
    # the source list since Reddit/HN/GitHub are English-dominant platforms.
    # Grounding covers Ynet, Walla, Mako, N12 etc. if a web search key is set.
    # Only reorder when grounding is already eligible — never inject it into an
    # explicit --search list that omitted grounding.
    if detect_language(topic) == 'he' and 'grounding' in eligible:
        eligible = ['grounding'] + [s for s in eligible if s != 'grounding']
        if effective_requested is not None:
            effective_requested = list(eligible)

    allowed_sources = eligible
    if not allowed_sources:
        return schema.QueryPlan(
            intent=intent,
            freshness_mode=_default_freshness(intent),
            cluster_mode=_default_cluster_mode(intent),
            raw_topic=topic,
            subqueries=[],
            source_weights={},
            notes=[note] + (_enablement_notes(topic) if intent == "how_to" and _is_enablement(topic) else []),
        )
    source_weights = _default_source_weights(intent, allowed_sources)
    editor = _LEADING_VS_CODE.match(topic)
    if editor:
        # Subject extraction drops "vs" as noise. Reserve one of the six
        # words for the name, while still filtering later comparisons.
        tail = re.sub(r"^['’]s\b", "", topic[editor.end():], flags=re.I)
        # A detached hyphen would turn "Code-insiders" into an exclusion.
        tail = tail.lstrip("/-–—:;,.!?")
        core = "vs " + query.extract_core_subject(f"code {tail}", max_words=5, strip_suffixes=True)
    else:
        core = query.extract_core_subject(topic, max_words=6, strip_suffixes=True)
    base_search = _keyword_query(topic, core)
    base_ranking = _ranking_query(topic, core)

    subqueries = [schema.SubQuery(
        label="primary",
        search_query=base_search,
        ranking_query=base_ranking,
        sources=list(source_weights),
        weight=1.0,
    )]

    if depth != "quick" and intent == "comparison":
        entities = _comparison_entities(topic)
        if entities:
            for index, entity in enumerate(entities, start=1):
                subqueries.append(
                    schema.SubQuery(
                        label=f"entity-{index}",
                        search_query=entity,
                        ranking_query=f"What recent evidence from the last 30 days is most relevant to {entity} in the comparison '{topic}'?",
                        sources=list(source_weights),
                        weight=0.65,
                    )
                )
    elif depth != "quick" and intent == "prediction":
        subqueries.append(
            schema.SubQuery(
                label="odds",
                search_query=f"{base_search} odds forecast",
                ranking_query=f"What are the current odds, forecasts, or market signals about {topic}?",
                sources=[source for source in source_weights if source in {"polymarket", "grounding", "x", "reddit"}] or list(source_weights),
                weight=0.7,
            )
        )
    elif depth != "quick" and intent == "breaking_news":
        subqueries.append(
            schema.SubQuery(
                label="reaction",
                search_query=f"{base_search} reaction update",
                ranking_query=f"What new reactions or follow-up reporting from the last 30 days matter for {topic}?",
                sources=[source for source in source_weights if source in {"x", "reddit", "grounding", "hackernews"}] or list(source_weights),
                weight=0.7,
            )
        )

    if depth != "quick" and intent == "how_to" and _is_enablement(topic):
        subqueries.extend(_enablement_subqueries(topic, list(source_weights)))

    # Intent-modifier fanout: when topic contains a phrase like "use cases",
    # "workflows", "examples", "review" (see _INTENT_MODIFIER_PATTERNS),
    # paraphrase the intent across 3 extra subqueries rather than echoing
    # the literal phrase. Fixes 2026-04-19 Hermes Agent Use Cases failure.
    # Excluded for comparison/prediction since those already have dedicated
    # fanout (entity-per-subquery / odds).
    if depth != "quick" and intent not in {"comparison", "prediction"} and _has_intent_modifier(topic):
        subqueries.extend(_intent_modifier_subqueries(topic, core, base_search, source_weights))

    return schema.QueryPlan(
        intent=intent,
        freshness_mode=_default_freshness(intent),
        cluster_mode=_default_cluster_mode(intent),
        raw_topic=topic,
        subqueries=_normalize_subquery_weights(
            _trim_subqueries_for_depth(
                subqueries[:_max_subqueries(intent, topic)],
                intent,
                depth,
                list(source_weights),
                requested_sources=effective_requested,
            )
        ),
        source_weights=_normalize_weights(source_weights),
        notes=[note] + (_enablement_notes(topic) if intent == "how_to" and _is_enablement(topic) else []),
    )


_SLASH_COMPARISON = re.compile(r"\b[A-Z][a-z]{2,}(?:/[A-Z][a-z]{2,})+\b")
_LEADING_VS_CODE = re.compile(r"^\s*vs\.?\s+code\b", re.I)


# Plan notes marking a topic that asks how to give a named tool (the host) a
# capability. Rerank reads them to keep capability-only search results, which
# name the tool that delivers the capability rather than the host, out of the
# entity cap.
ENABLEMENT_NOTE = "enablement"
ENABLEMENT_HOST_NOTE = "enablement-host:"
_HOST_FILLER = frozenset(
    "a an the best top good which what how to can i we get make let have that "
    "who is are for my your our some any".split()
)
_GENERIC_HOST = frozenset("ai agent agents bot bots tool tools app apps assistant llm model".split())

_DEVICE = r"(?:my|the|your|our)\s+(?:own\s+)?(?:computer|mac|pc|desktop|laptop|browser|screen|phone|terminal)s?\b"
# Mirrors the hosted service worker's detect_enablement_intent.
# A tool acting on a device the person owns: "grok bot control my computer",
# "agent that automates the browser". Plain "use the browser" is ordinary use.
_ENABLEMENT_TARGET_RE = re.compile(
    r"\b(?P<verb>control(?:s|ling)?|operat(?:e|es|ing)|automat(?:e|es|ing))\s+" + _DEVICE,
    re.IGNORECASE,
)
# A named tool made to act on the device: "get claude to control my browser",
# "make chatgpt use my mac". The lookahead keeps people and idioms out, as in
# "let my kid use the phone", "make kids use the computer", "make sure I use".
_ENABLEMENT_AGENT_RE = re.compile(
    r"\b(?:get|make|let|have)\s+"
    r"(?!(?:to|me|us|them|you|sure|my|your|our|his|her|their|the\s+most|kids?|children|teens?|users?|people|customers?|employees?|students?|staff|team)\b)"
    r"[\w.-]+(?:\s+[\w.-]+){0,2}?\s+(?:to\s+)?"
    r"(?P<verb>control(?:s|ling)?|operat(?:e|es|ing)|drives?|automat(?:e|es|ing)|uses?)\s+" + _DEVICE,
    re.IGNORECASE,
)
# Asking for news about device control is not asking how to enable it. Bare
# "latest" or "released" stays allowed: "get the latest Claude to use my mac".
_ENABLEMENT_NEWS_RE = re.compile(
    r"\b(?:news|headlines?|announce(?:d|s|ment)|breaking"
    r"|just\s+(?:shipped|launched|released)"
    r"|(?:launch(?:ed|es)|release[sd]|unveil(?:ed|s)|ships)\s+(?:a|an|its|new)\b)",
    re.IGNORECASE,
)
# A threat as the actor ("malware controlling my browser") is a security topic.
# Only words before the verb count, so "...my browser without malware" is fine.
_ENABLEMENT_THREAT_RE = re.compile(
    r"\b(?:malware|virus(?:es)?|spyware|ransomware|trojans?|keyloggers?|rootkits?"
    r"|hack(?:ed|er|ers)|scam(?:s|mers?)?|attackers?|someone|somebody|stranger)\b",
    re.IGNORECASE,
)


def _is_enablement(topic: str) -> bool:
    """The topic asks how to give a named tool a capability, such as
    controlling the person's computer. That is a how-to, not a comparison."""
    if _ENABLEMENT_NEWS_RE.search(topic):
        return False
    for pattern in (_ENABLEMENT_TARGET_RE, _ENABLEMENT_AGENT_RE):
        for match in pattern.finditer(topic):
            if not _ENABLEMENT_THREAT_RE.search(topic, 0, match.start("verb")):
                return True
    return False


def _enablement_host(topic: str) -> str:
    """The named tool an enablement topic wants to give a capability, as one
    lowercase token ("grok" for "best Grok AI bot to control my computer"), or
    "" when the topic names no distinctive tool ("agent that automates the
    desktop")."""
    match = _ENABLEMENT_AGENT_RE.search(topic) or _ENABLEMENT_TARGET_RE.search(topic)
    if not match:
        return ""
    if match.re is _ENABLEMENT_AGENT_RE:
        words = re.findall(r"[\w.-]+", match.group(0).lower())[1:]
    else:
        words = re.findall(r"[\w.-]+", topic[: match.start()].lower())
    words = [word for word in words if word not in _HOST_FILLER]
    if not words or words[0] in _GENERIC_HOST:
        return ""
    return words[0]


def _enablement_notes(topic: str) -> list[str]:
    host = _enablement_host(topic)
    return [ENABLEMENT_NOTE] + ([f"{ENABLEMENT_HOST_NOTE}{host}"] if host else [])


def _enablement_capability_queries(topic: str) -> list[str]:
    """Capability-only searches for an enablement topic, without the named tool.

    General tools (MCP servers, agent CLIs) rarely appear in posts that name
    the host, so the plan searches for the capability itself as well.
    """
    match = _ENABLEMENT_TARGET_RE.search(topic) or _ENABLEMENT_AGENT_RE.search(topic)
    device = match.group(0).lower() if match else ""
    if "browser" in device:
        return ["browser automation MCP server", "browser automation CLI for AI agents"]
    if "phone" in device:
        return ["phone automation MCP server for AI agents", "AI agent control phone app automation"]
    if "terminal" in device:
        return ["terminal MCP server for AI agents", "AI agent shell CLI tool"]
    if "mac" in device.split():
        return ["macOS computer use MCP server", "macOS automation CLI for AI agents"]
    return ["computer use MCP server", "desktop automation CLI for AI agents"]


def _has_capability_subquery(subqueries, host: str) -> bool:
    # Must leave out the host: fusion.capability_labels ignores searches that name it.
    return any(
        re.search(r"\b(?:mcp|cli|computer[- ]use|automation)\b", sq.search_query, re.IGNORECASE)
        and not (host and re.search(rf"\b{re.escape(host)}", sq.search_query, re.IGNORECASE))
        for sq in subqueries
    )


def _enablement_subqueries(topic: str, sources: list[str], start: int = 1) -> list[schema.SubQuery]:
    return [
        schema.SubQuery(
            label=f"capability-{index}",
            search_query=search,
            ranking_query=f"Which tools, MCP servers, or CLIs give an AI agent this capability, as asked in '{topic}'?",
            sources=list(sources),
            weight=0.7,
        )
        for index, search in enumerate(_enablement_capability_queries(topic), start=start)
    ]


def _infer_intent(topic: str) -> str:
    text = topic.lower().strip()
    probe = _LEADING_VS_CODE.sub("", text)
    if re.search(r"\b(vs|versus|compare|compared to|difference between)\b", probe):
        return "comparison"
    # Slash-separated proper nouns: "React/Vue/Svelte" (not URLs, not acronyms like CI/CD or I/O)
    if not re.search(r"https?://", topic) and _SLASH_COMPARISON.search(topic):
        return "comparison"
    if re.search(r"\b(odds|predict|prediction|forecast|chance|probability|will .* win)\b", text):
        return "prediction"
    if _is_enablement(topic) or re.search(r"\b(how to|tutorial|guide|setup|step by step|deploy|install)\b", text):
        return "how_to"
    if re.search(r"\b(what is|what are|who is|who acquired|when did|parameter count|release date)\b", text):
        return "factual"
    if re.search(r"\b(thoughts on|worth it|should i|opinion|review)\b", text):
        return "opinion"
    if re.search(r"\b(latest|news|announced|just shipped|launched|released|update)\b", text):
        return "breaking_news"
    if re.search(r"\b(pricing|feature|features|best .* for|top .* for)\b", text):
        return "product"
    if re.search(r"\b(explain|concept|protocol|architecture|what does)\b", text):
        return "concept"
    if re.search(r"\b(tournament|championship|playoffs|march madness|world cup|olympics|super bowl|final four|ceremony|awards|keynote)\b", text):
        return "breaking_news"
    # Recency signals take priority when nothing more specific matched.
    if re.search(r"\b(trending|this week|right now|today|this month)\b", text):
        return "breaking_news"
    # Default changed from "breaking_news" to "concept" on 2026-04-19 after
    # the Hermes Agent Use Cases failure: unclassified topics were getting
    # strict_recent freshness, which over-weighted the last 7 days and
    # under-weighted older relevant material. "concept" defaults to
    # evergreen_ok freshness, a safer posture for unknown topics.
    return "concept"


def _default_freshness(intent: str) -> str:
    if intent in {"breaking_news", "prediction"}:
        return "strict_recent"
    if intent in {"concept", "how_to"}:
        return "evergreen_ok"
    return "balanced_recent"


def _default_cluster_mode(intent: str) -> str:
    return {
        "breaking_news": "story",
        "comparison": "debate",
        "opinion": "debate",
        "prediction": "market",
        "how_to": "workflow",
        "factual": "none",
        "product": "none",
        "concept": "none",
    }.get(intent, "none")


def _default_source_weights(intent: str, sources: list[str]) -> dict[str, float]:
    base = {source: 1.0 for source in sources}
    if "news_rss" in base:
        base["news_rss"] = 0.75 if intent == "breaking_news" else 0.55
    if intent == "prediction":
        for source, bonus in {"polymarket": 2.5, "x": 1.3}.items():
            if source in base:
                base[source] += bonus
    elif intent == "breaking_news":
        for source, bonus in {"x": 1.5, "reddit": 1.3, "hackernews": 0.8}.items():
            if source in base:
                base[source] += bonus
    elif intent == "how_to":
        for source, bonus in {"youtube": 2.0, "hackernews": 0.8}.items():
            if source in base:
                base[source] += bonus
    elif intent == "factual":
        for source, bonus in {"reddit": 0.8, "x": 0.5}.items():
            if source in base:
                base[source] += bonus
    elif intent == "product":
        for source, bonus in {"jobs": 0.8, "youtube": 0.5}.items():
            if source in base:
                base[source] += bonus
    return base


def _keyword_query(topic: str, core: str) -> str:
    """Build a search_query string for the deterministic fallback.

    Quote ONLY title-cased multi-word proper nouns ("Hermes Agent",
    "Claude Code", "Nous Research") so platform search engines preserve the
    name as a phrase. Hyphenated compounds and lowercase terms are left as
    bare keywords, which broadens retrieval instead of narrowing it.

    Prior behavior quoted the entire compound including the user's typed
    topic, producing searches like `"Hermes Agent Actual Use Cases" hermes agent actual`
    that returned near-zero matches on X and Reddit because nobody posts
    that exact phrase. See 2026-04-19 Hermes Agent Use Cases failure.
    """
    editor = _LEADING_VS_CODE.match(topic)
    if editor:
        compounds = ["VS Code", *query.extract_compound_terms(topic[editor.end():])]
    else:
        compounds = query.extract_compound_terms(topic)
    # Only quote short (2-3 word) capitalized/brand proper nouns. Hyphenated
    # compounds go unquoted so platform tokenizers can split and match.
    title_cased = [
        term for term in compounds
        if query.COMPOUND_ENTITY_PHRASE_RE.fullmatch(term)
    ]
    selected = title_cased[:2]
    quoted = " ".join(f'"{term}"' for term in selected)
    remainder = core.strip() or topic.strip()
    # Drop words already carried by a quoted phrase. Emitting both produced
    # '"Peter Steinberger" peter steinberger steipete', which reads to a
    # provider as the phrase AND each of its words again -- strictly narrower
    # than the phrase alone, and on X it degraded to a bare token conjunction
    # once the quotes were stripped downstream. Distinct tokens (here
    # "steipete") are preserved.
    if selected and remainder:
        phrase_words = {
            word.lower()
            for term in selected
            for word in term.split()
        }
        remainder = " ".join(
            word for word in remainder.split()
            if word.strip('"').lower() not in phrase_words
        )
    keywords = [quoted.strip(), remainder.strip()]
    return " ".join(part for part in keywords if part).strip()


def _ranking_query(topic: str, core: str) -> str:
    if topic.strip().endswith("?"):
        return topic.strip()
    if core and core.lower() != topic.lower():
        return f"What recent evidence from the last 30 days is most relevant to {topic}, especially about {core}?"
    return f"What recent evidence from the last 30 days is most relevant to {topic}?"


_TRAILING_CONTEXT = re.compile(
    r"\s+\b(?:for|in|on|at|to|with|about|from|by|during|since|after|before|using|via)\b.*$",
    re.I,
)


def _comparison_entities(topic: str, *, uncapped: bool = False) -> list[str]:
    """Split a comparison topic into entity names.

    Caps at ``competitors.COMPARISON_ENTITY_MAX`` unless ``uncapped`` (caller
    truncates and may warn about dropped entities).

    Standalone comparator tokens are syntax, including repeated tokens.
    Compact ``vs.`` separates entities only after a nonempty left entity.
    """
    if _infer_intent(topic) != "comparison":
        return []

    # "difference between X and Y" -> "X vs Y" (replace "and" only in this context)
    normalized = re.sub(
        r"\bdifference between\s+(.+?)\s+and\s+",
        r"\1 vs ",
        topic,
        flags=re.I,
    )
    normalized = re.sub(r"\b(compared to)\b", " vs ", normalized, flags=re.I)
    separator = re.compile(r"(?<!\S)(?:(?P<standalone>vs\.?|versus)(?!\S)|vs\.(?=\S))", re.I)
    editor = _LEADING_VS_CODE.match(normalized)
    start = editor.end() if editor else 0
    if not separator.search(normalized, start):
        if re.search(r"https?://", normalized):
            return []
        normalized = _SLASH_COMPARISON.sub(
            lambda match: match.group(0).replace("/", " vs "), normalized,
        )
    trim = " \t\r\n?.,:;!()[]{}\"'"
    parts = []
    part_start = 0
    for match in separator.finditer(normalized, start):
        part = normalized[part_start:match.start()].strip(trim)
        if part:
            parts.append(part)
        if part or match.group("standalone") is not None:
            part_start = match.end()
    last_part = normalized[part_start:].strip(trim)
    if last_part:
        parts.append(last_part)
    # Strip trailing context from parts ("Svelte for frontend in 2026" -> "Svelte")
    if len(parts) < 2:
        return []
    parts = [_TRAILING_CONTEXT.sub("", part).strip() or part for part in parts]
    deduped: list[str] = []
    for part in parts:
        if part and part not in deduped:
            deduped.append(part)
    if uncapped:
        return deduped
    return deduped[: competitors.COMPARISON_ENTITY_MAX]


def _should_force_deterministic_plan(topic: str) -> bool:
    return _infer_intent(topic) == "comparison" and len(_comparison_entities(topic)) >= 2


_INTENT_MODIFIER_PATTERNS = (
    "use cases", "use case", "workflows", "workflow",
    "examples", "example", "tutorial", "tutorials",
    "review", "reviews", "comparison", "applications",
    "in practice", "production use", "production",
    "how i use",
)

# Word-boundary match: a substring test treats "preview" as a "review" topic
# (and would fan out paraphrase subqueries for "Figma preview").
_INTENT_MODIFIER_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(p) for p in _INTENT_MODIFIER_PATTERNS) + r")\b"
)


def _has_intent_modifier(topic: str) -> bool:
    """Return True if the topic contains an intent modifier phrase.

    See 2026-04-19 Hermes Agent Use Cases failure: a literal "Hermes Agent
    use cases" search returns near-zero matches because nobody posts that
    exact phrase. Intent modifiers should be stripped from search_query
    and paraphrased across multiple subqueries.
    """
    return _INTENT_MODIFIER_RE.search(topic.lower()) is not None


def _intent_modifier_subqueries(
    topic: str,
    core: str,
    base_search: str,
    source_weights: dict[str, float],
) -> list[schema.SubQuery]:
    """Produce paraphrased subqueries for intent-modifier topics.

    The deterministic fallback used to echo the user's literal phrase
    (e.g., "hermes agent use cases") into every search_query. This helper
    fans out 3 extra subqueries that each express the intent differently
    so retrieval pulls a broader corpus for reranking.
    """
    entity = core or topic.strip()
    sources = list(source_weights)
    return [
        schema.SubQuery(
            label="workflows",
            search_query=f"{entity} workflow pipeline",
            ranking_query=f"What real-world workflows or pipelines are people running with {entity}?",
            sources=sources,
            weight=0.6,
        ),
        schema.SubQuery(
            label="production",
            search_query=f"{entity} production real-world",
            ranking_query=f"What production deployments or real-world use cases of {entity} are people describing?",
            sources=sources,
            weight=0.55,
        ),
        schema.SubQuery(
            label="experience",
            search_query=f"{entity} experience review",
            ranking_query=f"What hands-on experience reports or reviews of {entity} exist in the last 30 days?",
            sources=sources,
            weight=0.5,
        ),
    ]


def _max_subqueries(intent: str, topic: str | None = None) -> int:
    # how_to/opinion/product/breaking_news/prediction benefit from 4-5
    # paraphrased subqueries when the topic carries an intent modifier
    # (use cases, workflows, examples, review, etc.). See 2026-04-19
    # Hermes Agent Use Cases failure: prior cap of 3 produced near-literal
    # echoes of the topic instead of a paraphrase fanout.
    if intent == "comparison":
        # primary + one dedicated subquery per entity (up to COMPARISON_ENTITY_MAX)
        return competitors.COMPARISON_ENTITY_MAX + 1
    # Intent-modifier topics get headroom for paraphrase fanout even when
    # the intent itself is factual/concept. Without this, a "Hermes Agent
    # use cases" query (classified "concept" after the 2026-04-19 default
    # change) would be capped at 2 and drop the fanout.
    if topic and _has_intent_modifier(topic):
        return 5
    if intent in {"factual", "concept"}:
        return 2
    return 5


def _default_sources_for_intent(intent: str, available_sources: list[str]) -> list[str]:
    if intent == "how_to":
        sources = _how_to_sources(available_sources)
    else:
        target_capabilities = DEFAULT_INTENT_CAPABILITIES.get(intent)
        if not target_capabilities:
            sources = list(available_sources)
        else:
            matched = [
                source
                for source in available_sources
                if SOURCE_CAPABILITIES.get(source, set()) & target_capabilities
            ]
            sources = matched or list(available_sources)
    excluded = INTENT_SOURCE_EXCLUSIONS.get(intent, set())
    if excluded:
        filtered = [s for s in sources if s not in excluded]
        return filtered or sources
    return sources


def _how_to_sources(available_sources: list[str]) -> list[str]:
    """Pick one source per role: web/reference, video (prefer longform), discussion."""
    selected: set[str] = set()
    has_video = False
    # Order matters: web first, then longform video, generic video, discussion.
    role_capabilities = [
        {"web", "reference"},
        {"video_longform"},
        {"video"},
        {"discussion"},
    ]
    for role in role_capabilities:
        is_video_role = role & {"video", "video_longform"}
        if is_video_role and has_video:
            continue
        for source in available_sources:
            if source in selected:
                continue
            if SOURCE_CAPABILITIES.get(source, set()) & role:
                selected.add(source)
                if is_video_role:
                    has_video = True
                break
    # After core role-based selection, include remaining sources with any
    # how_to-relevant capability (video, discussion, web, reference, link).
    how_to_caps = DEFAULT_INTENT_CAPABILITIES.get("how_to", set())
    for source in available_sources:
        if source not in selected and SOURCE_CAPABILITIES.get(source, set()) & how_to_caps:
            selected.add(source)
    if not selected:
        return list(available_sources)
    return [source for source in available_sources if source in selected]
