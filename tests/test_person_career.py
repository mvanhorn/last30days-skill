"""Career structuring for a person profile: role kinds, dates, and the merge of
current roles with history."""

import pytest

from lib import person, person_career


@pytest.mark.parametrize(("title", "kind"), [
    ("Founder & CEO", "founding"),
    ("Co-founder and CTO", "founding"),
    ("Board Member", "board"),
    ("Member of the Board of Directors", "board"),
    ("Non-Executive Director", "board"),
    ("Advisor", "advisor"),
    ("Strategic Adviser", "advisor"),
    ("Angel Investor", "investor"),
    ("Senior Director, Engineering", "operating"),
    ("VP Operations", "operating"),
    # Founding wins over operating, operating over the side kinds, then
    # advisor, board and investor in that order.
    ("Co-founder & Board Member", "founding"),
    ("CEO and Board Member", "operating"),
    ("Advisor and Board Member", "advisor"),
    ("Board Member and Angel Investor", "board"),
    ("Advisor, Angel Investor", "advisor"),
    ("", "operating"),
])
def test_classify_role_kind(title, kind):
    assert person_career.classify_role_kind(title) == kind


@pytest.mark.parametrize(("raw", "shown"), [
    ("Mar 2024", "Mar 2024"),
    ("March 2024", "Mar 2024"),
    ("2019", "2019"),
    ("2023-04", "Apr 2023"),
    ("2023-04-15", "Apr 2023"),
    ("Present", ""),
    ("", ""),
    (None, ""),
    ("sometime last spring", ""),
])
def test_display_date_keeps_source_precision(raw, shown):
    assert person_career.display_date(raw) == shown


def _role(title, company, start, end=None, **extra):
    return {"title": title, "company": company, "start_date": start, "end_date": end, **extra}


def test_a_current_role_repeated_in_history_collapses_to_one():
    current = _role("VP Operations", "Northwind Freight", "Mar 2024")
    career = person_career.career_roles({
        "current_roles": [current],
        "history": [
            _role("VP Operations", "Northwind Freight", "Mar 2024", "Present"),
            _role("Director of Dispatch", "Contoso Logistics", "Jan 2019", "Feb 2024"),
            _role("Director of Dispatch", "Contoso Logistics", "Jan 2019", "Feb 2024"),
        ],
    })
    assert [(r["title"], r["company"]) for r in career["current"]] == [("VP Operations", "Northwind Freight")]
    assert [(r["title"], r["start"], r["end"]) for r in career["prior"]] == [
        ("Director of Dispatch", "Jan 2019", "Feb 2024"),
    ]


def test_separate_tenures_at_one_employer_both_stay():
    career = person_career.career_roles({
        "current_roles": [],
        "history": [
            _role("Planner", "Contoso Logistics", "2021", "2023"),
            _role("Planner", "Contoso Logistics", "2015", "2017"),
        ],
    })
    assert [(r["start"], r["end"]) for r in career["prior"]] == [("2021", "2023"), ("2015", "2017")]


def test_prior_roles_sort_newest_first_and_undated_last():
    career = person_career.career_roles({"history": [
        _role("Dispatcher", "Fabrikam Kitchens", "Jun 2014", "Dec 2018"),
        _role("Intern", "Somewhere", None, None),
        _role("Director of Dispatch", "Contoso Logistics", "Jan 2019", "Feb 2024"),
        _role("Planner", "Tailspin", "2012", "2014"),
    ]})
    assert [r["title"] for r in career["prior"]] == [
        "Director of Dispatch", "Dispatcher", "Planner", "Intern",
    ]


def test_board_advisor_and_investor_roles_are_kept_apart_from_the_job():
    career = person_career.career_roles({
        "current_roles": [
            _role("Board Member", "Tailspin Toys", "2022"),
            _role("CEO", "Northwind Freight", "Mar 2024"),
            _role("Angel Investor", "Self-employed", "2020"),
        ],
        "history": [_role("Advisor", "Fabrikam Kitchens", "2018", "2021")],
    })
    assert [r["company"] for r in career["current"]] == ["Northwind Freight"]
    assert [(r["kind"], r["company"], r["current"]) for r in career["side"]] == [
        ("board", "Tailspin Toys", True),
        ("investor", "Self-employed", True),
        ("advisor", "Fabrikam Kitchens", False),
    ]
    assert career["prior"] == []


def test_an_ongoing_history_role_counts_as_current_but_an_undated_one_does_not():
    career = person_career.career_roles({"current_roles": [], "history": [
        _role("Head of Planning", "Northwind Freight", "2025", "Present"),
        _role("Dispatcher", "Contoso Logistics", None, None),
    ]})
    assert [r["title"] for r in career["current"]] == ["Head of Planning"]
    assert [r["title"] for r in career["prior"]] == ["Dispatcher"]


def test_no_roles_supplied_gives_no_roles():
    career = person_career.career_roles({"headline": "VP Operations at Northwind Freight"})
    assert career == {"current": [], "prior": [], "side": []}
    assert person_career.career_roles(None) == {"current": [], "prior": [], "side": []}


def test_roles_carry_description_location_and_duration():
    career = person_career.career_roles({"current_roles": [_role(
        "VP Operations", "Northwind Freight", "Mar 2024",
        description="Cold-chain lanes.", location="Columbus", duration="2 yrs 9 mos",
    )]})
    role = career["current"][0]
    assert role["kind"] == "operating" and role["current"] is True
    assert role["description"] == "Cold-chain lanes."
    assert role["location"] == "Columbus"
    assert role["duration"] == "2 yrs 9 mos"


def test_person_context_serializes_the_structured_career():
    ctx = person.PersonContext(full_name="Dana Okafor")
    ctx.profile = {"current_roles": [_role("Founder & CEO", "Northwind Freight", "2024")], "history": []}
    career = ctx.to_dict()["career"]
    assert [(r["kind"], r["company"]) for r in career["current"]] == [("founding", "Northwind Freight")]
