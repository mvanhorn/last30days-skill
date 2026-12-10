"""Deterministic, source-grounded act-time freshness verification."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from . import dates, github, grounding, health, polymarket, schema, stocktwits


@dataclass(frozen=True)
class Claim:
    """A conservative, machine-verifiable claim extracted from one source item."""

    claim_id: str
    candidate_id: str
    text: str
    source: str
    source_item_id: str
    source_url: str
    source_timestamp: str | None
    datum_kind: str
    datum_key: str
    original_value: Any
    datum_market_id: str | None = None
    lead_market_id: str | None = None
    lead_market_explicit: bool = False
    has_matched_market: bool = False
    has_outcome_market_ids: bool = False


@dataclass(frozen=True)
class RefetchedDatum:
    value: Any
    url: str
    timestamp: str | None = None
    values: dict[str, Any] | None = None
    legacy_values: dict[str, Any] | None = None
    market_values: dict[str, Any] | None = None
    market_outcome_values: dict[str, dict[str, Any]] | None = None
    market_non_binary: frozenset[str] = frozenset()
    market_end_dates: dict[str, str] | None = None
    parsed_empty: bool = False
    blocked_repeats: frozenset[str] = frozenset()
    legacy_blocked_repeats: frozenset[str] | None = None


Refetcher = Callable[[schema.SourceItem | None, str], RefetchedDatum | dict[str, Any] | Any]

_STATUS_PATTERN = re.compile(
    r"\b(?P<subject>[A-Z][A-Za-z0-9&.'’/+_-]*(?:\s+[A-Z0-9][A-Za-z0-9&.'’/+_-]*){0,5})"
    r"\s+(?P<copula>is|was|remains|became|has been)\s+"
    r"(?P<status>open|closed|active|inactive|available|unavailable|"
    r"approved|rejected|launched|discontinued|online|offline)\b"
)
_STATUS_COPULA_PRIORITY = {"was": 0, "became": 1, "has been": 2, "is": 3, "remains": 3}
_DATE_ONLY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_OPPOSITE_STATUS = {
    "open": "closed",
    "closed": "open",
    "active": "inactive",
    "inactive": "active",
    "available": "unavailable",
    "unavailable": "available",
    "approved": "rejected",
    "rejected": "approved",
    "launched": "discontinued",
    "discontinued": "launched",
    "online": "offline",
    "offline": "online",
}
_REFETCHABLE_SOURCES = frozenset({"polymarket", "github", "stocktwits"})
_USABLE_SOURCE_STATES = frozenset({health.OK, schema.PARTIAL})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _claim_id(candidate_id: str, kind: str, key: str) -> str:
    digest = hashlib.sha256(f"{candidate_id}\0{kind}\0{key}".encode()).hexdigest()[:12]
    return f"claim-{digest}"


def _star_observation_time(*receipts: object) -> str | None:
    """Keep the precision of a recorded count, including older day-only observations."""
    for receipt in receipts:
        if isinstance(receipt, str) and dates.parse_date(receipt) is not None:
            return receipt.strip()
    return None


def _claim(
    grounded: grounding.GroundedClaimText,
    kind: str,
    key: str,
    value: Any,
    text: str,
    *,
    datum_market_id: str | None = None,
    lead_market_id: str | None = None,
    lead_market_explicit: bool = False,
    has_matched_market: bool = False,
    has_outcome_market_ids: bool = False,
) -> Claim:
    item = grounded.item
    timestamp = item.published_at
    if kind == "github_stars":
        timestamp = _star_observation_time(
            item.metadata.get("repo_counts_observed_at"), item.metadata.get("repo_counts_observed_on"),
        )
    return Claim(
        claim_id=_claim_id(grounded.candidate_id, kind, key),
        candidate_id=grounded.candidate_id,
        text=text,
        source=item.source,
        source_item_id=item.item_id,
        source_url=item.url,
        source_timestamp=timestamp,
        datum_kind=kind,
        datum_key=key,
        original_value=value,
        datum_market_id=datum_market_id,
        lead_market_id=lead_market_id,
        lead_market_explicit=lead_market_explicit,
        has_matched_market=has_matched_market,
        has_outcome_market_ids=has_outcome_market_ids,
    )


def extract_claims(report: schema.Report) -> list[Claim]:
    """Extract only structured numerics/dates and tightly shaped status claims."""
    claims: list[Claim] = []
    item_level_repos: set[tuple[str, str]] = set()
    for grounded in grounding.claim_source_map(report).values():
        item = grounded.item
        if item.source == "polymarket":
            lead_mid, lead_explicit, has_matched, has_outcome_mids = (
                polymarket._saved_lead_market_info(item)
            )
            outcome_pairs = item.metadata.get("outcome_prices") or []
            raw_market_ids = item.metadata.get("outcome_market_ids")
            aligned_market_ids = (
                raw_market_ids
                if isinstance(raw_market_ids, (list, tuple))
                and len(raw_market_ids) == len(outcome_pairs)
                else None
            )
            valid_pairs: list[tuple[str, float, str | None]] = []
            for idx, pair in enumerate(outcome_pairs):
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    continue
                name, value = pair
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                try:
                    numeric = float(value)
                except OverflowError:
                    continue
                if not math.isfinite(numeric):
                    continue
                key = str(name).strip()
                if not key:
                    continue
                market_id = (
                    str(aligned_market_ids[idx] or "").strip() or None
                    if aligned_market_ids is not None
                    else None
                )
                valid_pairs.append((key, numeric, market_id))
            outcome_counts = Counter(key.casefold() for key, _value, _mid in valid_pairs)
            seen_outcomes: dict[str, int] = defaultdict(int)
            for key, numeric, market_id in valid_pairs:
                normalized_key = key.casefold()
                occurrence = seen_outcomes[normalized_key]
                seen_outcomes[normalized_key] += 1
                datum_key = (
                    f"{key}\x1f{occurrence}"
                    if outcome_counts[normalized_key] > 1
                    else key
                )
                claims.append(
                    _claim(
                        grounded,
                        "polymarket_probability",
                        datum_key,
                        numeric,
                        f"{item.title}: {key} is {numeric * 100:g}%",
                        datum_market_id=market_id,
                        lead_market_id=lead_mid,
                        lead_market_explicit=lead_explicit,
                        has_matched_market=has_matched,
                        has_outcome_market_ids=has_outcome_mids,
                    )
                )
            end_date = item.metadata.get("end_date")
            if isinstance(end_date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", end_date):
                claims.append(
                    _claim(
                        grounded,
                        "polymarket_end_date",
                        "end_date",
                        end_date,
                        f"{item.title} closes {end_date}",
                        lead_market_id=lead_mid,
                        lead_market_explicit=lead_explicit,
                        has_matched_market=has_matched,
                        has_outcome_market_ids=has_outcome_mids,
                    )
                )
        elif item.source == "github":
            stars = schema.engagement_value(item, "stars")
            repo = _github_repo(item)
            if repo and stars is not None:
                item_level_repos.add((grounded.candidate_id, repo.casefold()))
                claims.append(
                    _claim(
                        grounded,
                        "github_stars",
                        "stars",
                        stars,
                        f"{repo} has {stars:,} GitHub stars",
                    )
                )
        elif item.source == "stocktwits":
            aggregate = item.metadata.get("sentiment_aggregate") or {}
            pct = aggregate.get("pct_bullish") if isinstance(aggregate, dict) else None
            symbol = str(item.metadata.get("symbol") or item.container or "").strip()
            if symbol and isinstance(pct, (int, float)) and not isinstance(pct, bool):
                claims.append(
                    _claim(
                        grounded,
                        "stocktwits_bullish_pct",
                        "pct_bullish",
                        float(pct),
                        f"StockTwits ${symbol} tagged sentiment is {float(pct):g}% bullish",
                    )
                )

        # Status assertions are accepted only when a short, explicit subject +
        # copula + status occurs in the exact candidate text tied above.
        status_text = " ".join(part for part in (grounded.title, grounded.summary) if part)
        match = _STATUS_PATTERN.search(status_text)
        if match:
            subject = match.group("subject").strip()
            status = match.group("status").lower()
            claims.append(
                _claim(
                    grounded,
                    "status_assertion",
                    subject.lower(),
                    status,
                    match.group(0),
                )
            )

    claims.extend(_candidate_star_claims(report, item_level_repos))
    return claims


def _candidate_star_claims(
    report: schema.Report,
    item_level_repos: set[tuple[str, str]],
) -> list[Claim]:
    """Emit star claims from candidate enrichment metadata.

    Star enrichment attaches ``metadata["github_stars"]`` (repo -> stars)
    after reranking, so these facts never appear on item-level engagement -
    typically the candidate's primary item is a non-GitHub source. Each repo
    becomes one repo-keyed claim unless the same candidate already claimed it
    at item level; a different candidate's item-level claim never suppresses
    this candidate's own verdict (and its inline freshness flag).
    """
    claims: list[Claim] = []
    candidates_by_id = {
        candidate.candidate_id: candidate for candidate in report.ranked_candidates
    }
    for grounded in grounding.claim_source_map(report).values():
        candidate = candidates_by_id.get(grounded.candidate_id)
        if candidate is None:
            continue
        stars_map = candidate.metadata.get("github_stars")
        if not isinstance(stars_map, dict):
            continue
        observed = candidate.metadata.get("github_stars_observed_at")
        for repo, raw_stars in sorted(stars_map.items()):
            if not isinstance(repo, str) or not re.fullmatch(r"[^/\s]+/[^/\s]+", repo):
                continue
            stars = schema.github_repo_count(raw_stars)
            if stars is None:
                continue
            if (grounded.candidate_id, repo.casefold()) in item_level_repos:
                continue
            item = grounded.item
            claims.append(
                Claim(
                    claim_id=_claim_id(grounded.candidate_id, "github_stars", repo),
                    candidate_id=grounded.candidate_id,
                    text=f"{repo} has {stars:,} GitHub stars",
                    source="github",
                    source_item_id=item.item_id,
                    source_url=f"https://github.com/{repo}",
                    source_timestamp=_star_observation_time(observed.get(repo)) if isinstance(observed, dict) else None,
                    datum_kind="github_stars",
                    datum_key=repo,
                    original_value=stars,
                )
            )
    return claims


def _github_repo(item: schema.SourceItem) -> str | None:
    if item.container and re.fullmatch(r"[^/\s]+/[^/\s]+", item.container):
        return item.container
    match = re.match(r"https?://github\.com/([^/]+/[^/#?]+)", item.url)
    return match.group(1).removesuffix(".git") if match else None


def _default_refetchers() -> dict[str, Refetcher]:
    return {
        "polymarket": polymarket.refetch_datum,
        "github": github.refetch_datum,
        "stocktwits": stocktwits.refetch_datum,
    }


def _coerce_blocked_repeats(raw: Any) -> frozenset[str]:
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(str(name).strip().casefold() for name in raw if name and str(name).strip())


def _coerce_non_binary_ids(raw: Any) -> frozenset[str]:
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(str(mid).strip() for mid in raw if mid and str(mid).strip())


def _coerce_refetched(value: RefetchedDatum | dict[str, Any] | Any, fallback_url: str) -> RefetchedDatum:
    if isinstance(value, RefetchedDatum):
        return value
    if isinstance(value, dict) and "value" in value:
        raw_legacy_blocked = value.get("legacy_blocked_repeats")
        return RefetchedDatum(
            value=value["value"],
            url=str(value.get("url") or fallback_url),
            timestamp=value.get("timestamp"),
            values=value.get("values") if isinstance(value.get("values"), dict) else None,
            legacy_values=(
                value.get("legacy_values")
                if isinstance(value.get("legacy_values"), dict)
                else None
            ),
            market_values=(
                value.get("market_values")
                if isinstance(value.get("market_values"), dict)
                else None
            ),
            market_outcome_values=(
                value.get("market_outcome_values")
                if isinstance(value.get("market_outcome_values"), dict)
                else None
            ),
            market_non_binary=_coerce_non_binary_ids(value.get("market_non_binary")),
            market_end_dates=(
                value.get("market_end_dates")
                if isinstance(value.get("market_end_dates"), dict)
                else None
            ),
            parsed_empty=bool(value.get("parsed_empty")),
            blocked_repeats=_coerce_blocked_repeats(value.get("blocked_repeats")),
            legacy_blocked_repeats=(
                _coerce_blocked_repeats(raw_legacy_blocked)
                if raw_legacy_blocked is not None
                else None
            ),
        )
    return RefetchedDatum(value=value, url=fallback_url)


def _format_verdict_value(kind: str, value: Any) -> str:
    """Format a verdict value the way the matching claim text renders it."""
    if kind == "polymarket_probability":
        try:
            return f"{float(value) * 100:g}%"
        except (TypeError, ValueError):
            return str(value)
    if kind == "stocktwits_bullish_pct":
        try:
            return f"{float(value):g}%"
        except (TypeError, ValueError):
            return str(value)
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _values_match(claim: Claim, current: Any) -> bool:
    if claim.datum_kind == "github_stars":
        return not isinstance(current, bool) and claim.original_value == current
    if claim.datum_kind == "polymarket_probability":
        try:
            return abs(float(claim.original_value) - float(current)) < 0.005
        except (TypeError, ValueError):
            return False
    if isinstance(claim.original_value, (int, float)) and isinstance(current, (int, float)):
        return float(claim.original_value) == float(current)
    return claim.original_value == current


def _item_identity(source: str, url: str | None, item_id: str) -> tuple[str, str]:
    return (source, (url or "").strip() or item_id)


def _parse_timestamp(raw: str | None) -> tuple[datetime, bool] | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = dates.parse_date(text)
    except (ValueError, TypeError, OverflowError, OSError):
        parsed = None
    if parsed is None:
        try:
            iso = datetime.fromisoformat(text)
        except ValueError:
            return None
        parsed = (
            iso.astimezone(timezone.utc)
            if iso.tzinfo is not None
            else iso.replace(tzinfo=timezone.utc)
        )
    return parsed, bool(_DATE_ONLY_RE.fullmatch(text))


def _is_strictly_newer(
    item_ts: tuple[datetime, bool],
    reference_ts: tuple[datetime, bool],
) -> bool:
    item_dt, item_date_only = item_ts
    ref_dt, ref_date_only = reference_ts
    if not item_date_only and not ref_date_only:
        return item_dt > ref_dt
    return item_dt.date() > ref_dt.date()


def _newer_status_contradiction(
    report: schema.Report,
    claim: Claim,
) -> schema.SourceItem | None:
    if not claim.source_timestamp:
        return None
    claim_ts = _parse_timestamp(claim.source_timestamp)
    if claim_ts is None:
        return None
    opposite = _OPPOSITE_STATUS.get(str(claim.original_value))
    if not opposite:
        return None
    subject_tokens = [
        token.lower()
        for token in re.findall(r"[A-Za-z0-9]+", claim.datum_key)
        if len(token) >= 3
    ]
    if not subject_tokens:
        return None
    claim_identity = _item_identity(claim.source, claim.source_url, claim.source_item_id)
    matched: list[tuple[tuple[datetime, bool], schema.SourceItem, dict[int, set[str]]]] = []
    for items in report.items_by_source.values():
        for item in items:
            if _item_identity(item.source, item.url, item.item_id) == claim_identity:
                continue
            item_ts = _parse_timestamp(item.published_at)
            if item_ts is None or not _is_strictly_newer(item_ts, claim_ts):
                continue
            text = f"{item.title} {item.snippet} {item.body}"
            statuses_by_priority: dict[int, set[str]] = defaultdict(set)
            for match in _STATUS_PATTERN.finditer(text):
                asserted_subject = [
                    token.lower()
                    for token in re.findall(r"[A-Za-z0-9]+", match.group("subject"))
                    if len(token) >= 3
                ]
                if asserted_subject == subject_tokens:
                    status = match.group("status").lower()
                    if status in {opposite, claim.original_value}:
                        priority = _STATUS_COPULA_PRIORITY[match.group("copula")]
                        statuses_by_priority[priority].add(status)
            if statuses_by_priority:
                matched.append((item_ts, item, statuses_by_priority))
    if not matched:
        return None
    newest = [
        entry
        for entry in matched
        if not any(_is_strictly_newer(other[0], entry[0]) for other in matched)
    ]
    newest.sort(
        key=lambda entry: (
            -entry[0][0].timestamp(),
            entry[1].source,
            entry[1].url,
            entry[1].item_id,
        )
    )
    aggregated: dict[int, set[str]] = defaultdict(set)
    opposite_item: dict[int, schema.SourceItem] = {}
    for _item_ts, item, item_statuses in newest:
        for priority, statuses in item_statuses.items():
            aggregated[priority].update(statuses)
            if opposite in statuses and priority not in opposite_item:
                opposite_item[priority] = item
    top_priority = max(aggregated)
    top_statuses = aggregated[top_priority]
    if top_statuses == {opposite}:
        return opposite_item[top_priority]
    return None


def _normalize_datum_key(key: str) -> str:
    if "\x1f" in key:
        name, occurrence = key.rsplit("\x1f", 1)
        return f"{name.strip().casefold()}\x1f{occurrence.strip()}"
    return key.strip().casefold()


def _clone_cached_datum(cached_datum: RefetchedDatum, value: Any) -> RefetchedDatum:
    return RefetchedDatum(
        value=value,
        url=cached_datum.url,
        timestamp=cached_datum.timestamp,
        values=cached_datum.values,
        legacy_values=cached_datum.legacy_values,
        market_values=cached_datum.market_values,
        market_outcome_values=cached_datum.market_outcome_values,
        market_non_binary=cached_datum.market_non_binary,
        market_end_dates=cached_datum.market_end_dates,
        parsed_empty=cached_datum.parsed_empty,
        blocked_repeats=cached_datum.blocked_repeats,
        legacy_blocked_repeats=cached_datum.legacy_blocked_repeats,
    )


def _lookup_cached_datum(
    cached: tuple[str | None, RefetchedDatum],
    claim: Claim,
) -> RefetchedDatum | None:
    """Resolve ``claim.datum_key`` from a cached snapshot using refetch_datum semantics."""
    cached_key, cached_datum = cached
    if (
        claim.datum_kind == "polymarket_probability"
        and claim.datum_market_id
        and cached_datum.market_values is not None
    ):
        value = cached_datum.market_values.get(claim.datum_market_id)
        return _clone_cached_datum(cached_datum, value) if value is not None else None
    if (
        claim.datum_kind == "polymarket_probability"
        and not claim.datum_market_id
        and claim.lead_market_id
        and not claim.has_outcome_market_ids
        and cached_datum.market_outcome_values is not None
        and (claim.lead_market_explicit or claim.lead_market_id in cached_datum.market_non_binary)
    ):
        value = polymarket.resolve_snapshot_value(
            cached_datum.market_outcome_values.get(claim.lead_market_id) or {},
            claim.datum_key,
            allow_occurrence_zero=True,
        )
        return _clone_cached_datum(cached_datum, value) if value is not None else None
    if (
        claim.datum_kind == "polymarket_end_date"
        and claim.lead_market_id
        and cached_datum.market_end_dates is not None
    ):
        if cached_datum.parsed_empty:
            return None
        if claim.lead_market_id in cached_datum.market_end_dates:
            return _clone_cached_datum(
                cached_datum, cached_datum.market_end_dates[claim.lead_market_id]
            )
        if claim.lead_market_explicit or claim.has_matched_market or not claim.has_outcome_market_ids:
            return None
    values = cached_datum.values
    legacy_values = cached_datum.legacy_values
    if (
        values
        or legacy_values
        or cached_datum.market_values is not None
        or cached_datum.market_outcome_values is not None
    ):
        value = polymarket.resolve_snapshot_value(
            values or {},
            claim.datum_key,
            legacy_values=legacy_values,
            blocked_repeats=cached_datum.blocked_repeats,
            legacy_blocked_repeats=cached_datum.legacy_blocked_repeats,
            allow_occurrence_zero=(claim.datum_kind == "polymarket_probability"),
        )
        return _clone_cached_datum(cached_datum, value) if value is not None else None
    if cached_key is not None and _normalize_datum_key(cached_key) == _normalize_datum_key(claim.datum_key):
        return cached_datum if cached_datum.value is not None else None
    return None


def _point_refetch_key(item: schema.SourceItem, claim: Claim) -> tuple[str, ...]:
    """Identify the source snapshot shared by claims in one verification pass."""
    if claim.source == "polymarket":
        key = item.metadata.get("event_id") or item.url
    elif claim.source == "stocktwits":
        window = item.metadata.get("freshness_window") or {}
        return tuple(
            str(value or "").strip().casefold()
            for value in (
                claim.source,
                item.metadata.get("symbol") or item.container or item.url,
                window.get("depth"),
                window.get("from_date"),
                window.get("to_date"),
            )
        )
    elif claim.source == "github":
        key = _github_repo(item) or item.url
    else:
        key = item.item_id
    return claim.source, str(key).strip().casefold()


def _point_verdict(
    claim: Claim,
    checked_at: str,
    refreshed: RefetchedDatum,
) -> schema.FreshnessVerdict:
    """Build the current/stale verdict for a successfully re-fetched datum."""
    matches = _values_match(claim, refreshed.value)
    return schema.FreshnessVerdict(
        claim_id=claim.claim_id,
        candidate_id=claim.candidate_id,
        claim=claim.text,
        source=claim.source,
        source_item_id=claim.source_item_id,
        verdict="current" if matches else "stale",
        checked_at=checked_at,
        source_url=claim.source_url,
        source_timestamp=claim.source_timestamp,
        evidence_url=refreshed.url,
        evidence_timestamp=refreshed.timestamp or checked_at,
        original_value=claim.original_value,
        current_value=refreshed.value,
        detail=None if matches else (
            "moved: "
            f"{_format_verdict_value(claim.datum_kind, claim.original_value)}"
            " -> "
            f"{_format_verdict_value(claim.datum_kind, refreshed.value)}"
        ),
    )


def _unsupported(
    claim: Claim,
    checked_at: str,
    detail: str,
) -> schema.FreshnessVerdict:
    return schema.FreshnessVerdict(
        claim_id=claim.claim_id,
        candidate_id=claim.candidate_id,
        claim=claim.text,
        source=claim.source,
        source_item_id=claim.source_item_id,
        verdict="unsupported",
        checked_at=checked_at,
        source_url=claim.source_url,
        source_timestamp=claim.source_timestamp,
        # No fresh evidence was obtained; the original source stays on
        # source_url/source_timestamp and the evidence fields stay empty.
        evidence_url="",
        evidence_timestamp=None,
        original_value=claim.original_value,
        detail=detail,
    )


def verify_report(
    report: schema.Report,
    *,
    refetchers: dict[str, Refetcher] | None = None,
    allow_network: bool = True,
    checked_at: str | None = None,
) -> list[schema.FreshnessVerdict]:
    """Attach and return deterministic freshness verdicts for ``report``."""
    checked = checked_at or _now()
    dispatch = _default_refetchers() if refetchers is None else refetchers
    grounded_items = {
        candidate_id: grounded.item
        for candidate_id, grounded in grounding.claim_source_map(report).items()
    }
    fallback_items: dict[tuple[str, str], schema.SourceItem] = {}
    for source_items in report.items_by_source.values():
        for item in source_items:
            fallback_items[_item_identity(item.source, item.url, item.item_id)] = item
    for candidate in report.ranked_candidates:
        for item in candidate.source_items:
            fallback_items.setdefault(
                _item_identity(item.source, item.url, item.item_id), item
            )

    verdicts: list[schema.FreshnessVerdict] = []
    point_cache: dict[tuple[str, ...], tuple[str | None, RefetchedDatum]] = {}
    point_errors: dict[tuple[str, ...], str] = {}
    for claim in extract_claims(report):
        if claim.datum_kind == "status_assertion":
            contradiction = _newer_status_contradiction(report, claim)
            if contradiction:
                verdicts.append(
                    schema.FreshnessVerdict(
                        claim_id=claim.claim_id,
                        candidate_id=claim.candidate_id,
                        claim=claim.text,
                        source=claim.source,
                        source_item_id=claim.source_item_id,
                        verdict="contradicted",
                        checked_at=checked,
                        source_url=claim.source_url,
                        source_timestamp=claim.source_timestamp,
                        evidence_url=contradiction.url,
                        evidence_timestamp=contradiction.published_at,
                        original_value=claim.original_value,
                        current_value=_OPPOSITE_STATUS.get(str(claim.original_value)),
                        detail=f"Newer {contradiction.source} item disagrees",
                    )
                )
            else:
                verdicts.append(
                    _unsupported(
                        claim,
                        checked,
                        "Status could not be positively re-derived from a current source",
                    )
                )
            continue

        if claim.datum_kind == "github_stars" and claim.datum_key != "stars":
            # Candidate-enrichment star claim: the repo slug in datum_key is
            # the refetch subject. The datum came from post-rerank enrichment,
            # not the github search source, so it bypasses the grounding-item
            # lookup and the per-source outcome gate.
            refetcher = dispatch.get("github")
            if refetcher is None:
                verdicts.append(
                    _unsupported(claim, checked, "No point-refetch verifier is registered")
                )
                continue
            if not allow_network:
                verdicts.append(
                    _unsupported(claim, checked, "Network verification is disabled for this run")
                )
                continue
            cache_key = ("github", claim.datum_key.strip().casefold())
            if cache_key in point_errors:
                verdicts.append(_unsupported(claim, checked, point_errors[cache_key]))
                continue
            try:
                cached = point_cache.get(cache_key)
                if cached:
                    # Any snapshot for this repo is the star count, whether an
                    # item-level claim ("stars") or a repo-keyed one fetched it.
                    refreshed = cached[1]
                else:
                    refreshed = _coerce_refetched(
                        refetcher(None, claim.datum_key), claim.source_url
                    )
                    point_cache[cache_key] = (claim.datum_key, refreshed)
                verdicts.append(_point_verdict(claim, checked, refreshed))
            except Exception as exc:  # verifier failures degrade to a typed verdict
                detail = f"Re-check failed: {exc}"
                point_errors[cache_key] = detail
                verdicts.append(_unsupported(claim, checked, detail))
            continue

        item = grounded_items.get(claim.candidate_id)
        if item is None or item.source != claim.source:
            item = fallback_items.get(
                _item_identity(claim.source, claim.source_url, claim.source_item_id)
            )
        outcome = report.source_status.get(claim.source)
        if item is None:
            verdicts.append(_unsupported(claim, checked, "Grounding source item is unavailable"))
            continue
        if outcome and outcome.state not in _USABLE_SOURCE_STATES:
            verdicts.append(
                _unsupported(
                    claim,
                    checked,
                    f"Source status is {outcome.state}; the datum could not be re-checked",
                )
            )
            continue
        refetcher = dispatch.get(claim.source)
        if claim.source not in _REFETCHABLE_SOURCES or refetcher is None:
            verdicts.append(_unsupported(claim, checked, "No point-refetch verifier is registered"))
            continue
        if not allow_network:
            verdicts.append(_unsupported(claim, checked, "Network verification is disabled for this run"))
            continue
        cache_key = _point_refetch_key(item, claim)
        if cache_key in point_errors:
            verdicts.append(_unsupported(claim, checked, point_errors[cache_key]))
            continue
        try:
            cached = point_cache.get(cache_key)
            if cached is not None:
                refreshed = _lookup_cached_datum(cached, claim)
                if refreshed is None:
                    verdicts.append(
                        _unsupported(
                            claim,
                            checked,
                            "Re-fetched snapshot did not include this datum",
                        )
                    )
                    continue
            else:
                refreshed = _coerce_refetched(refetcher(item, claim.datum_key), claim.source_url)
                if refreshed.value is None:
                    point_cache[cache_key] = (None, refreshed)
                    verdicts.append(
                        _unsupported(
                            claim,
                            checked,
                            "Re-fetched snapshot did not include this datum",
                        )
                    )
                    continue
                point_cache[cache_key] = (claim.datum_key, refreshed)
            verdicts.append(_point_verdict(claim, checked, refreshed))
        except Exception as exc:  # verifier failures degrade to a typed verdict
            detail = f"Re-check failed: {exc}"
            # A miss on one datum says nothing of the snapshot's other data.
            if not getattr(exc, "datum_only", False):
                point_errors[cache_key] = detail
            elif cache_key not in point_cache and getattr(exc, "snapshot", None):
                # Keep the fetched snapshot so sibling claims reuse it.
                snapshot = exc.snapshot
                raw_legacy_blocked = snapshot.get("legacy_blocked_repeats")
                point_cache[cache_key] = (
                    None,
                    RefetchedDatum(
                        value=None,
                        url=str(snapshot.get("url") or claim.source_url),
                        timestamp=snapshot.get("timestamp"),
                        values=dict(snapshot.get("values") or {}),
                        legacy_values=(
                            dict(snapshot.get("legacy_values") or {})
                            if isinstance(snapshot.get("legacy_values"), dict)
                            else None
                        ),
                        market_values=(
                            dict(snapshot.get("market_values") or {})
                            if isinstance(snapshot.get("market_values"), dict)
                            else None
                        ),
                        market_outcome_values=(
                            dict(snapshot.get("market_outcome_values") or {})
                            if isinstance(snapshot.get("market_outcome_values"), dict)
                            else None
                        ),
                        market_non_binary=_coerce_non_binary_ids(snapshot.get("market_non_binary")),
                        market_end_dates=(
                            dict(snapshot.get("market_end_dates") or {})
                            if isinstance(snapshot.get("market_end_dates"), dict)
                            else None
                        ),
                        parsed_empty=bool(snapshot.get("parsed_empty")),
                        blocked_repeats=_coerce_blocked_repeats(snapshot.get("blocked_repeats")),
                        legacy_blocked_repeats=(
                            _coerce_blocked_repeats(raw_legacy_blocked)
                            if raw_legacy_blocked is not None
                            else None
                        ),
                    ),
                )
            verdicts.append(_unsupported(claim, checked, detail))

    report.freshness_verdicts = verdicts
    return verdicts
