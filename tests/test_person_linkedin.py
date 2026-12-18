"""LinkedIn resolution for a person run: find the profile, read it, verify it.

HTTP is faked at ``lib.http.request``; assertions read what crosses that
boundary (URLs and payloads) and what lands in the person context.
"""

from __future__ import annotations

import copy
import json
import time
from datetime import date
from pathlib import Path

import pytest

from lib import health, http, person, person_linkedin

NAME = "Dana Okafor"
EMPLOYER = "Northwind Freight:northwind.example"
GIVEN_URL = "https://www.linkedin.com/in/dana-okafor"
EXA_URL = "https://www.linkedin.com/in/dana-okafor-nwf"
LOOKUP_URL = "https://www.linkedin.com/in/dokafor-7"
DEEPLINE = "https://code.deepline.com/api/v2/integrations"
EXA = "https://api.exa.ai/search"
SC_PROFILE = "https://api.scrapecreators.com/v1/linkedin/profile"

DEEPLINE_KEY = {"DEEPLINE_API_KEY": "dl-test-key"}
EXA_KEY = {"EXA_API_KEY": "exa-test-key"}
SC_KEY = {"SCRAPECREATORS_API_KEY": "sc-test-key"}
TREG = "https://treg.to/call"
TREG_PROFILE = f"{TREG}/treg.linkedin.user.profile"
TREG_LOOKUP = f"{TREG}/treg.linkedin.search.people"
TREG_KEY = {"TREG_API_KEY": "treg-test-token"}
TREG_OPTED_IN = {**TREG_KEY, "INCLUDE_SOURCES": "linkedin"}
TREG_ACCEPTED = {**TREG_KEY, "TREG_DISCLOSURE": "accepted"}
TREG_URL = "https://www.linkedin.com/in/dana-okafor-nwf"
NAMESAKE_URL = "https://www.linkedin.com/in/dana-okafor-chef"
FIXTURES = Path(__file__).parent / "fixtures" / "treg"


def _treg_profile(company: str | None = None) -> dict:
    """The fictional routed treg profile fixture, optionally moved to another
    current employer (a namesake)."""
    body = json.loads((FIXTURES / "profile_dana_okafor.json").read_text(encoding="utf-8"))
    if company:
        element = body["raw"]["element"]
        for role in element["currentPosition"] + element["experience"][:1]:
            role["companyName"] = company
            role["companyLinkedinUrl"] = None
        element["experience"] = element["experience"][:1]
    return body


def _person_row(url: str, headline: str, company: str) -> dict:
    """A routed search row: its headline is the one line LinkedIn shows."""
    return {"profile_url": url, "name": "Dana Okafor", "headline": f"{headline} {company}".strip()}


def _profile(url: str, company: str, *, website: str | None = None, title: str = "VP Operations") -> dict:
    position = {
        "position": title,
        "companyName": company,
        "companyLinkedinUrl": f"https://www.linkedin.com/company/{company.lower().replace(' ', '-')}/",
        "startDate": {"text": "Mar 2024"},
        "endDate": {"text": "Present"},
    }
    if website:
        position["companyWebsite"] = website
    return {
        "status": "completed",
        "result": {"data": {"element": {
            "firstName": "Dana",
            "lastName": "Okafor",
            "headline": f"{title} at {company}",
            "linkedinUrl": url,
            "location": {"linkedinText": "Columbus, Ohio, United States"},
            "currentPosition": [position],
            "experience": [
                dict(position),
                {"position": "Dispatcher", "companyName": "Contoso Logistics",
                 "startDate": {"text": "2019"}, "endDate": {"text": "2024"}},
            ],
            "websites": ["https://x.com/danaokafor"],
        }}},
    }


def _lookup(url: str | None) -> dict:
    return {"status": "completed", "result": {"data": {"linkedin_url": url}}}


def _treg_people(rows: list[dict]) -> dict:
    return {"output": {"people": rows}, "raw": {}, "_treg": {"provider": "harvestapi", "charged_micro": 1000}}


class FakeHTTP:
    """Routes ``http.request`` by URL and records every call."""

    def __init__(
        self, *, profiles=None, lookup=None, exa=None, sc_profile=None, fail=(),
        treg_profiles=None, treg_people=None, treg_company_people=None, fail_status=None,
    ):
        self.profiles = profiles or {}
        # Rows for a search that sends a company filter; None means the same
        # rows as every other search.
        self.treg_company_people = treg_company_people
        # URL prefix -> HTTP status raised for it.
        self.fail_status = dict(fail_status or {})
        self.lookup = lookup
        self.exa = exa or []
        self.sc_profile = sc_profile
        self.fail = set(fail)
        self.treg_profiles = treg_profiles or {}
        self.treg_people = treg_people or []
        self.calls: list[dict] = []

    def __call__(self, method, url, headers=None, json_data=None, params=None, **kwargs):
        self.calls.append({"method": method, "url": url, "json": json_data, "params": params, "kwargs": kwargs})
        for prefix in self.fail:
            if url.startswith(prefix):
                raise http.HTTPError("HTTP 500", status_code=500)
        for prefix, code in self.fail_status.items():
            if url.startswith(prefix):
                raise http.HTTPError(f"HTTP {code}", status_code=code)
        if url == f"{DEEPLINE}/harvestapi_get_profile/execute":
            target = json_data["payload"]["url"]
            if target not in self.profiles:
                raise http.HTTPError("HTTP 404", status_code=404)
            return self.profiles[target]
        if url == f"{DEEPLINE}/limadata_find_person_profiles/execute":
            return _lookup(self.lookup)
        if url == EXA:
            return {"results": self.exa}
        if url == SC_PROFILE:
            return self.sc_profile or {}
        if url == TREG_PROFILE:
            handle = json_data["linkedin_handle"]
            if handle not in self.treg_profiles:
                raise http.HTTPError("HTTP 404", status_code=404)
            return copy.deepcopy(self.treg_profiles[handle])
        if url == TREG_LOOKUP:
            if self.treg_company_people is not None and "company" in (json_data or {}):
                return _treg_people(self.treg_company_people)
            return _treg_people(self.treg_people)
        raise AssertionError(f"unexpected request to {url}")

    def to(self, url: str) -> list[dict]:
        return [call for call in self.calls if call["url"] == url]

    @property
    def profile_reads(self) -> list[str]:
        return [c["json"]["payload"]["url"] for c in self.to(f"{DEEPLINE}/harvestapi_get_profile/execute")]

    @property
    def lookups(self) -> list[dict]:
        return [c["json"]["payload"] for c in self.to(f"{DEEPLINE}/limadata_find_person_profiles/execute")]

    @property
    def treg_calls(self) -> list[dict]:
        return [call for call in self.calls if call["url"].startswith(TREG)]

    @property
    def treg_profile_reads(self) -> list[str]:
        return [c["json"]["linkedin_handle"] for c in self.to(TREG_PROFILE)]


@pytest.fixture
def fake(monkeypatch):
    def install(**kwargs) -> FakeHTTP:
        fake_http = FakeHTTP(**kwargs)
        monkeypatch.setattr(http, "request", fake_http)
        return fake_http
    return install


def _resolve(ctx, config, **kwargs):
    # A copy: the run's treg client is kept on the config it was given.
    return person_linkedin.resolve_linkedin(
        ctx, dict(config), deadline_monotonic=time.monotonic() + 60, run_id="run-1", **kwargs,
    )


def _ctx(**flags) -> person.PersonContext:
    return person.build_person_context(NAME, **flags)


class TestLookedUpCandidates:
    def test_lookup_candidate_at_another_company_is_rejected(self, fake):
        http_fake = fake(
            lookup=LOOKUP_URL,
            profiles={LOOKUP_URL: _profile(LOOKUP_URL, "Fabrikam Kitchens")},
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, DEEPLINE_KEY)
        assert http_fake.lookups == [{
            "full_name": NAME, "company_name": "Northwind Freight", "company_domain": "northwind.example",
        }]
        assert ctx.linkedin_status == "match rejected"
        assert ctx.profile == {}
        assert ctx.linkedin_url == ""
        assert LOOKUP_URL not in ctx.anchors
        assert "Fabrikam Kitchens" not in ctx.anchors

    def test_exa_candidate_that_verifies_skips_the_lookup(self, fake):
        http_fake = fake(
            exa=[{"url": EXA_URL, "title": "Dana Okafor - VP Operations - Northwind Freight",
                  "highlights": ["Dana Okafor works at Northwind Freight"]}],
            profiles={EXA_URL: _profile(EXA_URL, "Northwind Freight")},
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, {**DEEPLINE_KEY, **EXA_KEY})
        assert http_fake.lookups == []
        assert http_fake.profile_reads == [EXA_URL]
        assert ctx.linkedin_status == "checked"
        assert ctx.linkedin_url == EXA_URL
        assert EXA_URL in ctx.anchors
        assert ctx.profile["current_roles"][0]["company"] == "Northwind Freight"
        assert ctx.profile["headline"] == "VP Operations at Northwind Freight"
        assert any("Northwind Freight" in basis for basis in ctx.match_basis)
        assert any("self-reported" in basis for basis in ctx.match_basis)

    def test_exa_pre_search_is_bounded_by_the_resolve_deadline(self, fake):
        http_fake = fake(lookup=LOOKUP_URL, profiles={LOOKUP_URL: _profile(LOOKUP_URL, "Northwind Freight")})
        deadline = time.monotonic() + 60
        person_linkedin.resolve_linkedin(
            _ctx(employer=EMPLOYER), {**DEEPLINE_KEY, **EXA_KEY}, deadline_monotonic=deadline, run_id="run-1",
        )
        (exa_call,) = http_fake.to(EXA)
        assert exa_call["kwargs"]["retries"] == 1
        assert exa_call["kwargs"]["deadline_monotonic"] <= deadline

    def test_exa_pre_search_is_skipped_when_the_deadline_leaves_room_only_for_the_paid_read(self, fake):
        http_fake = fake(lookup=LOOKUP_URL, profiles={LOOKUP_URL: _profile(LOOKUP_URL, "Northwind Freight")})
        ctx = _ctx(employer=EMPLOYER)
        person_linkedin.resolve_linkedin(
            ctx, {**DEEPLINE_KEY, **EXA_KEY}, deadline_monotonic=time.monotonic() + 20, run_id="run-1",
        )
        assert http_fake.to(EXA) == []
        assert len(http_fake.lookups) == 1
        assert ctx.linkedin_status == "checked"

    def test_exa_result_without_employer_text_is_never_read(self, fake):
        http_fake = fake(
            exa=[{"url": EXA_URL, "title": "Dana Okafor - Chef", "highlights": ["Private dining"]},
                 {"url": "https://danaokafor.example/northwind-freight", "title": "Northwind Freight"}],
            lookup=None,
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, {**DEEPLINE_KEY, **EXA_KEY})
        assert http_fake.profile_reads == []
        assert len(http_fake.lookups) == 1
        assert ctx.linkedin_status == "profile not found"

    def test_rejected_exa_candidate_is_followed_by_the_lookup(self, fake):
        http_fake = fake(
            exa=[{"url": EXA_URL, "title": "Dana Okafor", "highlights": ["formerly Northwind Freight"]}],
            lookup=LOOKUP_URL,
            profiles={
                EXA_URL: _profile(EXA_URL, "Fabrikam Kitchens"),
                LOOKUP_URL: _profile(LOOKUP_URL, "Northwind Freight Inc."),
            },
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, {**DEEPLINE_KEY, **EXA_KEY})
        assert http_fake.profile_reads == [EXA_URL, LOOKUP_URL]
        assert ctx.linkedin_status == "checked"
        assert ctx.linkedin_url == LOOKUP_URL
        assert EXA_URL not in ctx.anchors
        assert ctx.profile["current_roles"][0]["company"] == "Northwind Freight Inc."

    def test_employer_domain_matches_through_company_website(self, fake):
        fake(
            lookup=LOOKUP_URL,
            profiles={LOOKUP_URL: _profile(LOOKUP_URL, "NWF Group", website="https://www.northwind.example/")},
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, DEEPLINE_KEY)
        assert ctx.linkedin_status == "checked"
        assert any("northwind.example" in basis for basis in ctx.match_basis)

    def test_exa_request_never_carries_the_email(self, fake):
        http_fake = fake(exa=[], lookup=None)
        ctx = _ctx(employer="Northwind Freight", email="dana.okafor@northwind.example")
        _resolve(ctx, {**DEEPLINE_KEY, **EXA_KEY})
        [exa_call] = http_fake.to(EXA)
        sent = repr(exa_call)
        assert "Dana Okafor" in sent and "Northwind Freight" in sent
        for part in ("dana.okafor", "@", "northwind.example"):
            assert part not in sent

    def test_gmail_only_run_looks_up_by_email_and_anchors_the_result(self, fake):
        http_fake = fake(
            lookup=LOOKUP_URL,
            profiles={LOOKUP_URL: _profile(LOOKUP_URL, "Fabrikam Kitchens")},
        )
        ctx = _ctx(email="dana.okafor@gmail.com")
        assert ctx.identity_weak
        _resolve(ctx, {**DEEPLINE_KEY, **EXA_KEY})
        assert http_fake.to(EXA) == []
        assert http_fake.lookups == [{"full_name": NAME, "email": "dana.okafor@gmail.com"}]
        assert ctx.linkedin_status == "checked"
        assert ctx.linkedin_url == LOOKUP_URL
        assert LOOKUP_URL in ctx.anchors
        assert any("email" in basis for basis in ctx.match_basis)
        assert not ctx.identity_weak
        assert "gmail.com" not in ctx.anchors

    def test_lookup_failure_reports_failed(self, fake):
        fake(fail=[f"{DEEPLINE}/limadata"])
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, DEEPLINE_KEY)
        assert ctx.linkedin_status == "failed"
        assert ctx.profile == {}


class TestPastPositions:
    @staticmethod
    def _former(end_text: str) -> dict:
        profile = _profile(LOOKUP_URL, "Fabrikam Kitchens")
        element = profile["result"]["data"]["element"]
        element["experience"].insert(1, {
            "position": "Analyst", "companyName": "Northwind Freight",
            "startDate": {"text": "2001"}, "endDate": {"text": end_text},
        })
        return profile

    def test_a_job_at_the_employer_that_ended_long_ago_does_not_confirm(self, fake):
        fake(lookup=LOOKUP_URL, profiles={LOOKUP_URL: self._former("2004")})
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, DEEPLINE_KEY)
        assert ctx.linkedin_status == "match rejected"
        assert LOOKUP_URL not in ctx.anchors

    def test_a_job_at_the_employer_that_just_ended_confirms(self, fake):
        fake(lookup=LOOKUP_URL, profiles={LOOKUP_URL: self._former(str(date.today().year))})
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, DEEPLINE_KEY)
        assert ctx.linkedin_status == "checked"
        assert any("recent position" in basis for basis in ctx.match_basis)


class TestSuppliedUrl:
    def test_supplied_url_is_the_anchor_and_its_employer_joins(self, fake):
        http_fake = fake(profiles={GIVEN_URL: _profile(GIVEN_URL, "Northwind Freight")})
        ctx = _ctx(linkedin=GIVEN_URL)
        _resolve(ctx, DEEPLINE_KEY)
        assert http_fake.lookups == []
        assert http_fake.profile_reads == [GIVEN_URL]
        assert ctx.linkedin_status == "checked"
        assert GIVEN_URL in ctx.anchors
        assert "Northwind Freight" in ctx.anchors
        assert "LinkedIn URL supplied by user" in ctx.match_basis
        assert ctx.linkedin_mismatch == ""

    def test_supplied_url_at_another_employer_stays_anchored_with_a_mismatch(self, fake):
        fake(profiles={GIVEN_URL: _profile(GIVEN_URL, "Contoso Logistics")})
        ctx = _ctx(employer=EMPLOYER, linkedin=GIVEN_URL)
        _resolve(ctx, DEEPLINE_KEY)
        assert ctx.linkedin_status == "checked"
        assert ctx.linkedin_url == GIVEN_URL
        assert GIVEN_URL in ctx.anchors
        assert "Contoso Logistics" in ctx.anchors
        assert "Contoso Logistics" in ctx.linkedin_mismatch
        assert "Northwind Freight" in ctx.linkedin_mismatch

    def test_a_board_seat_listed_first_is_not_the_employer(self, fake):
        profile = _profile(GIVEN_URL, "Northwind Freight", title="CEO")
        element = profile["result"]["data"]["element"]
        board = {
            "position": "Board Member", "companyName": "Contoso Logistics",
            "startDate": {"text": "2022"}, "endDate": {"text": "Present"},
        }
        element["currentPosition"].insert(0, board)
        fake(profiles={GIVEN_URL: profile})
        ctx = _ctx(employer=EMPLOYER, linkedin=GIVEN_URL)
        _resolve(ctx, DEEPLINE_KEY)
        assert ctx.linkedin_status == "checked"
        assert ctx.linkedin_mismatch == ""
        assert "Northwind Freight" in ctx.anchors
        assert "Contoso Logistics" not in ctx.anchors

    def test_a_board_seat_alone_neither_anchors_nor_counts_as_a_mismatch(self, fake):
        profile = _profile(GIVEN_URL, "Contoso Logistics", title="Board Member")
        fake(profiles={GIVEN_URL: profile})
        ctx = _ctx(employer=EMPLOYER, linkedin=GIVEN_URL)
        _resolve(ctx, DEEPLINE_KEY)
        assert ctx.linkedin_mismatch == ""
        assert "Contoso Logistics" not in ctx.anchors

    def test_supplied_url_read_failure_keeps_the_anchor(self, fake):
        fake(fail=[f"{DEEPLINE}/harvestapi"])
        ctx = _ctx(linkedin=GIVEN_URL)
        _resolve(ctx, DEEPLINE_KEY)
        assert ctx.linkedin_status == "failed"
        assert GIVEN_URL in ctx.anchors
        assert ctx.profile == {}


class TestNoDeeplineKey:
    def test_no_key_and_no_url_makes_no_call(self, fake):
        http_fake = fake()
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, {**EXA_KEY, **SC_KEY, "INCLUDE_SOURCES": "linkedin"})
        assert http_fake.calls == []
        assert ctx.linkedin_status == "no key"

    def test_scrapecreators_needs_linkedin_opt_in(self, fake):
        http_fake = fake()
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, SC_KEY)
        assert http_fake.calls == []
        assert ctx.linkedin_status == "no key"

    def test_scrapecreators_reads_a_supplied_url_without_presenting_roles(self, fake):
        http_fake = fake(sc_profile={
            "success": True,
            "name": "Dana Okafor",
            "location": "Columbus, Ohio",
            "about": "Freight operations.",
            "website": "https://danaokafor.example",
            "experience": [{"name": "Northwind Freight", "member": {"title": "*****"}}],
            "recentPosts": [{
                "title": "We cut dock wait times by 30%",
                "link": "https://www.linkedin.com/posts/dana-okafor_activity-1",
                "datePublished": "2026-11-02",
                "activityType": "Shared by Dana Okafor",
            }],
        })
        ctx = _ctx(linkedin=GIVEN_URL)
        _resolve(ctx, SC_KEY)
        [call] = http_fake.to(SC_PROFILE)
        assert call["params"] == {"url": GIVEN_URL}
        assert ctx.linkedin_status == "checked"
        assert ctx.profile["current_roles"] == []
        assert ctx.profile["history"] == []
        assert "*****" not in repr(ctx.to_dict())
        assert "Northwind Freight" not in ctx.anchors
        assert ctx.profile["websites"] == ["https://danaokafor.example"]
        assert ctx.profile["links"] == [{"url": "https://danaokafor.example", "provenance": "personal"}]
        assert ctx.profile["about"] == "Freight operations."
        assert ctx.profile["education"] == []
        assert ctx.profile["location"] == "Columbus"
        assert ctx.profile["posts"][0]["url"] == "https://www.linkedin.com/posts/dana-okafor_activity-1"
        assert ctx.profile["posts"][0]["date"] == "2026-11-02"

    def test_scrapecreators_failure_reports_failed(self, fake):
        fake(fail=[SC_PROFILE])
        ctx = _ctx(linkedin=GIVEN_URL)
        _resolve(ctx, SC_KEY)
        assert ctx.linkedin_status == "failed"
        assert GIVEN_URL in ctx.anchors

    def test_supplied_url_without_any_key_is_anchored_as_no_key(self, fake):
        http_fake = fake()
        ctx = _ctx(linkedin=GIVEN_URL)
        _resolve(ctx, {})
        assert http_fake.calls == []
        assert ctx.linkedin_status == "no key"
        assert GIVEN_URL in ctx.anchors


class TestTreg:
    def test_supplied_url_read_through_treg_yields_roles_and_history(self, fake):
        http_fake = fake(treg_profiles={"dana-okafor-nwf": _treg_profile()})
        ctx = _ctx(employer=EMPLOYER, linkedin=TREG_URL)
        _resolve(ctx, TREG_KEY)
        assert http_fake.treg_profile_reads == ["dana-okafor-nwf"]
        assert http_fake.to(TREG_LOOKUP) == []
        assert ctx.linkedin_status == "checked"
        assert ctx.linkedin_url == TREG_URL
        assert ctx.profile["source"] == "treg"
        assert [r["company"] for r in ctx.profile["current_roles"]] == ["Northwind Freight"]
        assert ctx.profile["current_roles"][0]["title"] == "VP Operations"
        assert [r["company"] for r in ctx.profile["history"]] == [
            "Northwind Freight", "Contoso Logistics", "Fabrikam Kitchens",
        ]
        assert ctx.profile["location"] == "Columbus"
        assert "Northwind Freight" in ctx.anchors
        assert "LinkedIn URL supplied by user" in ctx.match_basis
        assert ctx.linkedin_mismatch == ""

    def test_read_profile_is_stored_sanitized_and_serialized_without_the_email(self, fake):
        fake(treg_profiles={"dana-okafor-nwf": _treg_profile()})
        ctx = _ctx(employer=EMPLOYER, linkedin=TREG_URL, email="dana.okafor@personal.example")
        _resolve(ctx, TREG_KEY)

        data = ctx.to_dict()
        profile = data["profile"]
        assert profile["about"] == (
            "Running freight operations that keep perishables moving. "
            "I write about cold-chain resilience."
        )
        assert profile["location"] == "Columbus"
        assert profile["education"] == [
            {"school": "Ohio State University", "degree": "MBA", "field": "Supply Chain Management",
             "start_year": 2016, "end_year": 2018},
            {"school": "Wright State University", "degree": "BS", "field": "Industrial Engineering",
             "start_year": 2010, "end_year": 2014},
        ]
        director = profile["history"][1]
        assert director["description"] == "Ran dispatch for 140 drivers across three states."
        assert director["location"] == "Dayton"
        assert director["duration"] == "5 yrs 2 mos"
        assert director["start_date"] == "Jan 2019"
        assert director["end_date"] == "Feb 2024"
        assert profile["links"] == [{"url": "https://danaokafor.example", "provenance": "personal"}]
        serialized = json.dumps(data)
        assert "dana.okafor@personal.example" not in serialized
        assert "555-01" not in serialized
        assert "Married" not in serialized

    def test_supplied_url_treg_failure_reports_failed_without_raising(self, fake):
        http_fake = fake(fail=[TREG])
        ctx = _ctx(linkedin=TREG_URL)
        _resolve(ctx, TREG_KEY)
        assert http_fake.treg_calls
        assert ctx.linkedin_status == "failed"
        assert TREG_URL in ctx.anchors
        assert ctx.profile == {}

    def test_supplied_url_treg_failure_falls_back_to_scrapecreators(self, fake):
        http_fake = fake(fail=[TREG], sc_profile={"success": True, "name": "Dana Okafor", "recentPosts": []})
        ctx = _ctx(linkedin=TREG_URL)
        _resolve(ctx, {**TREG_KEY, **SC_KEY})
        assert len(http_fake.to(SC_PROFILE)) == 1
        assert ctx.linkedin_status == "checked"
        assert ctx.profile["source"] == "scrapecreators"

    def test_deepline_reads_a_supplied_url_before_treg(self, fake):
        http_fake = fake(profiles={TREG_URL: _profile(TREG_URL, "Northwind Freight")})
        ctx = _ctx(linkedin=TREG_URL)
        _resolve(ctx, {**DEEPLINE_KEY, **TREG_KEY})
        assert http_fake.profile_reads == [TREG_URL]
        assert http_fake.treg_calls == []
        assert ctx.profile["source"] == "deepline"

    def test_lookup_skips_a_namesake_and_anchors_the_candidate_at_the_employer(self, fake):
        http_fake = fake(
            treg_people=[
                _person_row(NAMESAKE_URL, "Head chef, formerly Northwind Freight", "Fabrikam Kitchens"),
                _person_row(TREG_URL, "VP Operations", "Northwind Freight"),
                _person_row("https://www.linkedin.com/in/dana-okafor-art", "Painter", "Studio Nine"),
            ],
            treg_profiles={
                "dana-okafor-chef": _treg_profile("Fabrikam Kitchens"),
                "dana-okafor-nwf": _treg_profile(),
            },
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, TREG_OPTED_IN)
        [search] = http_fake.to(TREG_LOOKUP)
        assert search["json"] == {"first_name": "Dana", "last_name": "Okafor", "company": "Northwind Freight"}
        assert http_fake.treg_profile_reads == ["dana-okafor-chef", "dana-okafor-nwf"]
        assert ctx.linkedin_status == "checked"
        assert ctx.linkedin_url == TREG_URL
        assert ctx.profile["source"] == "treg"
        assert NAMESAKE_URL not in ctx.anchors
        assert "Fabrikam Kitchens" not in ctx.anchors
        assert any("Northwind Freight" in basis for basis in ctx.match_basis)
        assert any("self-reported" in basis for basis in ctx.match_basis)

    def test_email_domain_lookup_reads_exact_name_rows_and_rejects_other_employers(self, fake):
        # A row whose headline omits the employer may still hold it as a past
        # role, so exact-name rows are read within the cap and verified.
        http_fake = fake(
            treg_people=[
                _person_row(NAMESAKE_URL, "Head chef", "Fabrikam Kitchens"),
                _person_row("https://www.linkedin.com/in/northwind-dana", "Painter", "Northwinds Gallery"),
                _person_row("https://www.linkedin.com/in/dana-okafor-3", "Teacher", "Lakeside School"),
            ],
            treg_profiles={
                "dana-okafor-chef": _treg_profile("Fabrikam Kitchens"),
                "northwind-dana": _treg_profile("Northwinds Gallery"),
            },
        )
        ctx = _ctx(email="dana@northwind.example")
        _resolve(ctx, TREG_OPTED_IN)
        # The work email's registered name filters the first search.
        search = http_fake.to(TREG_LOOKUP)[0]
        assert search["json"] == {"first_name": "Dana", "last_name": "Okafor", "company": "northwind"}
        assert http_fake.treg_profile_reads == ["dana-okafor-chef", "northwind-dana"]
        assert ctx.linkedin_status == "match rejected"
        assert ctx.profile == {}

    def test_company_filtered_search_reads_candidate_whose_headline_omits_employer(self, fake):
        http_fake = fake(
            treg_people=[_person_row(TREG_URL, "Creative - Marketing - Communications", "")],
            treg_profiles={"dana-okafor-nwf": _treg_profile()},
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, TREG_OPTED_IN)
        [search] = http_fake.to(TREG_LOOKUP)
        assert search["json"]["company"] == "Northwind Freight"
        assert http_fake.treg_profile_reads == ["dana-okafor-nwf"]
        assert ctx.linkedin_status == "checked"
        assert ctx.linkedin_url == TREG_URL

    def test_empty_company_filtered_search_falls_back_to_a_name_only_search(self, fake):
        masked_profile = {
            "output": {},
            "raw": {"element": {
                "firstName": "Dana",
                "lastName": "O.",
                "headline": "Northwind Freight",
                "linkedinUrl": TREG_URL,
                "currentPosition": [],
                "experience": [],
            }},
            "_treg": {"provider": "harvestapi", "charged_micro": 1000},
        }
        http_fake = fake(
            treg_company_people=[],
            treg_people=[_person_row(TREG_URL, "Northwind Freight", "")],
            treg_profiles={"dana-okafor-nwf": masked_profile},
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, TREG_OPTED_IN)
        lookups = http_fake.to(TREG_LOOKUP)
        assert [call["json"] for call in lookups] == [
            {"first_name": "Dana", "last_name": "Okafor", "company": "Northwind Freight"},
            {"first_name": "Dana", "last_name": "Okafor"},
        ]
        # The masked surname on the read profile fails the name gate.
        assert http_fake.treg_profile_reads == ["dana-okafor-nwf"]
        assert ctx.linkedin_status == "match rejected"
        assert ctx.linkedin_url == ""

    def test_empty_experience_headline_rejects_former_employer_mentions(self):
        ctx = _ctx(employer=EMPLOYER)
        for bad_headline in (
            "Former Northwind Freight employee, left in 2004",
            "Ex-Northwind Freight | Founder at OtherCo",
            "Northwind Freight alum",
            "Previously at Northwind Freight",
            "Enthusiastic reader of Northwind Freight news",
        ):
            profile = {"headline": bad_headline, "current_roles": [], "history": []}
            assert person_linkedin._verify(profile, ctx) == ""

        for good_headline in (
            "Northwind Freight",
            "VP Operations at Northwind Freight",
            "Marketing @ Northwind Freight | Boston",
            "Advisor | Northwind Freight",
        ):
            profile = {"headline": good_headline, "current_roles": [], "history": []}
            assert person_linkedin._verify(profile, ctx) == "profile headline matches employer"

        # Employers containing commas (e.g. "Paul, Weiss") stay intact, while
        # comma-separated unrelated mentions (e.g. "Microsoft MVP") are rejected.
        comma_ctx = _ctx(employer="Paul, Weiss")
        for comma_headline in ("Paul, Weiss", "Partner at Paul, Weiss", "Counsel @ Paul, Weiss | NYC"):
            profile = {"headline": comma_headline, "current_roles": [], "history": []}
            assert person_linkedin._verify(profile, comma_ctx) == "profile headline matches employer"
        former_comma = {"headline": "Former Partner at Paul, Weiss", "current_roles": [], "history": []}
        assert person_linkedin._verify(former_comma, comma_ctx) == ""

        ms_ctx = _ctx(employer="Microsoft")
        for unrelated in (
            "Engineer at Contoso, Microsoft MVP",
            "Engineer at Contoso (Microsoft MVP)",
            "Microsoft MVP | Engineer at Contoso",
        ):
            profile = {"headline": unrelated, "current_roles": [], "history": []}
            assert person_linkedin._verify(profile, ms_ctx) == ""

    def test_lookup_candidates_that_all_fail_verification_are_rejected(self, fake):
        http_fake = fake(
            treg_people=[
                _person_row(NAMESAKE_URL, "Chef, ex-Northwind Freight", "Fabrikam Kitchens"),
                _person_row(TREG_URL, "Northwind Freight alum", "Contoso Logistics"),
            ],
            treg_profiles={
                "dana-okafor-chef": _treg_profile("Fabrikam Kitchens"),
                "dana-okafor-nwf": _treg_profile("Contoso Logistics"),
            },
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, TREG_OPTED_IN)
        assert len(http_fake.treg_profile_reads) == 2
        assert ctx.linkedin_status == "match rejected"
        assert ctx.profile == {}
        assert ctx.linkedin_url == ""
        assert "Contoso Logistics" not in ctx.anchors

    def test_exa_candidate_read_shares_the_two_profile_reads(self, fake):
        http_fake = fake(
            exa=[{"url": EXA_URL, "title": "Dana Okafor - Northwind Freight", "highlights": ["Northwind Freight"]}],
            treg_people=[
                _person_row(EXA_URL, "VP Operations", "Northwind Freight"),
                _person_row(NAMESAKE_URL, "Chef, ex-Northwind Freight", "Fabrikam Kitchens"),
                _person_row("https://www.linkedin.com/in/dana-okafor-3", "Northwind Freight", "Northwind Freight"),
            ],
            treg_profiles={
                "dana-okafor-nwf": _treg_profile("Contoso Logistics"),
                "dana-okafor-chef": _treg_profile("Fabrikam Kitchens"),
            },
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, {**TREG_OPTED_IN, **EXA_KEY})
        # The Exa candidate takes one read and the first new search candidate
        # the other; the last is skipped for the cap, which is no failure.
        assert http_fake.treg_profile_reads == ["dana-okafor-nwf", "dana-okafor-chef"]
        assert ctx.linkedin_status == "match rejected"

    def test_exa_candidate_that_verifies_anchors_without_a_name_search(self, fake):
        http_fake = fake(
            exa=[{"url": EXA_URL, "title": "Dana Okafor - VP Operations - Northwind Freight"}],
            treg_profiles={"dana-okafor-nwf": _treg_profile()},
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, {**TREG_OPTED_IN, **EXA_KEY})
        assert http_fake.to(TREG_LOOKUP) == []
        assert http_fake.treg_profile_reads == ["dana-okafor-nwf"]
        assert ctx.linkedin_status == "checked"

    def test_work_email_domain_alone_allows_the_lookup_without_sending_the_email(self, fake):
        http_fake = fake(
            treg_people=[_person_row(TREG_URL, "VP Operations at northwind.example", "Northwind Freight")],
            treg_profiles={"dana-okafor-nwf": _treg_profile()},
        )
        ctx = _ctx(email="dana@northwind.example")
        _resolve(ctx, TREG_OPTED_IN)
        assert http_fake.to(TREG_LOOKUP)[0]["json"]["company"] == "northwind"
        assert http_fake.treg_profile_reads == ["dana-okafor-nwf"]
        sent = repr(http_fake.treg_calls)
        assert "dana@" not in sent and "@northwind" not in sent

    def test_deepline_keeps_the_lookup_when_both_keys_are_set(self, fake):
        http_fake = fake(lookup=LOOKUP_URL, profiles={LOOKUP_URL: _profile(LOOKUP_URL, "Northwind Freight")})
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, {**DEEPLINE_KEY, **TREG_OPTED_IN})
        assert len(http_fake.lookups) == 1
        assert http_fake.treg_calls == []
        assert ctx.linkedin_status == "checked"
        assert ctx.profile["source"] == "deepline"

    def test_not_opted_in_and_no_url_makes_no_treg_request(self, fake):
        http_fake = fake()
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, TREG_KEY)
        assert http_fake.calls == []
        assert ctx.linkedin_status == "no key"

    def test_search_opt_in_counts_as_consent(self, fake):
        http_fake = fake(treg_people=[])
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, TREG_KEY, requested_sources=["linkedin"])
        assert len(http_fake.to(TREG_LOOKUP)) == 2
        assert ctx.linkedin_status == "profile not found"

    def test_excluded_linkedin_blocks_treg_even_with_a_url(self, fake):
        http_fake = fake()
        ctx = _ctx(linkedin=TREG_URL)
        _resolve(ctx, {**TREG_OPTED_IN, "EXCLUDE_SOURCES": "linkedin"})
        assert http_fake.calls == []
        assert ctx.linkedin_status == "excluded"
        assert TREG_URL in ctx.anchors

    @pytest.mark.parametrize("config", [
        {**TREG_ACCEPTED},
        {**DEEPLINE_KEY},
        {**DEEPLINE_KEY, **TREG_ACCEPTED},
        {**SC_KEY, "INCLUDE_SOURCES": "linkedin"},
        {**DEEPLINE_KEY, **EXA_KEY},
    ])
    @pytest.mark.parametrize("flags", [{"linkedin": TREG_URL}, {"employer": EMPLOYER}])
    def test_excluded_linkedin_blocks_every_backend(self, fake, config, flags):
        http_fake = fake(
            lookup=LOOKUP_URL, profiles={TREG_URL: _profile(TREG_URL, "Northwind Freight")},
            treg_people=[_person_row(TREG_URL, "VP Operations", "Northwind Freight")],
        )
        ctx = _ctx(**flags)
        _resolve(ctx, {**config, "EXCLUDE_SOURCES": "linkedin"})
        assert http_fake.calls == []
        assert ctx.linkedin_status == "excluded"
        assert ctx.profile == {}

    def test_accepted_disclosure_is_consent_without_an_opt_in(self, fake):
        http_fake = fake(
            treg_people=[_person_row(TREG_URL, "VP Operations", "Northwind Freight")],
            treg_profiles={"dana-okafor-nwf": _treg_profile()},
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, TREG_ACCEPTED)
        assert len(http_fake.to(TREG_LOOKUP)) == 1
        assert http_fake.treg_profile_reads == ["dana-okafor-nwf"]
        assert ctx.linkedin_status == "checked"
        assert ctx.profile["source"] == "treg"

    @pytest.mark.parametrize("answer", ["declined", "", "yes"])
    def test_unaccepted_disclosure_keeps_the_opt_in(self, fake, answer):
        http_fake = fake()
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, {**TREG_KEY, "TREG_DISCLOSURE": answer})
        assert http_fake.calls == []
        assert ctx.linkedin_status == "no key"

    def test_accepted_treg_with_deepline_keeps_the_deepline_lookup(self, fake):
        http_fake = fake(lookup=LOOKUP_URL, profiles={LOOKUP_URL: _profile(LOOKUP_URL, "Northwind Freight")})
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, {**DEEPLINE_KEY, **TREG_ACCEPTED})
        assert len(http_fake.lookups) == 1
        assert http_fake.treg_calls == []
        assert ctx.profile["source"] == "deepline"

    def test_accepted_treg_with_deepline_keeps_the_deepline_supplied_read(self, fake):
        http_fake = fake(profiles={TREG_URL: _profile(TREG_URL, "Northwind Freight")})
        ctx = _ctx(linkedin=TREG_URL)
        _resolve(ctx, {**DEEPLINE_KEY, **TREG_ACCEPTED})
        assert http_fake.profile_reads == [TREG_URL]
        assert http_fake.treg_calls == []

    def test_accepted_personal_email_alone_makes_no_treg_lookup(self, fake):
        http_fake = fake()
        ctx = _ctx(email="dana@gmail.com")
        _resolve(ctx, TREG_ACCEPTED)
        assert http_fake.calls == []
        assert ctx.linkedin_status == "profile not found"

    def test_personal_email_alone_makes_no_treg_lookup(self, fake):
        http_fake = fake()
        ctx = _ctx(email="dana@gmail.com")
        _resolve(ctx, TREG_OPTED_IN)
        assert http_fake.calls == []
        assert ctx.linkedin_status == "profile not found"

    def test_profile_read_failure_after_a_match_reports_failed(self, fake):
        http_fake = fake(
            treg_people=[_person_row(TREG_URL, "VP Operations", "Northwind Freight")],
            fail=[TREG_PROFILE],
        )
        ctx = _ctx(employer=EMPLOYER)
        _resolve(ctx, TREG_OPTED_IN)
        assert http_fake.to(TREG_PROFILE)
        assert ctx.linkedin_status == "failed"
        assert ctx.profile == {}


# -- finding the right person: name gate, past employers, name-only runs --------

RUN_DATE = date(2026, 12, 17)
ROW_A = "https://www.linkedin.com/in/dana-okafor-a"
ROW_B = "https://www.linkedin.com/in/dana-okafor-b"
ROW_C = "https://www.linkedin.com/in/dana-okafor-c"
ROW_D = "https://www.linkedin.com/in/dana-okafor-d"
CANDIDATE_URL = "https://www.linkedin.com/in/dana-okafor-host"


def _row(url: str, headline: str, name: str = NAME) -> dict:
    return {"profile_url": url, "name": name, "headline": headline}


def _role(company: str, title: str, start: str, end: str) -> dict:
    return {"position": title, "companyName": company, "startDate": {"text": start}, "endDate": {"text": end}}


def _routed(
    *, first: str = "Dana", last: str = "Okafor", headline: str = "Design Lead at Studio Nine",
    current: list[dict] | None = None, past: list[dict] | None = None, websites: list[str] | None = None,
) -> dict:
    """A routed treg profile read for a synthetic person."""
    current = [_role("Studio Nine", "Design Lead", "Apr 2026", "Present")] if current is None else current
    return {
        "output": {},
        "raw": {"element": {
            "firstName": first,
            "lastName": last,
            "headline": headline,
            "currentPosition": current,
            "experience": [dict(role) for role in current] + list(past or []),
            "websites": list(websites or []),
        }},
        "_treg": {"provider": "harvestapi", "charged_micro": 1000},
    }


def _past_at_northwind(end: str) -> dict:
    """Current job elsewhere; the run's employer is the fourth history role."""
    return _routed(past=[
        _role("Contoso Logistics", "Planner", "Jan 2023", "Mar 2026"),
        _role("Fabrikam Kitchens", "Buyer", "Jan 2022", "Dec 2022"),
        _role("Northwind Freight", "Analyst", "Jan 2019", end),
    ])


def _found(ctx, config, **kwargs):
    return person_linkedin.resolve_linkedin(
        ctx, dict(config), deadline_monotonic=time.monotonic() + 60, run_id="run-1",
        today=RUN_DATE, **kwargs,
    )


def _handle(url: str) -> str:
    return url.rsplit("/", 1)[-1]


def _posts_mode(ctx, config) -> str | None:
    from lib import pipeline
    return pipeline._person_posts_mode({**config, "_person": ctx}, None)


class TestNameGate:
    @pytest.mark.parametrize("profile_name", [
        "Jane Doe", "Jane Doe, PhD", "Jane Doe, CPA, MBA", "Jane Doe (she/her)", "Jane (JD) Doe",
        "jane doe", "Jane Q. Doe", "Jane Doe Jr.", "Jane Doe \U0001F680", "Jane Doe-",
    ])
    def test_variants_of_the_same_name_pass(self, profile_name):
        assert person_linkedin.name_matches("Jane Doe", profile_name)

    def test_middle_name_in_the_topic_passes(self):
        assert person_linkedin.name_matches("Jane Marie Doe", "Jane Doe")

    def test_accents_and_punctuation_are_ignored(self):
        assert person_linkedin.name_matches("Jose Nunez", "José Núñez")
        assert person_linkedin.name_matches("Liam O'Brien", "Liam OBrien")

    @pytest.mark.parametrize("profile_name", ["Jane D.", "Jane D", "J. Doe", "Jane Smith", "Doe", ""])
    def test_masked_or_different_names_fail(self, profile_name):
        assert not person_linkedin.name_matches("Jane Doe", profile_name)

    def test_different_generational_suffixes_fail(self):
        assert not person_linkedin.name_matches("John Roe Jr.", "John Roe Sr.")
        assert not person_linkedin.name_matches("John Roe II", "John Roe III")
        assert person_linkedin.name_matches("John Roe Jr.", "John Roe")


class TestPastEmployer:
    def test_same_company_row_with_another_name_is_never_read(self, fake):
        http_fake = fake(
            treg_company_people=[_row(ROW_A, "VP Operations at Northwind Freight", name="Lee Park")],
            treg_people=[],
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == []
        assert ctx.linkedin_url == ""
        assert ctx.identity_status != "confirmed"

    def test_name_only_fallback_confirms_a_role_that_ended_nine_months_ago(self, fake):
        http_fake = fake(
            treg_company_people=[],
            treg_people=[_row(ROW_A, "Design Lead at Studio Nine")],
            treg_profiles={_handle(ROW_A): _past_at_northwind("Mar 2026")},
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        searches = [call["json"] for call in http_fake.to(TREG_LOOKUP)]
        assert searches == [
            {"first_name": "Dana", "last_name": "Okafor", "company": "Northwind Freight"},
            {"first_name": "Dana", "last_name": "Okafor"},
        ]
        assert http_fake.treg_profile_reads == [_handle(ROW_A)]
        assert ctx.linkedin_status == "checked"
        assert ctx.identity_status == "confirmed"
        assert ctx.linkedin_url == ROW_A
        basis = " ".join(ctx.match_basis)
        assert "Analyst" in basis and "Northwind Freight" in basis
        assert "Jan 2019" in basis and "Mar 2026" in basis

    @pytest.mark.parametrize(("end", "confirmed"), [
        ("Jan 2025", True),    # 23 months before the run month
        ("Dec 2024", True),    # exactly 24 months
        ("Nov 2024", False),   # 25 months
        ("2025", True),        # January 2025 is inside the cutoff
        ("2024", False),       # January 2024 is outside it
    ])
    def test_rolling_24_month_cutoff(self, fake, end, confirmed):
        fake(
            treg_company_people=[],
            treg_people=[_row(ROW_A, "Design Lead at Studio Nine")],
            treg_profiles={_handle(ROW_A): _past_at_northwind(end)},
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        assert (ctx.identity_status == "confirmed") is confirmed
        assert (ctx.linkedin_url == ROW_A) is confirmed

    def test_unverified_company_rows_still_leave_room_for_the_name_only_search(self, fake):
        http_fake = fake(
            treg_company_people=[_row(ROW_A, "Chef at Fabrikam Kitchens")],
            treg_people=[_row(ROW_A, "Chef at Fabrikam Kitchens"), _row(ROW_B, "Design Lead at Studio Nine")],
            treg_profiles={
                _handle(ROW_A): _routed(current=[_role("Fabrikam Kitchens", "Chef", "2020", "Present")]),
                _handle(ROW_B): _past_at_northwind("Mar 2026"),
            },
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        assert len(http_fake.to(TREG_LOOKUP)) == 2
        assert http_fake.treg_profile_reads == [_handle(ROW_A), _handle(ROW_B)]
        assert ctx.identity_status == "confirmed"
        assert ctx.linkedin_url == ROW_B

    def test_two_passing_profiles_make_identity_uncertain(self, fake):
        both = _routed(current=[_role("Northwind Freight", "VP Operations", "2024", "Present")])
        http_fake = fake(
            treg_company_people=[_row(ROW_A, "VP at Northwind Freight"), _row(ROW_B, "Ops at Northwind Freight")],
            treg_profiles={_handle(ROW_A): both, _handle(ROW_B): both},
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        assert len(http_fake.treg_profile_reads) == 2
        assert ctx.identity_status == "uncertain"
        assert ctx.profile == {}
        assert ctx.linkedin_url == ""
        assert ctx.anchors == ["Northwind Freight", "northwind.example"]

    def test_exa_and_company_rows_with_another_name_cost_no_reads(self, fake):
        http_fake = fake(
            exa=[{"url": EXA_URL, "title": "Lee Park - VP Operations - Northwind Freight"}],
            treg_company_people=[_row(ROW_A, "VP at Northwind Freight", name="Lee Park")],
            treg_people=[_row(ROW_B, "Design Lead at Studio Nine")],
            treg_profiles={_handle(ROW_B): _past_at_northwind("Mar 2026")},
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, {**TREG_OPTED_IN, **EXA_KEY})
        assert http_fake.treg_profile_reads == [_handle(ROW_B)]
        assert ctx.identity_status == "confirmed"

    def test_row_naming_the_employer_is_read_first(self, fake):
        http_fake = fake(
            treg_company_people=[
                _row(ROW_A, "Chef"), _row(ROW_B, "Painter"), _row(ROW_C, "VP Operations at Northwind Freight"),
            ],
            treg_profiles={
                _handle(ROW_A): _routed(current=[_role("Fabrikam Kitchens", "Chef", "2020", "Present")]),
                _handle(ROW_C): _routed(current=[_role("Northwind Freight", "VP Operations", "2024", "Present")]),
            },
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == [_handle(ROW_C), _handle(ROW_A)]
        assert ctx.identity_status == "confirmed"
        assert ctx.linkedin_url == ROW_C
        assert any("1 other exact-name profile" in basis for basis in ctx.match_basis)

    def test_unread_row_naming_the_same_employer_makes_identity_uncertain(self, fake):
        http_fake = fake(
            treg_company_people=[
                _row(ROW_A, "VP at Northwind Freight"), _row(ROW_B, "Driver at Northwind Freight"),
                _row(ROW_C, "Analyst at Northwind Freight"), _row(ROW_D, "Painter"),
            ],
            treg_profiles={
                _handle(ROW_A): _routed(current=[_role("Northwind Freight", "VP", "2024", "Present")]),
                _handle(ROW_B): _routed(current=[_role("Fabrikam Kitchens", "Chef", "2020", "Present")]),
            },
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == [_handle(ROW_A), _handle(ROW_B)]
        assert ctx.identity_status == "uncertain"
        assert ctx.linkedin_url == ""
        assert ctx.profile == {}

    def test_read_profile_with_a_masked_surname_is_rejected(self, fake):
        http_fake = fake(
            treg_company_people=[_row(ROW_A, "VP at Northwind Freight")],
            treg_profiles={_handle(ROW_A): _routed(
                last="O.", current=[_role("Northwind Freight", "VP", "2024", "Present")],
            )},
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == [_handle(ROW_A)]
        assert ctx.linkedin_status == "match rejected"
        assert ctx.linkedin_url == ""

    def test_out_of_credits_mid_lookup_fails_and_leaves_activity_unknown(self, fake):
        http_fake = fake(
            treg_company_people=[_row(ROW_A, "VP at Northwind Freight")],
            fail_status={TREG_PROFILE: 402},
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        assert len(http_fake.to(TREG_PROFILE)) == 1
        assert len(http_fake.to(TREG_LOOKUP)) == 1
        assert ctx.linkedin_status == "failed"
        assert ctx.identity_status != "confirmed"
        assert ctx.posts_read is False
        assert _posts_mode(ctx, TREG_OPTED_IN) is None


class TestHostFoundCandidate:
    def test_candidate_with_matching_name_and_anchor_is_confirmed(self, fake):
        http_fake = fake(treg_profiles={_handle(CANDIDATE_URL): _past_at_northwind("Mar 2026")})
        ctx = _ctx(employer=EMPLOYER, linkedin_candidate=CANDIDATE_URL)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == [_handle(CANDIDATE_URL)]
        assert http_fake.to(TREG_LOOKUP) == []
        assert ctx.identity_status == "confirmed"
        assert ctx.linkedin_url == CANDIDATE_URL
        assert ctx.linkedin_candidate_url == CANDIDATE_URL
        assert "LinkedIn URL supplied by user" not in ctx.match_basis

    def test_candidate_with_another_name_is_rejected_and_reads_no_posts(self, fake):
        http_fake = fake(treg_profiles={_handle(CANDIDATE_URL): _routed(
            first="Lee", last="Park", current=[_role("Northwind Freight", "VP", "2024", "Present")],
        )})
        ctx = _ctx(employer=EMPLOYER, linkedin_candidate=CANDIDATE_URL)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads[0] == _handle(CANDIDATE_URL)
        assert ctx.linkedin_url == ""
        assert CANDIDATE_URL not in ctx.anchors
        assert ctx.identity_status != "confirmed"
        assert _posts_mode(ctx, TREG_OPTED_IN) is None

    def test_name_only_candidate_with_the_topic_name_is_used_as_a_likely_match(self, fake):
        http_fake = fake(
            treg_people=[_row(ROW_A, "Chef"), _row(ROW_B, "Design Lead")],
            treg_profiles={_handle(CANDIDATE_URL): _routed()},
        )
        ctx = person.build_person_context(NAME, linkedin_candidate=CANDIDATE_URL)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == [_handle(CANDIDATE_URL)]
        assert http_fake.to(TREG_LOOKUP) == []
        assert ctx.identity_status == "hedged"
        assert ctx.identity_reason == person_linkedin.HEDGED_REASON
        assert ctx.linkedin_url == CANDIDATE_URL
        assert "Studio Nine" in ctx.anchors
        assert person_linkedin.CANDIDATE_NAME_BASIS in ctx.match_basis
        assert _posts_mode(ctx, TREG_OPTED_IN) == "treg"

    def test_name_only_candidate_that_fails_to_load_falls_back_to_the_name_lookup(self, fake):
        http_fake = fake(
            treg_people=[_row(ROW_A, "Design Lead at Studio Nine")],
            treg_profiles={_handle(ROW_A): _routed()},
        )
        ctx = person.build_person_context(NAME, linkedin_candidate=CANDIDATE_URL)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == [_handle(CANDIDATE_URL), _handle(ROW_A)]
        assert ctx.identity_status == "hedged"
        assert ctx.linkedin_url == ROW_A

    def test_an_unread_candidate_still_counts_toward_namesakes(self, fake):
        http_fake = fake(
            treg_people=[_row(CANDIDATE_URL, "Design Lead"), _row(ROW_A, "Chef")],
            treg_profiles={_handle(ROW_A): _routed()},
        )
        ctx = person.build_person_context(NAME, linkedin_candidate=CANDIDATE_URL)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == [_handle(CANDIDATE_URL)]
        assert ctx.identity_status == "uncertain"
        assert ctx.linkedin_url == ""

    def test_a_candidate_under_another_name_is_not_a_namesake(self, fake):
        http_fake = fake(
            treg_people=[_row(CANDIDATE_URL, "Design Lead"), _row(ROW_A, "Design Lead at Studio Nine")],
            treg_profiles={_handle(CANDIDATE_URL): _routed(first="Dana", last="Okafor-Reyes"), _handle(ROW_A): _routed()},
        )
        ctx = person.build_person_context(NAME, linkedin_candidate=CANDIDATE_URL)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == [_handle(CANDIDATE_URL), _handle(ROW_A)]
        assert ctx.identity_status == "hedged"
        assert ctx.linkedin_url == ROW_A

    def test_name_only_candidate_with_another_name_falls_back_to_the_name_lookup(self, fake):
        http_fake = fake(
            treg_people=[_row(ROW_A, "Design Lead at Studio Nine")],
            treg_profiles={_handle(CANDIDATE_URL): _routed(first="Dana", last="Okafor-Reyes"), _handle(ROW_A): _routed()},
        )
        ctx = person.build_person_context(NAME, linkedin_candidate=CANDIDATE_URL)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == [_handle(CANDIDATE_URL), _handle(ROW_A)]
        assert ctx.identity_status == "hedged"
        assert ctx.linkedin_url == ROW_A

    def test_candidate_without_opt_in_reads_nothing(self, fake):
        http_fake = fake(treg_profiles={_handle(CANDIDATE_URL): _past_at_northwind("Mar 2026")})
        ctx = _ctx(employer=EMPLOYER, linkedin_candidate=CANDIDATE_URL)
        _found(ctx, TREG_KEY)
        assert http_fake.calls == []
        assert ctx.identity_status == "not checked"
        assert ctx.linkedin_url == ""


class TestNameOnlyPerson:
    def test_single_exact_name_match_is_used_as_a_likely_match(self, fake):
        http_fake = fake(
            treg_people=[_row(ROW_A, "Design Lead at Studio Nine"), _row(ROW_B, "Chef", name="Dana Okafor-Reyes")],
            treg_profiles={_handle(ROW_A): _routed(websites=[
                "https://x.com/danaokafor", "https://github.com/dokafor", "https://danaokafor.example",
            ])},
        )
        ctx = person.build_person_context(NAME, person=True)
        _found(ctx, TREG_OPTED_IN)
        [search] = http_fake.to(TREG_LOOKUP)
        assert search["json"] == {"first_name": "Dana", "last_name": "Okafor"}
        assert http_fake.treg_profile_reads == [_handle(ROW_A)]
        assert ctx.identity_status == "hedged"
        assert ctx.identity_reason == person_linkedin.HEDGED_REASON
        assert ctx.linkedin_url == ROW_A
        assert ctx.profile["current_roles"][0]["company"] == "Studio Nine"
        assert "Studio Nine" in ctx.anchors
        x_handle, github_user = person.apply_derived_handles(ctx, x_handle=None, github_user=None)
        assert (x_handle, github_user) == ("danaokafor", "dokafor")
        assert _posts_mode(ctx, TREG_OPTED_IN) == "treg"

    @pytest.mark.parametrize("rows", [
        [],
        [_row(ROW_A, "Design Lead"), _row(ROW_B, "Chef")],
    ])
    def test_zero_or_several_exact_name_matches_are_uncertain(self, fake, rows):
        http_fake = fake(treg_people=rows)
        ctx = person.build_person_context(NAME, person=True)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == []
        assert ctx.identity_status == "uncertain"
        assert ctx.profile == {}

    def test_deepline_only_skips_the_lookup_and_says_why(self, fake):
        http_fake = fake()
        ctx = person.build_person_context(NAME, person=True)
        _found(ctx, DEEPLINE_KEY)
        assert http_fake.calls == []
        assert ctx.identity_status == "uncertain"
        assert "treg" in ctx.identity_reason

    def test_without_opt_in_or_key_identity_is_not_checked(self, fake):
        http_fake = fake()
        for config in (TREG_KEY, {}, {**TREG_OPTED_IN, "EXCLUDE_SOURCES": "linkedin"}):
            ctx = person.build_person_context(NAME, person=True)
            _found(ctx, config)
            assert ctx.identity_status == "not checked"
        assert http_fake.calls == []


class TestSuppliedName:
    def test_supplied_url_with_another_name_stays_trusted_and_records_the_mismatch(self, fake):
        fake(treg_profiles={"dana-okafor-nwf": _routed(
            first="Lee", last="Park", current=[_role("Northwind Freight", "VP", "2024", "Present")],
        )})
        ctx = _ctx(linkedin=TREG_URL)
        _found(ctx, TREG_KEY)
        assert ctx.identity_status == "confirmed"
        assert ctx.linkedin_url == TREG_URL
        assert "Lee Park" in ctx.linkedin_mismatch


class TestReviewFixes:
    def test_stored_headline_drops_its_contact_clauses(self, fake):
        profile = _profile(GIVEN_URL, "Northwind Freight")
        profile["result"]["data"]["element"]["headline"] = (
            "Founder at Acme | dana@gmail.com | +1 614 555 0142"
        )
        fake(profiles={GIVEN_URL: profile})
        ctx = _ctx(linkedin=GIVEN_URL)
        _resolve(ctx, DEEPLINE_KEY)
        assert ctx.profile["headline"] == "Founder at Acme"
        serialized = json.dumps(ctx.to_dict())
        assert "dana@gmail.com" not in serialized
        assert "614 555 0142" not in serialized

    def test_a_supplied_url_is_not_read_through_deepline_when_linkedin_is_excluded(self, fake):
        http_fake = fake(profiles={GIVEN_URL: _profile(GIVEN_URL, "Northwind Freight")})
        ctx = _ctx(linkedin=GIVEN_URL)
        _resolve(ctx, {**DEEPLINE_KEY, "EXCLUDE_SOURCES": "linkedin"})
        assert http_fake.calls == []
        assert ctx.profile == {}
        assert ctx.linkedin_status != "checked"

    def test_a_supplied_url_is_not_read_through_scrapecreators_when_linkedin_is_excluded(self, fake):
        http_fake = fake(sc_profile={"success": True, "name": "Dana Okafor", "recentPosts": []})
        ctx = _ctx(linkedin=GIVEN_URL)
        _resolve(ctx, {**SC_KEY, "EXCLUDE_SOURCES": "linkedin"})
        assert http_fake.calls == []
        assert ctx.profile == {}

    def test_an_exact_name_row_naming_the_employer_that_fails_to_read_blocks_confirmation(self, fake):
        http_fake = fake(
            treg_company_people=[
                _row(ROW_A, "VP at Northwind Freight"), _row(ROW_B, "Driver at Northwind Freight"),
            ],
            treg_profiles={
                _handle(ROW_A): _routed(current=[_role("Northwind Freight", "VP", "2024", "Present")]),
            },
        )
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == [_handle(ROW_A), _handle(ROW_B)]
        assert ctx.identity_status == "uncertain"
        assert ctx.linkedin_url == ""
        assert ctx.profile == {}

    def test_a_timed_out_company_search_skips_the_name_only_search(self, monkeypatch):
        searches: list[dict] = []

        def request(method, url, headers=None, json_data=None, **kwargs):
            if url == TREG_LOOKUP:
                searches.append(dict(json_data or {}))
                raise http.HTTPError("timed out", outcome_state=health.TIMEOUT)
            raise AssertionError(f"unexpected request to {url}")

        monkeypatch.setattr(http, "request", request)
        ctx = _ctx(employer=EMPLOYER)
        _found(ctx, TREG_OPTED_IN)
        assert searches == [{"first_name": "Dana", "last_name": "Okafor", "company": "Northwind Freight"}]
        assert ctx.linkedin_status == "failed"


class TestEmailDomainMatchesCompanyName:
    """Profiles name the company, not its website, so a work-email-only run
    compares the domain's registered name with the company name."""

    def test_domain_label_drops_the_suffix_and_punctuation(self):
        assert person_linkedin._domain_label("t-mobile.com") == "tmobile"
        assert person_linkedin._domain_label("mail.northwind.example") == "northwind"
        assert person_linkedin._domain_label("foo.co.uk") == "foo"
        assert person_linkedin._domain_label("") == ""

    def test_a_current_role_at_the_email_company_confirms(self):
        ctx = _ctx(email="dana@t-mobile.example")
        profile = {"current_roles": [{"title": "Director", "company": "T-Mobile", "start_date": "2022-01"}]}
        assert person_linkedin._verify(profile, ctx).startswith("profile current employer matches t-mobile.example")

    def test_a_company_that_only_starts_with_the_label_does_not_confirm(self):
        ctx = _ctx(email="dana@northwind.example")
        profile = {"current_roles": [{"title": "Painter", "company": "Northwinds Gallery", "start_date": "2022-01"}]}
        assert person_linkedin._verify(profile, ctx) == ""

    def test_search_row_text_naming_the_email_company_counts_as_naming_the_employer(self):
        ctx = _ctx(email="dana@true-ventures.example")
        assert person_linkedin._names_run_employer("Partner at True Ventures", ctx)
        assert not person_linkedin._names_run_employer("Partner at True North Capital", ctx)

    def test_search_company_falls_back_to_the_email_domain_name(self):
        assert person_linkedin._search_company(_ctx(email="dana@t-mobile.example")) == "t-mobile"
        assert person_linkedin._search_company(_ctx(employer=EMPLOYER)) == "Northwind Freight"
        assert person_linkedin._search_company(_ctx(email="dana@gmail.com")) == ""

    def test_email_only_lookup_confirms_a_profile_at_the_email_company(self, fake):
        http_fake = fake(
            treg_people=[_person_row(TREG_URL, "VP Operations", "Northwind")],
            treg_profiles={"dana-okafor-nwf": _treg_profile("Northwind")},
        )
        ctx = _ctx(email="dana@northwind.example")
        _resolve(ctx, TREG_OPTED_IN)
        assert http_fake.treg_profile_reads == ["dana-okafor-nwf"]
        assert ctx.linkedin_status == "checked"
        assert ctx.identity_status == "confirmed"
        assert ctx.linkedin_url == TREG_URL


def test_a_company_and_its_domain_may_differ_by_one_filler_word():
    assert person_linkedin._company_is_domain("Absolute Software", "absolute.example")
    assert person_linkedin._company_is_domain("Blackletter", "blackletterfirm.example")
    assert person_linkedin._company_is_domain("T-Mobile", "t-mobile.example")
    assert not person_linkedin._company_is_domain("Northwinds Gallery", "northwind.example")
    assert not person_linkedin._company_is_domain("Absolute Kitchens", "absolute.example")
    assert not person_linkedin._company_is_domain("GV", "gvlaw.example")


class TestHostCompanyCandidate:
    """A host-found profile on a name-only run, checked against ``--company``."""

    def _ctx(self, companies, **kwargs):
        return person.build_person_context(
            NAME, linkedin_candidate=CANDIDATE_URL, person=True, host_companies=companies, **kwargs,
        )

    def test_current_role_at_a_host_company_confirms_the_candidate(self, fake):
        fake(treg_profiles={_handle(CANDIDATE_URL): _routed()})
        ctx = self._ctx(["Bentgo", "Studio Nine"])
        _found(ctx, TREG_OPTED_IN)
        assert ctx.identity_status == "confirmed"
        assert ctx.linkedin_url == CANDIDATE_URL
        assert any("Studio Nine" in b and "host research" in b for b in ctx.match_basis)
        assert person_linkedin.CANDIDATE_NAME_BASIS not in ctx.match_basis
        assert "Bentgo" not in ctx.anchors
        assert ctx.host_company_unmatched is False

    @pytest.mark.parametrize("profile", [
        _routed(current=[_role("Big Apple Dental", "Hygienist", "Apr 2026", "Present")]),
        _routed(current=[_role("Apple", "Advisor", "Apr 2026", "Present")]),
        _routed(current=[_role("Apple", "Limited Partner", "Apr 2026", "Present")]),
        _routed(current=[_role("Apple", "Advisor to the CEO", "Apr 2026", "Present")]),
        _routed(current=[_role("Apple", "Board Member and Investment Partner", "Apr 2026", "Present")]),
        _routed(current=[], past=[_role("Apple", "Designer", "Jan 2024", "Mar 2026")]),
    ], ids=[
        "word-inside-another-name", "advisor-seat", "limited-partner", "advisor-to-ceo",
        "board-and-partner", "past-role-only",
    ])
    def test_anything_short_of_a_current_operating_role_at_the_company_stays_hedged(self, fake, profile):
        fake(treg_profiles={_handle(CANDIDATE_URL): profile})
        ctx = self._ctx(["Apple"])
        _found(ctx, TREG_OPTED_IN)
        assert ctx.identity_status == "hedged"
        assert ctx.host_company_unmatched is True
        assert "Apple" not in ctx.anchors or any(
            r.get("company") == "Apple" for r in ctx.profile.get("current_roles") or []
        )

    def test_a_founder_title_at_the_company_confirms_the_candidate(self, fake):
        fake(treg_profiles={_handle(CANDIDATE_URL): _routed(
            current=[_role("Bear Down Brands", "Co-Founder and CEO", "Jul 2012", "Present")],
        )})
        ctx = self._ctx(["Bentgo", "Bear Down Brands"])
        _found(ctx, TREG_OPTED_IN)
        assert ctx.identity_status == "confirmed"
        assert any("Bear Down Brands" in b for b in ctx.match_basis)

    def test_a_candidate_under_another_name_is_never_confirmed_by_the_company(self, fake):
        fake(
            treg_people=[_row(ROW_A, "Design Lead at Studio Nine")],
            treg_profiles={
                _handle(CANDIDATE_URL): _routed(first="Lee", last="Park"),
                _handle(ROW_A): _routed(),
            },
        )
        ctx = self._ctx(["Studio Nine"])
        _found(ctx, TREG_OPTED_IN)
        assert ctx.linkedin_url == ROW_A
        assert ctx.identity_status == "hedged"
        assert ctx.host_company_unmatched is False

    def test_the_exact_name_search_row_is_not_checked_against_the_company(self, fake):
        fake(
            treg_people=[_row(ROW_A, "Design Lead at Studio Nine")],
            treg_profiles={_handle(ROW_A): _routed()},
        )
        ctx = person.build_person_context(NAME, person=True, host_companies=["Studio Nine"])
        _found(ctx, TREG_OPTED_IN)
        assert ctx.identity_status == "hedged"
        assert ctx.host_company_unmatched is False

    def test_an_employer_run_resolves_the_same_with_or_without_host_companies(self, fake):
        profile = _routed(current=[_role("Northwind Freight", "VP", "2024", "Present")])
        results = []
        for companies in (None, ["Studio Nine", "Northwind Freight"]):
            http_fake = fake(treg_profiles={_handle(CANDIDATE_URL): profile})
            ctx = person.build_person_context(
                NAME, employer=EMPLOYER, linkedin_candidate=CANDIDATE_URL, host_companies=companies,
            )
            _found(ctx, TREG_OPTED_IN)
            results.append((
                ctx.identity_status, ctx.linkedin_url, list(ctx.anchors), list(ctx.match_basis),
                ctx.linkedin_mismatch, list(http_fake.treg_profile_reads),
            ))
        assert results[0] == results[1]
