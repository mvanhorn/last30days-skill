"""A person's low-engagement X replies do not outrank their own posts."""

from __future__ import annotations

from lib import rerank, schema


def _plan(person_run=True):
    return schema.QueryPlan(
        "opinion", "balanced_recent", "none", "Peter Yang",
        [schema.SubQuery("primary", "Peter Yang", "Peter Yang", ["x", "linkedin"])],
        {"x": 1.0}, person_identity_anchors=["Behind the Craft"], person_run=person_run,
    )


def _candidate(cid, source, title, *, author, likes, comments=0, own=False, mentions=(), relevance=0.2):
    item = schema.SourceItem(
        item_id=cid, source=source, title=title, body=title,
        url=f"https://example.invalid/{cid}", author=author,
        published_at="2026-12-12", date_confidence="high", snippet=title,
        engagement={"likes": likes, "comments": comments},
        metadata={"identity_anchor": True} if own else {"mentioned_handles": list(mentions)},
    )
    return schema.Candidate(
        cid, cid, source, title, item.url, title, ["primary"], {f"primary:{source}": 1},
        relevance, 80, likes + comments, 0.6, 0.01, source_items=[item],
    )


def _rank(candidates, plan):
    return rerank.rerank_candidates(
        topic="Peter Yang", plan=plan, candidates=candidates, provider=None, model=None,
        shortlist_size=10, resolved_handles={"petergyang"}, primary_handle="petergyang",
    )


def _reply(likes):
    return _candidate("x1", "x", "@rasmic is it worth watching in theaters",
                      author="petergyang", likes=likes, mentions=["rasmic"], relevance=0.3)


def _linkedin_post():
    return _candidate("li1", "linkedin", "My review of GTA 6 after beating the game in 70 hours",
                      author="Peter Yang", likes=145, comments=28, own=True, relevance=0.3)


def test_low_engagement_reply_ranks_below_own_linkedin_post():
    ranked = _rank([_reply(1), _linkedin_post()], _plan())
    assert [c.candidate_id for c in ranked] == ["li1", "x1"]
    reply = next(c for c in ranked if c.candidate_id == "x1")
    assert reply.final_score < rerank.INTERACTION_FLOOR
    assert reply.metadata["interaction_targets"] == ["rasmic"]


def test_engaged_reply_keeps_the_interaction_floor_in_a_person_run():
    ranked = _rank([_reply(rerank.PERSON_REPLY_MIN_LIKES), _linkedin_post()], _plan())
    reply = next(c for c in ranked if c.candidate_id == "x1")
    assert reply.final_score >= rerank.INTERACTION_FLOOR


def test_own_linkedin_post_gets_the_first_party_floor():
    ranked = _rank([_linkedin_post()], _plan())
    assert ranked[0].final_score >= rerank.FIRST_PARTY_FLOOR


def test_non_person_run_keeps_the_interaction_floor():
    plan = _plan(person_run=False)
    plan.person_identity_anchors = []
    ranked = _rank([_reply(1)], plan)
    assert ranked[0].final_score >= rerank.INTERACTION_FLOOR


def test_rerank_prompt_marks_own_linkedin_post_first_party():
    prompt = rerank._build_prompt(
        "Peter Yang", _plan(), [_linkedin_post()], primary_entity="Peter Yang",
    )
    assert "first_party: true" in prompt
