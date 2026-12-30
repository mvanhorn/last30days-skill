"""Fallback (no reasoning provider) ranking behavior.

With no LLM reranker every candidate is scored by rerank._fallback_tuple +
rerank._final_score. These tests pin the five fixes from the 2026-10-11 live
traces (Ghostty, SQLite): engagement on an absolute per-source log scale with
real weight, freshness counted once, the low-rerank cliff limited to LLM
scores, the All Items dump printing a real score, and first-party floors
limited to on-topic posts or the topic's own handle.
"""

from lib import fusion, planner, render, rerank, schema, signals

TO = "2026-10-11"
FROM = "2026-09-11"
SOURCES = ["reddit", "x", "hackernews"]


def _plan(topic: str) -> schema.QueryPlan:
    return schema.QueryPlan(
        intent="product",
        freshness_mode="balanced_recent",
        cluster_mode="none",
        raw_topic=topic,
        subqueries=[
            schema.SubQuery(
                label="primary", search_query=topic, ranking_query=topic,
                sources=SOURCES, weight=1.0,
            )
        ],
        source_weights=planner._normalize_weights({s: 1.0 for s in SOURCES}),
    )


def _item(item_id, source, title, date, engagement, author=None, mentions=()):
    return schema.SourceItem(
        item_id=item_id, source=source, title=title, body=title,
        url=f"https://example.test/{source}/{item_id}", author=author,
        published_at=date, date_confidence="high", engagement=engagement,
        metadata={"mentioned_handles": list(mentions)} if mentions else {},
    )


def _rank(topic, streams, handles=frozenset()):
    """Run the real annotate -> fuse -> fallback-rerank path; return ids in order."""
    annotated = {
        ("primary", source): signals.annotate_stream(
            items, topic, "balanced_recent", reference_date=TO, max_days=30
        )
        for source, items in streams.items()
    }
    plan = _plan(topic)
    candidates = fusion.weighted_rrf(
        annotated, plan, pool_limit=40, range_from=FROM, range_to=TO,
        first_party_handles=set(handles),
    )
    ranked = rerank.rerank_candidates(
        topic=topic, plan=plan, candidates=candidates, provider=None, model=None,
        shortlist_size=40, resolved_handles=set(handles),
    )
    return ranked


# --- Fix 1: absolute per-source engagement scale with real weight -----------

def test_engagement_score_is_absolute_not_stream_relative():
    """A thread's engagement score must not depend on what else is in its stream."""
    big = _item("big", "reddit", "Ghostty smooth cursor animation shader", "2026-09-14",
                {"score": 254, "num_comments": 24})
    alone = signals.annotate_stream([big], "ghostty", "balanced_recent", reference_date=TO)[0]
    alone_score = alone.engagement_score
    big2 = _item("big", "reddit", "Ghostty smooth cursor animation shader", "2026-09-14",
                 {"score": 254, "num_comments": 24})
    huge = _item("huge", "reddit", "Ghostty 2.0 released", "2026-09-14",
                 {"score": 9000, "num_comments": 900})
    mixed = signals.annotate_stream([big2, huge], "ghostty", "balanced_recent", reference_date=TO)
    mixed_score = next(i for i in mixed if i.item_id == "big").engagement_score
    assert alone_score == mixed_score
    # A 3-like post must not be lifted to the stream midpoint just because it is alone.
    tiny = _item("tiny", "x", "ghostty", TO, {"likes": 3})
    tiny = signals.annotate_stream([tiny], "ghostty", "balanced_recent", reference_date=TO)[0]
    assert tiny.engagement_score < 15


def test_250_upvote_reddit_thread_outranks_3_like_x_post_at_equal_relevance():
    title = "Ghostty smooth cursor animation shader"
    ranked = _rank("Ghostty", {
        "reddit": [_item("r", "reddit", title, "2026-10-09", {"score": 250, "num_comments": 24})],
        "x": [_item("x", "x", title, "2026-10-09", {"likes": 3}, author="someone")],
    })
    assert [c.item_id for c in ranked] == ["r", "x"]


def test_380_point_hn_story_from_26_days_ago_outranks_3_point_story_from_today():
    title = "Show HN: Capsule - single-file web apps that save their data into SQLite"
    ranked = _rank("SQLite", {
        "hackernews": [
            _item("old", "hackernews", title, "2026-09-15", {"points": 380, "comments": 166}),
            _item("new", "hackernews", title, TO, {"points": 3}),
        ],
    })
    assert [c.item_id for c in ranked] == ["old", "new"]


# --- Fix 2: freshness enters the fallback score once -------------------------

def _candidate(*, freshness=50, rel=0.5, sq=0.6, engagement=None, explanation=None,
               author=None, text="SQLite note", mentions=(), source="x"):
    item = schema.SourceItem(
        item_id="i", source=source, title=text, body=text,
        url="https://example.test/i", author=author, snippet=text,
        metadata={"mentioned_handles": list(mentions)} if mentions else {},
    )
    c = schema.Candidate(
        candidate_id=f"c-{author}-{freshness}-{text}", item_id="i", source=source,
        title=text, url=item.url, snippet=text, subquery_labels=["primary"],
        native_ranks={"primary:x": 1}, local_relevance=rel, freshness=freshness,
        engagement=engagement, source_quality=sq, rrf_score=0.0, source_items=[item],
    )
    c.explanation = explanation
    return c


def test_fallback_rerank_score_does_not_include_freshness():
    old = _candidate(freshness=10)
    new = _candidate(freshness=90)
    assert rerank._fallback_tuple(old)[0] == rerank._fallback_tuple(new)[0]


def test_fallback_final_score_counts_freshness_once():
    old = _candidate(freshness=10)
    new = _candidate(freshness=90)
    rerank._apply_fallback_scores([old, new])
    # _final_score weights freshness at 0.10; 80 points of freshness is worth 8.
    assert abs((new.final_score - old.final_score) - 8.0) < 1e-6


# --- Fix 3: the <20 rerank cliff applies to LLM scores only -------------------

def test_fallback_scored_candidate_below_20_is_not_cliffed():
    fallback = _candidate(text="SQLite fallback")
    rerank._apply_fallback_scores([fallback])
    fallback.rerank_score = 18.0
    llm = _candidate(text="SQLite judged")
    rerank._apply_llm_scores(
        [llm], {"scores": [{"candidate_id": llm.candidate_id, "relevance": 18, "reason": "weak match"}]}
    )
    assert abs(rerank._final_score(llm) - 0.3 * rerank._final_score(fallback)) < 1e-6


def test_llm_scored_candidate_below_20_is_still_cliffed():
    above = _candidate(explanation="ok")
    above.rerank_score = 20.0
    below = _candidate(explanation="weak")
    below.rerank_score = 19.0
    assert rerank._final_score(below) < 0.35 * rerank._final_score(above)


# --- Fix 4: All Items by Source prints a real score --------------------------

def test_all_items_by_source_prints_local_rank_score_on_a_100_scale():
    item = _item("i1", "reddit", "SQLite 3.54.0 released", "2026-10-10",
                 {"score": 47, "num_comments": 6})
    item.local_rank_score = 0.73
    report = schema.Report(
        topic="SQLite", range_from=FROM, range_to=TO,
        generated_at="2026-10-11T00:00:00+00:00",
        provider_runtime=schema.ProviderRuntime(
            reasoning_provider="mock", planner_model="mock", rerank_model="mock",
        ),
        query_plan=_plan("SQLite"),
        clusters=[], ranked_candidates=[],
        items_by_source={"reddit": [item]}, errors_by_source={},
    )
    dump = render.render_full(report).split("## All Items by Source", 1)[1]
    assert "**i1** (score:73)" in dump


# --- Fix 5: first-party floors only for on-topic posts or the topic's handle --

def _rerank_one_with_peers(topic, target, handles, primary_handle=None):
    peers = [
        _candidate(author=f"peer{i}", text=f"{topic} thoughts {i}", engagement=e, freshness=80)
        for i, e in enumerate((1, 2))
    ]
    pool = [target, *peers]
    for c in pool:
        c.candidate_id = f"{c.candidate_id}-{id(c)}"
    rerank.rerank_candidates(
        topic=topic, plan=_plan(topic), candidates=pool, provider=None, model=None,
        shortlist_size=10, resolved_handles=set(handles), primary_handle=primary_handle,
    )
    return target


def test_off_topic_first_party_reply_is_not_floored():
    nanit = _candidate(author="mitchellh", text="@johnsoncory_ Nanit", rel=0.0,
                       mentions=["johnsoncory_"], engagement=20, freshness=82)
    # --x-handle mitchellh: the primary handle, but not the topic's own account.
    _rerank_one_with_peers("Ghostty terminal", nanit, {"mitchellh"}, primary_handle="mitchellh")
    # Its own score stands: no interaction / first-party / rescue floor lifted it.
    assert nanit.final_score == rerank._final_score(nanit)
    assert nanit.final_score < rerank.FIRST_PARTY_FLOOR
    # Still protected from the entity-miss marker / visibility prune.
    assert "entity-miss" not in (nanit.explanation or "")
    assert rerank.prune_fallback_entity_misses([nanit], topic="Ghostty terminal") == [nanit]


def test_off_topic_related_handle_post_is_not_rescued_by_engagement():
    """Top of the X pool by engagement, but off-topic: the rescue must not lift it."""
    shower = _candidate(author="simonw", text="Current iPhones are waterproof enough for the shower",
                        rel=0.0, engagement=24, freshness=87, mentions=["romanhotsiy"])
    _rerank_one_with_peers("SQLite", shower, {"simonw"})
    assert shower.final_score == rerank._final_score(shower)
    assert shower.final_score < rerank.FIRST_PARTY_FLOOR


def test_on_topic_first_party_reply_is_still_floored():
    c = _candidate(author="mitchellh", text="@someone Ghostty 1.3 fixes that", rel=0.5,
                   mentions=["someone"])
    c.final_score = 5.0
    rerank._apply_interaction_signal(
        [c], resolved_handles={"mitchellh"}, primary_entity="Ghostty terminal",
        topic="Ghostty terminal",
    )
    assert c.final_score >= rerank.INTERACTION_FLOOR


def test_person_topic_subject_reply_is_still_floored():
    """214a8fa0's case: the subject's own reply never names them (--x-handle steipete)."""
    c = _candidate(author="steipete", text="@someone thanks, shipping tonight", rel=0.0,
                   mentions=["someone"])
    c.final_score = 5.0
    rerank._apply_interaction_signal(
        [c], resolved_handles={"steipete"}, primary_entity="Peter Steinberger",
        topic="Peter Steinberger", primary_handle="steipete",
    )
    assert c.final_score >= rerank.INTERACTION_FLOOR
    d = _candidate(author="steipete", text="shipping tonight", rel=0.0)
    d.final_score = 2.0
    rerank._apply_first_party_floor(
        [d], resolved_handles={"steipete"}, primary_entity="Peter Steinberger",
        topic="Peter Steinberger", primary_handle="steipete",
    )
    assert d.final_score >= rerank.FIRST_PARTY_FLOOR


def test_person_topic_end_to_end_keeps_subject_reply_floored():
    reply = _candidate(author="steipete", text="@someone thanks, shipping tonight", rel=0.0,
                       mentions=["someone"], engagement=1, freshness=80)
    _rerank_one_with_peers("Peter Steinberger", reply, {"steipete"}, primary_handle="steipete")
    assert reply.final_score >= rerank.INTERACTION_FLOOR


def test_handle_is_topic_matching():
    assert rerank._handle_is_topic("steipete", "Peter Steinberger")
    assert rerank._handle_is_topic("sama", "Sam Altman")
    assert rerank._handle_is_topic("mitchellh", "Mitchell Hashimoto")
    assert rerank._handle_is_topic("karpathy", "Andrej Karpathy")
    assert rerank._handle_is_topic("ghostty", "Ghostty terminal")
    assert rerank._handle_is_topic("steipete", "Peter Steinberger steipete")
    assert not rerank._handle_is_topic("mitchellh", "Ghostty terminal")
    assert not rerank._handle_is_topic("simonw", "SQLite")
    assert not rerank._handle_is_topic("", "SQLite")


def test_off_topic_first_party_gets_no_authorship_credit():
    off = _candidate(author="mitchellh", text="@johnsoncory_ Nanit", rel=0.0)
    stranger = _candidate(author="stranger", text="@johnsoncory_ Nanit", rel=0.0)
    off_score, off_reason = rerank._fallback_tuple(
        off, primary_entity="Ghostty terminal", resolved_handles={"mitchellh"},
        subject_handles=set(),
    )
    base, _ = rerank._fallback_tuple(stranger)
    assert off_score == base
    assert "entity-miss" not in off_reason


# --- Review fixes: provenance, subject role, short topics, engagement units --

def test_llm_reason_starting_with_fallback_is_still_cliffed():
    """Provenance comes from the scoring path, not the explanation wording."""
    tricky = _candidate(text="SQLite tricky")
    plain = _candidate(text="SQLite plain")
    payload = {"scores": [
        {"candidate_id": tricky.candidate_id, "relevance": 10,
         "reason": "fallback option only, barely related"},
        {"candidate_id": plain.candidate_id, "relevance": 10, "reason": "barely related"},
    ]}
    rerank._apply_llm_scores([tricky, plain], payload)
    assert tricky.explanation == "fallback option only, barely related"
    assert abs(tricky.final_score - plain.final_score) < 1e-9


def test_unscored_candidate_in_llm_batch_is_fallback_scored_and_not_cliffed():
    missing = _candidate(rel=0.1, text="SQLite missing")
    rerank._apply_llm_scores([missing], {"scores": []})
    assert missing.rerank_score < 20.0
    assert missing.explanation == "fallback-local-score"
    assert rerank._is_fallback_scored(missing)


def test_related_handle_inside_a_topic_word_is_not_a_subject():
    """'art' sits inside 'smart', but a related handle is never the subject."""
    reply = _candidate(author="art", text="@friend lunch was great", rel=0.0, mentions=["friend"])
    reply.final_score = 5.0
    rerank._apply_interaction_signal(
        [reply], resolved_handles={"art"}, primary_entity="Smart home", topic="Smart home",
    )
    assert reply.final_score == 5.0
    post = _candidate(author="art", text="lunch was great", rel=0.0)
    post.final_score = 2.0
    rerank._apply_first_party_floor(
        [post], resolved_handles={"art"}, primary_entity="Smart home", topic="Smart home",
    )
    assert post.final_score == 2.0


def test_related_handle_off_topic_post_end_to_end_gets_no_lift():
    reply = _candidate(author="art", text="@friend lunch was great", rel=0.0,
                       mentions=["friend"], engagement=30, freshness=82)
    _rerank_one_with_peers("Smart home", reply, {"art", "homeowner"}, primary_handle="homeowner")
    assert reply.final_score == rerank._final_score(reply)
    assert reply.final_score < rerank.FIRST_PARTY_FLOOR


def test_primary_handle_must_still_name_the_topic():
    assert rerank._subject_handles("steipete", "Peter Steinberger") == {"steipete"}
    assert rerank._subject_handles("@SteiPete", "Peter Steinberger") == {"steipete"}
    assert rerank._subject_handles("mitchellh", "Ghostty terminal") == set()
    assert rerank._subject_handles(None, "Smart home") == set()


def test_short_topic_related_handle_off_topic_post_is_not_floored():
    """'Go' cannot be grounded safely, so the floors need real relevance."""
    reply = _candidate(author="rob", text="@friend lunch was great", rel=0.0,
                       mentions=["friend"], engagement=30, freshness=82)
    _rerank_one_with_peers("Go", reply, {"rob"})
    assert reply.final_score == rerank._final_score(reply)
    assert reply.final_score < rerank.FIRST_PARTY_FLOOR


def test_short_topic_on_topic_first_party_post_is_still_floored():
    c = _candidate(author="rob", text="@someone go 1.26 generics are great", rel=0.5,
                   mentions=["someone"])
    c.final_score = 5.0
    rerank._apply_interaction_signal(
        [c], resolved_handles={"rob"}, primary_entity="Go", topic="Go",
    )
    assert c.final_score >= rerank.INTERACTION_FLOOR


def test_polymarket_engagement_does_not_saturate_on_dollar_amounts():
    pm = _item("pm", "polymarket", "Will SQLite 4 ship?", TO,
               {"volume": 5678, "liquidity": 100000})
    reddit = _item("r", "reddit", "SQLite thread", TO, {"score": 250, "num_comments": 24})
    assert signals.engagement_score(reddit) == 51
    # 0.6*log1p(5678) + 0.4*log1p(100000) over polymarket.py's own anchors
    # (0.6*16 + 0.4*14 = 15.2): 9.79 / 15.2.
    assert signals.engagement_score(pm) == 64


def test_engagement_reference_units_per_source():
    def score(source, engagement):
        return signals.engagement_score(_item("i", source, "t", TO, engagement))

    # Lifetime totals on a company or product: ~300 maps near 50, not 100.
    assert score("trustpilot", {"reviews": 300, "trustScore": 4.2}) == 50
    assert score("amazon", {"ratings": 300}) == 50
    # A busy issue sits mid-scale; a repo snapshot's lifetime stars are not engagement.
    assert 40 <= score("github", {"reactions": 50, "comments": 80}) <= 55
    assert score("github", {"stars": 2000, "comments": 50}) is None
    # A Digg cluster from a CLI that reports no Digg Score is scored on its
    # two counts alone: 15 posts from 10 authors is strong but not saturated,
    # and its leaderboard rank adds nothing.
    counts_only = score("digg", {"postCount": 15, "uniqueAuthors": 10})
    assert 50 <= counts_only <= 65
    assert score(
        "digg", {"postCount": 15, "uniqueAuthors": 10, "rank": 1, "rank_score": 50.0}
    ) == counts_only
    # No audience signal: no engagement score at all.
    assert score("jobs", {"open_roles": 1}) is None
    assert score("meta_ads", {"variants": 7}) is None
    assert score("perplexity", {"citations": 12}) is None
    assert score("grounding", {"citations": 3}) is None
    assert score("stocktwits", {"likes": 0, "reshares": 0, "followers": 50000}) is None
    assert score("telegram", {"views": 100, "reactions": 0, "subscribers": 1000000}) is None


def test_every_source_declares_its_engagement_units():
    from lib import pipeline

    sources = set(pipeline.MOCK_AVAILABLE_SOURCES) | {"stocktwits"}
    undeclared = {
        s for s in sources
        if s not in signals._ENGAGEMENT_LOG_REFERENCE
        and s not in signals._NO_ENGAGEMENT_SCORE_SOURCES
    }
    assert undeclared == set()


# --- Repo snapshot cards carry lifetime totals, not month-window engagement ---
# 2026-10-11 e2e: --github-repo project cards ranked #1 in 3 of 4 runs
# (Ghostty 62K stars, Bun 96K, SQLite 11K) on saturated engagement from
# lifetime stars, and the SQLite card also took first-party authorship credit
# because its owner ("sqlite") matched a topic-token handle.

def _repo_snapshot(item_id, repo, stars, open_issues, author, labels=("project-mode",)):
    return schema.SourceItem(
        item_id=item_id, source="github",
        title=f"{repo} ({stars // 1000}K stars) - {open_issues} open issues",
        body=f"Project: {repo}", url=f"https://github.com/{repo}", author=author,
        container=repo, published_at=TO, date_confidence="high",
        engagement={"stars": stars, "comments": open_issues},
        metadata={"labels": list(labels), "state": "open", "is_pr": False},
    )


def test_project_tool_matching_the_requested_task_outranks_host_only_discussion():
    topic = "Claude Code and Codex skills for presentations: PPT slides and HTML slide decks"
    repo = _repo_snapshot("ppt", "sample/html-ppt-skill", 9200, 14, "sample")
    repo.snippet = "Create editable presentations and HTML slide decks."
    other = _repo_snapshot("other", "sample2/codex-skills", 90000, 75, "sample2")
    other.snippet = "Codex skills for generating database migrations."
    discussion = _item("hn", "hackernews", "Claude Code and Codex repaired my Jeep", TO, {"points": 100})
    plan = _plan(topic)
    # Project mode annotates the explicitly selected repositories against their
    # names before fusing them with the ordinary topic searches.
    pinned = signals.annotate_stream(
        [repo, other], "What are sample/html-ppt-skill and sample2/codex-skills doing on GitHub?",
        "balanced_recent", reference_date=TO,
    )
    posts = signals.annotate_stream([discussion], topic, "balanced_recent", reference_date=TO)
    candidates = fusion.weighted_rrf(
        {("primary", "github"): pinned, ("primary", "hackernews"): posts},
        plan, pool_limit=10, range_from=FROM, range_to=TO,
    )
    ranked = rerank.rerank_candidates(
        topic=topic, plan=plan, candidates=candidates, provider=None, model=None, shortlist_size=10,
    )
    by_id = {c.item_id: c for c in ranked}
    assert rerank.candidate_counts_for_topic(by_id["ppt"], topic)
    assert by_id["ppt"].final_score > by_id["hn"].final_score
    assert not rerank.candidate_counts_for_topic(by_id["other"], topic)


def test_description_does_not_dilute_an_explicit_tool_name_match():
    topic = "Agent skills to test web forms with Playwright"
    cli = _repo_snapshot("cli", "one/playwright-cli", 3000, 2, "one")
    other = _repo_snapshot("other", "two/playwright-reporter", 9000, 5, "two")
    other.metadata["repo_description"] = "Publish Playwright results to a dashboard."
    for description, expected in (
        ("", ["cli"]),
        ("CLI for common Playwright actions. Inspect selectors and take screenshots.", ["cli"]),
        ("A command-line client for the Playwrights theatre calendar.", []),
    ):
        cli.metadata["repo_description"] = description
        ranked = _rank(topic, {"github": [other, cli]})
        assert [c.item_id for c in ranked if rerank.candidate_counts_for_topic(c, topic)] == expected


def test_task_named_in_the_repository_can_precede_the_tool_noun():
    for topic in ("Claude Code and Codex: PPT and HTML presentation skills",
                  "Claude Code 和 Codex 有哪些 PPT 和 HTML 演示工具？"):
        selected = _repo_snapshot("selected", "one/html-ppt-skill", 5000, 2, "one")
        selected.snippet = "Creates HTML presentations and PPT slide decks."
        unrelated = _repo_snapshot("other", "two/codex-skills", 50000, 12, "two")
        ranked = _rank(topic, {"github": [selected, unrelated]})
        assert [c.item_id for c in ranked if rerank.candidate_counts_for_topic(c, topic)] == ["selected"]

    topic = "Claude Code and Visual Studio presentation tools"
    host_only = _repo_snapshot("host-only", "two/visual-studio-tools", 50000, 12, "two")
    host_only.snippet = "Database migrations for Visual Studio."
    on_topic = _repo_snapshot("on-topic", "one/slides", 5000, 2, "one")
    on_topic.snippet = "A presentation editor for slide decks."
    ranked = _rank(topic, {"github": [host_only, on_topic]})
    assert [c.item_id for c in ranked if rerank.candidate_counts_for_topic(c, topic)] == ["on-topic"]


def test_coordinated_tool_tasks_can_match_either_requested_format():
    topic = "Claude Code PPT slide and HTML tools"
    for query in (topic, topic.lower()):
        ppt = _repo_snapshot("ppt", "one/ppt-slide-skill", 5000, 2, "one")
        ppt.snippet = "Generate editable PPT slides."
        html = _repo_snapshot("html", "two/html-pages", 3000, 2, "two")
        html.snippet = "Creates HTML pages."
        unrelated = _repo_snapshot("db", "three/migrations", 8000, 2, "three")
        ranked = _rank(query, {"github": [ppt, html, unrelated]})
        assert {c.item_id for c in ranked if rerank.candidate_counts_for_topic(c, query)} == {"ppt", "html"}


def test_coordinated_languages_share_the_document_translation_task():
    topic = "Claude Code: English and Chinese document translation tools"
    descriptions = {
        "translate": "English document translation for office files.",
        "flashcards": "English and Chinese vocabulary flashcards.",
        "formatting": "English document formatting and layout.",
        "french": "French document translation for office files.",
    }
    cards = []
    for key, description in descriptions.items():
        card = _repo_snapshot(key, f"one/{key}", 3000, 2, "one")
        card.snippet = description
        cards.append(card)
    for query in (
        topic, topic.lower().replace(":", ""),
        "Claude Code tools for English and Chinese document translation",
    ):
        ranked = _rank(query, {"github": cards})
        assert [c.item_id for c in ranked if rerank.candidate_counts_for_topic(c, query)] == ["translate"]

    linting = _repo_snapshot("linting", "two/linting", 5000, 2, "two")
    linting.snippet = "Source code linting and diagnostics."
    cards.append(linting)
    query = "Claude Code: linting or English and Chinese document translation tools"
    ranked = _rank(query, {"github": cards})
    assert {c.item_id for c in ranked if rerank.candidate_counts_for_topic(c, query)} == {"linting", "translate"}


def test_tool_task_match_is_scoped_to_explicit_projects():
    topic = "StudioOne and StudioTwo plugins to transcribe meeting recordings"
    selected = _repo_snapshot("selected", "one/transcribe", 3000, 2, "one")
    profile = _repo_snapshot("profile", "two/transcribe", 50000, 12, "two", labels=("person-profile", "own-repo"))
    issue = _item("issue", "github", "Transcribe meeting recordings", TO, {"comments": 40})
    issue.metadata["labels"] = ["project-mode"]  # A repository can give an issue this label.
    for item in (selected, profile, issue):
        item.snippet = "Transcribe meeting recordings."
    by_id = {c.item_id: c for c in _rank(topic, {"github": [selected, profile, issue]})}
    assert rerank.candidate_relevance_ok(by_id["selected"])
    assert not rerank.candidate_relevance_ok(by_id["profile"])
    assert not rerank.candidate_relevance_ok(by_id["issue"])
    generic = _rank("StudioOne and StudioTwo plugins for me", {"github": [selected]})
    assert not rerank.candidate_relevance_ok(generic[0])


def test_project_feature_requests_and_complaints_do_not_establish_a_tool_capability():
    topic = "StudioOne tools to transcribe meeting recordings"
    for heading in ("Top feature request", "Top complaint", "Open issue (by comments)"):
        for metadata in ({}, {"repo_description": "Team scheduling calendar"}):
            card = _repo_snapshot("calendar", "one/calendar", 3000, 2, "one")
            card.metadata.update(metadata)
            card.snippet = (
                "Project: one/calendar (3K stars, 2 open issues, Python)\n"
                f"  {heading}: Transcribe meeting recordings"
            )
            ranked = _rank(topic, {"github": [card]})
            assert not rerank.candidate_relevance_ok(ranked[0])
            # Cached cards can use a top comment as the display snippet.
            card.body = f"{card.title}\n{card.snippet}"
            card.snippet = "Please transcribe meeting recordings."
            assert not rerank.candidate_relevance_ok(_rank(topic, {"github": [card]})[0])


def test_repo_snapshot_gets_no_engagement_score():
    # Project mode (owner as author) and every person-mode repo card shape.
    assert signals.engagement_score(_repo_snapshot("p", "oven-sh/bun", 96195, 9551, "oven-sh")) is None
    for labels in (["person-profile", "own-repo"], ["person-profile", "external-repo"],
                   ["person-profile", "recent-push"]):
        card = _repo_snapshot("o", "steipete/peekaboo", 3000, 12, "steipete", labels=labels)
        assert signals.engagement_score(card) is None


def test_missing_stars_do_not_hide_selected_tools_or_credit_repository_owners():
    topic = "StudioOne and StudioTwo plugins to transcribe meeting recordings"
    selected = _repo_snapshot("project", "alice/recorder", 0, 0, "alice")
    selected.metadata["repo_description"] = "Transcribe meeting recordings."
    for counters in ({}, {"open_issues": 4}, {"stars": 0}):
        selected.engagement = counters
        ranked = _rank(topic, {"github": [selected]})
        assert rerank.candidate_counts_for_topic(ranked[0], topic)
    selected.metadata["labels"] = "not-project-mode"
    assert not rerank.candidate_counts_for_topic(_rank(topic, {"github": [selected]})[0], topic)
    for kind in ("own-repo", "recent-push", "external-repo"):
        card = _repo_snapshot("repo", "alice/recorder", 0, 0, "alice", labels=("person-profile", kind))
        card.engagement = {"contributed_prs": 3} if kind == "external-repo" else {}
        assert signals.is_repo_snapshot(card)
        ranked = _rank("Alice", {"github": [card]}, handles={"alice"})
        assert "first-party" not in (ranked[0].explanation or "")


def test_historical_project_card_recovers_description_past_notes_and_releases():
    topic = "StudioOne and StudioTwo plugins to transcribe meeting recordings"
    description = "Transcribe meeting recordings."
    notes = (
        "Repository counts, descriptions, README and issue status are current at retrieval.",
        "Descriptions, README and issue status are current at retrieval.",
        "Repository counts observed 2026-10-11 UTC. Descriptions, README and issue status are current at retrieval.",
    )
    for note in notes:
        for release in ("No verified release evidence through 2026-10-11 is available for this card.",
                        "Latest release: v1 (2026-10-10) - Updated UI",
                        f"Latest release: v1 (2026-10-10) - Roadmap\n  {description}",
                        f"Release: v1 (2026-10-10) - Notes\r\n## Planned features:\r\n\r\n  {description}",
                        "Latest release: v1 (2026-10-10) - " + f"\r\n  {description}".rjust(150, "x"),
                        "Release: v1 (2026-10-10) - " + f"Notes\n  {description}\nMore".ljust(150, "x"),
                        "Latest release: v1 (2026-10-10) - Updated UI\nRelease notes continued",
                        "Latest release: v1 (2026-10-10) - Requests\n  - Transcribe meeting recordings.",
                        "Release: v1 (2026-10-10)"):
            card = _repo_snapshot("project", "alice/recorder", 1, 0, "alice")
            header = f"Project: alice/recorder (1 star)\n  {note}\n  {release}"
            card.body = f"{card.title}\n{header}\n  {description}\n  README: Setup"
            card.snippet = "An unrelated comment."
            assert rerank._project_description(card) == description
            assert rerank.candidate_counts_for_topic(_rank(topic, {"github": [card]})[0], topic)
            card.body = f"{card.title}\n{header}\n  README: {description}"
            assert rerank._project_description(card) == "", release
            assert not rerank.candidate_counts_for_topic(_rank(topic, {"github": [card]})[0], topic)


def test_github_issues_and_prs_keep_their_engagement():
    issue = _item("i", "github", "SQLite WAL corruption", TO, {"reactions": 50, "comments": 80})
    issue.metadata = {"labels": [], "state": "open", "is_pr": False}
    pr = _item("p", "github", "Fix WAL checkpoint", TO, {"reactions": 12, "comments": 30})
    pr.metadata = {"labels": [], "state": "closed", "is_pr": True}
    assert 40 <= signals.engagement_score(issue) <= 55
    assert signals.engagement_score(pr) > 0


def test_repo_snapshot_gets_no_first_party_credit_or_floor():
    # "sqlite" is a topic-token handle (pipeline._topic_first_party_candidates)
    # and the project card's author is the repo owner, so it matched.
    card = _repo_snapshot("g", "sqlite/sqlite", 96000, 24, "sqlite")
    with_handle = _rank("SQLite", {"github": [card]}, handles={"sqlite"})[0]
    card2 = _repo_snapshot("g", "sqlite/sqlite", 96000, 24, "sqlite")
    without = _rank("SQLite", {"github": [card2]})[0]
    assert "first-party" not in (with_handle.explanation or "")
    assert with_handle.final_score == without.final_score


def test_person_mode_repo_card_is_not_floored_but_not_pruned():
    card = _repo_snapshot("o", "steipete/peekaboo", 3000, 12, "steipete",
                          labels=["person-profile", "own-repo"])
    c = _candidate(author="steipete", text=card.title, rel=0.0, source="github")
    c.source_items = [card]
    _rerank_one_with_peers("Peter Steinberger", c, {"steipete"}, primary_handle="steipete")
    assert c.final_score < rerank.FIRST_PARTY_FLOOR
    assert "entity-miss" not in (c.explanation or "")
    assert rerank.prune_fallback_entity_misses([c], topic="Peter Steinberger") == [c]


def test_96k_star_repo_card_does_not_outrank_equally_relevant_380_point_hn_story():
    title = "sqlite/sqlite SQLite source repository"
    card = _repo_snapshot("g", "sqlite/sqlite", 96000, 24, "sqlite")
    card.title = card.body = title
    hn = _item("hn", "hackernews", title, "2026-10-09", {"points": 380, "comments": 166})
    ranked = _rank("SQLite", {"github": [card], "hackernews": [hn]}, handles={"sqlite"})
    assert [c.item_id for c in ranked] == ["hn", "g"]


# --- View-weighted platforms are calibrated on a view scale -------------------
# 2026-10-11 e2e: a 117-view YouTube video ranked #2 for SQLite, and 655-view
# TikToks with 17 likes scored near a 9,676-upvote Reddit thread, because
# log1p(views) dominates engagement_raw for YouTube/TikTok/Instagram while the
# reference was calibrated like votes.

def _score(source, engagement):
    return signals.engagement_score(_item("i", source, "t", TO, engagement))


def test_view_platform_scores_land_in_intended_bands():
    # A barely-watched upload is near the bottom, like a 3-like X post (~8).
    assert _score("youtube", {"views": 117, "likes": 1}) <= 10
    assert _score("tiktok", {"views": 1000}) <= 15
    # Hundreds of views and a few dozen likes: low, below a 50-upvote Reddit post.
    assert 10 <= _score("tiktok", {"views": 655, "likes": 17}) <= 25
    assert _score("tiktok", {"views": 655, "likes": 17}) < _score(
        "reddit", {"score": 50, "num_comments": 20, "upvote_ratio": 0.9})
    # A real hit is strong; ~1M+ views nears the top.
    assert 60 <= _score("tiktok", {"views": 133690, "likes": 8441, "comments": 192}) <= 80
    assert 75 <= _score("youtube", {"views": 726269, "likes": 13031, "comments": 1300}) <= 92
    assert _score("youtube", {"views": 5_000_000, "likes": 150_000, "comments": 5000}) >= 95
    assert _score("instagram", {"views": 1_000_000, "likes": 50_000, "comments": 1000}) >= 80


def test_655_view_tiktok_scores_well_below_9676_upvote_reddit_thread():
    tiktok = _score("tiktok", {"views": 655, "likes": 17})
    reddit = _score("reddit", {"score": 9676, "num_comments": 455, "upvote_ratio": 0.95})
    assert reddit - tiktok >= 60


# --- Digg engagement follows Digg Score, source count and author count -------

def _digg_score(engagement):
    return signals.engagement_score(_item("d", "digg", "t", TO, engagement))


def test_digg_story_with_a_top_score_saturates_and_a_small_one_does_not():
    # The largest story of a 30-day sample, and one from its lower half.
    big = _digg_score({"postCount": 120, "uniqueAuthors": 90, "digg_score": 1286})
    small = _digg_score({"postCount": 5, "uniqueAuthors": 4, "digg_score": 30})
    assert big >= 98
    assert 40 <= small <= 65
    # The tenth of 99 sampled stories (the top-decile boundary) sits near the top.
    assert 88 <= _digg_score({"postCount": 27, "uniqueAuthors": 22, "digg_score": 150}) <= 100


def test_digg_stories_with_equal_counts_rank_by_digg_score():
    counts = {"postCount": 20, "uniqueAuthors": 15}
    quiet = _item("quiet", "digg", "SQLite 4 ships", TO, {**counts, "digg_score": 40})
    loud = _item("loud", "digg", "SQLite 4 ships", TO, {**counts, "digg_score": 400})

    assert signals.engagement_score(loud) > signals.engagement_score(quiet)
    ranked = signals.annotate_stream(
        [quiet, loud], "SQLite 4", "balanced_recent", reference_date=TO, max_days=30
    )
    assert [item.item_id for item in ranked] == ["loud", "quiet"]


def test_digg_cluster_without_a_score_still_scores_from_its_counts():
    assert _digg_score({"postCount": 3, "uniqueAuthors": 2}) > 0
    assert _digg_score({"postCount": 100, "uniqueAuthors": 100}) >= 98
