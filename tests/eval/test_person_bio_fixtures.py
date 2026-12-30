"""Person-bio fixtures: one offline person run per identity branch.

Each case under ``person_fixtures/`` is a hand-written, fictional person run.
``manifest.json`` holds the topic, the person flags, the plan and what the
rendered Person Profile must and must not say (``expect``); ``http.json``
holds the provider answers the run gets, keyed by what was asked (treg
people searches, profile and posts reads, Deepline reads, Brave searches by
query, and page fetches by URL). The run goes through the CLI's person
resolve step and ``pipeline.run`` with only ``http.request`` and
``http.get_text`` faked, then through the compact renderer.

These cases live outside ``fixtures/`` so the research-quality matrix and
its baseline floors never see them.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import parse_qs, urlparse

import pytest
from lib import fetch_memo, http, person_linkedin, pipeline, render, schema

from . import harness

PERSON_FIXTURES_DIR = Path(__file__).with_name("person_fixtures")
FORMAT = "person-fixture/v1"
TREG = "https://treg.to/call/"
DEEPLINE = "https://code.deepline.com/api/v2/integrations/"
BRAVE = "https://api.search.brave.com/res/v1/web/search"
BACKGROUND_QUERY_MARK = '" talk OR interview OR podcast OR keynote'
RUN_DAY = date(2026, 7, 10)
# Listed when a case names no public host, so every name still fails to
# resolve instead of reaching the real resolver.
NO_PUBLIC_HOST = "no-public-host.invalid"


class _RunDate(date):
    """The run date ``person_linkedin`` measures past roles from."""

    @classmethod
    def today(cls):
        return cls(RUN_DAY.year, RUN_DAY.month, RUN_DAY.day)


def _load_cases() -> list[harness.EvalFixture]:
    cases = []
    for manifest_path in sorted(PERSON_FIXTURES_DIR.glob("*/manifest.json")):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        cases.append(harness.EvalFixture(
            name=manifest["name"], path=manifest_path.parent, manifest=manifest, input_urls=frozenset(),
        ))
    return cases


CASES = _load_cases()
CASE_NAMES = [case.name for case in CASES]


def _error(spec: dict) -> http.HTTPError:
    return http.HTTPError(
        str(spec.get("message") or "fixture error"),
        status_code=spec.get("status_code"),
        outcome_state=spec.get("outcome_state"),
    )


def _answer(value: Any) -> Any:
    if isinstance(value, dict) and isinstance(value.get("error"), dict):
        raise _error(value["error"])
    return value


@dataclass
class FakeNet:
    """Answers the run's requests from one case's ``http.json``."""

    spec: dict
    calls: list[tuple[str, str, Any]] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)

    def request(self, method, url, headers=None, json_data=None, **_kwargs):
        self.calls.append((method, url, json_data))
        if url.startswith(TREG):
            return self._treg(url[len(TREG):], json_data or {})
        if url.startswith(DEEPLINE):
            return self._deepline(url[len(DEEPLINE):], (json_data or {}).get("payload") or {})
        if url.startswith(BRAVE):
            query = parse_qs(urlparse(url).query).get("q", [""])[0]
            return {"web": {"results": list((self.spec.get("brave") or {}).get(query) or [])}}
        self.unexpected.append(url)
        raise http.HTTPError("HTTP 404", status_code=404)

    def get_text(self, url, *_args, **_kwargs):
        self.calls.append(("GET", url, None))
        page = (self.spec.get("pages") or {}).get(url)
        if page is None:
            page = (self.spec.get("pages") or {}).get(url.rstrip("/"))
        return page

    def _treg(self, endpoint: str, body: dict) -> Any:
        treg = self.spec.get("treg") or {}
        meta = {"provider": "harvestapi", "charged_micro": 1000}
        if endpoint == "treg.linkedin.search.people":
            rows = treg.get("people_company") if "company" in body else treg.get("people_name")
            return {"output": {"people": list(rows or [])}, "raw": {}, "_treg": meta}
        if endpoint == "treg.google.serp.organic":
            rows = (treg.get("google") or {}).get(body.get("q") or "") or []
            return {"output": {"results": list(rows), "count": len(rows)}, "raw": {}, "_treg": meta}
        handle = body.get("linkedin_handle")
        if endpoint == "treg.linkedin.user.profile" and handle in (treg.get("profiles") or {}):
            return {"raw": {"element": _answer(treg["profiles"][handle])}, "_treg": meta}
        if endpoint == "treg.linkedin.user.posts" and handle in (treg.get("posts") or {}):
            return {"raw": {"elements": _answer(treg["posts"][handle])}, "_treg": meta}
        self.unexpected.append(f"{TREG}{endpoint}")
        raise http.HTTPError("HTTP 404", status_code=404)

    def _deepline(self, tool: str, payload: dict) -> Any:
        deepline = self.spec.get("deepline") or {}
        if tool == "harvestapi_get_profile/execute" and payload.get("url") in (deepline.get("profiles") or {}):
            element = deepline["profiles"][payload["url"]]
            return {"status": "completed", "result": {"data": {"element": element}}}
        pages = deepline.get("posts") or {}
        token = payload.get("paginationToken") or ""
        if tool == "harvestapi_get_profile_posts/execute" and token in pages:
            return {"status": "completed", "result": {"data": _answer(pages[token])}}
        self.unexpected.append(f"{DEEPLINE}{tool}")
        raise http.HTTPError("HTTP 404", status_code=404)

    def urls(self, prefix: str) -> list[str]:
        return [url for _method, url, _body in self.calls if url.startswith(prefix)]

    def treg_reads(self, endpoint: str) -> list[str]:
        return [
            (body or {}).get("linkedin_handle", "")
            for _method, url, body in self.calls if url == f"{TREG}{endpoint}"
        ]

    def brave_queries(self) -> list[str]:
        return [parse_qs(urlparse(url).query).get("q", [""])[0] for url in self.urls(BRAVE)]

    def page_reads(self) -> list[str]:
        return [url for method, url, _body in self.calls if method == "GET" and not url.startswith(BRAVE)]


@dataclass
class CaseRun:
    case: harness.EvalFixture
    net: FakeNet
    report: schema.Report
    text: str
    profile: str
    handles: tuple[str | None, str | None]


def _run(case: harness.EvalFixture) -> CaseRun:
    payload = json.loads((case.path / "http.json").read_text(encoding="utf-8"))
    assert payload.get("format") == FORMAT, case.name
    net = FakeNet(payload)
    manifest = case.manifest
    config = dict(manifest.get("config") or {})
    network_error = AssertionError(f"Network attempted while running {case.name}")
    fetch_memo.reset()
    with mock.patch.object(pipeline, "datetime", harness._FrozenDateTime), \
         mock.patch.object(schema, "datetime", harness._FrozenDateTime), \
         mock.patch.object(person_linkedin, "date", _RunDate), \
         mock.patch.object(pipeline, "available_sources", return_value=list(manifest["fixture_sources"])), \
         mock.patch.object(http.urllib.request, "urlopen", side_effect=network_error), \
         mock.patch.object(http, "request", net.request), \
         mock.patch.object(http, "get_text", net.get_text), \
         harness._fixture_dns(list(manifest.get("public_hosts") or []) or [NO_PUBLIC_HOST]):
        handles = harness._resolve_person(case, config)
        report = pipeline.run(
            topic=manifest["topic"],
            config=config,
            depth=manifest.get("depth", "quick"),
            requested_sources=list(manifest["fixture_sources"]),
            mock=False,
            x_handle=handles[0],
            github_user=handles[1],
            web_backend=manifest.get("web_backend", "none"),
            external_plan=manifest["plan"],
            lookback_days=int(manifest.get("lookback_days", 30)),
            as_of_date=manifest["as_of_date"],
        )
    text = render.render_compact(report)
    start = text.index("## Person Profile")
    end = text.find("\n## ", start + 1)
    return CaseRun(case, net, report, text, text[start:] if end < 0 else text[start:end], handles)


_RUNS: dict[str, CaseRun] = {}


@pytest.fixture(params=CASE_NAMES)
def run(request) -> CaseRun:
    name = request.param
    if name not in _RUNS:
        _RUNS[name] = _run(next(case for case in CASES if case.name == name))
    return _RUNS[name]


def _expect(run: CaseRun) -> dict:
    return run.case.manifest["expect"]


_MARKDOWN_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~])")


def _plain(text: str) -> str:
    """Rendered text with the renderer's Markdown escapes removed."""
    return _MARKDOWN_ESCAPE.sub(r"\1", text)


def test_every_listed_case_exists():
    assert CASE_NAMES == sorted([
        "book-talk-background-only", "hedged-with-links", "linkedin-candidate", "name-only-ambiguous",
        "name-only-unique", "namesake-old-role", "past-employer", "quiet-background", "quiet-older-posts",
        "same-company-different-name", "timed-out-second-posts-page", "treg-402",
    ])


def test_person_fixtures_stay_out_of_the_eval_matrix():
    assert all(fixture.path.parent == harness.FIXTURES_DIR for fixture in harness.load_fixtures())
    assert not set(CASE_NAMES) & {fixture.name for fixture in harness.load_fixtures()}


def test_run_asks_only_for_what_the_case_recorded(run):
    assert run.net.unexpected == []


def test_identity_and_linkedin_status(run):
    person_artifact = run.report.artifacts["person_profile"]
    expect = _expect(run)
    assert person_artifact["identity_status"] == expect["identity_status"]
    if "linkedin_status" in expect:
        assert person_artifact["linkedin_status"] == expect["linkedin_status"]


def test_rendered_profile_says_what_the_case_expects(run):
    expect = _expect(run)
    assert run.text.count("## Person Profile") == 1
    profile = _plain(run.profile)
    for needle in expect.get("profile_contains") or []:
        assert needle in profile, f"{run.case.name}: missing {needle!r}\n{run.profile}"
    for needle in expect.get("profile_excludes") or []:
        assert needle not in profile, f"{run.case.name}: unexpected {needle!r}\n{run.profile}"


def test_no_namesake_fact_reaches_the_report(run):
    forbidden = _expect(run).get("forbidden") or []
    text = (run.text + "\n" + _plain(run.text)).casefold()
    hits = [needle for needle in forbidden if needle.casefold() in text]
    assert hits == [], f"{run.case.name}: forbidden text in the report: {hits}"


def test_linkedin_status_is_explicit_and_never_an_unqualified_quiet(run):
    lines = run.profile.splitlines()
    assert any(line.startswith("- LinkedIn: ") for line in lines), run.profile
    assert any(line.startswith("- LinkedIn posts in the window: ") for line in lines), run.profile
    assert "quiet" not in run.text.casefold()


def test_cases_without_a_role_render_none(run):
    if _expect(run).get("no_role"):
        assert "Current role" not in run.profile
        assert "Earlier roles" not in run.profile
        assert "Education" not in run.profile


def test_read_limits(run):
    expect = _expect(run)
    if "max_profile_reads" in expect:
        reads = run.net.treg_reads("treg.linkedin.user.profile") + [
            url for url in run.net.urls(DEEPLINE) if url.endswith("harvestapi_get_profile/execute")
        ]
        assert len(reads) <= expect["max_profile_reads"]
    if expect.get("no_posts_read"):
        assert run.net.treg_reads("treg.linkedin.user.posts") == []
        assert not [url for url in run.net.urls(DEEPLINE) if "posts" in url]
        assert run.report.items_by_source.get("linkedin_profile", []) == []
    if expect.get("no_background"):
        assert not [q for q in run.net.brave_queries() if BACKGROUND_QUERY_MARK in q]
        assert not run.report.artifacts["person_profile"]["background"]
    if expect.get("no_page_reads"):
        assert run.net.page_reads() == []
    if expect.get("no_derived_handles"):
        assert run.handles == (None, None)
        assert run.report.artifacts["person_profile"]["derived_handles"] == {}
    if "derived_handles" in expect:
        assert run.report.artifacts["person_profile"]["derived_handles"] == expect["derived_handles"]


def test_past_employer_names_the_matched_role_with_dates():
    run = _RUNS.get("past-employer") or _run(next(c for c in CASES if c.name == "past-employer"))
    basis = next(line for line in run.profile.splitlines() if line.startswith("- Identity basis:"))
    assert "Brightline Kinetics" in basis
    assert "Jan 2017 to Oct 2025" in basis


def test_book_talk_bio_comes_from_background_alone():
    run = _RUNS.get("book-talk-background-only") or _run(
        next(c for c in CASES if c.name == "book-talk-background-only")
    )
    person_artifact = run.report.artifacts["person_profile"]
    assert person_artifact["profile"] == {}
    pages = person_artifact["background"]["pages"]
    assert {page["url"] for page in pages} == {
        "https://conf.example.org/2025/lenora-quist", "https://books.example.org/harbor-maps",
    }
    assert all("Tidewater Atlas" in page["snippet"] for page in pages)


def test_timed_out_second_page_count_is_a_floor():
    run = _RUNS.get("timed-out-second-posts-page") or _run(
        next(c for c in CASES if c.name == "timed-out-second-posts-page")
    )
    posts_pages = [url for url in run.net.urls(DEEPLINE) if url.endswith("harvestapi_get_profile_posts/execute")]
    assert len(posts_pages) >= 2
    assert run.report.artifacts["person_profile"]["posts_read"] is False
    assert run.report.artifacts["person_profile"]["in_window_posts"] == 2


# -- privacy -------------------------------------------------------------------


def _branch_diff() -> str | None:
    """The branch's diff against origin/main, or None when git cannot give it."""
    try:
        result = subprocess.run(
            ["git", "diff", "origin/main...HEAD"],
            cwd=harness.ROOT, capture_output=True, text=True, timeout=60, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def test_person_fixtures_and_branch_diff_name_none_of_the_private_names():
    """Local only: names listed one per line in PERSON_FIXTURE_DENYLIST must
    not appear in any person fixture or in the branch diff. Failures report
    only where and how many hits, never the names."""
    names_file = os.environ.get("PERSON_FIXTURE_DENYLIST")
    if not names_file:
        pytest.skip("PERSON_FIXTURE_DENYLIST is not set")
    # Whole words only, so a short surname inside an ordinary word is no hit.
    patterns = [
        re.compile(rf"(?<!\w){re.escape(line.strip())}(?!\w)", re.IGNORECASE)
        for line in Path(names_file).expanduser().read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    texts = {
        str(path.relative_to(harness.ROOT)): path.read_text(encoding="utf-8")
        for path in sorted(PERSON_FIXTURES_DIR.rglob("*")) if path.is_file()
    }
    texts[str(Path(__file__).relative_to(harness.ROOT))] = Path(__file__).read_text(encoding="utf-8")
    diff = _branch_diff()
    if diff is not None:
        texts["git diff origin/main...HEAD"] = diff
    hits = {
        where: count
        for where, text in texts.items()
        if (count := sum(len(pattern.findall(text)) for pattern in patterns))
    }
    assert not hits, "private-name hits (counts only): " + ", ".join(
        f"{where}: {count}" for where, count in sorted(hits.items())
    )
