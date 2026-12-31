"""U3 - enrichment stage: full pipeline pass per nominated topic.

The fault-tolerance contract is the point of these tests: one topic failing or
running past the batch budget must never sink the others, and the batch never
raises. The U4 resume section pins the leg-2 tier parameterization: the
one-shot path keeps quick/240/3 while a deep-tier resume upgrades to
default/450/4 - both ways, so neither tier can leak into the other.
"""

import time
from unittest import mock

from lib import discovery_handoff, pipeline, rerank, schema


def _nomination(name: str, score: float = 50.0) -> pipeline.Nomination:
    return pipeline.Nomination(name=name, seed_score=score, items=[], summary=name)


def _report(topic: str) -> schema.Report:
    return schema.Report(
        topic=topic,
        range_from="2026-06-10",
        range_to="2026-07-10",
        generated_at="2026-07-10T00:00:00+00:00",
        provider_runtime=schema.ProviderRuntime(
            reasoning_provider="none",
            planner_model="deterministic",
            rerank_model="deterministic",
        ),
        query_plan=schema.QueryPlan(
            intent="factual",
            freshness_mode="balanced_recent",
            cluster_mode="none",
            raw_topic=topic,
            subqueries=[],
            source_weights={},
        ),
        clusters=[],
        ranked_candidates=[],
        items_by_source={},
        errors_by_source={},
    )


def test_enrich_all_success_preserves_order():
    nominations = [_nomination("Topic A"), _nomination("Topic B"), _nomination("Topic C")]

    def fake_run(*, topic, **_kwargs):
        return _report(topic)

    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        enriched = pipeline.enrich_nominations(nominations, config={})

    assert [entry.nomination.name for entry in enriched] == ["Topic A", "Topic B", "Topic C"]
    assert all(entry.report is not None for entry in enriched)
    assert all(entry.error is None for entry in enriched)


def test_enrich_one_failure_does_not_sink_the_batch():
    nominations = [_nomination("Good"), _nomination("Bad"), _nomination("Also good")]

    def fake_run(*, topic, **_kwargs):
        if topic == "Bad":
            raise RuntimeError("upstream exploded")
        return _report(topic)

    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        enriched = pipeline.enrich_nominations(nominations, config={})

    by_name = {entry.nomination.name: entry for entry in enriched}
    assert by_name["Good"].report is not None
    assert by_name["Also good"].report is not None
    assert by_name["Bad"].report is None
    assert "upstream exploded" in (by_name["Bad"].error or "")


def test_enrich_budget_expiry_drops_slow_topic_to_nomination_only():
    nominations = [_nomination("Fast"), _nomination("Slow")]

    slow_cancellations = []

    def fake_run(*, topic, config, **_kwargs):
        if topic == "Slow":
            # Hold the worker until the batch cancels outstanding work.
            cancel = config["_enrich_cancel"]
            slow_cancellations.append(cancel)
            cancel.wait(timeout=10)
        return _report(topic)

    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        enriched = pipeline.enrich_nominations(
            nominations, config={}, budget_seconds=1.0, max_workers=2,
        )

    by_name = {entry.nomination.name: entry for entry in enriched}
    assert len(slow_cancellations) == 1 and slow_cancellations[0].is_set()
    assert by_name["Fast"].report is not None
    assert by_name["Slow"].report is None
    assert "budget" in (by_name["Slow"].error or "")


def test_enrich_runs_as_internal_subrun():
    """Sub-runs must use the internal_subrun lane (no library context, capped
    inner workers) exactly like comparison-mode entity passes."""
    seen: dict[str, object] = {}

    def fake_run(*, topic, **kwargs):
        seen.update(kwargs)
        return _report(topic)

    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        pipeline.enrich_nominations([_nomination("One")], config={})

    assert seen.get("internal_subrun") is True


def test_enrich_empty_nominations_returns_empty():
    assert pipeline.enrich_nominations([], config={}) == []


def test_enrich_workers_are_daemon_threads():
    """Stragglers must not block interpreter exit: every enrichment worker runs
    as a daemon thread (the P1 from PR #816 review - a hung sub-run kept the
    process alive past the wall-clock budget with non-daemon executor threads)."""
    import threading

    daemon_flags: list[bool] = []

    def fake_run(*, topic, **_kwargs):
        daemon_flags.append(threading.current_thread().daemon)
        return _report(topic)

    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        pipeline.enrich_nominations([_nomination("One"), _nomination("Two")], config={})

    assert daemon_flags and all(daemon_flags)


def test_enrich_concurrency_capped_by_semaphore():
    """Never more than max_workers sub-runs in flight."""
    import threading

    lock = threading.Lock()
    state = {"active": 0, "peak": 0}

    def fake_run(*, topic, **_kwargs):
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        time.sleep(0.05)
        with lock:
            state["active"] -= 1
        return _report(topic)

    nominations = [_nomination(f"T{i}") for i in range(6)]
    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        enriched = pipeline.enrich_nominations(nominations, config={}, max_workers=2)

    assert state["peak"] <= 2
    assert all(entry.report is not None for entry in enriched)


def test_enrichment_reaches_all_sources_by_default():
    """No user source filter -> sub-runs get requested_sources=None, which is
    what lets Techmeme, arXiv, YouTube, and Polymarket reach discovery despite
    having no river feed of their own."""
    seen: dict[str, object] = {}

    def fake_run(*, topic, **kwargs):
        seen.update(kwargs)
        return _report(topic)

    raw = {
        "id": "seed1",
        "title": "AI agents breakthrough sweeps the industry",
        "url": "https://example.com/seed1",
        "hn_url": "https://news.ycombinator.com/item?id=1",
        "author": "example",
        "date": "2026-07-09",
        "engagement": {"points": 900, "comments": 400},
        "relevance": 0.9,
    }
    with mock.patch.object(pipeline, "available_sources", return_value=["hackernews"]), \
         mock.patch.object(pipeline, "_fetch_discovery_source", return_value=([raw], None)), \
         mock.patch.object(pipeline, "run", side_effect=fake_run):
        pipeline.run_discover(
            domain="AI agents", config={}, as_of_date="2026-07-10", enrich=True,
        )

    assert seen.get("internal_subrun") is True
    assert seen.get("requested_sources") is None


def test_user_source_boundary_holds_through_enrichment():
    """--search reddit must bound the sub-runs too, not just the sweep."""
    seen: dict[str, object] = {}

    def fake_run(*, topic, **kwargs):
        seen.update(kwargs)
        return _report(topic)

    raw = {
        "id": "seed1",
        "title": "AI agents breakthrough sweeps the industry",
        "url": "https://reddit.com/r/x/seed1",
        "subreddit": "example",
        "date": "2026-07-09",
        "engagement": {"score": 900, "num_comments": 400},
        "selftext": "AI agents breakthrough",
        "relevance": 0.9,
    }
    with mock.patch.object(pipeline, "available_sources", return_value=["reddit"]), \
         mock.patch.object(pipeline, "_fetch_discovery_source", return_value=([raw], None)), \
         mock.patch.object(pipeline, "run", side_effect=fake_run):
        pipeline.run_discover(
            domain="AI agents", config={}, as_of_date="2026-07-10",
            requested_sources=["reddit"], enrich=True,
            enrich_requested_sources=["reddit"],
        )

    assert seen.get("requested_sources") == ["reddit"]


# --- U4 leg 2: resume enrichment tiers -----------------------------------------
# The resume leg parameterizes enrich_nominations rather than editing the
# one-shot constants: deep-tier bundles get default/450(config)/4, shallow-tier
# bundles and the one-shot --discover path keep quick/240/3. Pinned BOTH ways
# so neither tier can leak into the other.


def _seed_item(
    item_id: str,
    source: str,
    title: str,
    *,
    points: int = 300,
    published_at: str = "2026-07-09",
) -> schema.SourceItem:
    engagement = (
        {"score": points, "num_comments": 40}
        if source == "reddit"
        else {"points": points, "comments": 40}
    )
    return schema.SourceItem(
        item_id=item_id,
        source=source,
        title=title,
        body=title,
        url=f"https://{source}.example/{item_id}",
        published_at=published_at,
        engagement=engagement,
        snippet=f"Evidence about {title}",
    )


def _ranked_candidate(item: schema.SourceItem, explanation: str) -> schema.Candidate:
    return schema.Candidate(
        candidate_id=f"c-{item.item_id}", item_id=item.item_id, source=item.source,
        title=item.title, url=item.url, snippet=item.snippet, subquery_labels=["primary"],
        native_ranks={"primary": 1}, local_relevance=0.6, freshness=80,
        engagement=1, source_quality=0.8, rrf_score=0.02, sources=[item.source],
        source_items=[item], final_score=50.0, explanation=explanation,
    )


def test_discovery_excludes_items_judged_off_topic_from_all_trend_signals():
    """A viral video sharing a project name is retrieval, not corroboration."""
    title = "Shrooms.md agent experiments"
    seed = _seed_item("seed", "hackernews", title, points=677)
    matching = _seed_item("matching", "reddit", title)
    # A source item may remain in the diagnostic dump even after its candidate
    # failed relevance, or be absent from the candidate pool altogether.
    off_topic = schema.SourceItem(
        item_id="unrelated", source="youtube", title="Your Brain On Shrooms",
        body="A video about mushrooms", url="https://example.test/unrelated",
        published_at="2026-07-09", engagement={"views": 21_000_000},
        metadata={"top_comments": [{"text": "Unrelated high-vote comment", "score": 24000}]},
    )
    pruned = schema.SourceItem(
        item_id="pruned", source="instagram", title="A different mushroom video",
        body="Not about the agent", url="https://example.test/pruned",
        published_at="2026-07-09", engagement={"views": 50_000},
    )
    unjudged = _seed_item("unjudged", "hackernews", title, points=30)
    report = _report(title)
    report.items_by_source = {
        "hackernews": [seed, unjudged], "reddit": [matching],
        "youtube": [off_topic], "instagram": [pruned],
    }
    report.ranked_candidates = [
        _ranked_candidate(seed, "fallback-local-score"),
        _ranked_candidate(matching, "fallback-local-score"),
        _ranked_candidate(off_topic, rerank._FALLBACK_ENTITY_MISS_EXPLANATION),
    ]
    report.artifacts[rerank.REJECTED_ITEMS_ARTIFACT] = [[pruned.source, pruned.url]]
    entry = pipeline.EnrichedTopic(pipeline.Nomination(title, 50.0, [seed]), report)

    assert pipeline._discovery_evidence_and_seeds(entry) == ([seed, unjudged, matching], [seed])
    survivors, _, _ = pipeline._floor_survivor_records(
        [entry], to_date="2026-07-10", topic_limit=1,
    )
    record, = survivors
    assert record["sources"] == ["hackernews", "reddit"]
    assert record["engagement_by_source"] == pipeline._discovery_engagement([seed, unjudged, matching])
    assert record["velocity_score"] == round(rerank.discovery_velocity_score(
        [seed, unjudged, matching], as_of_date="2026-07-10",
    ), 2)
    assert off_topic.url not in record["evidence_urls"]
    assert pruned.url not in record["evidence_urls"]
    assert off_topic.title not in record["titles"]
    assert record["top_comment"] is None
    assert report.items_by_source["youtube"] == [off_topic]  # diagnostics unchanged


def test_discovery_rejected_enrichment_does_not_restore_rejected_items():
    title = "Agent project"
    seed = _seed_item("seed", "hackernews", title)
    rejected = _seed_item("rejected", "reddit", "Different project")
    report = _report(title)
    report.items_by_source = {"reddit": [rejected]}
    report.ranked_candidates = [_ranked_candidate(rejected, rerank._FALLBACK_ENTITY_MISS_EXPLANATION)]
    entry = pipeline.EnrichedTopic(pipeline.Nomination(title, 50.0, [seed]), report)
    assert pipeline._discovery_evidence_and_seeds(entry) == ([seed], [seed])

    # A seed explicitly rejected by the full topic pass must not be resurrected.
    report.artifacts[rerank.REJECTED_ITEMS_ARTIFACT] = [[seed.source, seed.url]]
    assert pipeline._discovery_evidence_and_seeds(entry) == ([], [])


def test_discovery_floor_excludes_rejected_seed_sources():
    title = "Agent project"
    reddit = _seed_item("reddit", "reddit", title, points=30)
    reddit.engagement = {"score": 30}
    hn = _seed_item("hn", "hackernews", "Different project")
    report = _report(title)
    report.items_by_source = {"reddit": [reddit], "hackernews": [hn]}
    report.ranked_candidates = [
        _ranked_candidate(reddit, "fallback-local-score"),
        _ranked_candidate(hn, rerank._FALLBACK_ENTITY_MISS_EXPLANATION),
    ]
    nomination = pipeline.Nomination(title, 50.0, [reddit, hn], junk_shape=True)
    entry = pipeline.EnrichedTopic(nomination, report)

    def survivors():
        records, _, _ = pipeline._floor_survivor_records(
            [entry], to_date="2026-07-10", topic_limit=1,
        )
        return records

    # Though 30 interactions exceed the ordinary minimum, the heuristic junk
    # gate needs two eligible original seed sources, not two pre-rerank seeds.
    assert not survivors()

    # Even independent enrichment corroboration cannot replace a rejected seed.
    matching = _seed_item("github", "github", title)
    report.items_by_source["github"] = [matching]
    report.ranked_candidates.append(_ranked_candidate(matching, "fallback-local-score"))
    evidence, seeds = pipeline._discovery_evidence_and_seeds(entry)
    assert evidence == [reddit, matching]
    assert seeds == [reddit]
    assert not survivors()

    # A relevance-pruned seed is also rejected, even outside ranked candidates.
    report.ranked_candidates = [_ranked_candidate(reddit, "fallback-local-score")]
    report.items_by_source = {"reddit": [reddit]}
    report.artifacts[rerank.REJECTED_ITEMS_ARTIFACT] = [[hn.source, hn.url]]
    assert not survivors()

    # A seed omitted by selection limits has no verdict, not a rejection.
    report.artifacts.clear()
    assert len(survivors()) == 1

    # Non-junk nominations keep their independent single-source exception.
    report.artifacts[rerank.REJECTED_ITEMS_ARTIFACT] = [[hn.source, hn.url]]
    entry.nomination = pipeline.Nomination(title, 50.0, [reddit, hn], junk_shape=False)
    assert not survivors()
    reddit.engagement = {"score": 200}
    assert len(survivors()) == 1


def _bundle_row(
    nomination_id: str,
    name: str,
    items: list[schema.SourceItem],
    *,
    heuristic_junk: bool = False,
) -> discovery_handoff.BundleNomination:
    return discovery_handoff.BundleNomination(
        nomination_id=nomination_id,
        nomination=pipeline.Nomination(
            name=name,
            seed_score=50.0,
            items=items,
            summary=f"Summary of {name}",
            junk_shape=heuristic_junk,
            worthiness=None,
        ),
        cluster_id=f"c-{nomination_id}",
        heuristic_name=name,
        heuristic_junk=heuristic_junk,
        sources=sorted({item.source for item in items}),
        engagement_by_source={},
    )


def _resume_bundle(
    rows: list[discovery_handoff.BundleNomination],
    *,
    tier: str = "deep",
    boundary: list[str] | None = None,
    lookback_days: int = 30,
) -> discovery_handoff.NominationsBundle:
    return discovery_handoff.NominationsBundle(
        schema_version=schema.DISCOVERY_NOMINATIONS_SCHEMA_VERSION,
        bundle_id="cafef00dcafef00d",
        generated_at="2026-07-10T00:00:00Z",
        from_date="2026-06-10",
        to_date="2026-07-10",
        domain="AI agents",
        tier=tier,
        enrichment_source_boundary=boundary,
        requested_sources=None,
        lookback_days=lookback_days,
        nominations=rows,
    )


def _enrich_spy(seen: dict):
    def spy(nominations, **kwargs):
        seen["nominations"] = list(nominations)
        seen.update(kwargs)
        return [pipeline.EnrichedTopic(nomination=n) for n in nominations]
    return spy


def test_one_shot_discover_enrichment_stays_quick_tier():
    """Tier-leak pin, direction 1: the one-shot --discover path must keep the
    quick/240/3 enrichment constants untouched by the resume-leg tiers."""
    seen: dict = {}
    raw = {
        "id": "seed1",
        "title": "AI agents breakthrough sweeps the industry",
        "url": "https://example.com/seed1",
        "hn_url": "https://news.ycombinator.com/item?id=1",
        "author": "example",
        "date": "2026-07-09",
        "engagement": {"points": 900, "comments": 400},
        "relevance": 0.9,
    }
    with mock.patch.object(pipeline, "available_sources", return_value=["hackernews"]), \
         mock.patch.object(pipeline, "_fetch_discovery_source", return_value=([raw], None)), \
         mock.patch.object(pipeline, "enrich_nominations", side_effect=_enrich_spy(seen)):
        pipeline.run_discover(
            domain="AI agents", config={}, as_of_date="2026-07-10", enrich=True,
        )

    assert seen.get("depth", pipeline.ENRICH_DEPTH) == "quick"
    assert seen.get("max_workers", pipeline.ENRICH_MAX_WORKERS) == 3
    assert seen.get("budget_seconds", pipeline.ENRICH_BUDGET_SECONDS) == 240.0
    assert (pipeline.ENRICH_DEPTH, pipeline.ENRICH_MAX_WORKERS,
            pipeline.ENRICH_BUDGET_SECONDS) == ("quick", 3, 240.0)


def test_resume_deep_tier_uses_default_depth_budget_and_workers():
    """Tier-leak pin, direction 2: a deep-tier bundle upgrades sub-runs to
    default/450(default)/4 and scores against the bundle's window/boundary."""
    seen: dict = {}
    bundle = _resume_bundle(
        [_bundle_row("n1", "Topic A", [_seed_item("a1", "hackernews", "Topic A")])],
        tier="deep", boundary=["reddit"], lookback_days=7,
    )
    with mock.patch.object(pipeline, "enrich_nominations", side_effect=_enrich_spy(seen)):
        pipeline.run_discover_resume(bundle, {}, config={})

    assert seen["depth"] == "default"
    assert seen["budget_seconds"] == 450.0
    assert seen["max_workers"] == 4
    assert seen["as_of_date"] == "2026-07-10"
    assert seen["lookback_days"] == 7
    assert seen["requested_sources"] == ["reddit"]


def test_resume_shallow_tier_keeps_quick_constants():
    """A shallow-tier bundle enriches with today's one-shot quick constants."""
    seen: dict = {}
    bundle = _resume_bundle(
        [_bundle_row("n1", "Topic A", [_seed_item("a1", "hackernews", "Topic A")])],
        tier="shallow",
    )
    with mock.patch.object(pipeline, "enrich_nominations", side_effect=_enrich_spy(seen)):
        pipeline.run_discover_resume(bundle, {}, config={})

    assert seen["depth"] == pipeline.ENRICH_DEPTH == "quick"
    assert seen["budget_seconds"] == pipeline.ENRICH_BUDGET_SECONDS == 240.0
    assert seen["max_workers"] == pipeline.ENRICH_MAX_WORKERS == 3


def test_resume_budget_knob_reads_config_only_never_os_environ(monkeypatch):
    """LAST30DAYS_ENRICH_BUDGET_SECONDS comes from the RESOLVED config dict;
    a bare os.environ value that never went through env.get_config is
    invisible to the pipeline (no bare os.environ reads in lib/)."""
    monkeypatch.setenv("LAST30DAYS_ENRICH_BUDGET_SECONDS", "77")
    seen: dict = {}
    bundle = _resume_bundle(
        [_bundle_row("n1", "Topic A", [_seed_item("a1", "hackernews", "Topic A")])],
    )
    with mock.patch.object(pipeline, "enrich_nominations", side_effect=_enrich_spy(seen)):
        pipeline.run_discover_resume(bundle, {}, config={})
    assert seen["budget_seconds"] == 450.0

    seen.clear()
    with mock.patch.object(pipeline, "enrich_nominations", side_effect=_enrich_spy(seen)):
        pipeline.run_discover_resume(
            bundle, {}, config={"LAST30DAYS_ENRICH_BUDGET_SECONDS": "333"},
        )
    assert seen["budget_seconds"] == 333.0


def test_resume_budget_env_file_seam(tmp_path, monkeypatch):
    """The knob rides the same .env-file seam as every other config value
    (mirrors the queue-toggle seam tests in test_discover_mode.py)."""
    from lib import env

    monkeypatch.delenv("LAST30DAYS_ENRICH_BUDGET_SECONDS", raising=False)
    env_file = tmp_path / "config.env"
    env_file.write_text("LAST30DAYS_ENRICH_BUDGET_SECONDS=333\n", encoding="utf-8")
    monkeypatch.setattr(env, "CONFIG_FILE", env_file)
    monkeypatch.chdir(tmp_path)
    with mock.patch.object(env, "_load_keychain", return_value={}), \
         mock.patch.object(env, "_load_pass", return_value={}):
        config = env.get_config()
    assert config["LAST30DAYS_ENRICH_BUDGET_SECONDS"] == "333"

    seen: dict = {}
    bundle = _resume_bundle(
        [_bundle_row("n1", "Topic A", [_seed_item("a1", "hackernews", "Topic A")])],
    )
    with mock.patch.object(pipeline, "enrich_nominations", side_effect=_enrich_spy(seen)):
        pipeline.run_discover_resume(bundle, {}, config=config)
    assert seen["budget_seconds"] == 333.0


def test_resume_budget_parser_rejects_garbage_and_nonpositive():
    default = pipeline.RESUME_DEEP_ENRICH_BUDGET_SECONDS
    assert default == 450.0
    assert pipeline._resume_enrich_budget_seconds({}) == default
    assert pipeline._resume_enrich_budget_seconds(
        {"LAST30DAYS_ENRICH_BUDGET_SECONDS": ""}) == default
    assert pipeline._resume_enrich_budget_seconds(
        {"LAST30DAYS_ENRICH_BUDGET_SECONDS": "not-a-number"}) == default
    assert pipeline._resume_enrich_budget_seconds(
        {"LAST30DAYS_ENRICH_BUDGET_SECONDS": "0"}) == default
    assert pipeline._resume_enrich_budget_seconds(
        {"LAST30DAYS_ENRICH_BUDGET_SECONDS": "-5"}) == default
    assert pipeline._resume_enrich_budget_seconds(
        {"LAST30DAYS_ENRICH_BUDGET_SECONDS": "600"}) == 600.0
    assert pipeline._resume_enrich_budget_seconds(
        {"LAST30DAYS_ENRICH_BUDGET_SECONDS": 300}) == 300.0


def test_enrich_budget_expiry_downgrades_at_deep_tier():
    """The wall-clock downgrade contract holds unchanged under the deep-tier
    parameters (default depth, 4 workers): stragglers become nomination-only."""
    nominations = [_nomination("Fast"), _nomination("Slow")]
    depths: list[str] = []

    slow_cancellations = []

    def fake_run(*, topic, config, depth, **_kwargs):
        depths.append(depth)
        if topic == "Slow":
            # Hold the worker until the batch cancels outstanding work.
            cancel = config["_enrich_cancel"]
            slow_cancellations.append(cancel)
            cancel.wait(timeout=10)
        return _report(topic)

    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        enriched = pipeline.enrich_nominations(
            nominations, config={}, depth="default",
            budget_seconds=1.0, max_workers=4,
        )

    by_name = {entry.nomination.name: entry for entry in enriched}
    assert len(slow_cancellations) == 1 and slow_cancellations[0].is_set()
    assert by_name["Fast"].report is not None
    assert by_name["Slow"].report is None
    assert "budget" in (by_name["Slow"].error or "")
    assert depths and all(depth == "default" for depth in depths)


def test_enrich_workers_are_daemon_threads_at_deep_tier():
    """Daemon-thread containment holds at the deep tier too: a hung default-
    depth sub-run must never block interpreter exit."""
    import threading

    daemon_flags: list[bool] = []

    def fake_run(*, topic, **_kwargs):
        daemon_flags.append(threading.current_thread().daemon)
        return _report(topic)

    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        pipeline.enrich_nominations(
            [_nomination("One"), _nomination("Two")], config={},
            depth="default", max_workers=4,
        )

    assert daemon_flags and all(daemon_flags)


def test_enrich_concurrency_capped_at_deep_tier():
    """Never more than the deep tier's 4 sub-runs in flight."""
    import threading

    lock = threading.Lock()
    state = {"active": 0, "peak": 0}

    def fake_run(*, topic, **_kwargs):
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        time.sleep(0.05)
        with lock:
            state["active"] -= 1
        return _report(topic)

    nominations = [_nomination(f"T{i}") for i in range(9)]
    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        enriched = pipeline.enrich_nominations(
            nominations, config={}, depth="default", max_workers=4,
        )

    assert state["peak"] <= 4
    assert all(entry.report is not None for entry in enriched)


def test_enrich_workers_get_isolated_config_copies():
    """CR-020: run() mutates config in place (config["_financial_topic"] =
    ... in pipeline.run). The fan-out must hand each daemon worker its own
    dict(config) copy - same idiom as the competitor runner - or topic A's
    flag overwrites topic B's mid-run and abandoned stragglers keep mutating
    the shared dict after budget expiry."""
    import threading

    received: dict[str, dict] = {}
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def fake_run(*, topic, config, **_kwargs):
        # Mirror run()'s in-place write, forced to overlap via the barrier.
        barrier.wait(timeout=10)
        config["_financial_topic"] = f"flag-for-{topic}"
        barrier.wait(timeout=10)
        with lock:
            received[topic] = dict(config)
        return _report(topic)

    shared = {"BASE": "1"}
    nominations = [_nomination("Topic A"), _nomination("Topic B")]
    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        enriched = pipeline.enrich_nominations(
            nominations, config=shared, max_workers=2,
        )

    assert all(entry.report is not None for entry in enriched)
    assert received["Topic A"]["_financial_topic"] == "flag-for-Topic A"
    assert received["Topic B"]["_financial_topic"] == "flag-for-Topic B"
    assert "_financial_topic" not in shared


def test_host_judged_name_becomes_enrichment_sub_run_topic():
    """Relocated from the retired engine-judge suite, retargeted to the
    judgments-file path: the host's applied name IS the enrichment sub-run
    topic (the nomination name is what run() researches)."""
    seen: dict = {}

    def fake_run(*, topic, **kwargs):
        seen["topic"] = topic
        seen.update(kwargs)
        return _report(topic)

    bundle = _resume_bundle([
        _bundle_row(
            "n1",
            "Google is updating Gemma 4 chat templates",
            [_seed_item("hn1", "hackernews",
                        "Google is updating Gemma 4 chat templates",
                        points=900)],
        ),
    ])
    judgments = {
        "n1": discovery_handoff.HostJudgment(
            name="Gemma 4 Flash Attention", junk=False, worthiness=88,
        ),
    }
    with mock.patch.object(pipeline, "run", side_effect=fake_run):
        result = pipeline.run_discover_resume(bundle, judgments, config={})

    assert seen["topic"] == "Gemma 4 Flash Attention"
    assert seen.get("internal_subrun") is True
    assert [topic.name for topic in result.report.topics] == ["Gemma 4 Flash Attention"]
