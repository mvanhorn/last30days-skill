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

from lib import http, person, person_linkedin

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
        treg_profiles=None, treg_people=None,
    ):
        self.profiles = profiles or {}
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
        assert ctx.profile["location"] == "Columbus, Ohio, United States"
        assert "Northwind Freight" in ctx.anchors
        assert "LinkedIn URL supplied by user" in ctx.match_basis
        assert ctx.linkedin_mismatch == ""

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

    def test_lookup_without_a_candidate_naming_the_employer_reads_nothing(self, fake):
        http_fake = fake(treg_people=[
            _person_row(NAMESAKE_URL, "Head chef", "Fabrikam Kitchens"),
            _person_row("https://www.linkedin.com/in/northwind-dana", "Painter", "Northwinds Gallery"),
        ])
        ctx = _ctx(email="dana@northwind.example")
        _resolve(ctx, TREG_OPTED_IN)
        assert len(http_fake.to(TREG_LOOKUP)) == 1
        assert http_fake.treg_profile_reads == []
        assert ctx.linkedin_status == "profile not found"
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

    def test_empty_company_filtered_search_falls_back_to_name_plus_employer_search(self, fake):
        masked_profile = {
            "output": {},
            "raw": {
                "element": {
                    "firstName": "Dana",
                    "lastName": "O.",
                    "headline": "Northwind Freight",
                    "linkedinUrl": TREG_URL,
                    "currentPosition": [],
                    "experience": [],
                }
            },
            "_treg": {"provider": "harvestapi", "charged_micro": 1000},
        }
        http_fake = fake(
            treg_people=[],
            treg_profiles={"dana-okafor-nwf": masked_profile},
        )
        original_call = http_fake.__call__
        calls_seen = 0

        def two_step(method, url, **kwargs):
            nonlocal calls_seen
            if TREG_LOOKUP in url:
                calls_seen += 1
                http_fake.calls.append({"method": method, "url": url, "json": kwargs.get("json_data"), "params": kwargs.get("params")})
                if calls_seen == 1:
                    return _treg_people([])
                return _treg_people([_person_row(TREG_URL, "Northwind Freight", "")])
            return original_call(method, url, **kwargs)

        http_fake_orig = person_linkedin.treg.http.request
        person_linkedin.treg.http.request = two_step
        try:
            ctx = _ctx(employer=EMPLOYER)
            _resolve(ctx, TREG_OPTED_IN)
        finally:
            person_linkedin.treg.http.request = http_fake_orig
        lookups = http_fake.to(TREG_LOOKUP)
        assert len(lookups) == 2
        assert lookups[0]["json"]["company"] == "Northwind Freight"
        assert lookups[1]["json"] == {"full_name": f"{NAME} Northwind Freight"}
        assert ctx.linkedin_status == "checked"
        assert ctx.linkedin_url == TREG_URL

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
        assert len(http_fake.to(TREG_LOOKUP)) == 1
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
