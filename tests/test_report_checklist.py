"""The checklist's lines for a person run's Person Profile block."""

from lib import render, report_checklist

from tests.test_render_person_profile import _profile, _report

PAST_ROLE_BASIS = (
    "profile recent position matches Northwind Freight "
    "(Director of Operations at Northwind Freight, 2021-03 to 2025-06)"
)


def _checklist(rendered):
    return report_checklist.build(rendered, environ={})


def _person_checklist(**overrides):
    return _checklist(render.render_compact(_report(_profile(**overrides))))


def _bullets(block):
    return [line for line in block.splitlines() if line.startswith("• ")]


def _bullet(block, marker):
    found = [line for line in _bullets(block) if marker in line]
    assert len(found) == 1, (marker, _bullets(block))
    return found[0]


def test_confirmed_profile_requires_the_bio_lead():
    lead = _bullet(_person_checklist(), "Person bio:")
    assert "bold lead" in lead
    assert "current role and organization" in lead
    assert "1-3 sentences" in lead
    assert "start date only when the block gives one" in lead


def test_confirmed_profile_dates_every_older_fact():
    dates = _bullet(_person_checklist(), "real date")
    assert "date is unknown" in dates
    assert "never this month's news" in dates


def test_confirmed_profile_carries_the_privacy_rule():
    privacy = _bullet(_person_checklist(), "home address")
    for field in ("phone number", "personal email", "family members", "net worth"):
        assert field in privacy
    assert "data-broker" in privacy


def test_matched_past_role_is_named_only_when_the_basis_names_one():
    assert "past role" not in _person_checklist()
    past = _bullet(_person_checklist(match_basis=[PAST_ROLE_BASIS]), "past role")
    assert "which past role and dates confirmed the identity" in past
    assert "label its news as their former company's" in past
    assert "never call its products theirs" in past


def test_quiet_is_allowed_once_when_posts_were_read_and_nothing_first_party_is_in_the_window():
    quiet = _bullet(_person_checklist(), "quiet")
    assert "say so once, neutrally" in quiet
    assert "Quiet month, built from older background" in quiet


def test_quiet_is_ruled_out_when_any_condition_fails():
    for overrides in (
        {"posts_read": False},
        {"in_window_posts": 2, "first_party_in_window": 2},
        {"first_party_in_window": 1},
        {"linkedin_status": "no key"},
    ):
        quiet = _bullet(_person_checklist(**overrides), "quiet")
        assert "Do not call the person quiet" in quiet, overrides
        assert "say so once" not in quiet, overrides


def test_hedged_profile_gets_the_hedged_opening_and_no_confirmed_lead():
    block = _person_checklist(
        identity_status="hedged", identity_reason="likely match, not confirmed",
        match_basis=["only LinkedIn profile with this exact name; nothing to check it against"],
        anchors=[], posts_read=False,
    )
    opening = _bullet(block, "likely match, not confirmed")
    assert "first sentence" in opening
    assert "posts, links and handles may be used, each carrying that hedge" in opening
    assert "no handle" not in opening
    assert "bold lead" not in block
    assert "past role" not in block
    _bullet(block, "home address")


def test_uncertain_profile_opens_with_who_could_not_be_identified():
    block = _person_checklist(
        identity_status="uncertain", identity_reason="2 LinkedIn profiles share this exact name",
        match_basis=[], anchors=[], posts_read=False, linkedin_status="profile not found",
    )
    opening = _bullet(block, "could not be identified")
    assert "no profile facts" in opening
    assert "bold lead" not in block


def test_no_person_profile_block_adds_no_person_bullets():
    block = _checklist(render.render_compact(_report()))
    assert "Person Profile" not in block
    for marker in ("Person bio", "bold lead", "past role", "real date", "quiet", "home address",
                   "likely match", "could not be identified"):
        assert marker not in block, marker


def test_person_rules_leave_the_other_checklist_lines_unchanged():
    with_profile = _bullets(_person_checklist())
    without = _bullets(_checklist(render.render_compact(_report())))
    assert [line for line in with_profile if line in without] == without
    assert len(with_profile) - len(without) <= 5


def test_anchored_run_without_a_profile_states_no_role():
    block = _person_checklist(
        identity_status="not checked", linkedin_status="failed", match_basis=[],
        profile={}, bio={}, posts_read=False,
    )
    opening = _bullet(block, "Person bio:")
    assert "has no profile facts" in opening
    assert "state no role" in opening
    assert "bold lead" not in block
    assert "real date" not in block


def test_anchored_run_without_a_profile_does_not_blame_linkedin():
    block = _person_checklist(
        identity_status="not checked", linkedin_status="no key", match_basis=[],
        profile={}, bio={}, posts_read=False,
    )
    opening = _bullet(block, "Person bio:")
    assert "no career lines or bio were found for this person" in opening
    assert "LinkedIn read failed" not in opening


def test_a_trusted_bio_without_a_linkedin_profile_counts_as_profile_facts():
    block = _person_checklist(
        identity_status="not checked", linkedin_status="no key", match_basis=[],
        profile={}, posts_read=False,
    )
    opening = _bullet(block, "Person bio:")
    assert "state no role" not in opening
    assert "bold lead" in opening
    assert "start date only when the block gives one" in opening


def test_a_bio_from_the_persons_own_site_counts_as_profile_facts():
    rendered = render.render_compact(_report(_profile(
        identity_status="not checked", linkedin_status="no key", match_basis=[],
        profile={}, bio={}, posts_read=False,
        personal_site={"url": "https://danaokafor.example/", "bio": "Dana Okafor builds routing tools."},
    )))
    assert "- Bio from the person's own site" in rendered
    assert "state no role" not in _bullet(_checklist(rendered), "Person bio:")


def test_quiet_is_ruled_out_when_the_person_lookups_timed_out():
    quiet = _bullet(_person_checklist(timed_out=True, posts_read=True), "quiet")
    assert "Do not call the person quiet" in quiet
    assert "say so once" not in quiet


def test_an_anchored_run_whose_only_facts_are_background_pages_uses_them():
    block = _person_checklist(
        identity_status="not checked", linkedin_status="no key", match_basis=[],
        profile={}, bio={}, posts_read=False,
        background={"status": "checked", "pages": [{
            "url": "https://conf.example.org/talk", "title": "A talk", "date": "2025-09-12",
            "snippet": "Dana Okafor of Northwind Freight on port congestion.",
        }]},
    )
    opening = _bullet(block, "Person bio:")
    assert "older background pages are the bio" in opening
    assert "never present a page's role as a confirmed current role" in opening
    assert "has no profile facts" not in opening
    assert _bullet(block, "real date")


def test_ongoing_history_role_is_never_called_a_former_employer():
    ongoing = (
        "profile current employer matches Northwind Freight "
        "(Director of Operations at Northwind Freight, 2021-03 to Present)"
    )
    block = _person_checklist(match_basis=[ongoing])
    assert "former company" not in block
    assert "past role" not in block
