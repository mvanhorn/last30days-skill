"""Resolve a research topic to the company it names, through Wikidata.

One conservative lookup, keyless. A wrong company or a wrong ticker is far
worse than none, so every step that is not certain returns nothing. When
Wikidata names nothing and ``EXA_API_KEY`` is in the caller's config, an
undated Exa official-site search is the only extra step: it can fill
``company`` and ``company_site``, never a ticker.

- The company is certain when Wikidata's top search hit for the topic carries
  the topic as its label or an alias and is a business, or is a person who is
  the current chief executive of exactly one organization, itself a business.
  There is no hop from a product to its maker or from a subsidiary to its
  parent.
- The one hop is downward, from a company that is already certain to the names
  its own Wikidata record lists, and it is made only for a caller that asks
  for them (``names=True``). A holding company files little under its own
  name, so a caller searching filings needs these, and it treats each one as a
  name that certainly belongs to the company. So only names that could be a
  legal filing name and that say something new are returned, compared by the
  key filings are matched by (case, punctuation and trailing legal designators
  removed):

  - Own names, at most ``MAX_OWN_NAMES``: the English official names, current
    ones first, then the English and all-language label and aliases. One is
    kept when its key has at least two words, it ends in a legal designator
    (a nickname such as "Big Blue" does not), it is not a domain, it carries
    no parenthetical, and its key is not the company's own or one already
    kept. "Microsoft Corp." adds nothing to "Microsoft"; "MS" and
    "microsoft.com" could be anyone.
  - Subsidiary names, at most ``MAX_SUBSIDIARY_NAMES``: the labels of the
    current subsidiaries, then of what the company owns, in the record's
    order. One is kept when its key has at least three characters, is not
    already kept, and does not extend the company's own name ("Microsoft
    Algeria" is already reachable from "Microsoft").

  The names are not checked to be companies, and a long list of subsidiaries
  is not returned whole.
- The ticker is certain when the company has exactly one primary listing:
  the one listing marked preferred, or the only listing when none is marked.
  A listing with an end time is ignored. Two share classes or two exchanges
  with none marked give no ticker. They give ``ticker_candidates`` instead:
  the symbols of the current listings, for a caller that can confirm one of
  them against a second source. A candidate is never a ticker on its own.

Any error, timeout or unexpected response returns nothing and logs once. That
nothing is a ``FailedLookup``, so a caller can tell "Wikidata did not answer"
from "Wikidata answered and nothing is certain". The one exception is the
one request for the subsidiaries' labels, made only when the names are asked
for: the company is certain before it is made, so its failure logs once and
costs only the subsidiary names.
"""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import urlsplit

from . import env, grounding, http, log, public_host
from .company_names import name_key

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
TIMEOUT_SECONDS = 5

_INSTANCE_OF = "P31"
_SUBCLASS_OF = "P279"
_STOCK_EXCHANGE = "P414"
_TICKER_SYMBOL = "P249"
_CHIEF_EXECUTIVE = "P169"
_OFFICIAL_WEBSITE = "P856"
_END_TIME = "P582"
_OFFICIAL_NAME = "P1448"
_SUBSIDIARY = "P355"
_OWNER_OF = "P1830"

MAX_OWN_NAMES = 3
MAX_SUBSIDIARY_NAMES = 12
MAX_COMPANY_NAMES = MAX_OWN_NAMES + MAX_SUBSIDIARY_NAMES
# Labels are asked for more subsidiaries than are kept, so one that is
# filtered out does not cost a later one its place. One request takes 50 ids.
_MAX_LABEL_IDS = 50
_DOMAIN = re.compile(r"(?:[\w-]+\.)+[a-z]{2,}", re.IGNORECASE)

_HUMAN = "Q5"
# business, enterprise, company, public company, corporation. "organization"
# is left out on purpose: bands, parties and constituencies sit under it.
_BUSINESS_CLASSES = frozenset({"Q4830453", "Q6881511", "Q783794", "Q891723", "Q167037"})
# Direct P31 only: a product company named after its app is often
# "software" / "application" and must still get company peers.
_LANGUAGE_OR_OS_CLASSES = frozenset({
    "Q9143",  # programming language
    "Q9135",  # operating system
})
# A person recorded as chief executive of more organizations than this is not
# checked further; the answer would be "more than one" or a very large fetch.
_MAX_LED_ORGANIZATIONS = 5

_GENERIC_TOPIC_WORDS = frozenset({
    "how", "what", "why", "best", "top", "tutorial", "guide", "prompts",
    "news", "latest", "ideas", "examples",
})
_KNOWN_SINGLE_WORD_COMPANIES = frozenset({
    "apple", "uber", "google", "microsoft", "amazon", "meta", "netflix",
    "openai", "anthropic", "qualtrics", "stripe", "brex",
})
_COMMON_TECH_TERMS = frozenset({
    "python", "ruby", "javascript", "typescript", "java", "go", "golang",
    "rust", "php", "swift", "kotlin", "scala", "clojure", "elixir",
    "react", "vue", "angular", "svelte", "node", "django", "rails",
    "postgres", "mysql", "redis", "kubernetes", "docker",
})

# Directories, news, and social profiles that Exa often ranks near a named
# company's own site. A hit on one of these is not an official homepage.
_EXA_DIRECTORY_HOSTS = frozenset({
    "wikipedia.org", "crunchbase.com", "linkedin.com", "bloomberg.com",
    "pitchbook.com", "facebook.com", "twitter.com", "x.com", "youtube.com",
    "instagram.com", "tiktok.com", "reddit.com", "glassdoor.com", "indeed.com",
    "owler.com", "zoominfo.com", "cbinsights.com", "similarweb.com",
    "google.com", "bing.com", "yahoo.com", "tracxn.com", "craft.co",
})
_EXA_HOMEPAGE_PATHS = frozenset({"", "/en", "/en-us", "/home"})
EXA_COMPANY_SOURCE = "exa"
# Trailing generic words dropped once when the compact topic is not the
# registrable label ("Modal Labs" → modal.com). Not prefixes, and not "co"
# (that would let StripeCo claim stripe.com).
_TRAILING_LABEL_WORDS = frozenset({
    "labs", "lab", "ai", "hq", "inc", "technologies", "systems",
    "studio", "studios",
})
COMPANY_PEER_KEYWORD = "keyword"
WIKIDATA_NONE = "none"
WIKIDATA_HUMAN = "human"
WIKIDATA_SOFTWARE = "software"


class FailedLookup(dict):
    """The empty result of a lookup that failed, as opposed to one Wikidata
    answered. It is an empty dict to every caller that does not ask."""


class UncertainLookup(dict):
    """Wikidata answered and nothing is certain.

    Empty to every caller that does not ask. ``kind`` is ``none`` (no matching
    entity, or a non-business that is not a language or OS), ``human``, or
    ``software`` (a programming language or operating system, direct P31).
    """

    def __init__(self, kind: str = WIKIDATA_NONE):
        super().__init__()
        self.kind = kind


def company_topic_likely(topic: str) -> bool:
    """Whether a topic is shaped like a company or a person's name.

    A cheap shape check, with no network: questions, long topics and generic
    research phrasing are not company topics.
    """
    text = topic.strip()
    if not text:
        return False
    lower = text.lower()
    if "?" in text or len(text.split()) > 4:
        return False
    if any(word in _GENERIC_TOPIC_WORDS for word in lower.split()):
        return False
    if " vs " in lower or " versus " in lower:
        parts = re.split(r"\s+(?:vs|versus)\s+", text, maxsplit=1, flags=re.IGNORECASE)
        if len(parts) != 2:
            return False
        return _comparison_side_company_like(parts[0]) or _comparison_side_company_like(parts[1])
    return bool(text[:1].isupper() or lower in _KNOWN_SINGLE_WORD_COMPANIES)


def _comparison_side_company_like(side: str) -> bool:
    token = re.sub(r"[^\w.+#-]", "", side.strip().split()[0] if side.strip() else "")
    if not token:
        return False
    lower = token.lower()
    if lower in _COMMON_TECH_TERMS:
        return False
    return bool(token[:1].isupper() or lower in _KNOWN_SINGLE_WORD_COMPANIES)


def resolve_company(
    topic: str, *, listing: bool = True, names: bool = False,
    config: dict | None = None,
) -> dict[str, Any]:
    """Return what is certain about the company a topic names.

    Keys, each present only when resolved: ``company``, ``company_site``,
    ``ticker``, ``exchange``, ``ticker_candidates`` (the current listings'
    symbols, only when the company is certain and its ticker is not),
    ``company_names`` (only with ``names``; other names that certainly belong
    to the company: its official names and aliases that could be a legal
    filing name, then its subsidiaries, at most ``MAX_COMPANY_NAMES`` distinct
    strings and never ``company`` itself), and
    ``company_via_person`` (True) when the topic is the person who leads
    the company. ``company_peer_discovery`` is ``keyword`` when Wikidata's
    top hit is a human with no unique company, or directly a programming
    language or operating system, so competitor discovery keeps keyword
    SERPs. A food, occupation, application, or other homonym is treated
    like no entity: Exa may still fill the site and company peers stay on.
    An empty dict means nothing is certain; it
    is a ``FailedLookup`` when the lookup itself failed, and an
    ``UncertainLookup`` when Wikidata answered with nothing certain and Exa
    did not fill a site. No request is made for a topic that is not
    company-shaped. With ``listing`` off the company's stock listing is not
    read, so there is no ``ticker``, ``exchange`` or ``ticker_candidates``.
    Without ``names`` the company's other names are not read: there is no
    ``company_names`` and no request for the subsidiaries' labels. Only a
    caller that searches filings under those names needs them.

    ``config`` is optional. When Wikidata answers with nothing certain and
    ``EXA_API_KEY`` is set, an undated official-site search can fill
    ``company`` and ``company_site`` (``company_source`` is ``exa``). A
    failed Wikidata lookup is not retried on Exa, so the Yahoo ticker
    backup still runs.
    """
    if not company_topic_likely(topic):
        return {}
    try:
        found = _resolve(" ".join(topic.split()), listing, names)
    except Exception as exc:
        log.source_log(
            "Company",
            f"Wikidata lookup failed for {topic!r}: {type(exc).__name__}: {exc}",
            tty_only=False,
        )
        return FailedLookup()
    if found:
        return found
    kind = found.kind if isinstance(found, UncertainLookup) else WIKIDATA_NONE
    filled = _exa_site_fallback(topic, config, wikidata_kind=kind)
    return filled or found


def _is_directory_host(host: str) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in _EXA_DIRECTORY_HOSTS)


def _compact_name(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def _registrable_label(host: str) -> str:
    """The registered-domain name (eTLD+1), same split as resolve.py.

    ``stripe.com`` → ``stripe``; ``foo.co.uk`` → ``foo``;
    ``stripeco.example.org`` → ``example``. Two-label ccSLDs in the last
    two labels are ``co`` / ``com`` under a 2-letter ccTLD only; that is
    the repo's existing conservative heuristic, not a public-suffix list.
    """
    labels = [part for part in host.split(".") if part]
    if len(labels) < 2:
        return ""
    name = (
        labels[-3]
        if labels[-2] in {"co", "com"} and len(labels[-1]) == 2 and len(labels) >= 3
        else labels[-2]
    )
    return _compact_name(name)


def _compact_topic_keys(topic: str, *, trim_generic: bool = True) -> tuple[str, ...]:
    """Registrable-label keys for this topic: exact names, then one trim.

    A conventional leading "The" may be present or absent in the domain.
    After those exact forms fail, one trailing generic word (labs, ai, hq,
    ...) may be dropped from the topic. The domain is never trimmed, and a
    shared prefix is never a match.
    """
    keys: list[str] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        normalized = name_key(text)
        key = _compact_name(normalized) or _compact_name(text)
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
        words = re.sub(r"[^\w\s]|_", " ", html.unescape(str(text)).casefold()).split()
        article_key = "the" + key
        if len(words) > 1 and words[0] == "the" and article_key not in seen:
            seen.add(article_key)
            keys.append(article_key)

    add(topic)
    words = topic.split()
    if trim_generic and len(words) >= 2:
        last = re.sub(r"[^a-z0-9]+", "", words[-1].casefold())
        if last in _TRAILING_LABEL_WORDS:
            add(" ".join(words[:-1]))
    return tuple(keys)


def _exa_hit_site(url: str) -> tuple[str, str, str] | None:
    """Registrable label, homepage (or ''), and host root, or None if unusable."""
    host = _site_host(url)
    if not host or _is_directory_host(host):
        return None
    label = _registrable_label(host)
    if not label:
        return None
    return label, _exa_homepage(url), f"https://{host}/"


def _exa_site_matches_topic(topic: str, url: str) -> bool:
    """True when the URL's registrable label is this company, not a look-alike.

    The compact topic (legal designators stripped via ``name_key``) must
    equal the registrable label. If that misses, one trailing generic word
    may be dropped from the topic (``Modal Labs`` → ``modal.com``). Shared
    prefixes (``StripeCo`` / ``stripe.com``) and a matching first label on
    someone else's domain (``stripeco.example.org``) do not count.
    """
    hit = _exa_hit_site(url)
    return bool(hit) and hit[0] in _compact_topic_keys(topic)


def _exa_homepage(url: str) -> str:
    """The site root when the path is a homepage, else ''."""
    host = _site_host(url)
    if not host:
        return ""
    parsed = urlsplit(str(url).strip())
    path = (parsed.path or "").rstrip("/").lower()
    if path not in _EXA_HOMEPAGE_PATHS:
        return ""
    return f"https://{host}/"


def _pick_exa_official_site(topic: str, items: list[dict]) -> str:
    """The Exa hit that looks like this company's own homepage.

    An exact registrable-label match against the full compact topic
    (``Acme Labs`` → ``acmelabs.com``) wins over a match that needed a
    trailing generic word trimmed (``acme.com``), regardless of result
    order. Homepages beat a host-root fallback within each of those
    tiers.
    """
    exact = _compact_topic_keys(topic, trim_generic=False)
    if not exact:
        return ""
    trimmed = tuple(key for key in _compact_topic_keys(topic) if key not in exact)

    def first_site(wanted: tuple[str, ...]) -> str:
        fallback = ""
        for item in items:
            hit = _exa_hit_site(str(item.get("url") or ""))
            if not hit or hit[0] not in wanted:
                continue
            homepage, host_root = hit[1], hit[2]
            if homepage:
                return homepage
            if not fallback:
                fallback = host_root
        return fallback

    return first_site(exact) or first_site(trimmed)


def _exa_site_fallback(
    topic: str, config: dict | None, *, wikidata_kind: str = WIKIDATA_NONE,
) -> dict[str, Any]:
    """Official-site search when Wikidata named nothing certain.

    Searches Exa's company index only (undated). A person, language, or OS
    site is kept; ``wikidata_kind`` decides whether peer discovery may use
    that company index (``none``) or must stay on keyword SERPs (``human``,
    ``software``).
    """
    if env.web_backend(config or {}) not in ("auto", "exa"):
        return {}
    api_key = grounding.exa_api_key(config)
    if not api_key:
        return {}
    try:
        items, _artifact = grounding.exa_company_search(
            f"official website of {topic}; exclude similarly named firms",
            api_key,
            count=5,
            objective=(
                f"Find the official homepage of {topic}. Rank that company's own "
                "site first. Exclude similarly named firms, directories, news "
                "articles, and social profiles."
            ),
        )
    except Exception as exc:
        log.source_log(
            "Company",
            f"Exa official-site lookup failed for {topic!r}: "
            f"{type(exc).__name__}: {exc}",
            tty_only=False,
        )
        return {}
    site = _pick_exa_official_site(topic, items)
    if not site:
        return {}
    log.source_log(
        "Company",
        f"Exa official site for {topic!r}: {site}",
        tty_only=False,
    )
    found: dict[str, Any] = {
        "company": topic, "company_site": site, "company_source": EXA_COMPANY_SOURCE,
    }
    if wikidata_kind in {WIKIDATA_HUMAN, WIKIDATA_SOFTWARE}:
        found["company_peer_discovery"] = COMPANY_PEER_KEYWORD
    return found


def _resolve(topic: str, listing: bool = True, names: bool = False) -> dict[str, Any]:
    hits = _api({
        "action": "wbsearchentities", "search": topic, "language": "en",
        "uselang": "en", "type": "item", "limit": 1,
    })["search"]
    if not hits:
        return UncertainLookup(WIKIDATA_NONE)
    top_id = hits[0]["id"]
    entity = _entities([top_id], "labels|aliases|claims")[top_id]
    if topic.casefold() not in _names(entity):
        return UncertainLookup(WIKIDATA_NONE)
    if _HUMAN in _item_ids(_statements(entity, _INSTANCE_OF)):
        company = _company_led_by(top_id)
        if company is None:
            return UncertainLookup(WIKIDATA_HUMAN)
        return {**_company_fields(company, listing, names), "company_via_person": True}
    if _is_language_or_os(entity):
        return UncertainLookup(WIKIDATA_SOFTWARE)
    if _is_business(entity):
        return _company_fields(entity, listing, names)
    return UncertainLookup(WIKIDATA_NONE)


# Wikimedia's User-Agent policy asks for a contact URL. Without one, Wikidata
# answers bursts with 429: two company runs at once lost their resolution.
WIKIMEDIA_USER_AGENT = "last30days-skill (https://github.com/mvanhorn/last30days-skill)"


def _api(params: dict[str, Any]) -> dict[str, Any]:
    data = http.get(
        WIKIDATA_API,
        headers={"User-Agent": WIKIMEDIA_USER_AGENT},
        params={**params, "format": "json"},
        timeout=TIMEOUT_SECONDS,
        retries=1,
    )
    if not isinstance(data, dict) or "error" in data:
        raise ValueError(f"unexpected Wikidata response for {params.get('action')}")
    return data


def _entities(ids: list[str], props: str) -> dict[str, dict[str, Any]]:
    found = _api({
        "action": "wbgetentities", "ids": "|".join(ids), "props": props,
        "languages": "en|mul",
    })["entities"]
    for entity_id in ids:
        if "missing" in found[entity_id]:
            raise ValueError(f"Wikidata has no entity {entity_id}")
    return found


def _names(entity: dict[str, Any]) -> set[str]:
    """English and all-language labels and aliases, case-folded."""
    names = {label["value"] for label in entity.get("labels", {}).values()}
    for aliases in entity.get("aliases", {}).values():
        names.update(alias["value"] for alias in aliases)
    return {" ".join(name.split()).casefold() for name in names}


def _statements(entity: dict[str, Any], prop: str) -> list[dict[str, Any]]:
    """Statements that hold a value and are not deprecated."""
    return [
        statement
        for statement in entity.get("claims", {}).get(prop, [])
        if statement["rank"] != "deprecated" and statement["mainsnak"]["snaktype"] == "value"
    ]


def _preferred_or_all(statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    preferred = [statement for statement in statements if statement["rank"] == "preferred"]
    return preferred or statements


def _value(statement: dict[str, Any]) -> Any:
    return statement["mainsnak"]["datavalue"]["value"]


def _item_ids(statements: list[dict[str, Any]]) -> set[str]:
    return {_value(statement)["id"] for statement in statements}


def _ended(statement: dict[str, Any]) -> bool:
    return _END_TIME in statement.get("qualifiers", {})


def _is_instance_of(entity: dict[str, Any], class_ids: frozenset[str]) -> bool:
    """True when the entity is an instance of one of ``class_ids``, or of a
    class that is itself a direct subclass of one (same P279 hop as business)."""
    classes = _item_ids(_statements(entity, _INSTANCE_OF))
    if classes & class_ids:
        return True
    if not classes:
        return False
    parents = _entities(sorted(classes), "claims")
    return any(
        _item_ids(_statements(parent, _SUBCLASS_OF)) & class_ids
        for parent in parents.values()
    )


def _is_business(entity: dict[str, Any]) -> bool:
    """True when the entity is an instance of a business class, or of a class
    that is itself a direct subclass of one (an automobile manufacturer)."""
    return _is_instance_of(entity, _BUSINESS_CLASSES)


def _is_language_or_os(entity: dict[str, Any]) -> bool:
    """True when P31 is a programming language or OS. No P279 hop."""
    return bool(_item_ids(_statements(entity, _INSTANCE_OF)) & _LANGUAGE_OR_OS_CLASSES)


def _company_led_by(person_id: str) -> dict[str, Any] | None:
    """The one business whose current chief executive is this person."""
    found = _api({
        "action": "query", "list": "search", "srprop": "",
        "srsearch": f"haswbstatement:{_CHIEF_EXECUTIVE}={person_id}",
        "srlimit": _MAX_LED_ORGANIZATIONS + 1,
    })["query"]
    ids = [hit["title"] for hit in found["search"]]
    if not ids or len(ids) > _MAX_LED_ORGANIZATIONS or found["searchinfo"]["totalhits"] > len(ids):
        return None
    organizations = _entities(ids, "labels|aliases|claims")
    led = [
        organization
        for organization in organizations.values()
        if any(
            _value(statement)["id"] == person_id and not _ended(statement)
            for statement in _preferred_or_all(_statements(organization, _CHIEF_EXECUTIVE))
        )
    ]
    if len(led) != 1 or not _is_business(led[0]):
        return None
    return led[0]


_RESERVED_HOST_SUFFIXES = frozenset({"localhost", "local", "internal", "localdomain", "arpa"})
_VALID_HOST_RE = re.compile(
    r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+"
)
_VALID_TLD_RE = re.compile(r"[a-z]{2,63}|xn--[a-z0-9-]{2,59}")


def _site_host(url: str) -> str:
    raw = str(url).strip() if url is not None else ""
    if not raw or "\\" in raw or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return ""
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        return ""
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    if not parsed.netloc.isascii() or "%" in parsed.netloc:
        return ""
    if port is not None and not (
        (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
    ):
        return ""
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or not _VALID_HOST_RE.fullmatch(host):
        return ""
    if public_host._parse_ip_literal(host) is not None:
        return ""
    labels = host.split(".")
    if host == "localhost" or labels[-1] in _RESERVED_HOST_SUFFIXES:
        return ""
    if not _VALID_TLD_RE.fullmatch(labels[-1]):
        return ""
    bare = host.removeprefix("www.")
    if "." not in bare:
        return ""
    return bare


def _official_site(sites: list[dict[str, Any]]) -> str:
    """The one official site, or "" when the statements do not settle one.

    A single statement is the site. Several with no preferred one settle a
    site only when most of them are on one host, as with a company that lists
    a regional page per country (apple.com/de/, apple.com/jp/, ...): the site
    is that host's root.
    """
    if len(sites) == 1:
        raw = _value(sites[0])
        if not isinstance(raw, str):
            return ""
        candidate = raw.strip()
        if not _site_host(candidate) or not public_host.is_public_address_syntax(candidate):
            return ""
        return candidate
    hosts = [_site_host(_value(site)) for site in sites]
    if not hosts:
        return ""
    top = max(set(hosts), key=hosts.count)
    if not top or hosts.count(top) * 2 <= len(hosts):
        return ""
    return f"https://{top}/"


def _company_fields(
    entity: dict[str, Any], listing: bool = True, names: bool = False,
) -> dict[str, Any]:
    labels = entity["labels"]
    fields: dict[str, Any] = {"company": (labels.get("en") or labels["mul"])["value"]}
    site = _official_site(_preferred_or_all(_statements(entity, _OFFICIAL_WEBSITE)))
    if site:
        fields["company_site"] = site
    if listing:
        fields.update(_primary_listing(entity))
    if names:
        other_names = _company_names(entity, fields["company"])
        if other_names:
            fields["company_names"] = other_names
    return fields


def _own_names(entity: dict[str, Any]) -> list[str]:
    """Official names in English, current ones first, then the English and
    all-language label and aliases."""
    official = [
        statement
        for statement in _statements(entity, _OFFICIAL_NAME)
        if _value(statement)["language"].split("-")[0] in ("en", "mul")
    ]
    official.sort(key=_ended)
    names = [_value(statement)["text"] for statement in official]
    labels, aliases = entity.get("labels", {}), entity.get("aliases", {})
    names.extend(labels[language]["value"] for language in ("en", "mul") if language in labels)
    names.extend(
        alias["value"] for language in ("en", "mul") for alias in aliases.get(language, [])
    )
    return names


def _subsidiary_ids(entity: dict[str, Any]) -> list[str]:
    """Current subsidiaries, then what the company owns, in the record's order."""
    ids = [
        _value(statement)["id"]
        for prop in (_SUBSIDIARY, _OWNER_OF)
        for statement in _statements(entity, prop)
        if not _ended(statement)
    ]
    return list(dict.fromkeys(ids))


def _subsidiary_names(entity: dict[str, Any]) -> list[str]:
    """Labels of the subsidiaries the company lists, from one request. A
    failure here is logged and gives none: the company is already certain."""
    ids = _subsidiary_ids(entity)[:_MAX_LABEL_IDS]
    if not ids:
        return []
    try:
        found = _entities(ids, "labels")
        labels = [found[entity_id].get("labels", {}) for entity_id in ids]
        return [
            (label.get("en") or label["mul"])["value"]
            for label in labels
            if "en" in label or "mul" in label
        ]
    except Exception as exc:
        log.source_log(
            "Company",
            f"Wikidata subsidiary names failed for {entity.get('id')}: "
            f"{type(exc).__name__}: {exc}",
            tty_only=False,
        )
        return []


def _carries_designator(name: str, key: str) -> bool:
    """True when the name ends in a legal designator ("... Corporation"), which
    a nickname ("Big Blue") never does: the key is the name without one."""
    words = re.sub(r"[^\w\s]", " ", name).casefold().split()
    if len(words) > 1 and words[0] == "the":
        del words[0]
    plain = " ".join(words)
    return plain != key


def _company_names(entity: dict[str, Any], company: str) -> list[str]:
    """Own names that could be a legal filing name, then subsidiary names,
    each new under the key filings are matched by."""
    company_key = name_key(company)
    seen = {company_key}
    own: list[str] = []
    for name in _own_names(entity):
        name = " ".join(name.split())
        key = name_key(name)
        if len(own) == MAX_OWN_NAMES:
            break
        if key in seen or " " not in key or "(" in name or _DOMAIN.fullmatch(name):
            continue
        if not _carries_designator(name, key):
            continue
        seen.add(key)
        own.append(name)
    subsidiaries: list[str] = []
    for name in _subsidiary_names(entity):
        name = " ".join(name.split())
        key = name_key(name)
        if len(subsidiaries) == MAX_SUBSIDIARY_NAMES:
            break
        if key in seen or len(key) < 3 or key.startswith(company_key + " "):
            continue
        seen.add(key)
        subsidiaries.append(name)
    return own + subsidiaries


def _listing_tickers(statement: dict[str, Any]) -> list[str]:
    return [
        snak["datavalue"]["value"]
        for snak in statement.get("qualifiers", {}).get(_TICKER_SYMBOL, [])
        if snak["snaktype"] == "value"
    ]


def _primary_listing(entity: dict[str, Any]) -> dict[str, Any]:
    current = [
        statement for statement in _statements(entity, _STOCK_EXCHANGE) if not _ended(statement)
    ]
    primary = _preferred_or_all(current)
    tickers = _listing_tickers(primary[0]) if len(primary) == 1 else []
    if len(tickers) != 1:
        candidates = list(dict.fromkeys(
            ticker for statement in current for ticker in _listing_tickers(statement)
        ))
        return {"ticker_candidates": candidates} if candidates else {}
    exchange_id = _value(primary[0])["id"]
    labels = _entities([exchange_id], "labels")[exchange_id]["labels"]
    listing = {"ticker": tickers[0]}
    label = labels.get("en") or labels.get("mul")
    if label:
        listing["exchange"] = label["value"]
    return listing
