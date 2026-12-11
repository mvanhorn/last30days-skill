"""A PR discussion can contain a project review even when its issue comments are empty."""
from copy import deepcopy

import pytest

from lib import fusion, github, normalize, render, schema


PR = "https://github.com/team/browser/pull/7"
API = "https://api.github.com/repos/team/browser/issues/7"
DAY = "2024-03-05"
STAMP = DAY + "T12:00:00Z"
AFTER = "2024-03-06T00:00:00Z"


def review(author="maintainer", number=10, **overrides):
    return {
        "event": "reviewed", "user": {"login": author, "type": "User"}, "author_association": "MEMBER",
        "state": "commented", "submitted_at": STAMP, "updated_at": STAMP,
        "body": "The label works in three browsers.", "html_url": f"{PR}#pullrequestreview-{number}",
        **overrides,
    }


def reply(number, score):
    return {
        "event": "commented", "id": number, "body": f"Feedback {number}", "user": {"login": "reader"},
        "created_at": STAMP, "updated_at": STAMP, "reactions": {"total_count": score},
        "html_url": f"{PR}#issuecomment-{number}",
    }


def parse():
    [item] = github.parse_github_response({"items": [{
        "html_url": PR, "title": "Read select labels", "body": "Uses the label attribute.",
        "user": {"login": "contributor"}, "created_at": STAMP, "state": "closed", "closed_at": STAMP,
        "pull_request": {"merged_at": STAMP}, "comments": 2,
    }], "context": {"core": "labels", "from_date": DAY, "to_date": DAY}})
    return item


def run(monkeypatch, pages):
    calls = []
    def fetch(url, *, timeout):
        assert 0 < timeout <= 15
        calls.append(url)
        return pages[url]
    monkeypatch.setattr(github, "_fetch_json", fetch)
    [item] = github.enrich_with_comments([parse()], depth="quick", to_date=DAY)
    return item, calls


def test_one_public_timeline_supplies_the_description_comments_and_mergers_review(monkeypatch):
    merged = {"event": "merged", "actor": {"login": "maintainer"}, "created_at": STAMP}
    by_merger = review(author_association="CONTRIBUTOR")
    by_member = review("other", 11, submitted_at=DAY + "T14:00:00Z", body="Second review.")
    item, calls = run(monkeypatch, {f"{API}/timeline?per_page=100": [
        reply(1, 2), by_merger, reply(2, 9), by_member, merged,
    ]})
    assert calls == [f"{API}/timeline?per_page=100"]
    [source] = normalize.normalize_source_items("github", [item], DAY, DAY)
    assert [c["score"] for c in source.metadata["top_comments"]] == [9, 2]
    assert source.engagement["comments"] == 2
    candidate = schema.Candidate(candidate_id="c", item_id=source.item_id, source="github", url=PR,
        title=source.title, snippet=source.snippet, source_items=[source], subquery_labels=[],
        native_ranks={}, local_relevance=1, freshness=1, engagement=1, source_quality=1, rrf_score=1)
    for output in (schema._agent_summary(candidate), "\n".join(render._render_candidate(candidate, "1."))):
        assert "Uses the label attribute." in output and "Feedback 2" in output
        assert f"PR merged {DAY} by maintainer" in output
        assert "Review by maintainer" in output and DAY in output
        assert by_merger["body"] in output and by_merger["html_url"] in output
        assert "Second review." not in output
    report = schema.Report(
        topic="labels", range_from=DAY, range_to=DAY, generated_at=STAMP,
        provider_runtime=schema.ProviderRuntime("local", "fixture-planner", "fixture-reranker"),
        query_plan=schema.QueryPlan("research", "strict_recent", "story", "labels", [], {}),
        clusters=[schema.Cluster("cluster-c", candidate.title, ["c"], ["c"], ["github"], 1)],
        ranked_candidates=[candidate], items_by_source={"github": [source]}, errors_by_source={},
    )
    exported = schema.to_agent_export(report)
    for summary in (exported["results"][0]["summary"], exported["clusters"][0]["summary"]):
        assert f"Comment by reader: Feedback 2 — {PR}#issuecomment-2" in summary
        assert f"Comment by reader: Feedback 1 — {PR}#issuecomment-1" in summary
    assert by_merger["body"] not in candidate.snippet
    without = deepcopy(source)
    without.metadata.pop("github_review")
    without.metadata.pop("github_merge_actor")
    combined = fusion.merge_source_items(without, source)
    assert combined.metadata["github_review"] == source.metadata["github_review"]
    assert combined.metadata["github_merge_actor"] == source.metadata["github_merge_actor"]


@pytest.mark.parametrize("entry", [
    review(body=""), review(body="LGTM, thanks @author!"), review(body="👍"), review(state="PENDING"),
    review(state="dismissed"), review(submitted_at=AFTER), review(updated_at=AFTER),
    review(updated_at=None), review(submitted_at=None), review(author="contributor"),
    review(author="helper[bot]"), review(user={"login": "helper", "type": "Bot"}),
    review(html_url=PR.replace("/7", "/8") + "#pullrequestreview-10"),
    review(author_association="CONTRIBUTOR"),
])
def test_no_unpublished_misattributed_or_pure_acknowledgement_review(monkeypatch, entry):
    future_merge = {"event": "merged", "actor": {"login": "maintainer"}, "created_at": AFTER}
    item, _ = run(monkeypatch, {f"{API}/timeline?per_page=100": [entry, future_merge]})
    assert not item["metadata"].get("github_review")
    assert not item["metadata"].get("github_merge_actor")


@pytest.mark.parametrize(("actor", "display"), [
    ({"login": "owner", "type": "User"}, " by owner"),
    ({"login": "queue[bot]", "type": "Bot"}, " by queue[bot]"),
    ({"login": "queue", "type": "Bot"}, " by queue (bot)"),
    (None, ""),
])
def test_merge_actor_is_independent_from_who_authored_and_who_reviewed(monkeypatch, actor, display):
    entry = review("reviewer", state="approved")
    item, _ = run(monkeypatch, {f"{API}/timeline?per_page=100": [
        entry, {"event": "merged", "actor": actor, "created_at": STAMP},
    ]})
    [source] = normalize.normalize_source_items("github", [item], DAY, DAY)
    assert source.metadata["github_review"]["author"] == "reviewer"
    assert schema.github_search_status(source) == f"PR merged {DAY}{display}"
    source.metadata["github_search_outcome"] = {"state": "unmerged", "date": DAY}
    assert schema.github_search_status(source) == f"PR unmerged as of {DAY}"
    source.metadata["github_search_outcome"] = {"state": "merged", "date": "2024-03-04"}
    assert schema.github_search_status(source) == "PR merged 2024-03-04"


def test_saved_review_url_must_cite_this_submission(monkeypatch):
    item, _ = run(monkeypatch, {f"{API}/timeline?per_page=100": [review()]})
    [source] = normalize.normalize_source_items("github", [item], DAY, DAY)
    source.metadata["github_review"]["url"] = PR.replace("/7", "/8") + "#pullrequestreview-10"
    assert schema.github_review_evidence(source) is None


def test_busy_timeline_recovers_more_recent_review_without_truncating_old_comment_budget(monkeypatch):
    filler = {"event": "committed"}
    first = [reply(1, 2)] + [filler] * 99
    second = [review(body="Fails on Safari.", state="changes_requested")] + [filler] * 99
    item, calls = run(monkeypatch, {f"{API}/timeline?per_page=100": first,
        f"{API}/timeline?per_page=100&page=2": second, f"{API}/comments?per_page=100": [reply(1, 2), reply(2, 11)]})
    assert calls == [f"{API}/timeline?per_page=100", f"{API}/timeline?per_page=100&page=2", f"{API}/comments?per_page=100"]
    assert [c["score"] for c in item["metadata"]["top_comments"]] == [11, 2]
    assert item["metadata"]["github_review"]["excerpt"] == "Fails on Safari."


def test_unavailable_timeline_keeps_public_issue_comments(monkeypatch):
    item, calls = run(monkeypatch, {f"{API}/timeline?per_page=100": None, f"{API}/comments?per_page=100": [reply(1, 4)]})
    assert calls == [f"{API}/timeline?per_page=100", f"{API}/comments?per_page=100"]
    assert item["metadata"]["top_comments"][0]["url"] == PR + "#issuecomment-1"
    assert not item["metadata"].get("github_review")


def test_stop_between_pages_keeps_available_feedback(monkeypatch):
    calls = []
    def first_page(url, *, timeout):
        calls.append(url)
        return [reply(1, 2)] + [{"event": "committed"}] * 99

    monkeypatch.setattr(github, "_fetch_json", first_page)
    metadata = github._fetch_discussion(parse(), timeout=10, deadline=None, as_of=DAY, stopped=lambda: bool(calls))
    assert calls == [f"{API}/timeline?per_page=100"]
    assert metadata["top_comments"][0]["url"] == PR + "#issuecomment-1"
