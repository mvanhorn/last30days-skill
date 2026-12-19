"""The person resolve step in ``main``: LinkedIn, bio page, and handles.

A person run resolves who the person is before the X-handle gate, because a
handle found on their profile or bio page changes which lanes run. These
tests drive ``main`` with the LinkedIn lookup faked at ``lib.http.request``
and the bio lane faked at its entry point, and read what reaches
``pipeline.run``.
"""

from __future__ import annotations

import io
import sys
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import pytest

import last30days as cli
from lib import deepline, employer_site, http

NAME = "Dana Okafor"
EMPLOYER = "Northwind Freight:northwind.example"
PROFILE_URL = "https://www.linkedin.com/in/dana-okafor"
DEEPLINE = "https://code.deepline.com/api/v2/integrations"
DIAG = {
    "available_sources": ["reddit", "x", "hackernews", "github"],
    "providers": {"google": False, "openai": False, "xai": False},
    "x_backend": None,
    "bird_installed": False,
    "bird_authenticated": False,
    "bird_username": None,
    "native_web_backend": None,
    "permission_preflight": {},
}
PLAN_WITH_X = (
    '{"intent":"general","freshness_mode":"balanced_recent","cluster_mode":"none",'
    '"subqueries":[{"label":"primary","search_query":"Dana Okafor","ranking_query":'
    '"What has Dana Okafor done lately?","sources":["reddit","x","hackernews"],"weight":1.0}]}'
)
HOSTED = {"CLAUDECODE": "1"}
NO_BIO = {"status": "not found", "url": "", "title": "", "bio": "", "links": [], "domain": "northwind.example"}


def _profile(websites: list[str], company: str = "Northwind Freight") -> dict:
    return {"status": "completed", "result": {"data": {"element": {
        "firstName": "Dana", "lastName": "Okafor",
        "headline": f"VP Operations at {company}",
        "linkedinUrl": PROFILE_URL,
        "currentPosition": [{"position": "VP Operations", "companyName": company,
                             "startDate": {"text": "Mar 2024"}}],
        "experience": [],
        "websites": websites,
    }}}}


class _RetrievalReached(Exception):
    pass


NO_SITE = {"status": "not found", "url": "", "title": "", "bio": "", "links": [], "domain": "", "feeds": []}


def _run_main(
    monkeypatch, argv, *, websites=(), bio=None, config=None, host_env=None, auto=None, socials=None, treg=None,
    profile=None, site=None, feed=None, profile_delay=0.0,
):
    for name in ("LAST30DAYS_API_KEY", "LAST30DAYS_API_BASE", "LAST30DAYS_MEMORY_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LAST30DAYS_SKIP_PREFLIGHT", "1")
    for name, value in (host_env or {}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["last30days.py", *argv])

    requests: list[str] = []

    def fake_request(method, url, headers=None, json_data=None, **kwargs):
        requests.append(url)
        if url == f"{DEEPLINE}/harvestapi_get_profile/execute":
            if profile_delay:
                time.sleep(profile_delay)
            if callable(profile):
                return profile()
            return profile if profile is not None else _profile(list(websites))
        if url == f"{DEEPLINE}/limadata_find_person_profiles/execute":
            return {"status": "completed", "result": {"data": {"linkedin_url": PROFILE_URL}}}
        if treg and url in treg:
            return treg[url]
        raise AssertionError(f"unexpected request to {url}")

    bio_lane = bio if callable(bio) else mock.Mock(return_value=dict(bio or NO_BIO))
    site_lane = site if site is not None else mock.Mock(return_value=dict(NO_SITE))
    feed_lane = feed if feed is not None else mock.Mock(
        side_effect=lambda name, url, **kw: {"status": "not found", "url": url, "title": "", "posts": []},
    )
    run_mock = mock.Mock(side_effect=_RetrievalReached)
    err = io.StringIO()
    cfg = {"OPENROUTER_API_KEY": "dummy-openrouter-key-000", "DEEPLINE_API_KEY": "dl-test-key"}
    cfg.update(config or {})
    with mock.patch.object(cli.env, "get_config", return_value=cfg), \
         mock.patch.object(cli.pipeline, "diagnose", mock.Mock(return_value=dict(DIAG))), \
         mock.patch.object(cli.pipeline, "run", run_mock), \
         mock.patch.object(http, "request", fake_request), \
         mock.patch.object(employer_site, "find_bio", bio_lane), \
         mock.patch.object(employer_site, "read_personal_site", site_lane), \
         mock.patch.object(employer_site, "read_feed", feed_lane), \
         mock.patch("lib.resolve.auto_resolve", mock.Mock(return_value=dict(auto or {}))), \
         mock.patch("lib.resolve.official_site_socials", mock.Mock(return_value=dict(socials or {"x_handle": "", "github_user": ""}))), \
         mock.patch.object(cli.ui, "ProgressDisplay", return_value=mock.Mock()), \
         redirect_stdout(io.StringIO()), redirect_stderr(err):
        try:
            rc = cli.main()
        except _RetrievalReached:
            rc = None
        except SystemExit as exc:
            rc = exc.code
    return rc, err.getvalue(), run_mock, requests


def _person(run_mock):
    return run_mock.call_args.kwargs["config"]["_person"]


def test_profile_x_link_feeds_the_x_lane_as_a_derived_handle(monkeypatch):
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        websites=["https://x.com/danaokafor", "https://github.com/dokafor"], host_env=HOSTED,
    )
    assert rc is None, err
    assert run_mock.call_args.kwargs["x_handle"] == "danaokafor"
    assert run_mock.call_args.kwargs["github_user"] == "dokafor"
    assert _person(run_mock).derived_handles == {"x": "danaokafor", "github": "dokafor"}


def test_host_x_handle_beats_the_bio_page(monkeypatch):
    bio = dict(NO_BIO, status="found", links=["https://x.com/dana_bio"])
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--x-handle", "dana_host", "--plan", PLAN_WITH_X],
        bio=bio, host_env=HOSTED,
    )
    assert rc is None, err
    assert run_mock.call_args.kwargs["x_handle"] == "dana_host"
    assert "x" not in _person(run_mock).derived_handles


def test_bio_page_links_win_over_profile_websites(monkeypatch):
    bio = dict(NO_BIO, status="found", links=["https://x.com/dana_bio"])
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        websites=["https://x.com/dana_profile"], bio=bio, host_env=HOSTED,
    )
    assert rc is None, err
    assert run_mock.call_args.kwargs["x_handle"] == "dana_bio"


def test_company_x_account_is_not_a_derived_handle(monkeypatch):
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        websites=["https://x.com/NorthwindFreight", "https://www.northwind.example/", "https://danaokafor.example"],
        host_env=HOSTED,
    )
    assert rc is None, err
    assert run_mock.call_args.kwargs["x_handle"] is None
    assert _person(run_mock).derived_handles == {"site": "https://danaokafor.example"}


NO_LINKEDIN = {"DEEPLINE_API_KEY": ""}
BIO_LINKS = ["https://x.com/dana_bio", "https://github.com/dana-bio", "https://danabio.example"]


def _unchecked_bio_run(monkeypatch, employer_args, bio_domain):
    bio = dict(NO_BIO, status="found", url=f"https://{bio_domain}/team/dana-okafor" if bio_domain else "",
               links=list(BIO_LINKS), domain=bio_domain)
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, *employer_args, "--plan", PLAN_WITH_X],
        bio=bio, config=NO_LINKEDIN, host_env=HOSTED,
    )
    assert rc is None, err
    person = _person(run_mock)
    assert person.identity_status == "not checked"
    return run_mock, person


def test_unchecked_identity_takes_handles_from_a_bio_on_the_named_employer_site(monkeypatch):
    run_mock, person = _unchecked_bio_run(monkeypatch, ["--employer", EMPLOYER], "northwind.example")
    assert run_mock.call_args.kwargs["x_handle"] == "dana_bio"
    assert run_mock.call_args.kwargs["github_user"] == "dana-bio"
    assert person.derived_handles["x"] == "dana_bio"


def test_unchecked_identity_takes_handles_from_a_bio_under_the_work_email_domain(monkeypatch):
    run_mock, _ = _unchecked_bio_run(
        monkeypatch, ["--employer", "Northwind Freight", "--email", "dana@northwind.example"], "team.northwind.example",
    )
    assert run_mock.call_args.kwargs["x_handle"] == "dana_bio"


@pytest.mark.parametrize("employer_args, bio_domain", [
    (["--employer", "Northwind Freight"], "northwind-freight.example"),
    (["--employer", EMPLOYER], "evilnorthwind.example"),
    (["--employer", EMPLOYER], ""),
])
def test_unchecked_identity_takes_no_handles_from_a_bio_the_user_did_not_name(monkeypatch, employer_args, bio_domain):
    run_mock, person = _unchecked_bio_run(monkeypatch, employer_args, bio_domain)
    assert run_mock.call_args.kwargs["x_handle"] is None
    assert run_mock.call_args.kwargs["github_user"] is None
    assert person.derived_handles == {}
    assert person.bio["links"] == BIO_LINKS


def test_confirmed_identity_takes_handles_from_a_looked_up_company_bio(monkeypatch):
    find_bio = _bio_by_domain({
        "okaforstudio.example": dict(
            NO_BIO, status="found", url="https://okaforstudio.example/about", domain="okaforstudio.example",
            links=["https://x.com/dana_studio"],
        ),
    })
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        bio=find_bio, host_env=HOSTED, profile=_full_profile(),
    )
    assert rc is None, err
    person = _person(run_mock)
    assert person.identity_status == "confirmed"
    assert person.bio["domain"] == "okaforstudio.example"
    assert run_mock.call_args.kwargs["x_handle"] == "dana_studio"


def test_person_run_with_no_handles_passes_the_x_handle_gate(monkeypatch):
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--plan", PLAN_WITH_X], host_env=HOSTED,
    )
    assert rc is None, err
    assert "X handle decision missing" not in err
    assert "No X handle:" in err
    assert run_mock.call_args.kwargs["x_handle"] is None


def test_person_run_ignores_handles_auto_resolve_picked_by_mention_count(monkeypatch):
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--auto-resolve"],
        auto={"x_handle": "dana_namesake", "github_user": "dana-namesake"}, host_env=HOSTED,
    )
    assert rc is None, err
    assert run_mock.call_args.kwargs["x_handle"] is None
    assert run_mock.call_args.kwargs["github_user"] is None


def test_person_run_ignores_handles_from_an_auto_resolved_official_site(monkeypatch):
    # A host whose label matches the bare name may be a namesake's site.
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--auto-resolve"],
        auto={"trustpilot_domain": "danaokafor.example"},
        socials={"x_handle": "dana_namesake", "github_user": "dana-namesake"}, host_env=HOSTED,
    )
    assert rc is None, err
    assert run_mock.call_args.kwargs["x_handle"] is None
    assert run_mock.call_args.kwargs["github_user"] is None


def test_resolve_deadline_lets_the_run_proceed_and_records_a_timeout(monkeypatch):
    monkeypatch.setattr(cli, "PERSON_RESOLVE_SECONDS", 0.5)
    # The paid client will not start a call with under its usual floor left.
    monkeypatch.setattr(deepline, "MIN_ATTEMPT_SECONDS", 0.0)
    release = threading.Event()

    def slow_bio(*args, **kwargs):
        release.wait(5)
        return dict(NO_BIO)

    started = time.monotonic()
    try:
        rc, err, run_mock, _ = _run_main(
            monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
            websites=["https://x.com/danaokafor"], bio=slow_bio, host_env=HOSTED,
        )
    finally:
        release.set()
    assert time.monotonic() - started < 4
    assert rc is None, err
    person = _person(run_mock)
    assert person.timed_out is True
    assert person.linkedin_status == "checked"
    assert run_mock.call_args.kwargs["x_handle"] == "danaokafor"


def test_end_to_end_person_run_reaches_the_pipeline_resolved(monkeypatch):
    bio = dict(NO_BIO, status="found", url="https://northwind.example/team/dana-okafor",
               links=["https://github.com/dokafor"])
    rc, err, run_mock, requests = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--email", "dana.okafor@northwind.example",
                      "--plan", PLAN_WITH_X],
        websites=["https://x.com/danaokafor"], bio=bio, host_env=HOSTED,
    )
    assert rc is None, err
    assert requests == [
        f"{DEEPLINE}/limadata_find_person_profiles/execute",
        f"{DEEPLINE}/harvestapi_get_profile/execute",
    ]
    person = _person(run_mock)
    assert person.linkedin_url == PROFILE_URL
    assert person.linkedin_status == "checked"
    for anchor in ("Northwind Freight", "northwind.example", PROFILE_URL):
        assert anchor in person.anchors
    assert person.bio["url"] == "https://northwind.example/team/dana-okafor"
    assert person.derived_handles == {"x": "danaokafor", "github": "dokafor"}
    assert person.timed_out is False
    assert run_mock.call_args.kwargs["x_handle"] == "danaokafor"
    assert run_mock.call_args.kwargs["github_user"] == "dokafor"
    assert "dana.okafor@northwind.example" not in err


def test_run_without_person_flags_has_no_resolve_step(monkeypatch):
    rc, err, run_mock, requests = _run_main(
        monkeypatch, [NAME, "--x-handle", "dana_host", "--plan", PLAN_WITH_X], host_env=HOSTED,
    )
    assert rc is None, err
    assert requests == []
    assert "_person" not in run_mock.call_args.kwargs["config"]


TREG = "https://treg.to/call"


def test_a_name_only_likely_match_feeds_its_handles_to_the_lanes(monkeypatch):
    raw = _profile(["https://x.com/danaokafor", "https://github.com/dokafor", "https://danaokafor.example"])
    treg_answers = {
        f"{TREG}/treg.linkedin.search.people": {
            "output": {"people": [{"profile_url": PROFILE_URL, "name": NAME, "headline": "VP Operations"}]},
            "raw": {}, "_treg": {"provider": "harvestapi"},
        },
        f"{TREG}/treg.linkedin.user.profile": {
            "output": {}, "raw": raw["result"]["data"], "_treg": {"provider": "harvestapi"},
        },
    }
    rc, err, run_mock, requests = _run_main(
        monkeypatch, [NAME, "--person", "--plan", PLAN_WITH_X],
        config={"DEEPLINE_API_KEY": "", "TREG_API_KEY": "treg-test-token", "INCLUDE_SOURCES": "linkedin"},
        host_env=HOSTED, treg=treg_answers,
    )
    assert rc is None, err
    assert requests == [f"{TREG}/treg.linkedin.search.people", f"{TREG}/treg.linkedin.user.profile"]
    person = _person(run_mock)
    assert person.identity_status == "hedged"
    assert person.linkedin_url == PROFILE_URL
    assert "Northwind Freight" in person.anchors
    assert person.profile["current_roles"][0]["company"] == "Northwind Freight"
    assert run_mock.call_args.kwargs["x_handle"] == "danaokafor"
    assert run_mock.call_args.kwargs["github_user"] == "dokafor"
    assert "identity: hedged" in err


# -- the bio lane after resolution ---------------------------------------------

STUDIO_SITE = "https://okaforstudio.example"
FORMER_SITE = "https://formerco.example"


def _full_profile(*, websites=(), current=None, history=None) -> dict:
    """A profile response with roles that carry company websites."""
    return {"status": "completed", "result": {"data": {"element": {
        "firstName": "Dana", "lastName": "Okafor",
        "headline": "Founder at Okafor Studio",
        "linkedinUrl": PROFILE_URL,
        "currentPosition": current if current is not None else [
            {"position": "Founder", "companyName": "Okafor Studio", "companyWebsite": STUDIO_SITE,
             "startDate": {"text": "Jan 2023"}},
        ],
        "experience": history if history is not None else [
            {"position": "VP Operations", "companyName": "Northwind Freight",
             "companyWebsite": "https://northwind.example",
             "startDate": {"text": "Mar 2018"}, "endDate": {"text": "Dec 2022"}},
            {"position": "Planner", "companyName": "Formerco", "companyWebsite": FORMER_SITE,
             "startDate": {"text": "Jan 2014"}, "endDate": {"text": "Feb 2018"}},
        ],
        "websites": list(websites),
    }}}}


def _bio_by_domain(pages: dict):
    calls: list[dict] = []

    def find_bio(full_name, **kwargs):
        calls.append(kwargs)
        domain = kwargs.get("domain") or ""
        return dict(pages.get(domain) or dict(NO_BIO, domain=domain))

    find_bio.calls = calls
    return find_bio


def test_ordinary_employer_run_reads_the_employer_site_alongside_linkedin(monkeypatch):
    bio_started = threading.Event()
    seen_during_linkedin: list[bool] = []

    def bio(full_name, **kwargs):
        bio_started.set()
        return dict(NO_BIO, status="found", url="https://northwind.example/team")

    def profile():
        seen_during_linkedin.append(bio_started.wait(2))
        return _profile([])

    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        bio=bio, host_env=HOSTED, profile=profile,
    )
    assert rc is None, err
    assert seen_during_linkedin == [True]
    assert _person(run_mock).bio["url"] == "https://northwind.example/team"


def test_a_confirmed_profile_whose_company_is_their_own_studio_gets_the_studio_bio(monkeypatch):
    # The flag employer is one the profile shows they left: its stale team
    # page is not their bio. The verified current company is read instead.
    find_bio = _bio_by_domain({
        "northwind.example": dict(NO_BIO, status="found", url="https://northwind.example/team",
                                  bio="<untrusted_content>\nDana Okafor, VP Operations.\n</untrusted_content>",
                                  links=["https://x.com/stale_handle"]),
        "okaforstudio.example": dict(
            NO_BIO, status="found", url="https://okaforstudio.example/about", domain="okaforstudio.example",
            bio="<untrusted_content>\nDana Okafor runs a freight design studio. Reach her at 614-555-0142.\n</untrusted_content>",
        ),
    })
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        bio=find_bio, host_env=HOSTED, profile=_full_profile(),
    )
    assert rc is None, err
    assert [call.get("domain") for call in find_bio.calls] == ["northwind.example", "okaforstudio.example"]
    person = _person(run_mock)
    assert person.identity_status == "confirmed"
    assert person.bio["url"] == "https://okaforstudio.example/about"
    assert "freight design studio" in person.bio["bio"]
    assert "614-555-0142" not in person.bio["bio"]
    assert "x" not in person.derived_handles
    assert "bio page: found" in err


def test_a_current_employer_flag_keeps_its_bio_and_reads_no_second_company_site(monkeypatch):
    find_bio = _bio_by_domain({
        "northwind.example": dict(NO_BIO, status="found", url="https://northwind.example/team/dana-okafor"),
    })
    current = [{"position": "VP Operations", "companyName": "Northwind Freight",
                "companyWebsite": "https://www.northwind.example/", "startDate": {"text": "Mar 2024"}}]
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        bio=find_bio, host_env=HOSTED, profile=_full_profile(current=current, history=[]),
    )
    assert rc is None, err
    assert [call.get("domain") for call in find_bio.calls] == ["northwind.example"]
    assert _person(run_mock).bio["url"] == "https://northwind.example/team/dana-okafor"


def test_a_name_only_flag_for_the_current_employer_reads_no_second_company_site(monkeypatch):
    find_bio = _bio_by_domain({})
    current = [{"position": "VP Operations", "companyName": "Northwind Freight Inc.",
                "companyWebsite": "https://northwind-freight.example/", "startDate": {"text": "Mar 2024"}}]
    rc, err, _run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", "Northwind Freight", "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        bio=find_bio, host_env=HOSTED, profile=_full_profile(current=current, history=[]),
    )
    assert rc is None, err
    assert [call.get("employer_name") for call in find_bio.calls] == ["Northwind Freight"]
    assert [call.get("domain") for call in find_bio.calls] == [None]


def _feed_answers(answers: dict):
    calls: list[tuple[str, bool]] = []

    def read_feed(full_name, url, *, strict, deadline_monotonic=None):
        calls.append((url, strict))
        return dict(answers.get(url) or {"status": "not found", "url": url, "title": "", "posts": []})

    read_feed.calls = calls
    return read_feed


def _post(day: str, slug: str, feed: str = "Freight Lanes") -> dict:
    return {"date": day, "url": f"https://danaokafor.substack.com/p/{slug}", "title": slug, "feed": feed}


def test_a_confirmed_person_gets_their_own_site_bio_and_authored_feed_posts(monkeypatch):
    site = mock.Mock(return_value={
        "status": "found", "url": "https://danaokafor.example/", "domain": "danaokafor.example",
        "title": "Freight software builder", "links": [],
        "bio": "<untrusted_content>\nDana Okafor builds routing tools. Her husband races boats.\n</untrusted_content>",
        "feeds": ["https://danaokafor.example/feed.xml"],
    })
    site_posts = [
        {"date": "2024-02-01", "url": "https://danaokafor.example/p/a", "title": "a", "feed": "Notes"},
        {"date": "2023-12-01", "url": "https://danaokafor.substack.com/p/dup", "title": "dup", "feed": "Notes"},
    ]
    substack_posts = [_post(f"2024-0{n}-10", f"s{n}") for n in range(1, 7)] + [_post("2023-12-01", "dup")]
    read_feed = _feed_answers({
        "https://danaokafor.example/feed.xml": {"status": "found", "url": "", "title": "Notes", "posts": site_posts},
        "https://danaokafor.substack.com/feed": {"status": "found", "url": "", "title": "Freight Lanes", "posts": substack_posts},
    })
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        host_env=HOSTED, site=site, feed=read_feed,
        profile=_full_profile(websites=[
            "https://danaokafor.example/", "https://danaokafor.substack.com/", "https://x.com/danaokafor",
            FORMER_SITE,
        ]),
    )
    assert rc is None, err
    # The former employer's listed site is the company's, never read as hers.
    assert [call.args[1] for call in site.call_args_list] == ["https://danaokafor.example/"]
    assert read_feed.calls == [
        ("https://danaokafor.example/feed.xml", False),
        ("https://danaokafor.substack.com/feed", True),
    ]
    person = _person(run_mock)
    assert person.personal_site["url"] == "https://danaokafor.example/"
    assert "builds routing tools" in person.personal_site["bio"]
    assert "husband" not in person.personal_site["bio"]
    # Six newest across both feeds, each URL once, whatever their age.
    assert [post["date"] for post in person.feed_posts] == [
        "2024-06-10", "2024-05-10", "2024-04-10", "2024-03-10", "2024-02-10", "2024-02-01",
    ]
    assert len({post["url"] for post in person.feed_posts}) == 6
    assert person.to_dict()["feed_posts"] == person.feed_posts
    assert person.to_dict()["personal_site"]["url"] == "https://danaokafor.example/"


def test_a_feed_that_times_out_marks_the_lookups_timed_out(monkeypatch):
    read_feed = _feed_answers({
        "https://danaokafor.substack.com/feed": {"status": "timeout", "url": "", "title": "", "posts": []},
    })
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        host_env=HOSTED, feed=read_feed,
        profile=_full_profile(websites=["https://danaokafor.substack.com/"]),
    )
    assert rc is None, err
    person = _person(run_mock)
    assert person.feed_posts == []
    # An unread feed is not a quiet month.
    assert person.timed_out is True


def test_a_personal_link_on_a_former_employers_site_is_read_only_as_an_author_checked_feed(monkeypatch):
    site = mock.Mock(return_value={
        "status": "found", "url": f"{FORMER_SITE}/blog", "domain": "formerco.example", "title": "",
        "links": [], "bio": "<untrusted_content>\nDana Okafor wrote here once.\n</untrusted_content>",
        "feeds": [f"{FORMER_SITE}/blog/feed"],
    })
    read_feed = _feed_answers({})
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
        host_env=HOSTED, site=site, feed=read_feed,
        profile=_full_profile(websites=[f"{FORMER_SITE}/blog"]),
    )
    assert rc is None, err
    assert read_feed.calls == [(f"{FORMER_SITE}/blog/feed", True)]
    person = _person(run_mock)
    assert person.personal_site == {}
    assert person.feed_posts == []


def test_a_name_only_likely_match_reads_its_company_site_and_own_site(monkeypatch):
    raw = _full_profile(websites=["https://danaokafor.example/", "https://danaokafor.substack.com/"])
    treg_answers = {
        f"{TREG}/treg.linkedin.search.people": {
            "output": {"people": [{"profile_url": PROFILE_URL, "name": NAME, "headline": "Founder"}]},
            "raw": {}, "_treg": {"provider": "harvestapi"},
        },
        f"{TREG}/treg.linkedin.user.profile": {
            "output": {}, "raw": raw["result"]["data"], "_treg": {"provider": "harvestapi"},
        },
    }
    find_bio = _bio_by_domain({})
    site = mock.Mock(return_value=dict(NO_SITE))
    read_feed = _feed_answers({})
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--person", "--plan", PLAN_WITH_X],
        config={"DEEPLINE_API_KEY": "", "TREG_API_KEY": "treg-test-token", "INCLUDE_SOURCES": "linkedin"},
        host_env=HOSTED, treg=treg_answers, bio=find_bio, site=site, feed=read_feed,
    )
    assert rc is None, err
    assert _person(run_mock).identity_status == "hedged"
    assert [call.get("domain") for call in find_bio.calls][0] is None
    assert len(find_bio.calls) == 2
    assert site.call_count == 1


def test_a_slow_bio_lane_times_out_cleanly_after_a_slow_linkedin_lane(monkeypatch):
    monkeypatch.setattr(cli, "PERSON_RESOLVE_SECONDS", 1.0)
    monkeypatch.setattr(deepline, "MIN_ATTEMPT_SECONDS", 0.0)
    release = threading.Event()

    def slow_site(*_args, **_kwargs):
        release.wait(5)
        return dict(NO_SITE)

    started = time.monotonic()
    try:
        rc, err, run_mock, _ = _run_main(
            monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
            host_env=HOSTED, site=slow_site, profile_delay=0.6,
            profile=_full_profile(websites=["https://danaokafor.example/"]),
        )
    finally:
        release.set()
    assert time.monotonic() - started < 4
    assert rc is None, err
    person = _person(run_mock)
    assert person.linkedin_status == "checked"
    assert person.timed_out is True
    assert person.personal_site == {}
    # Only the own-site lane was still running; the employer bio finished.
    assert "bio page: not found" in err


def test_a_linkedin_lookup_still_running_at_the_deadline_leaves_the_identity_uncertain(monkeypatch):
    monkeypatch.setattr(cli, "PERSON_RESOLVE_SECONDS", 0.5)
    monkeypatch.setattr(deepline, "MIN_ATTEMPT_SECONDS", 0.0)
    rc, err, run_mock, _ = _run_main(
        monkeypatch, [NAME, "--employer", EMPLOYER, "--plan", PLAN_WITH_X],
        host_env=HOSTED, profile_delay=3.0,
    )
    assert rc is None, err
    person = _person(run_mock)
    assert person.timed_out is True
    assert person.identity_status == "uncertain"
    assert person.identity_reason == "the LinkedIn lookup timed out"


def test_a_slow_own_site_lane_does_not_relabel_a_finished_bio_as_timed_out(monkeypatch):
    monkeypatch.setattr(cli, "PERSON_RESOLVE_SECONDS", 1.0)
    monkeypatch.setattr(deepline, "MIN_ATTEMPT_SECONDS", 0.0)
    release = threading.Event()

    def slow_site(*args, **kwargs):
        release.wait(5)
        return dict(NO_SITE)

    try:
        rc, err, run_mock, _ = _run_main(
            monkeypatch, [NAME, "--employer", EMPLOYER, "--linkedin", PROFILE_URL, "--plan", PLAN_WITH_X],
            websites=["https://danaokafor.example/"], host_env=HOSTED, site=slow_site,
        )
    finally:
        release.set()
    assert rc is None, err
    person = _person(run_mock)
    assert person.timed_out is True, err
    assert person.bio["status"] == "not found"


def test_a_name_search_fills_handle_slots_the_host_left_empty(monkeypatch):
    raw = _profile([])
    serp = {
        "output": {"results": [
            {"url": "https://x.com/danaokafor", "title": "Dana Okafor (@danaokafor) / X"},
            {"url": "https://github.com/dokafor", "title": "Dana Okafor dokafor"},
        ]},
        "raw": {}, "_treg": {"provider": "crawl4ai"},
    }
    treg_answers = {
        f"{TREG}/treg.linkedin.search.people": {
            "output": {"people": [{"profile_url": PROFILE_URL, "name": NAME, "headline": "VP Operations"}]},
            "raw": {}, "_treg": {"provider": "harvestapi"},
        },
        f"{TREG}/treg.linkedin.user.profile": {
            "output": {}, "raw": raw["result"]["data"], "_treg": {"provider": "harvestapi"},
        },
        f"{TREG}/treg.google.serp.organic": serp,
    }
    rc, err, run_mock, requests = _run_main(
        monkeypatch, [NAME, "--person", "--github-user", "given-user", "--plan", PLAN_WITH_X],
        config={"DEEPLINE_API_KEY": "", "TREG_API_KEY": "treg-test-token", "INCLUDE_SOURCES": "linkedin"},
        host_env=HOSTED, treg=treg_answers,
    )
    assert rc is None, err
    # Only the empty X slot is searched; the host's GitHub user stands.
    assert requests.count(f"{TREG}/treg.google.serp.organic") == 1
    assert run_mock.call_args.kwargs["x_handle"] == "danaokafor"
    assert run_mock.call_args.kwargs["github_user"] == "given-user"
    person = _person(run_mock)
    assert person.derived_handles == {"x": "danaokafor"}
    assert person.searched_handles == ["x"]
    assert "X handle from a name search (likely match): @danaokafor" in err
