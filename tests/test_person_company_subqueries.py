"""Person runs search their company and product subqueries on their own text."""

from __future__ import annotations

from types import SimpleNamespace

from lib import pipeline, schema


def _plan(*subqueries, person_run=True):
    return schema.QueryPlan(
        "opinion", "balanced_recent", "none", "Heston Liebowitz",
        list(subqueries), {"x": 1.0},
        person_identity_anchors=["Weber"], person_run=person_run,
    )


def _sq(label, query):
    return schema.SubQuery(label, query, query, ["reddit", "x"])


PERSON = SimpleNamespace(full_name="Heston Liebowitz")


def test_company_subquery_searches_its_own_text():
    sq = _sq("company", "Weber grills company news")
    assert pipeline._subquery_stream_topic(
        "Heston Liebowitz", sq, _plan(sq), PERSON) == "Weber grills company news"


def test_subquery_naming_the_person_keeps_the_topic():
    for text in ("Heston Liebowitz Weber", "Liebowitz, Heston interview", "heston liebowitz"):
        sq = _sq("primary", text)
        assert pipeline._subquery_stream_topic(
            "Heston Liebowitz", sq, _plan(sq), PERSON) == "Heston Liebowitz"


def test_company_sharing_the_surname_searches_its_own_text():
    sq = _sq("product", "Dyson vacuum review")
    dyson = SimpleNamespace(full_name="James Dyson")
    assert pipeline._subquery_stream_topic(
        "James Dyson", sq, _plan(sq), dyson) == "Dyson vacuum review"


def test_non_person_runs_are_unchanged():
    sq = _sq("company", "Weber grills company news")
    assert pipeline._subquery_stream_topic(
        "Weber grills", sq, _plan(sq, person_run=False), None) == "Weber grills"


def test_blank_subquery_keeps_the_topic():
    sq = _sq("company", "   ")
    assert pipeline._subquery_stream_topic(
        "Heston Liebowitz", sq, _plan(sq), PERSON) == "Heston Liebowitz"


def test_falls_back_to_topic_name_without_a_person_context():
    sq = _sq("company", "Weber grills company news")
    assert pipeline._subquery_stream_topic(
        "Heston Liebowitz", sq, _plan(sq), None) == "Weber grills company news"
    sq = _sq("primary", "Heston Liebowitz keynote")
    assert pipeline._subquery_stream_topic(
        "Heston Liebowitz", sq, _plan(sq), None) == "Heston Liebowitz"


def test_person_run_passes_each_subquery_its_own_search_topic():
    """Wiring: the company subquery reaches the fetchers as its own text."""
    from unittest.mock import patch

    from lib import person

    name = "Dana Okafor"
    ctx = person.PersonContext(
        full_name=name, employer_name="Northwind Freight",
        employer_domain="northwind.example",
        anchors=["Northwind Freight", "northwind.example"], linkedin_status="no key",
    )
    plan = {
        "intent": "research", "freshness_mode": "balanced_recent", "cluster_mode": "topic",
        "subqueries": [
            {"label": "primary", "search_query": f"{name} Northwind Freight",
             "ranking_query": f"What has {name} done lately?", "sources": ["grounding"]},
            {"label": "company", "search_query": "Northwind Freight earnings",
             "ranking_query": "What is happening at Northwind Freight?",
             "sources": ["grounding"]},
        ],
    }
    seen = {}

    def retrieve(*_args, subquery=None, raw_topic=None, **_kwargs):
        seen[subquery.label] = raw_topic
        return [], {}

    with patch.object(pipeline, "_retrieve_stream", side_effect=retrieve), \
            patch.object(pipeline, "_retry_thin_sources"):
        pipeline.run(topic=name, config={"_person": ctx}, depth="default",
                     requested_sources=["grounding"], web_backend="brave",
                     external_plan=plan)
    assert seen == {"primary": name, "company": "Northwind Freight earnings"}


def _reddit_candidate(title, *, local_relevance=0.4):
    item = schema.SourceItem(
        item_id="r1", source="reddit", title=title, body=title,
        url="https://www.reddit.com/r/grilling/comments/abc/", author="griller",
        published_at="2026-12-08", snippet=title,
    )
    return schema.Candidate(
        "c1", "r1", "reddit", title, item.url, title, ["company"], {"company:reddit": 1},
        local_relevance, 80, 0.6, 0.0, 0.0, source_items=[item],
    )


def test_company_post_matching_employer_anchor_is_not_demoted_or_pruned():
    from lib import rerank

    plan = _plan(_sq("company", "Weber grills company news"))
    ranked = rerank.rerank_candidates(
        topic="Heston Liebowitz", plan=plan,
        candidates=[_reddit_candidate("Weber Searwood or Recteq deck boss?")],
        provider=None, model=None, shortlist_size=10,
    )
    assert len(ranked) == 1
    assert "entity-miss" not in (ranked[0].explanation or "")
    assert rerank.prune_fallback_entity_misses(ranked, topic="Heston Liebowitz") == ranked


def test_non_person_run_still_demotes_entity_misses():
    from lib import rerank

    plan = _plan(_sq("company", "Weber grills company news"), person_run=False)
    plan.person_identity_anchors = []
    ranked = rerank.rerank_candidates(
        topic="Heston Liebowitz", plan=plan,
        candidates=[_reddit_candidate("Weber Searwood or Recteq deck boss?")],
        provider=None, model=None, shortlist_size=10,
    )
    assert "entity-miss" in (ranked[0].explanation or "")


def test_rerank_prompt_flags_person_anchored_candidates():
    from lib import rerank

    candidate = _reddit_candidate("Weber Searwood or Recteq deck boss?")
    candidate.metadata = {rerank.PERSON_ANCHORED_KEY: True}
    prompt = rerank._build_prompt(
        "Heston Liebowitz", _plan(_sq("company", "Weber grills company news")),
        [candidate], primary_entity="Heston Liebowitz",
    )
    assert "person_anchor: true" in prompt
    assert "`person_anchor: true`" in prompt


def test_anchor_only_in_video_transcript_earns_no_exemption():
    from lib import rerank

    transcript = "Welcome to Sidebar. I'm Jesse Weber. Jensen Huang runs Nvidia."
    item = schema.SourceItem(
        item_id="y1", source="youtube", title="11 Bombshells in the Testimony",
        body="11 Bombshells in the Testimony\n" + transcript,
        url="https://www.youtube.com/watch?v=x", author="Law Channel",
        published_at="2026-12-05", snippet=transcript,
        metadata={"transcript_snippet": transcript},
    )
    candidate = schema.Candidate(
        "c2", "y1", "youtube", item.title, item.url, transcript, ["primary"], {"primary:youtube": 1},
        0.4, 80, 0.6, 0.0, 0.0, source_items=[item],
    )
    ranked = rerank.rerank_candidates(
        topic="Heston Liebowitz", plan=_plan(_sq("primary", "Heston Liebowitz Weber")),
        candidates=[candidate], provider=None, model=None, shortlist_size=10,
    )
    assert "entity-miss" in (ranked[0].explanation or "")
    assert not rerank._is_person_anchored(ranked[0])


def _anchored(item):
    from lib import rerank

    candidate = schema.Candidate(
        "c3", item.item_id, item.source, item.title, item.url, item.snippet, ["primary"],
        {f"primary:{item.source}": 1}, 0.4, 80, 0.6, 0.0, 0.0, source_items=[item],
    )
    return rerank._anchor_in_own_text(candidate, ["Weber", "weber.com"])


def test_anchor_only_in_a_reddit_comment_does_not_count():
    comment = "I'd go with a Weber kettle instead"
    item = schema.SourceItem(
        item_id="r2", source="reddit", title="First smoker advice?",
        body="First smoker advice?\nWhat should I buy?\n" + comment,
        url="https://www.reddit.com/r/smoking/comments/x/", snippet=comment,
        metadata={"top_comments": [{"excerpt": comment, "score": 3}]},
    )
    assert not _anchored(item)
    item.body = "First smoker advice?\nThinking about a Weber kettle.\n" + comment
    assert _anchored(item)


def test_anchor_only_in_a_spoken_caption_does_not_count():
    caption = "shout out to my buddy weber for the help"
    item = schema.SourceItem(
        item_id="t1", source="tiktok", title="Brisket day",
        body="Brisket day\n" + caption, url="https://www.tiktok.com/@x/video/1",
        snippet=caption, metadata={"spoken_caption": True},
    )
    assert not _anchored(item)


def test_comment_matching_written_text_keeps_the_written_mention():
    comment = "Weber"
    item = schema.SourceItem(
        item_id="r3", source="reddit", title="First smoker advice?",
        body="First smoker advice?\nConsidering a Weber kettle\n" + comment,
        url="https://www.reddit.com/r/smoking/comments/y/", snippet=comment,
        metadata={"top_comments": [{"excerpt": comment, "score": 2}]},
    )
    assert _anchored(item)


def test_several_appended_comments_are_all_stripped():
    first, second = "Love my Weber", "Mine too"
    item = schema.SourceItem(
        item_id="r4", source="reddit", title="Which pellet grill?",
        body="Which pellet grill?\nNeed advice\n" + first + " " + second,
        url="https://www.reddit.com/r/pelletgrills/comments/z/", snippet=first,
        metadata={"top_comments": [{"excerpt": first}, {"excerpt": second}]},
    )
    assert not _anchored(item)
