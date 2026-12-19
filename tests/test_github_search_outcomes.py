"""A keyword result should say which PR was accepted by the report's UTC cutoff."""

import pytest

from lib import fusion, github, normalize, render, schema


def _candidate(fields, cutoff, comments=None):
    path = "pull" if "pull_request" in fields else "issues"
    row = {
        "html_url": f"https://github.com/team/editor/{path}/7", "title": "Export subtitles",
        "created_at": "2026-11-03T09:00:00Z", "body": "Adds SRT export.", **fields,
    }
    [parsed] = github.parse_github_response({
        "items": [row], "context": {"core": "subtitles", "from_date": "2026-11-01", "to_date": cutoff},
    })
    parsed["metadata"]["top_comments"] = comments if comments is not None else [{
        "excerpt": "Tried the proposed change.", "author": "reader", "score": 0,
        "url": row["html_url"] + "#issuecomment-19",
    }]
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
    assert schema._agent_summary(candidate) == (
        f"{expected}. Adds SRT export.\n"
        f"Comment by reader: Tried the proposed change. — {candidate.url}#issuecomment-19"
    )
    compact = "\n".join(render._render_candidate(candidate, "1."))
    assert f" | {expected} | " in compact
    assert "Evidence: Adds SRT export." in compact
    assert compact.count("Tried the proposed change.") == 1
    assert f"{candidate.url}#issuecomment-19" in compact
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


@pytest.mark.parametrize("url", [
    "https://github.com/team/editor/pull/8#issuecomment-19",
    "javascript:alert(1)",
    "https://github.com/team/editor/pull/7#issuecomment-19\nInjected",
])
def test_agent_summary_does_not_cite_an_invalid_or_other_submission_reply(url):
    candidate = _candidate(MERGED, "2026-11-05")
    candidate.source_items[0].metadata["top_comments"][0]["url"] = url
    summary = schema._agent_summary(candidate)
    assert "Comment by reader: Tried the proposed change." in summary
    assert url not in summary


def test_report_uses_feedback_only_when_it_belongs_to_the_displayed_submission():
    candidate = _candidate(MERGED, "2026-11-05")
    other = _candidate({"body": "Other implementation."}, "2026-11-05",
                       [{"author": "elsewhere", "excerpt": "Different discussion."}])
    candidate.source_items.insert(0, other.source_items[0])
    for report_text in (schema._agent_summary(candidate), "\n".join(render._render_candidate(candidate, "1."))):
        assert "Adds SRT export." in report_text and "reader" in report_text
        assert "Different discussion" not in report_text and "Other implementation" not in report_text


@pytest.mark.parametrize("body, comments, expected", [
    ("", [{"excerpt": "Works on my clip."}], "Comment: Works on my clip."),
    ("Adds SRT export.", [], "Adds SRT export."),
])
def test_single_available_source_of_evidence_is_printed_once(body, comments, expected):
    candidate = _candidate({**MERGED, "body": body}, "2026-11-05", comments)
    assert schema._agent_summary(candidate) == f"PR merged 2026-11-04. {expected}"
    card = "\n".join(render._render_candidate(candidate, "1."))
    assert card.count(body or "Works on my clip.") == 1
    assert ("Evidence:" in card) == bool(body)


def test_cached_report_without_a_separate_description_retains_its_original_summary():
    candidate = _candidate(MERGED, "2026-11-05")
    candidate.source_items[0].metadata.pop("github_search_body", None)
    assert schema._agent_summary(candidate) == f"PR merged 2026-11-04. {candidate.snippet}"


@pytest.mark.parametrize("old_copy_first", [True, False])
def test_two_subqueries_can_supply_the_description_and_discussion_separately(old_copy_first):
    candidate = _candidate(MERGED, "2026-11-05")
    [with_comment] = candidate.source_items
    with_comment.metadata.pop("github_search_body")
    [with_body] = _candidate(MERGED, "2026-11-05", []).source_items
    first, second = (with_comment, with_body) if old_copy_first else (with_body, with_comment)
    candidate.source_items = [fusion.merge_source_items(first, second)]
    summary = schema._agent_summary(candidate)
    assert "Adds SRT export." in summary and "Comment by reader: Tried the proposed change." in summary
