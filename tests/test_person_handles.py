"""Name-search handle discovery for person runs (lib/person_linkedin.search_handles)."""

from __future__ import annotations

from unittest import mock

from lib import person, person_linkedin as person_handles, treg

NAME = "Dana Okafor"
CONFIG = {"TREG_API_KEY": "treg-test-token", "TREG_DISCLOSURE": "accepted"}


def _row(url: str, title: str) -> dict:
    return {"url": url, "title": title, "snippet": ""}


class _FakeClient:
    def __init__(self, answers: dict[str, list[dict]] | None = None, status: str = treg.OK):
        self.answers = answers or {}
        self.status = status
        self.queries: list[str] = []

    def google_search(self, query, *, deadline_monotonic):
        self.queries.append(query)
        return {"status": self.status, "data": self.answers.get(query, []), "detail": ""}


def _search(ctx, client, slots=("x", "github"), config=CONFIG):
    with mock.patch.object(treg, "shared", return_value=client):
        return person_handles.search_handles(ctx, dict(config), list(slots))


def _ctx(name: str = NAME, status: str = person.IDENTITY_NOT_CHECKED) -> person.PersonContext:
    ctx = person.PersonContext(full_name=name, person_flagged=True)
    ctx.set_identity(status)
    return ctx


def test_profile_roots_whose_title_names_the_person_are_matched():
    rows = [
        _row("https://github.com/dokafor", "Dana Okafor dokafor"),
        _row("https://github.com/dokafor/freight-tools", "Dana Okafor"),
        _row("https://gist.github.com/dokafor", "Dana Okafor's gists"),
        _row("https://github.com/someoneelse", "Someone Else"),
    ]
    assert person_handles.matching_handles("github", NAME, rows) == ["dokafor"]
    x_rows = [
        _row("https://mobile.x.com/danaokafor?lang=da", "Dana Okafor (@danaokafor) / X"),
        _row("https://x.com/danaokafor/status/1", "Dana Okafor on X"),
        _row("https://x.com/search", "Dana Okafor - Search / X"),
    ]
    assert person_handles.matching_handles("x", NAME, x_rows) == ["danaokafor"]


def test_handle_before_the_name_in_a_title_matches():
    rows = [_row("https://github.com/dokafor", "dokafor (Dana Okafor) · GitHub")]
    assert person_handles.matching_handles("github", NAME, rows) == ["dokafor"]


def test_a_first_name_equal_to_the_handle_is_kept():
    rows = [_row("https://github.com/dana", "Dana Okafor dana")]
    assert person_handles.matching_handles("github", NAME, rows) == ["dana"]


def test_a_last_name_equal_to_the_handle_is_kept():
    rows = [_row("https://github.com/okafor", "Dana Okafor okafor")]
    assert person_handles.matching_handles("github", NAME, rows) == ["okafor"]


def test_an_extra_word_in_the_title_is_not_a_middle_name():
    rows = [
        _row("https://github.com/okafor", "Dana Smith okafor"),
        _row("https://x.com/dsokafor", "Dana Smith Okafor (@dsokafor) / X"),
    ]
    assert person_handles.matching_handles("github", NAME, rows[:1]) == []
    assert person_handles.matching_handles("x", NAME, rows[1:]) == []


def test_a_middle_name_or_credential_the_title_omits_still_matches():
    rows = [_row("https://github.com/dokafor", "Dana Okafor dokafor")]
    assert person_handles.matching_handles("github", "Dana Marie Okafor", rows) == ["dokafor"]
    assert person_handles.matching_handles("github", "Dana Okafor, PhD", rows) == ["dokafor"]
    initial = [_row("https://x.com/dokafor", "Dana M. Okafor (@dokafor) / X")]
    assert person_handles.matching_handles("x", "Dana Marie Okafor", initial) == ["dokafor"]
    assert person_handles.matching_handles("x", NAME, initial) == []


def test_one_match_per_slot_is_used():
    client = _FakeClient({
        f"{NAME} site:x.com": [_row("https://x.com/danaokafor", "Dana Okafor (@danaokafor) / X")],
        f"{NAME} github": [_row("https://github.com/dokafor", "Dana Okafor dokafor")],
    })
    assert _search(_ctx(), client) == {"x": "danaokafor", "github": "dokafor"}


def test_namesakes_leave_the_slot_empty():
    client = _FakeClient({
        f"{NAME} site:x.com": [
            _row("https://x.com/danaokafor", "Dana Okafor (@danaokafor) / X"),
            _row("https://x.com/dana_o", "Dana Okafor (@dana_o) / X"),
        ],
    })
    assert _search(_ctx(), client, slots=("x",)) == {}


def test_only_the_empty_slots_are_searched():
    client = _FakeClient()
    _search(_ctx(), client, slots=("github",))
    assert client.queries == [f"{NAME} github"]


def test_no_search_for_an_uncertain_identity_a_one_word_name_or_no_key():
    client = _FakeClient()
    assert _search(_ctx(status=person.IDENTITY_UNCERTAIN), client) == {}
    assert _search(_ctx(name="Dana"), client) == {}
    assert _search(_ctx(), client, config={}) == {}
    assert client.queries == []


def test_no_paid_handle_search_without_treg_consent():
    # A declined or unanswered disclosure keeps v4 behavior: no new treg spend.
    client = _FakeClient()
    for disclosure in ("declined", ""):
        config = {"TREG_API_KEY": "treg-test-token", "TREG_DISCLOSURE": disclosure}
        assert _search(_ctx(), client, config=config) == {}
    assert client.queries == []
    opted_in = {"TREG_API_KEY": "treg-test-token", "INCLUDE_SOURCES": "linkedin"}
    assert person_handles.should_search_handles(_ctx(), opted_in)


def test_a_failed_search_finds_nothing():
    client = _FakeClient({f"{NAME} github": [_row("https://github.com/dokafor", "Dana Okafor")]}, status=treg.ERROR)
    assert _search(_ctx(), client) == {}


def test_a_company_account_is_not_the_person():
    ctx = _ctx()
    ctx.employer_name = "Northwind Freight"
    client = _FakeClient({f"{NAME} github": [_row("https://github.com/northwindfreight", "Dana Okafor northwindfreight")]})
    assert _search(ctx, client, slots=("github",)) == {}


def test_searched_handles_fill_only_empty_slots_and_are_labeled():
    ctx = _ctx()
    x, gh = person.apply_searched_handles(
        ctx, {"x": "danaokafor", "github": "dokafor"}, x_handle="given", github_user=None,
    )
    assert (x, gh) == ("given", "dokafor")
    assert ctx.derived_handles == {"github": "dokafor"}
    assert ctx.searched_handles == ["github"]
    assert ctx.to_dict()["searched_handles"] == ["github"]
