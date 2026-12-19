"""Topic to company, site and ticker through Wikidata, replayed offline.

The fixture holds real Wikidata responses trimmed to the statements the
resolver reads. A row with ``edit`` changes one recorded entity to cover a
shape the live data did not have on the day it was recorded.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from unittest import mock

import pytest

from lib import company_resolve, http, render, schema

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "wikidata_company_resolve.json").read_text(
        encoding="utf-8"
    )
)

NVIDIA = "Q182477"
ALPHABET = "Q20800404"
TOYOTA = "Q53268"
NASDAQ = "Q82059"
TOKYO = "Q217475"
AUTOMOBILE_MANUFACTURER = "Q786820"
GOOGLE = "Q95"


class FakeWikidata:
    """Stands in for ``http.get`` and answers from the recorded fixture."""

    def __init__(
        self, entities: dict | None = None, error: Exception | None = None,
        search: dict | None = None,
    ):
        self.entities = {**FIXTURE["entities"], **(entities or {})}
        self.search = {**FIXTURE["search"], **(search or {})}
        self.error = error
        self.calls: list[dict] = []

    def __call__(self, url, headers=None, **kwargs):
        params = kwargs.get("params") or {}
        self.calls.append({"url": url, "headers": headers, **kwargs})
        if self.error is not None:
            raise self.error
        action = params.get("action")
        if action == "wbsearchentities":
            return self.search.get(params["search"], {"search": [], "success": 1})
        if action == "wbgetentities":
            return {
                "entities": {
                    qid: copy.deepcopy(self.entities.get(qid, {"id": qid, "missing": ""}))
                    for qid in params["ids"].split("|")
                },
                "success": 1,
            }
        if action == "query":
            person = params["srsearch"].rsplit("=", 1)[1]
            return FIXTURE["chief_executive_of"][person]
        raise AssertionError(f"unexpected Wikidata request: {params}")


def _resolve(
    monkeypatch, topic: str, *, names: bool = False, **fake_kwargs,
) -> tuple[dict, FakeWikidata]:
    fake = FakeWikidata(**fake_kwargs)
    monkeypatch.setattr(company_resolve.http, "get", fake)
    return company_resolve.resolve_company(topic, names=names), fake


def _label_requests(fake: FakeWikidata) -> list[list[str]]:
    """The ids of each request that asked for labels only."""
    return [
        call["params"]["ids"].split("|")
        for call in fake.calls
        if call["params"].get("props") == "labels"
    ]


def _edited(qid: str, change) -> dict:
    entity = copy.deepcopy(FIXTURE["entities"][qid])
    change(entity)
    return {qid: entity}


def _listing(entity: dict, ticker: str) -> dict:
    for statement in entity["claims"]["P414"]:
        if statement["qualifiers"]["P249"][0]["datavalue"]["value"] == ticker:
            return statement
    raise AssertionError(f"no {ticker} listing in the fixture")


def _prefer(ticker: str, exchange: str | None = None):
    def change(entity: dict) -> None:
        for statement in entity["claims"]["P414"]:
            listed_on = statement["mainsnak"]["datavalue"]["value"]["id"]
            if statement["qualifiers"]["P249"][0]["datavalue"]["value"] == ticker and (
                exchange is None or listed_on == exchange
            ):
                statement["rank"] = "preferred"
                return
        raise AssertionError(f"no {ticker} listing in the fixture")

    return change


def _end_listing(ticker: str):
    def change(entity: dict) -> None:
        _listing(entity, ticker)["qualifiers"]["P582"] = [{
            "snaktype": "value",
            "property": "P582",
            "datavalue": {
                "value": {
                    "time": "+2024-01-01T00:00:00Z", "timezone": 0, "before": 0,
                    "after": 0, "precision": 11,
                    "calendarmodel": "http://www.wikidata.org/entity/Q1985727",
                },
                "type": "time",
            },
        }]

    return change


def _only_instance_of(class_id: str):
    def change(entity: dict) -> None:
        template = entity["claims"]["P31"][0]
        template["mainsnak"]["datavalue"]["value"] = {
            "entity-type": "item", "numeric-id": int(class_id[1:]), "id": class_id,
        }
        entity["claims"]["P31"] = [template]

    return change


NVIDIA_RESULT = {
    "company": "Nvidia",
    "company_site": "https://www.nvidia.com/",
    "ticker": "NVDA",
    "exchange": "Nasdaq",
}

# (topic, edited entities, expected result)
CASES = [
    # Company and ticker.
    pytest.param("Nvidia", None, NVIDIA_RESULT, id="nvidia"),
    pytest.param(
        "Jensen Huang", None, {**NVIDIA_RESULT, "company_via_person": True},
        id="jensen-huang-leads-nvidia",
    ),
    pytest.param(
        "Apple", None,
        # Apple's regional sites carry no preferred one but share one host,
        # so the site is that host's root.
        {
            "company": "Apple Inc.", "company_site": "https://apple.com/",
            "ticker": "AAPL", "exchange": "Nasdaq",
        },
        id="apple-ignores-its-ended-tokyo-listing",
    ),
    # Recorded Tesla data lists four exchanges and marks none as primary, so
    # the listings are only candidates.
    pytest.param(
        "Tesla", None,
        {
            "company": "Tesla", "company_site": "https://www.tesla.com/",
            "ticker_candidates": ["TSLA", "TL0", "0R0X"],
        },
        id="tesla-four-exchanges-none-primary",
    ),
    # Company with no ticker.
    pytest.param(
        "Stripe", None,
        {"company": "Stripe", "company_site": "https://stripe.com/"},
        id="stripe-private",
    ),
    pytest.param(
        "OpenAI", None,
        {"company": "OpenAI", "company_site": "https://openai.com/"},
        id="openai-private",
    ),
    pytest.param(
        "Anthropic", None,
        {"company": "Anthropic", "company_site": "https://www.anthropic.com/"},
        id="anthropic-private",
    ),
    pytest.param(
        "Nvidia", _edited(NVIDIA, _end_listing("NVDA")),
        {"company": "Nvidia", "company_site": "https://www.nvidia.com/"},
        id="delisted-listing-has-an-end-time",
    ),
    pytest.param(
        "Patrick Collison", None,
        {
            "company": "Stripe", "company_site": "https://stripe.com/",
            "company_via_person": True,
        },
        id="person-leads-a-private-company",
    ),
    # Nothing at all.
    pytest.param("Kanye West", None, {}, id="kanye-west"),
    pytest.param("Taylor Swift", None, {}, id="taylor-swift"),
    pytest.param("Rust", None, {}, id="rust-programming-language"),
    pytest.param("Sundar Pichai", None, {}, id="person-leads-two-organizations"),
    # Two share classes on one exchange.
    pytest.param(
        "Alphabet", _edited(ALPHABET, _prefer("GOOGL")),
        {
            "company": "Alphabet Inc.", "company_site": "https://abc.xyz/",
            "ticker": "GOOGL", "exchange": "Nasdaq",
        },
        id="alphabet-class-marked-primary",
    ),
    pytest.param(
        "Alphabet", None,
        {
            "company": "Alphabet Inc.", "company_site": "https://abc.xyz/",
            "ticker_candidates": ["GOOG", "GOOGL"],
        },
        id="alphabet-no-class-marked",
    ),
    # Listings on several exchanges.
    pytest.param(
        "Toyota", _edited(TOYOTA, _prefer("7203", TOKYO)),
        {
            "company": "Toyota", "company_site": "https://global.toyota",
            "ticker": "7203", "exchange": "Tokyo Stock Exchange",
        },
        id="toyota-exchange-marked-primary",
    ),
    pytest.param(
        "Toyota", None,
        {
            "company": "Toyota", "company_site": "https://global.toyota",
            "ticker_candidates": ["7203", "TYT", "TM"],
        },
        id="toyota-no-exchange-marked",
    ),
    # An organization typed only by a kind of enterprise.
    pytest.param(
        "Toyota", _edited(TOYOTA, _only_instance_of(AUTOMOBILE_MANUFACTURER)),
        {
            "company": "Toyota", "company_site": "https://global.toyota",
            "ticker_candidates": ["7203", "TYT", "TM"],
        },
        id="typed-as-a-subclass-of-enterprise",
    ),
]


@pytest.mark.parametrize("topic,entities,expected", CASES)
def test_fixture_table(monkeypatch, topic, entities, expected):
    result, fake = _resolve(monkeypatch, topic, entities=entities)

    # Names are not asked for here; they are covered by their own tests below.
    assert result == expected
    assert 1 <= len(fake.calls) <= 5
    for call in fake.calls:
        assert call["url"] == company_resolve.WIKIDATA_API
        assert call["timeout"] == 5
        assert call["retries"] == 1


# The record's one own name, "Google holding", is a nickname without a legal
# designator, so Alphabet has no own names to return.
ALPHABET_OWN_NAMES: list[str] = []
# Alphabet's twelve current subsidiaries whose labels can be told from a
# stranger's. GV is two letters and Fitbit's statement is deprecated.
ALPHABET_SUBSIDIARY_NAMES = [
    "Google", "X Development", "Calico", "Google Nest", "Google Fiber",
    "Google Ireland Holdings Unlimited Company", "Loon", "Wing", "Owlchemy Labs",
    "Waymo", "Waymo Holding", "XXVI Holdings",
]

# topic -> the exact names from the recorded data: own names that could be a
# legal filing name, then the labels of subsidiaries and owned entities.
COMPANY_NAMES = {
    "Alphabet": ALPHABET_OWN_NAMES + ALPHABET_SUBSIDIARY_NAMES,
    "Microsoft": [
        "Xbox Game Studios", "Avanade", "Lionhead Studios", "Rare Ltd.", "Ensemble Studios",
        "ProClarity", "Danger, Inc.", "BigPark", "Games for Windows",
    ],
    "IBM": [
        "International Business Machines Corporation",
        "SoftLayer", "Internet Security Systems", "Lotus Software", "Rational Software",
        "Companhia IBM Portuguesa", "Telelogic",
    ],
    # "Stripe, LLC" and "Stripe, Inc." are the company's name and a designator.
    "Stripe": ["TaxJar", "Lemon Squeezy"],
}

# Names the records list that must not come back, and why.
REJECTED_NAMES = {
    "Alphabet": [
        "Alphabet",  # one word
        "Alphabet company", "Alphabet Incorporated", "Alphabet, Inc.",  # name and designator
        "abc.xyz",  # a domain
        "GV",  # a subsidiary label shorter than three characters
    ],
    "Microsoft": [
        "Microsoft Corporation", "Microsoft Corp.",  # name and designator
        "microsoft.com",  # a domain
        "MS", "MSFT",  # one word
        # Subsidiaries whose label extends the company's name.
        "Microsoft Algeria", "Microsoft India R & D", "Microsoft Mobile", "Microsoft Store",
    ],
    "IBM": [
        "IBM Corp.", "IBM Corporation",  # name and designator
        "18M", "I.B.M.",  # one word
        "ibm.com",  # a domain
        "International Business Machines Corporation (Armonk, NY)",  # a parenthetical variant
        "International Business Machines",  # the official name without its designator
        "IBM India Private Limited", "IBM Denmark", "IBM Canada",  # extend the company's name
    ],
}

_DOMAIN = re.compile(r"(?:[\w-]+\.)+[a-z]{2,}", re.IGNORECASE)


def _current_subsidiary_ids(qid: str) -> list[str]:
    ids = [
        statement["mainsnak"]["datavalue"]["value"]["id"]
        for prop in ("P355", "P1830")
        for statement in FIXTURE["entities"][qid]["claims"].get(prop, [])
        if statement["rank"] != "deprecated" and "P582" not in statement.get("qualifiers", {})
    ]
    return list(dict.fromkeys(ids))


def _subsidiary_label_requests(fake: FakeWikidata) -> list[list[str]]:
    exchanges = ([NASDAQ], ["Q13677"])
    return [ids for ids in _label_requests(fake) if ids not in exchanges]


@pytest.mark.parametrize("topic,names", COMPANY_NAMES.items(), ids=list(COMPANY_NAMES))
def test_company_names_are_filing_names_then_subsidiaries(monkeypatch, topic, names):
    result, fake = _resolve(monkeypatch, topic, names=True)

    assert result["company_names"] == names
    assert result["company"] not in names
    assert len(names) == len({name.casefold() for name in names}) <= 15
    # One request asks for the label of every current subsidiary, so a label
    # that is filtered out does not cost a later one its place.
    (asked,) = _subsidiary_label_requests(fake)
    assert asked == _current_subsidiary_ids(result_id(topic))
    assert len(asked) <= 50
    for call in fake.calls:
        assert call["timeout"] == 5
        assert call["retries"] == 1


def result_id(topic: str) -> str:
    return FIXTURE["search"][topic]["search"][0]["id"]


@pytest.mark.parametrize("topic", list(REJECTED_NAMES))
def test_no_name_is_a_short_token_a_domain_or_the_company_again(monkeypatch, topic):
    result, _fake = _resolve(monkeypatch, topic, names=True)
    names = result["company_names"]

    assert not set(REJECTED_NAMES[topic]) & set(names)
    company = result["company"].casefold().removesuffix(" inc.")
    for name in names:
        assert len(re.sub(r"[\W_]", "", name)) >= 3
        assert name not in ("MS", "GV", "18M")
        assert not _DOMAIN.fullmatch(name)
        assert "(" not in name
        assert not name.casefold().startswith(company + " ")


def test_alphabet_names_include_google_and_waymo(monkeypatch):
    result, _fake = _resolve(monkeypatch, "Alphabet", names=True)

    assert {"Google", "Waymo"} <= set(result["company_names"])
    assert len(_current_subsidiary_ids(ALPHABET)) == 13


def test_names_are_not_read_unless_asked_for(monkeypatch):
    result, fake = _resolve(monkeypatch, "Alphabet")

    assert result == {
        "company": "Alphabet Inc.", "company_site": "https://abc.xyz/",
        "ticker_candidates": ["GOOG", "GOOGL"],
    }
    assert "company_names" not in result
    assert _label_requests(fake) == []
    assert len(fake.calls) == 2


def test_ibm_keeps_every_key_it_had_beside_its_names(monkeypatch):
    result, _fake = _resolve(monkeypatch, "IBM", names=True)

    assert result == {
        "company": "IBM", "company_site": "https://www.ibm.com/",
        "ticker": "IBM", "exchange": "New York Stock Exchange",
        "company_names": COMPANY_NAMES["IBM"],
    }


def test_a_company_whose_names_add_nothing_has_no_names_key(monkeypatch):
    """Anthropic lists "Anthropic, PBC" and "Anthropic PBC" and no subsidiary."""
    result, fake = _resolve(monkeypatch, "Anthropic", names=True)

    assert result == {"company": "Anthropic", "company_site": "https://www.anthropic.com/"}
    assert _label_requests(fake) == []
    assert len(fake.calls) == 2


def test_at_most_three_own_names_are_kept(monkeypatch):
    def more_aliases(entity: dict) -> None:
        entity["aliases"]["en"] = [
            {"language": "en", "value": value}
            for value in (
                "Acme Holdings Corporation", "Acme Widgets Inc.",
                "Acme Industries LLC", "Acme Global Ltd.",
            )
        ] + entity["aliases"]["en"]

    result, _fake = _resolve(
        monkeypatch, "IBM", names=True, entities=_edited("Q37156", more_aliases),
    )

    # The official name and two aliases fill the three places; the two further
    # aliases that carry a designator are cut and the subsidiaries are untouched.
    assert result["company_names"] == [
        "International Business Machines Corporation",
        "Acme Holdings Corporation", "Acme Widgets Inc.",
    ] + COMPANY_NAMES["IBM"][1:]


def test_a_nickname_without_a_legal_designator_is_not_an_own_name(monkeypatch):
    """IBM lists "Big Blue" as an alias; only names that end in a designator stay."""
    recorded = FIXTURE["entities"]["Q37156"]["aliases"]["mul"]
    assert "Big Blue" in {alias["value"] for alias in recorded}

    result, _fake = _resolve(monkeypatch, "IBM", names=True)

    names = result["company_names"]
    assert "Big Blue" not in names
    assert "International Business Machines Corporation" in names


def test_a_leading_the_is_not_a_legal_designator():
    assert not company_resolve._carries_designator("The Trade Desk", "trade desk")
    assert company_resolve._carries_designator("The Trade Desk, Inc.", "trade desk")
    assert not company_resolve._carries_designator("McDonald’s", "mcdonalds")


def test_at_most_twelve_subsidiary_names_are_kept(monkeypatch):
    """With a label that passes in GV's place Alphabet has thirteen."""
    longer_label = {"Q2591662": {"id": "Q2591662", "labels": {"en": {"language": "en", "value": "Example Ventures"}}}}

    result, _fake = _resolve(monkeypatch, "Alphabet", names=True, entities=longer_label)

    expected = ALPHABET_SUBSIDIARY_NAMES[:2] + ["Example Ventures"] + ALPHABET_SUBSIDIARY_NAMES[2:]
    assert result["company_names"] == ALPHABET_OWN_NAMES + expected[:12]
    assert "XXVI Holdings" not in result["company_names"]
    assert len(result["company_names"]) <= 15


def test_the_label_request_never_asks_for_more_than_fifty_ids(monkeypatch):
    def sixty_more(entity: dict) -> None:
        template = entity["claims"]["P355"][0]
        for number in range(900000001, 900000061):
            statement = copy.deepcopy(template)
            statement["mainsnak"]["datavalue"]["value"] = {
                "entity-type": "item", "numeric-id": number, "id": f"Q{number}",
            }
            entity["claims"]["P355"].append(statement)

    monkeypatch.setattr(company_resolve.log, "source_log", mock.Mock())
    result, fake = _resolve(
        monkeypatch, "Alphabet", names=True, entities=_edited(ALPHABET, sixty_more),
    )

    (asked,) = _subsidiary_label_requests(fake)
    assert len(asked) == 50
    assert asked[:13] == _current_subsidiary_ids(ALPHABET)
    assert result["company"] == "Alphabet Inc."


def test_a_subsidiary_that_ended_or_is_deprecated_is_not_a_name(monkeypatch):
    def end_google(entity: dict) -> None:
        google = entity["claims"]["P355"][0]
        assert google["mainsnak"]["datavalue"]["value"]["id"] == GOOGLE
        google["qualifiers"] = {"P582": [{"snaktype": "value", "property": "P582"}]}

    result, fake = _resolve(
        monkeypatch, "Alphabet", names=True, entities=_edited(ALPHABET, end_google),
    )

    assert result["company_names"] == ALPHABET_OWN_NAMES + ALPHABET_SUBSIDIARY_NAMES[1:]
    # Fitbit is recorded as a deprecated subsidiary statement.
    assert not {GOOGLE, "Q5455414"} & set(_label_requests(fake)[-1])


@pytest.mark.parametrize(
    "error",
    [http.HTTPError("Request timed out"), http.HTTPError("HTTP 429: Too Many Requests", status_code=429)],
)
def test_a_failed_label_request_keeps_the_company_without_subsidiaries(monkeypatch, error):
    fake = FakeWikidata()

    def flaky(url, headers=None, **kwargs):
        if GOOGLE in kwargs["params"].get("ids", "").split("|"):
            raise error
        return fake(url, headers, **kwargs)

    logged = mock.Mock()
    monkeypatch.setattr(company_resolve.log, "source_log", logged)
    monkeypatch.setattr(company_resolve.http, "get", flaky)

    result = company_resolve.resolve_company("Alphabet", names=True)

    assert not isinstance(result, company_resolve.FailedLookup)
    assert result == {
        "company": "Alphabet Inc.", "company_site": "https://abc.xyz/",
        "ticker_candidates": ["GOOG", "GOOGL"],
    }
    assert logged.call_count == 1
    assert logged.call_args.kwargs == {"tty_only": False}


def test_a_subsidiary_wikidata_no_longer_has_costs_only_the_subsidiaries(monkeypatch):
    monkeypatch.setattr(company_resolve.log, "source_log", mock.Mock())

    result, _fake = _resolve(
        monkeypatch, "Alphabet", names=True,
        entities={"Q133928": {"id": "Q133928", "missing": ""}},
    )

    assert not isinstance(result, company_resolve.FailedLookup)
    # Alphabet has no own name with a designator, so nothing is left to return.
    assert "company_names" not in result


def test_a_person_carries_the_names_of_the_company_they_lead(monkeypatch):
    result, _fake = _resolve(monkeypatch, "Patrick Collison", names=True)

    assert result == {
        "company": "Stripe", "company_site": "https://stripe.com/",
        "company_via_person": True,
        "company_names": COMPANY_NAMES["Stripe"],
    }


def test_names_are_read_when_the_listing_is_not(monkeypatch):
    fake = FakeWikidata()
    monkeypatch.setattr(company_resolve.http, "get", fake)

    result = company_resolve.resolve_company("IBM", listing=False, names=True)

    assert "ticker" not in result
    assert result["company_names"] == COMPANY_NAMES["IBM"]


@pytest.mark.parametrize(
    "topic",
    ["how to deploy on Fly.io", "What is Nvidia?", "best noise cancelling headphones", "nvidia stock", ""],
)
def test_no_network_when_the_topic_is_not_company_shaped(monkeypatch, topic):
    result, fake = _resolve(monkeypatch, topic)

    assert result == {}
    assert fake.calls == []


@pytest.mark.parametrize(
    "error",
    [
        http.HTTPError("Request timed out"),
        http.HTTPError("HTTP 503: Service Unavailable", status_code=503),
        TimeoutError("timed out"),
    ],
)
def test_wikidata_failure_returns_nothing_and_logs_once(monkeypatch, error):
    logged = mock.Mock()
    monkeypatch.setattr(company_resolve.log, "source_log", logged)

    result, fake = _resolve(monkeypatch, "Nvidia", error=error)

    assert result == {}
    assert isinstance(result, company_resolve.FailedLookup)
    assert len(fake.calls) == 1
    assert logged.call_count == 1
    assert logged.call_args.kwargs == {"tty_only": False}
    assert "Nvidia" in logged.call_args.args[1]


@pytest.mark.parametrize(
    "response",
    [[], {"search": "not a list"}, {"search": [{"label": "Nvidia"}]}],
)
def test_unexpected_search_shape_returns_nothing_and_logs_once(monkeypatch, response):
    logged = mock.Mock()
    monkeypatch.setattr(company_resolve.log, "source_log", logged)
    monkeypatch.setattr(company_resolve.http, "get", lambda *_args, **_kwargs: response)

    result = company_resolve.resolve_company("Nvidia")

    assert result == {}
    assert isinstance(result, company_resolve.FailedLookup)
    assert logged.call_count == 1


def test_http_429_is_a_failed_lookup(monkeypatch):
    monkeypatch.setattr(company_resolve.log, "source_log", mock.Mock())

    result, _fake = _resolve(
        monkeypatch, "Tesla",
        error=http.HTTPError("HTTP 429: Too Many Requests", status_code=429),
    )

    assert result == {}
    assert isinstance(result, company_resolve.FailedLookup)


@pytest.mark.parametrize("topic", ["Rust", "Kanye West", "Sundar Pichai"])
def test_an_answer_of_nothing_certain_is_not_a_failed_lookup(monkeypatch, topic):
    result, fake = _resolve(monkeypatch, topic)

    assert result == {}
    assert fake.calls
    assert not isinstance(result, company_resolve.FailedLookup)


def test_a_topic_that_is_not_company_shaped_is_not_a_failed_lookup(monkeypatch):
    result, fake = _resolve(monkeypatch, "how to deploy on Fly.io")

    assert fake.calls == []
    assert not isinstance(result, company_resolve.FailedLookup)


def test_a_failure_after_the_company_is_known_still_returns_nothing(monkeypatch):
    """The exchange lookup is the last call; its failure must not leak a
    half-resolved company."""
    fake = FakeWikidata()

    def flaky(url, headers=None, **kwargs):
        if kwargs["params"].get("ids") == NASDAQ:
            raise http.HTTPError("Request timed out")
        return fake(url, headers, **kwargs)

    logged = mock.Mock()
    monkeypatch.setattr(company_resolve.log, "source_log", logged)
    monkeypatch.setattr(company_resolve.http, "get", flaky)

    result = company_resolve.resolve_company("Nvidia")

    assert result == {}
    assert isinstance(result, company_resolve.FailedLookup)
    assert logged.call_count == 1


def test_each_entity_of_a_comparison_resolves_on_its_own(monkeypatch):
    fake = FakeWikidata()
    monkeypatch.setattr(company_resolve.http, "get", fake)

    results = {
        entity: company_resolve.resolve_company(entity)
        for entity in ("Nvidia", "Stripe", "Rust")
    }

    assert results["Nvidia"]["ticker"] == "NVDA"
    assert results["Stripe"] == {
        "company": "Stripe", "company_site": "https://stripe.com/",
    }
    assert results["Rust"] == {}


def test_comparison_run_writes_each_entity_its_own_company(monkeypatch, tmp_path):
    from tests.competitor_cli_audit_helpers import run_competitor_cli

    companies = {
        "MainBrand": {"company": "MainBrand Inc.", "ticker": "MAIN", "exchange": "Nasdaq"},
        "PeerOne": {"company": "PeerOne", "company_site": "https://peerone.example/"},
    }
    observed = run_competitor_cli(monkeypatch, tmp_path, companies=companies)

    assert sorted(call.args[0] for call in observed.company_resolver.call_args_list) == [
        "MainBrand", "PeerOne", "PeerTwo",
    ]
    main = observed.reports["MainBrand"].artifacts["resolved"]
    assert (main["company"], main["ticker"], main["exchange"]) == ("MainBrand Inc.", "MAIN", "Nasdaq")
    assert "company_site" not in main
    peer_one = observed.reports["PeerOne"].artifacts["resolved"]
    assert peer_one["company"] == "PeerOne"
    assert peer_one["company_site"] == "https://peerone.example/"
    assert "ticker" not in peer_one
    peer_two = observed.reports["PeerTwo"].artifacts["resolved"]
    assert not {"company", "company_site", "ticker", "exchange"} & set(peer_two)


def test_mock_run_never_asks_for_a_company(monkeypatch, tmp_path):
    from tests.competitor_cli_audit_helpers import run_competitor_cli

    observed = run_competitor_cli(monkeypatch, tmp_path, args=["--mock"])

    observed.company_resolver.assert_not_called()


def test_company_resolves_when_the_host_supplied_a_plan(monkeypatch, tmp_path):
    from tests.competitor_cli_audit_helpers import run_competitor_cli

    plan = {
        "intent": "exploration", "freshness_mode": "balanced_recent",
        "cluster_mode": "topic", "raw_topic": "MainBrand",
        "source_weights": {"reddit": 1.0},
        "subqueries": [{
            "label": "primary", "search_query": "MainBrand",
            "ranking_query": "MainBrand", "sources": ["reddit"],
        }],
    }
    observed = run_competitor_cli(
        monkeypatch, tmp_path,
        args=["--plan", json.dumps(plan), "--x-handle", "mainbrand"],
        competitors_list=None, expected_topics={"MainBrand"},
        companies={"MainBrand": {"company": "MainBrand Inc.", "ticker": "MAIN"}},
    )

    assert observed.calls["MainBrand"]["external_plan"] is not None
    assert observed.reports["MainBrand"].artifacts["resolved"]["ticker"] == "MAIN"


def _report(topic: str, resolved: dict) -> schema.Report:
    return schema.Report(
        topic=topic, range_from="2026-06-01", range_to="2026-06-30",
        generated_at="2026-06-30T12:00:00Z",
        provider_runtime=schema.ProviderRuntime("local", "none", "none"),
        query_plan=schema.QueryPlan("general", "recent", "none", topic, [], {}),
        clusters=[], ranked_candidates=[], items_by_source={}, errors_by_source={},
        artifacts={"resolved": {"entity": topic, **resolved}},
    )


def test_resolved_entities_row_shows_the_ticker():
    rows = render._render_resolved_entities_block([
        ("Nvidia", _report("Nvidia", {"x_handle": "nvidia", **NVIDIA_RESULT})),
        ("Jensen Huang", _report("Jensen Huang", {**NVIDIA_RESULT, "company_via_person": True})),
        ("Stripe", _report("Stripe", {"company": "Stripe"})),
    ])

    assert rows[2] == "- **Nvidia**: X @nvidia | Subs - | GitHub - | Ticker NVDA | Context: -"
    assert rows[3] == (
        "- **Jensen Huang**: X - | Subs - | GitHub - | Ticker NVDA (via Nvidia) | Context: -"
    )
    assert rows[4] == "- **Stripe**: X - | Subs - | GitHub - | Context: -"


def test_resolved_entities_row_marks_a_ticker_from_the_yahoo_backup():
    rows = render._render_resolved_entities_block([
        ("Tesla", _report("Tesla", {
            "company": "Tesla", "ticker": "TSLA", "company_source": "yahoo-backup",
            "company_lookup": "wikidata failed; yahoo backup used",
        })),
        ("Rust", _report("Rust", {"company_lookup": "wikidata failed; no backup match"})),
    ])

    assert rows[2] == "- **Tesla**: X - | Subs - | GitHub - | Ticker TSLA (Yahoo match) | Context: -"
    assert rows[3] == "- **Rust**: X - | Subs - | GitHub - | Context: -"


@pytest.mark.parametrize(
    ("urls", "expected"),
    [
        pytest.param(["https://apple.com/de/", "https://www.apple.com/tw", "https://apple.com.cn/"],
                     "https://apple.com/", id="majority-host-root"),
        pytest.param(["https://a.example/", "https://b.example/"], "", id="split-hosts-settle-nothing"),
        pytest.param(["https://a.example/", "https://a.example/x", "https://b.example/", "https://c.example/"],
                     "", id="half-is-not-a-majority"),
        pytest.param(["https://only.example/path"], "https://only.example/path", id="single-site-kept"),
    ],
)
def test_official_site_from_several_statements(urls, expected):
    statements = [
        {"rank": "normal", "mainsnak": {"snaktype": "value", "datavalue": {"value": url}}}
        for url in urls
    ]
    assert company_resolve._official_site(statements) == expected


def test_wikidata_requests_send_a_contact_user_agent(monkeypatch):
    _, fake = _resolve(monkeypatch, "Nvidia")
    assert fake.calls
    for call in fake.calls:
        agent = (call.get("headers") or {}).get("User-Agent", "")
        assert "https://github.com/mvanhorn/last30days-skill" in agent


def test_exa_fills_an_official_site_when_wikidata_names_nothing(monkeypatch):
    fake = FakeWikidata()
    monkeypatch.setattr(company_resolve.http, "get", fake)
    exa = mock.Mock(return_value=([
        {
            "title": "AcmePayments | Billing APIs",
            "url": "https://acmepayments.com/",
            "snippet": "Billing infrastructure",
        },
        {
            "title": "AcmePayments - Crunchbase",
            "url": "https://www.crunchbase.com/organization/acmepayments",
        },
    ], {}))
    monkeypatch.setattr(company_resolve.grounding, "exa_search", exa)

    result = company_resolve.resolve_company("AcmePayments", config={"EXA_API_KEY": "exa-key"})

    # AcmePayments is company-shaped but not in the Wikidata fixture.
    assert fake.calls
    assert result == {
        "company": "AcmePayments",
        "company_site": "https://acmepayments.com/",
        "company_source": "exa",
    }
    query, date_range, key = exa.call_args.args[:3]
    assert "AcmePayments" in query
    assert date_range is None
    assert key == "exa-key"
    # Only Exa's company index: a person or project with a matching domain
    # (kanyewest.com, python.org) must not become a company, which would turn
    # on the jobs and patents lanes and the company competitor index.
    assert exa.call_args.kwargs.get("category") == "company"
    assert "startPublishedDate" not in (exa.call_args.kwargs or {})


def test_exa_official_site_uses_host_root_when_the_hit_is_not_the_homepage(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "AcmePayments blog", "url": "https://www.acmepayments.com/blog/hello"},
    ], {})))

    result = company_resolve.resolve_company("AcmePayments", config={"EXA_API_KEY": "exa-key"})

    assert result["company_site"] == "https://acmepayments.com/"


def test_exa_official_site_rejects_directory_and_lookalike_hosts(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Crunchbase", "url": "https://www.crunchbase.com/organization/stripe"},
        {"title": "Stripe-like", "url": "https://stripes.com/"},
        {"title": "Wikipedia", "url": "https://en.wikipedia.org/wiki/Stripe,_Inc."},
    ], {})))

    result = company_resolve.resolve_company("StripeCo", config={"EXA_API_KEY": "exa-key"})

    assert result == {}
    assert not isinstance(result, company_resolve.FailedLookup)


def test_exa_official_site_rejects_shared_prefix_on_another_company(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Stripe", "url": "https://stripe.com/"},
    ], {})))

    result = company_resolve.resolve_company("StripeCo", config={"EXA_API_KEY": "exa-key"})

    assert result == {}


def test_exa_official_site_rejects_subdomain_of_unrelated_registrable_domain(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "StripeCo", "url": "https://stripeco.example.org/"},
    ], {})))

    result = company_resolve.resolve_company("StripeCo", config={"EXA_API_KEY": "exa-key"})

    assert result == {}


def test_exa_official_site_accepts_anthropic_dot_com(monkeypatch):
    monkeypatch.setattr(company_resolve, "_resolve", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Anthropic", "url": "https://www.anthropic.com/"},
    ], {})))

    result = company_resolve.resolve_company("Anthropic", config={"EXA_API_KEY": "exa-key"})

    assert result == {
        "company": "Anthropic",
        "company_site": "https://anthropic.com/",
        "company_source": "exa",
    }


@pytest.mark.parametrize("label", ["thetradedesk", "tradedesk"])
def test_exa_official_site_accepts_a_domain_with_or_without_a_leading_the(label):
    assert company_resolve._pick_exa_official_site(
        "The Trade Desk", [{"url": f"https://www.{label}.com/"}],
    ) == f"https://{label}.com/"


def test_exa_official_site_keeps_the_leading_the_domain_when_wikidata_misses(monkeypatch):
    monkeypatch.setattr(company_resolve, "_resolve", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "The Trade Desk", "url": "https://www.thetradedesk.com/"},
    ], {})))

    result = company_resolve.resolve_company("The Trade Desk", config={"EXA_API_KEY": "exa-key"})

    assert result["company_site"] == "https://thetradedesk.com/"


def test_exa_leading_the_exact_label_beats_a_trimmed_generic_word():
    assert company_resolve._pick_exa_official_site("The Acme Labs", [
        {"url": "https://acme.com/"},
        {"url": "https://theacmelabs.com/"},
    ]) == "https://theacmelabs.com/"


def test_exa_official_site_does_not_add_the_to_a_name_without_it():
    assert company_resolve._pick_exa_official_site(
        "Trade Desk", [{"url": "https://thetradedesk.com/"}],
    ) == ""


def test_exa_is_not_called_when_wikidata_already_named_the_company(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    exa = mock.Mock(side_effect=AssertionError("Exa must not run after a Wikidata hit"))
    monkeypatch.setattr(company_resolve.grounding, "exa_search", exa)

    result = company_resolve.resolve_company("Stripe", config={"EXA_API_KEY": "exa-key"})

    assert result["company"] == "Stripe"
    assert result["company_site"] == "https://stripe.com/"
    assert "company_source" not in result
    exa.assert_not_called()


def test_exa_is_not_called_after_a_failed_wikidata_lookup(monkeypatch):
    monkeypatch.setattr(company_resolve.log, "source_log", mock.Mock())
    monkeypatch.setattr(
        company_resolve.http, "get",
        FakeWikidata(error=http.HTTPError("Request timed out")),
    )
    exa = mock.Mock(side_effect=AssertionError("Failed Wikidata lookups keep the Yahoo path"))
    monkeypatch.setattr(company_resolve.grounding, "exa_search", exa)

    result = company_resolve.resolve_company("Nvidia", config={"EXA_API_KEY": "exa-key"})

    assert isinstance(result, company_resolve.FailedLookup)
    exa.assert_not_called()


def test_exa_is_not_called_without_a_key(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    exa = mock.Mock(side_effect=AssertionError("No Exa call without EXA_API_KEY"))
    monkeypatch.setattr(company_resolve.grounding, "exa_search", exa)

    result = company_resolve.resolve_company("AcmePayments")

    assert result == {}
    exa.assert_not_called()


def test_exa_failure_leaves_wikidata_nothing_certain(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    logged = mock.Mock()
    monkeypatch.setattr(company_resolve.log, "source_log", logged)
    monkeypatch.setattr(
        company_resolve.grounding, "exa_search",
        mock.Mock(side_effect=http.HTTPError("HTTP 400: INVALID_REQUEST_BODY", status_code=400)),
    )

    result = company_resolve.resolve_company("AcmePayments", config={"EXA_API_KEY": "exa-key"})

    assert result == {}
    assert not isinstance(result, company_resolve.FailedLookup)
    assert logged.call_count >= 1
    assert logged.call_args.kwargs == {"tty_only": False}
    assert "AcmePayments" in logged.call_args.args[1]


def test_wikidata_exposes_why_nothing_is_certain(monkeypatch):
    cases = (
        ("AcmePayments", company_resolve.WIKIDATA_NONE),
        ("Kanye West", company_resolve.WIKIDATA_HUMAN),
        ("Rust", company_resolve.WIKIDATA_SOFTWARE),
    )
    for topic, kind in cases:
        result, fake = _resolve(monkeypatch, topic)
        assert result == {}
        assert isinstance(result, company_resolve.UncertainLookup)
        assert result.kind == kind
        assert fake.calls
        assert not isinstance(result, company_resolve.FailedLookup)


def test_exa_keeps_a_human_site_and_uses_keyword_peers(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Kanye West", "url": "https://www.kanyewest.com/"},
    ], {})))

    result = company_resolve.resolve_company("Kanye West", config={"EXA_API_KEY": "exa-key"})

    assert result == {
        "company": "Kanye West",
        "company_site": "https://kanyewest.com/",
        "company_source": "exa",
        "company_peer_discovery": "keyword",
    }
    assert "company_via_person" not in result


def test_exa_python_style_language_uses_keyword_peers(monkeypatch):
    python = copy.deepcopy(FIXTURE["entities"]["Q575650"])
    python["id"] = "Q28865"
    python["labels"] = {
        "en": {"language": "en", "value": "Python"},
        "mul": {"language": "mul", "value": "Python"},
    }
    fake = FakeWikidata(
        entities={"Q28865": python},
        search={"Python": {
            "search": [{"id": "Q28865", "label": "Python"}],
            "success": 1,
        }},
    )
    monkeypatch.setattr(company_resolve.http, "get", fake)
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Python", "url": "https://www.python.org/"},
    ], {})))

    result = company_resolve.resolve_company("Python", config={"EXA_API_KEY": "exa-key"})

    assert result == {
        "company": "Python",
        "company_site": "https://python.org/",
        "company_source": "exa",
        "company_peer_discovery": "keyword",
    }
    assert "company_via_person" not in result


def _p31_claim(class_id: str) -> dict:
    return {
        "rank": "normal",
        "type": "statement",
        "mainsnak": {
            "snaktype": "value",
            "property": "P31",
            "datavalue": {
                "value": {
                    "entity-type": "item",
                    "numeric-id": int(class_id[1:]),
                    "id": class_id,
                },
                "type": "wikibase-entityid",
            },
        },
    }


def test_exa_granola_style_food_homonym_keeps_company_peers(monkeypatch):
    granola = {
        "type": "item",
        "id": "Q999001",
        "labels": {"en": {"language": "en", "value": "Granola"}},
        "claims": {"P31": [_p31_claim("Q2095")]},
    }
    food = {"type": "item", "id": "Q2095", "claims": {}}
    fake = FakeWikidata(
        entities={"Q999001": granola, "Q2095": food},
        search={"Granola": {
            "search": [{"id": "Q999001", "label": "Granola"}],
            "success": 1,
        }},
    )
    monkeypatch.setattr(company_resolve.http, "get", fake)
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Granola", "url": "https://www.granola.so/"},
    ], {})))

    result = company_resolve.resolve_company("Granola", config={"EXA_API_KEY": "exa-key"})

    assert result == {
        "company": "Granola",
        "company_site": "https://granola.so/",
        "company_source": "exa",
    }
    assert "company_via_person" not in result
    assert "company_peer_discovery" not in result


def _p279_claim(class_id: str) -> dict:
    claim = _p31_claim(class_id)
    claim["mainsnak"]["property"] = "P279"
    return claim


def _homonym_fake(
    topic: str, entity_id: str, class_id: str, *, parent_id: str | None = None,
) -> FakeWikidata:
    entity = {
        "type": "item",
        "id": entity_id,
        "labels": {"en": {"language": "en", "value": topic}},
        "claims": {"P31": [_p31_claim(class_id)]},
    }
    klass: dict = {"type": "item", "id": class_id, "claims": {}}
    entities = {entity_id: entity, class_id: klass}
    if parent_id:
        klass["claims"]["P279"] = [_p279_claim(parent_id)]
        entities[parent_id] = {"type": "item", "id": parent_id, "claims": {}}
    return FakeWikidata(
        entities=entities,
        search={topic: {
            "search": [{"id": entity_id, "label": topic}],
            "success": 1,
        }},
    )


def test_exa_linux_style_os_uses_keyword_peers(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", _homonym_fake("Linux", "Q388", "Q9135"))
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Linux", "url": "https://www.linux.org/"},
    ], {})))

    result = company_resolve.resolve_company("Linux", config={"EXA_API_KEY": "exa-key"})

    assert result == {
        "company": "Linux",
        "company_site": "https://linux.org/",
        "company_source": "exa",
        "company_peer_discovery": "keyword",
    }


def test_exa_raycast_style_software_product_keeps_company_peers(monkeypatch):
    monkeypatch.setattr(
        company_resolve.http, "get",
        _homonym_fake("Raycast", "Q124372806", "Q7397"),
    )
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Raycast", "url": "https://www.raycast.com/"},
    ], {})))

    result = company_resolve.resolve_company("Raycast", config={"EXA_API_KEY": "exa-key"})

    assert result == {
        "company": "Raycast",
        "company_site": "https://raycast.com/",
        "company_source": "exa",
    }
    assert "company_peer_discovery" not in result
    assert "company_via_person" not in result


def test_exa_application_homonym_keeps_company_peers(monkeypatch):
    monkeypatch.setattr(
        company_resolve.http, "get",
        _homonym_fake("Exa", "Q57838499", "Q166142", parent_id="Q7397"),
    )
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Exa", "url": "https://exa.ai/"},
    ], {})))

    result = company_resolve.resolve_company("Exa", config={"EXA_API_KEY": "exa-key"})

    assert result == {
        "company": "Exa",
        "company_site": "https://exa.ai/",
        "company_source": "exa",
    }
    assert "company_peer_discovery" not in result
    assert "company_via_person" not in result


def test_exa_modal_labs_matches_modal_com(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Modal", "url": "https://modal.com/"},
    ], {})))

    result = company_resolve.resolve_company("Modal Labs", config={"EXA_API_KEY": "exa-key"})

    assert result == {
        "company": "Modal Labs",
        "company_site": "https://modal.com/",
        "company_source": "exa",
    }


def test_exa_prefers_exact_label_over_trimmed_generic(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Acme", "url": "https://acme.com/"},
        {"title": "Acme Labs", "url": "https://acmelabs.com/"},
    ], {})))

    result = company_resolve.resolve_company("Acme Labs", config={"EXA_API_KEY": "exa-key"})

    assert result == {
        "company": "Acme Labs",
        "company_site": "https://acmelabs.com/",
        "company_source": "exa",
    }


def test_exa_browserbase_is_an_unresolved_company(monkeypatch):
    monkeypatch.setattr(company_resolve.http, "get", FakeWikidata())
    monkeypatch.setattr(company_resolve.grounding, "exa_search", mock.Mock(return_value=([
        {"title": "Browserbase", "url": "https://www.browserbase.com/"},
    ], {})))

    result = company_resolve.resolve_company("Browserbase", config={"EXA_API_KEY": "exa-key"})

    assert result == {
        "company": "Browserbase",
        "company_site": "https://browserbase.com/",
        "company_source": "exa",
    }
    assert "company_via_person" not in result
    assert "company_peer_discovery" not in result
