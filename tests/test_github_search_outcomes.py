"""A keyword result should say which PR was accepted by the report's UTC cutoff."""

import pytest

from lib import github, normalize, render, schema


def _candidate(fields, cutoff):
    path = "pull" if "pull_request" in fields else "issues"
    row = {
        "html_url": f"https://github.com/team/editor/{path}/7", "title": "Export subtitles",
        "created_at": "2026-11-03T09:00:00Z", "body": "Adds SRT export.", **fields,
    }
    [parsed] = github.parse_github_response({
        "items": [row], "context": {"core": "subtitles", "from_date": "2026-11-01", "to_date": cutoff},
    })
    parsed["metadata"]["top_comments"] = [{"excerpt": "Tried the proposed change."}]
    [item] = normalize.normalize_source_items("github", [parsed], "2026-11-01", cutoff)
    return schema.Candidate(
        candidate_id="c1", item_id=item.item_id, source="github", title=item.title, url=item.url,
        snippet=item.snippet, subquery_labels=[], native_ranks={}, local_relevance=1, freshness=50,
        engagement=0, source_quality=1, rrf_score=0, source_items=[item],
    )


CLOSED = {"state": "closed", "closed_at": "2026-11-04T00:00:00Z"}
MERGED = {**CLOSED, "pull_request": {"merged_at": "2026-11-03T20:00:00-04:00"}}
UNMERGED = {**CLOSED, "pull_request": {"merged_at": None}}


@pytest.mark.parametrize("fields, cutoff, expected", [
    (MERGED, "2026-11-03", "PR unmerged as of 2026-11-03"),
    (MERGED, "2026-11-04", "PR merged 2026-11-04"),
    (UNMERGED, "2026-11-03", "PR with no recorded merge"),
    (UNMERGED, "2026-11-04", "PR closed unmerged 2026-11-04"),
    ({"state": "open", "pull_request": {"merged_at": None}}, "2099-01-01", "PR with no recorded merge"),
    ({**CLOSED, "pull_request": {}}, "2026-11-05", "Pull request"),
    ({**CLOSED, "pull_request": {"merged_at": "unknown"}}, "2026-11-05", "Pull request"),
    (CLOSED, "2026-11-03", "Issue"),
    (CLOSED, "2026-11-04", "Issue closed 2026-11-04"),
])
def test_rendered_keyword_outcome_is_independent_of_comments_and_ranking(fields, cutoff, expected):
    candidate = _candidate(fields, cutoff)
    [item] = candidate.source_items
    assert item.published_at == "2026-11-03"
    assert "Tried the proposed change" in candidate.snippet and expected not in candidate.snippet
    assert schema._agent_summary(candidate) == f"{expected}. {candidate.snippet}"
    compact = "\n".join(render._render_candidate(candidate, "1."))
    assert f" | {expected} | " in compact
    if cutoff == "2026-11-03":
        assert "2026-11-04" not in compact


def test_legacy_or_different_submission_cannot_supply_a_merge_label():
    candidate = _candidate(MERGED, "2026-11-05")
    original = candidate.url
    candidate.url = original.replace("/7", "/8")
    assert schema._agent_summary(candidate) == candidate.snippet
    candidate.url = original
    candidate.source = "hackernews"
    assert schema._agent_summary(candidate) == candidate.snippet
    candidate.source = "github"
    candidate.source_items[0].metadata.pop("github_search_outcome", None)
    assert schema._agent_summary(candidate) == candidate.snippet
