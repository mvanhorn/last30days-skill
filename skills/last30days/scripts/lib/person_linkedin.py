"""Find and verify a person's LinkedIn profile for a person run.

Order of trust:

1. A ``--linkedin`` URL the user supplied is an anchor as given. Its profile
   is read for facts (Deepline when keyed, else treg, else ScrapeCreators).
   A current employer other than ``--employer``, or a profile name other than
   the topic, is recorded as a mismatch, since people change jobs and names.
2. A ``--linkedin-candidate`` URL the host found by search is never trusted
   as given and never counts as consent to a paid read. It is read through
   treg only under the general LinkedIn opt-in, and only when the run has an
   employer or work email domain to check it against; it is confirmed only
   when the profile name matches the topic and a role matches an anchor.
3. With an Exa key, an Exa people search on the name and employer (never any
   part of an email) proposes ``linkedin.com/in/`` URLs. Only results whose
   title carries the topic's name and whose text names the employer are read.
4. A name lookup. With a Deepline key: by name plus employer, or by the full
   email when there is no employer. Without one, treg searches people by name
   with a company filter first, then by name alone while nothing has verified
   and profile reads remain (the filter matches current positions only, so a
   past employer needs the second search). Only rows whose name matches the
   topic are read: rows whose text names an anchor first, then in provider
   order. After one profile passes, the reads left go to other exact-name
   rows. Two passing profiles, or an unread exact-name row naming the same
   employer, make the identity uncertain and nothing is stored.
5. A name-only run (``--person`` with no employer, email or supplied URL)
   reads the host's ``--linkedin-candidate`` URL when one was passed and its
   profile name matches; otherwise it searches treg by name alone. One
   exact-name row is read. Either way the profile is used like a confirmed
   one (posts, employers as anchors, links) and labeled a likely match
   ("likely match, not confirmed"). None or several exact-name rows leave
   the identity uncertain. With only a Deepline key the lookup is skipped,
   because Deepline cannot search a bare name.

Every discovered profile must match the topic's name before it is read (on
the search row or Exa title) and again after (on the profile). A looked-up
URL becomes an anchor only when the profile shows a current position at the
employer (by name or company website) or at the work email's domain, or a
past one that ended within the last 24 months, or when the Deepline lookup
found it from the email itself. A rejected candidate leaves nothing behind.
All paths share the two profile reads a run allows.

Every treg read needs consent: LinkedIn opted in, the treg disclosure
accepted, or for the user's own ``--linkedin`` URL only, the URL itself.
``EXCLUDE_SOURCES`` listing linkedin stops every LinkedIn read on every
backend (treg, Deepline, ScrapeCreators).

Every outcome lands on the ``PersonContext``: ``linkedin_status``,
``identity_status`` and ``identity_reason``, ``match_basis`` in plain words,
``linkedin_url``, ``anchors`` and ``profile``.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from datetime import date
from typing import Any, Iterable
from urllib.parse import urlsplit

from . import company_names, deepline, env, grounding, linkedin, log, treg
from . import person, person_privacy
from .person import PersonContext, normalize_linkedin_url

# Exa people results read for candidates.
EXA_RESULT_COUNT = 5
# The free pre-search gets at most this long, and runs only when enough of the
# shared deadline is left for the paid profile read after it.
EXA_SECONDS = 15.0
# A past position counts only when it ended within this many months of the
# run month, inclusive.
RECENT_POSITION_MONTHS = 24
# Current-role employers added as anchors from an anchored profile.
MAX_EMPLOYER_ANCHORS = 3

SUPPLIED_BASIS = "LinkedIn URL supplied by user"
SELF_REPORTED_BASIS = "profile employer is self-reported"
EMAIL_LOOKUP_BASIS = "LinkedIn profile found by email lookup"
CANDIDATE_BASIS = "LinkedIn URL found by search, verified"
HEDGED_BASIS = "only LinkedIn profile with this exact name; nothing to check it against"
HEDGED_REASON = "likely match, not confirmed"
CANDIDATE_NAME_BASIS = "LinkedIn profile found by web search for this name; nothing to check it against"
HOST_COMPANY_BASIS = (
    "LinkedIn profile found by web search; its current role at {company} "
    "matches the company from host research"
)
DEEPLINE_NAME_ONLY_REASON = (
    "a name-only LinkedIn lookup needs a treg key; Deepline cannot search a bare name"
)

# The profile source name for a treg read.
TREG_SOURCE = "treg"


def _log(msg: str) -> None:
    log.source_log("Person", msg, tty_only=False)


def linkedin_opted_in(config: dict, requested_sources: Iterable[str] | None = None) -> bool:
    """True when the user opted into LinkedIn (INCLUDE_SOURCES or --search)."""
    include = {
        token.strip()
        for token in str(config.get("INCLUDE_SOURCES") or "").lower().split(",")
        if token.strip()
    }
    return "linkedin" in include or "linkedin" in set(requested_sources or ())


def linkedin_excluded(config: dict) -> bool:
    """True when EXCLUDE_SOURCES lists linkedin: no person read on any backend."""
    return "linkedin" in env.exclude_sources(config)


def scrapecreators_allowed(
    ctx: PersonContext, config: dict, requested_sources: Iterable[str] | None = None,
) -> bool:
    """The ScrapeCreators fallback: no Deepline key, a ScrapeCreators key, and
    LinkedIn opted in or a URL supplied (which is consent to read that one).
    LinkedIn in EXCLUDE_SOURCES wins, even over a supplied URL."""
    if deepline.is_available(config) or not str(config.get("SCRAPECREATORS_API_KEY") or "").strip():
        return False
    if linkedin_excluded(config):
        return False
    return bool(ctx.linkedin_url) or linkedin_opted_in(config, requested_sources)


def treg_allowed(
    ctx: PersonContext,
    config: dict,
    requested_sources: Iterable[str] | None = None,
    *,
    supplied: bool | None = None,
) -> bool:
    """Whether a treg person read may run: a treg key, LinkedIn not in
    EXCLUDE_SOURCES, and LinkedIn opted in, a supplied URL, or the treg
    disclosure accepted (which is the consent for treg person reads).

    ``supplied`` defaults to whether the context holds a URL, which before
    any lookup can only be the one the user passed.
    """
    if not treg.is_available(config) or linkedin_excluded(config):
        return False
    if treg.is_accepted(config):
        return True
    has_url = bool(ctx.linkedin_url) if supplied is None else supplied
    return has_url or linkedin_opted_in(config, requested_sources)


def anchor_supplied_url(ctx: PersonContext) -> None:
    """Anchor a user-supplied URL. No network; safe to call before any lookup."""
    if ctx.linkedin_url:
        ctx.add_anchor(ctx.linkedin_url)
        if SUPPLIED_BASIS not in ctx.match_basis:
            ctx.match_basis.append(SUPPLIED_BASIS)
        ctx.identity_weak = False
        ctx.set_identity(person.IDENTITY_CONFIRMED)


# -- matching ------------------------------------------------------------------


def _host(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    try:
        host = urlsplit(text if "://" in text else f"https://{text}").hostname or ""
    except ValueError:
        return ""
    host = host.lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _names_match(company: str, employer: str) -> bool:
    """Equal name keys, or one key a whole-word run inside the other."""
    a, b = company_names.name_key(company), company_names.name_key(employer)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long = (a, b) if len(a) < len(b) else (b, a)
    return bool(re.search(rf"(?<!\w){re.escape(short)}(?!\w)", long))


def _registered_name(domain: str | None) -> str:
    """A domain's registered name as written: ``t-mobile.com`` -> ``t-mobile``,
    ``foo.co.uk`` -> ``foo``."""
    labels = [part for part in str(domain or "").strip().lower().split(".") if part]
    if len(labels) < 2:
        return ""
    return labels[-3] if labels[-2] in {"co", "com"} and len(labels[-1]) == 2 and len(labels) >= 3 else labels[-2]


def _domain_label(domain: str | None) -> str:
    """A domain's registered name, letters and digits only: ``t-mobile.com``
    -> ``tmobile``. Profiles name the company, not its website, so an
    email-only run compares this label with company names."""
    label = re.sub(r"[^a-z0-9]", "", _registered_name(domain))
    return label if len(label) >= 2 else ""


# Words a company or its domain adds around the name: "Absolute Software" at
# absolute.com, "Blackletter" at blackletterfirm.com.
_COMPANY_FILLER = frozenset({
    "software", "technologies", "technology", "tech", "systems", "solutions",
    "labs", "group", "media", "global", "inc", "hq", "app", "firm", "law",
    "us", "usa", "io", "ai", "digital", "networks", "online", "team",
})


def _company_is_domain(company: str, domain: str | None) -> bool:
    """True when a company name and a domain's registered name are the same
    once spaces go, or differ only by a filler word on either side."""
    label = _domain_label(domain)
    words = company_names.name_key(company).split()
    if not label or not words:
        return False
    if "".join(words) == label:
        return True
    if words[-1] in _COMPANY_FILLER and len(words) > 1 and "".join(words[:-1]) == label:
        return True
    compact = "".join(words)
    return any(label == compact + filler for filler in _COMPANY_FILLER) and len(compact) >= 4


def _search_company(ctx: PersonContext) -> str:
    """The company words for treg's people-search filter: the employer name,
    else the registered name of the employer or work email domain."""
    if (ctx.employer_name or "").strip():
        return ctx.employer_name.strip()
    for domain in (ctx.employer_domain, ctx.email_domain):
        if _domain_label(domain):
            return _registered_name(domain)
    return ""


def _names_domain(text: str, domain: str | None) -> bool:
    """True when a run of 1-3 whole words in ``text`` (as name keys), joined
    without spaces, equals the domain's registered name."""
    label = _domain_label(domain)
    words = company_names.name_key(text).split()
    if not label or not words:
        return False
    for start in range(len(words)):
        for size in (1, 2, 3):
            if "".join(words[start:start + size]) == label and start + size <= len(words):
                return True
    return False


def _role_match(role: dict, ctx: PersonContext) -> str:
    """What about this role matches the person's anchors, or ""."""
    company = str(role.get("company") or "")
    if ctx.employer_name and _names_match(company, ctx.employer_name):
        return ctx.employer_name
    website = _host(str(role.get("company_website") or ""))
    for domain in (ctx.employer_domain, ctx.email_domain):
        if person.same_or_subdomain(website, domain):
            return domain
    if not ctx.employer_name:
        for domain in (ctx.employer_domain, ctx.email_domain):
            if domain and _company_is_domain(company, domain):
                return domain
    return ""


_GENERATIONAL = {
    "jr": "jr", "junior": "jr", "sr": "sr", "senior": "sr",
    "ii": "ii", "iii": "iii", "iv": "iv",
}
_CREDENTIALS = frozenset({
    "phd", "md", "mba", "cpa", "esq", "jd", "pe", "rn", "cfa", "dds", "dvm",
    "pmp", "msc", "ms", "ma", "bs", "ba", "cfp", "pharmd", "edd", "dphil",
})
_BRACKETED_RE = re.compile(r"[(\[{][^)\]}]*[)\]}]")
_APOSTROPHE_RE = re.compile(r"['\u2019`\u00b4-]")
_NON_NAME_RE = re.compile(r"[^\w\s]|_")


def _name_parts(name: str) -> tuple[str, str, str] | None:
    """(first, last, generational suffix) of a display name, or None when it
    has no usable first and last name. A one-letter last name is a masked
    surname and yields None."""
    text = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = _BRACKETED_RE.sub(" ", text)
    head, *tail = text.split(",")
    suffix = ""
    for part in tail:
        key = _NON_NAME_RE.sub("", part).strip().lower()
        if key in _GENERATIONAL:
            suffix = _GENERATIONAL[key]
    tokens = _NON_NAME_RE.sub(" ", _APOSTROPHE_RE.sub("", head.lower())).split()
    while len(tokens) > 2 and (tokens[-1] in _GENERATIONAL or tokens[-1] in _CREDENTIALS):
        token = tokens.pop()
        suffix = suffix or _GENERATIONAL.get(token, "")
    if len(tokens) > 1 and tokens[-1] in _GENERATIONAL:
        suffix = suffix or _GENERATIONAL[tokens.pop()]
    if len(tokens) < 2 or len(tokens[-1]) < 2:
        return None
    last = tokens[-1]
    given = [token for token in tokens[:-1] if len(token) >= 2]
    if not given:
        return None
    return given[0], last, suffix


def name_matches(topic: str, candidate: str) -> bool:
    """True when ``candidate`` names the same person as ``topic``.

    Case, accents, punctuation, middle names and initials, suffixes,
    comma-separated credentials, parenthesized segments and emoji are
    ignored; first and last names must be equal. A masked surname ("J.")
    fails, and so do two different generational suffixes (Jr. and Sr.).
    """
    want, have = _name_parts(topic), _name_parts(candidate)
    if want is None or have is None:
        return False
    if want[0] != have[0] or want[1] != have[1]:
        return False
    return not (want[2] and have[2] and want[2] != have[2])


_MONTHS = {
    name: number for number, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1,
    )
}
_NAMED_MONTH_RE = re.compile(r"\b([a-z]{3})[a-z]*\.?\s+((?:19|20)\d{2})(?!\d)")
_ISO_MONTH_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})-(\d{1,2})(?!\d)")
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


def _end_month(text: str) -> int | None:
    """The end month of a date text as ``year * 12 + month - 1``. A year with
    no month counts from its January, so a year that straddles the cutoff
    never confirms on its own."""
    found: list[int] = []
    for month, year in _NAMED_MONTH_RE.findall(text):
        if month in _MONTHS:
            found.append(int(year) * 12 + _MONTHS[month] - 1)
    for year, month in _ISO_MONTH_RE.findall(text):
        if 1 <= int(month) <= 12:
            found.append(int(year) * 12 + int(month) - 1)
    if not found:
        found = [int(year) * 12 for year in _YEAR_RE.findall(text)]
    return max(found) if found else None


def _ended_recently(role: dict, today: date | None = None) -> bool:
    """True when the role is ongoing or ended within the last
    RECENT_POSITION_MONTHS months, counted from its end month to the run
    month. A role whose end cannot be dated does not count: an old job at
    the same employer must not confirm a namesake."""
    end = str(role.get("end_date") or "").strip().lower()
    if end in ("present", "current", "now"):
        return True
    ended = _end_month(end)
    if ended is None:
        return False
    today = today or date.today()
    return today.year * 12 + today.month - 1 - ended <= RECENT_POSITION_MONTHS


_FORMER_EMPLOYER_RE = re.compile(
    r"(?i)(?:\b(?:former|formerly|previously|prev|past|retired|alum|alumni|alumnus|alumna|left)\b|\bex[-/\s])"
)
_HEADLINE_CLAUSE_SPLIT_RE = re.compile(r"[|•·;—–,]")
_CURRENT_AT_RE = re.compile(r"(?i)(?:@|\bat\b)\s*(.+)$")


def _matches_exact_employer(text: str, ctx: PersonContext) -> bool:
    """True when ``text`` (after corporate-suffix normalization) equals the
    run's employer name, employer domain, or work email domain."""
    key = company_names.name_key(text)
    if not key:
        return False
    if any(
        company_names.name_key(v) == key
        for v in (ctx.employer_name, ctx.employer_domain, ctx.email_domain)
        if v and company_names.name_key(v)
    ):
        return True
    compact = "".join(key.split())
    return any(
        _domain_label(d) == compact for d in (ctx.employer_domain, ctx.email_domain) if d
    )


def _split_headline_clauses(headline: str, ctx: PersonContext) -> list[str]:
    """Split a headline on clause separators while preserving punctuation
    (such as commas in 'Paul, Weiss') inside the run's employer name."""
    text = headline or ""
    employer = (ctx.employer_name or "").strip()
    sentinel = "\x00EMPLOYER\x00"
    if employer and _HEADLINE_CLAUSE_SPLIT_RE.search(employer):
        text = re.sub(re.escape(employer), sentinel, text, flags=re.I)
    return [
        part.replace(sentinel, employer).strip()
        for part in _HEADLINE_CLAUSE_SPLIT_RE.split(text)
        if part.strip()
    ]


def _headline_shows_current_employer(headline: str, ctx: PersonContext) -> bool:
    """True when an empty-experience profile's headline clearly states current
    employment at the run's employer (exact employer clause or 'Role at/@
    Employer'), rejecting former/ex/alumni or unrelated mentions."""
    for clause in _split_headline_clauses(headline, ctx):
        if _FORMER_EMPLOYER_RE.search(clause):
            continue
        if _matches_exact_employer(clause, ctx):
            return True
        at_match = _CURRENT_AT_RE.search(clause)
        if at_match and _matches_exact_employer(at_match.group(1), ctx):
            return True
    return False


def _role_label(role: dict) -> str:
    """"Title at Company, Start to End" with whatever parts the role has."""
    title = str(role.get("title") or "").strip()
    company = str(role.get("company") or "").strip()
    start = str(role.get("start_date") or "").strip()
    end = str(role.get("end_date") or "").strip()
    label = " at ".join(part for part in (title, company) if part)
    if start and end:
        dates = f"{start} to {end}"
    else:
        dates = f"since {start}" if start else (f"until {end}" if end else "")
    return ", ".join(part for part in (label, dates) if part)


def _verify(profile: dict, ctx: PersonContext, today: date | None = None) -> str:
    """A plain-words basis naming the matched role when a current position,
    or a past one that ended recently, matches an anchor; else ""."""
    for role in profile.get("current_roles") or []:
        matched = _role_match(role, ctx)
        if matched:
            return f"profile current employer matches {matched} ({_role_label(role)})"
    for role in profile.get("history") or []:
        if not _ended_recently(role, today):
            continue
        matched = _role_match(role, ctx)
        if matched:
            # A history entry with no end ("Present") is a current job, not a
            # past one: the report must not call that employer former.
            ongoing = str(role.get("end_date") or "").strip().lower() in ("present", "current", "now")
            kind = "current employer" if ongoing else "recent position"
            return f"profile {kind} matches {matched} ({_role_label(role)})"
    if not (profile.get("current_roles") or profile.get("history")):
        headline = str(profile.get("headline") or "").strip()
        if headline and _headline_shows_current_employer(headline, ctx):
            return "profile headline matches employer"
    return ""


def employer_shown_past(ctx: PersonContext) -> bool:
    """True when the stored profile shows the run's employer only as a job
    the person has left: a past role matches it and no current one does."""
    if not (ctx.employer_name or ctx.employer_domain or ctx.email_domain):
        return False
    profile = ctx.profile or {}
    current = list(profile.get("current_roles") or []) + [
        role for role in profile.get("history") or []
        if str(role.get("end_date") or "").strip().lower() in ("", "present", "current", "now")
    ]
    if any(_role_match(role, ctx) for role in current):
        return False
    return any(_role_match(role, ctx) for role in profile.get("history") or [])


# -- context writes ------------------------------------------------------------


def _stored_role(role: dict) -> dict:
    """A role with its free text sanitized and its location narrowed."""
    stored = dict(role)
    stored["description"] = person_privacy.sanitize_text(role.get("description"))
    stored["location"] = person_privacy.city_or_metro(role.get("location")) or None
    return stored


def _store_profile(ctx: PersonContext, profile: dict, source: str) -> None:
    """Keep the profile's named fields. Free text is sanitized and the location
    narrowed to a city or metro before anything lands on the context."""
    websites = list(profile.get("websites") or [])
    links = profile.get("links")
    if not isinstance(links, list):
        links = [{"url": url, "provenance": deepline.LINK_PERSONAL} for url in websites]
    ctx.profile = {
        "source": source,
        "headline": person_privacy.sanitize_headline(profile.get("headline")),
        "about": person_privacy.sanitize_text(profile.get("about")),
        "location": person_privacy.city_or_metro(profile.get("city") or profile.get("location")),
        "current_roles": [_stored_role(role) for role in profile.get("current_roles") or []],
        "history": [_stored_role(role) for role in profile.get("history") or []],
        "education": [dict(row) for row in profile.get("education") or []],
        "websites": websites,
        "links": [dict(link) for link in links if isinstance(link, dict)],
    }
    if profile.get("posts"):
        ctx.profile["posts"] = list(profile["posts"])


def _anchor_profile(ctx: PersonContext, url: str, profile: dict | None, source: str) -> None:
    ctx.linkedin_url = url
    ctx.add_anchor(url)
    ctx.identity_weak = False
    ctx.set_identity(person.IDENTITY_CONFIRMED)
    if profile is None:
        return
    _store_profile(ctx, profile, source)
    # Every current position counts, except a board, advisor or investor
    # seat: that is not the operating employer, so it neither anchors nor
    # contradicts the run's employer.
    employers: list[str] = []
    for role in profile.get("current_roles") or []:
        company = str(role.get("company") or "").strip()
        if (
            company and company not in employers
            and person.classify_role_kind(role.get("title")) not in person.SIDE_KINDS
        ):
            employers.append(company)
    for company in employers[:MAX_EMPLOYER_ANCHORS]:
        ctx.add_anchor(company)
    if ctx.employer_name and employers and not any(
        _names_match(company, ctx.employer_name) for company in employers
    ):
        ctx.linkedin_mismatch = (
            f"LinkedIn lists current employer {', '.join(employers[:MAX_EMPLOYER_ANCHORS])}, "
            f"not {ctx.employer_name}"
        )


def _canonical(url: str | None) -> str:
    try:
        return normalize_linkedin_url(url or "")
    except ValueError:
        return ""


# -- lanes -----------------------------------------------------------------


def _note_name_mismatch(ctx: PersonContext, profile: dict | None) -> None:
    """Record a supplied profile whose name is not the topic's. The URL stays
    trusted, since the user gave it."""
    name = str((profile or {}).get("name") or "").strip()
    if not name or name_matches(ctx.full_name, name):
        return
    note = f"LinkedIn profile name is {name}, not {ctx.full_name}"
    ctx.linkedin_mismatch = f"{ctx.linkedin_mismatch}; {note}" if ctx.linkedin_mismatch else note


def _read_supplied(ctx, config, client, deadline, requested_sources, treg_client=None) -> None:
    if client is not None:
        result = client.get_profile(ctx.linkedin_url, deadline_monotonic=deadline)
        if result["status"] != deepline.OK:
            ctx.set_linkedin_status(person.LINKEDIN_FAILED)
            return
        _anchor_profile(ctx, ctx.linkedin_url, result["data"], "deepline")
        _note_name_mismatch(ctx, result["data"])
        ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
        return
    if treg_client is not None:
        handle = treg.handle_from_url(ctx.linkedin_url)
        result = (
            treg_client.get_profile(handle, deadline_monotonic=deadline)
            if handle else {"status": treg.ERROR}
        )
        if result["status"] == treg.OK:
            _anchor_profile(ctx, ctx.linkedin_url, result["data"], TREG_SOURCE)
            _note_name_mismatch(ctx, result["data"])
            ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
            return
        if not scrapecreators_allowed(ctx, config, requested_sources):
            ctx.set_linkedin_status(person.LINKEDIN_FAILED)
            return
        _log("treg profile read failed; trying ScrapeCreators")
    if scrapecreators_allowed(ctx, config, requested_sources):
        result = linkedin.read_profile(
            ctx.linkedin_url, str(config["SCRAPECREATORS_API_KEY"]).strip(),
            deadline_monotonic=deadline,
        )
        if result["status"] != "ok":
            ctx.set_linkedin_status(person.LINKEDIN_FAILED)
            return
        _store_profile(ctx, result["data"], "scrapecreators")
        _note_name_mismatch(ctx, result["data"])
        ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
        return
    ctx.set_linkedin_status(person.LINKEDIN_NO_KEY)


_TITLE_SPLIT_RE = re.compile(r"\s+[-|–—·]\s+")


def _exa_candidates(ctx: PersonContext, config: dict, deadline: float | None = None) -> list[str]:
    """LinkedIn profile URLs from an Exa people search whose title carries the
    topic's name and whose text names the employer. The query is the name
    and employer only."""
    key = grounding.exa_api_key(config)
    if not key or not ctx.employer_name:
        return []
    exa_deadline = time.monotonic() + EXA_SECONDS
    if deadline is not None:
        if deadline - time.monotonic() < EXA_SECONDS + deepline.MIN_ATTEMPT_SECONDS:
            return []
        exa_deadline = min(exa_deadline, deadline)
    try:
        results, _artifact = grounding.exa_people_search(
            f"{ctx.full_name} {ctx.employer_name}", key, count=EXA_RESULT_COUNT,
            deadline_monotonic=exa_deadline, retries=1,
        )
    except Exception as exc:  # noqa: BLE001 - a free pre-search failing just skips it
        _log(f"Exa people search failed: {type(exc).__name__}")
        return []
    employer_key = company_names.name_key(ctx.employer_name)
    urls: list[str] = []
    for result in results:
        url = _canonical(str(result.get("url") or ""))
        if not url or url in urls:
            continue
        title = str(result.get("title") or "")
        if not name_matches(ctx.full_name, _TITLE_SPLIT_RE.split(title, maxsplit=1)[0]):
            continue
        text = f"{title} {result.get('snippet') or ''}"
        key_text = company_names.name_key(text)
        named = bool(employer_key) and bool(
            re.search(rf"(?<!\w){re.escape(employer_key)}(?!\w)", key_text)
        )
        if named or (ctx.employer_domain and ctx.employer_domain in text.lower()):
            urls.append(url)
    return urls


def _lookup(ctx: PersonContext, client, deadline) -> tuple[str, bool, bool]:
    """(candidate URL or "", found by email, lookup failed)."""
    if ctx.employer_name or ctx.employer_domain:
        result = client.find_profiles(
            deadline_monotonic=deadline, full_name=ctx.full_name,
            company_name=ctx.employer_name or None, company_domain=ctx.employer_domain or None,
        )
        by_email = False
    elif ctx.email:
        result = client.find_profiles(
            deadline_monotonic=deadline, full_name=ctx.full_name, email=ctx.email,
        )
        by_email = True
    else:
        return "", False, False
    if result["status"] != deepline.OK:
        return "", by_email, True
    return _canonical((result["data"] or {}).get("linkedin_url")), by_email, False


def _named(profile: dict | None, ctx: PersonContext) -> bool:
    return profile is not None and name_matches(ctx.full_name, str(profile.get("name") or ""))


def _look_up(ctx, config, client, deadline, today: date | None = None, *, rejected: bool = False) -> None:
    failed = False
    read: dict[str, dict | None] = {}

    def read_profile(url: str) -> dict | None:
        nonlocal failed
        if url not in read:
            result = client.get_profile(url, deadline_monotonic=deadline)
            read[url] = result["data"] if result["status"] == deepline.OK else None
            failed = failed or read[url] is None
        return read[url]

    for url in _exa_candidates(ctx, config, deadline)[:1]:
        profile = read_profile(url)
        if profile is None:
            continue
        basis = _verify(profile, ctx, today) if _named(profile, ctx) else ""
        if basis:
            _anchor_profile(ctx, url, profile, "deepline")
            ctx.match_basis += [basis, SELF_REPORTED_BASIS]
            ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
            return
        rejected = True

    url, by_email, lookup_failed = _lookup(ctx, client, deadline)
    failed = failed or lookup_failed
    if url:
        profile = read_profile(url)
        named = profile is None or _named(profile, ctx)
        basis = _verify(profile, ctx, today) if profile is not None and named else ""
        if by_email and named:
            _anchor_profile(ctx, url, profile, "deepline")
            ctx.match_basis.append(EMAIL_LOOKUP_BASIS)
            if basis:
                ctx.match_basis += [basis, SELF_REPORTED_BASIS]
            ctx.set_linkedin_status(person.LINKEDIN_CHECKED if profile is not None else person.LINKEDIN_FAILED)
            return
        if basis:
            _anchor_profile(ctx, url, profile, "deepline")
            ctx.match_basis += [basis, SELF_REPORTED_BASIS]
            ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
            return
        rejected = rejected or profile is not None

    if rejected:
        ctx.set_linkedin_status(person.LINKEDIN_REJECTED)
    elif failed:
        ctx.set_linkedin_status(person.LINKEDIN_FAILED)
    else:
        ctx.set_linkedin_status(person.LINKEDIN_NOT_FOUND)


def _names_run_employer(text: str, ctx: PersonContext) -> bool:
    """True when ``text`` names the employer, its domain, or the work email
    domain, compared as name keys on word boundaries."""
    key_text = company_names.name_key(text)
    if not key_text:
        return False
    for value in (ctx.employer_name, ctx.employer_domain, ctx.email_domain):
        key = company_names.name_key(value)
        if key and re.search(rf"(?<!\w){re.escape(key)}(?!\w)", key_text):
            return True
    return any(_names_domain(text, d) for d in (ctx.employer_domain, ctx.email_domain) if d)


def _split_first_last(full_name: str) -> tuple[str, str]:
    """Split a clean two-token name into (first, last) for treg's people
    search; multi-token or initialed names are sent whole."""
    parts = [p for p in str(full_name or "").strip().split() if p]
    if len(parts) == 2 and all(len(p.strip(".")) >= 2 for p in parts):
        return parts[0], parts[1]
    return "", ""


def _profile_reads_left(client) -> int:
    return max(0, client.caps.get(treg.PROFILE, 0) - client.calls_made(treg.PROFILE))


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


class _TregSearch:
    """One treg lookup's candidates, reads and outcome.

    Rows are read only when their name matches the topic. Every read
    profile is checked again by name and then by ``_verify``; the ones that
    pass are kept so a second pass can be seen as ambiguity rather than
    silently ignored.
    """

    def __init__(self, ctx: PersonContext, client, deadline, today: date | None, tried: Iterable[str] = ()):
        self.ctx = ctx
        self.client = client
        self.deadline = deadline
        self.today = today
        self.tried: set[str] = set(tried)
        self.rejected = False
        self.failed = False
        # A treg call ran out of time: the run's deadline is spent.
        self.timed_out = False
        # Rows whose read failed: as unknown as rows never read.
        self.failed_reads: set[str] = set()
        self.passes: list[tuple[str, dict, str]] = []
        # Exact-name rows seen, URL -> search text, in first-seen order.
        self.exact: dict[str, str] = {}

    def read(self, url: str, *, verify: bool = True) -> dict | None:
        """Read one profile. Returns it when its name matches (and, with
        ``verify``, a role matches an anchor), else None."""
        self.tried.add(url)
        handle = treg.handle_from_url(url)
        if not handle:
            return None
        result = self.client.get_profile(handle, deadline_monotonic=self.deadline)
        if result["status"] != treg.OK:
            self.failed = True
            self.timed_out = self.timed_out or result["status"] == treg.TIMEOUT
            self.failed_reads.add(url)
            return None
        profile = result["data"] or {}
        if not _named(profile, self.ctx):
            self.rejected = True
            return None
        if not verify:
            return profile
        basis = _verify(profile, self.ctx, self.today)
        if not basis:
            self.rejected = True
            return None
        self.passes.append((url, profile, basis))
        return profile

    def search(self, *, company: str = "") -> list[str]:
        """Run one people search; return the new exact-name rows, rows that
        name an anchor first, then in provider order."""
        first, last = _split_first_last(self.ctx.full_name)
        result = self.client.search_people(
            self.ctx.full_name, deadline_monotonic=self.deadline,
            first_name=first or None, last_name=last or None,
            company_keywords=company or None,
        )
        if result["status"] != treg.OK:
            self.failed = True
            self.timed_out = self.timed_out or result["status"] == treg.TIMEOUT
            return []
        named: list[str] = []
        others: list[str] = []
        for row in result["data"] or []:
            url = _canonical(str(row.get("url") or ""))
            if not url or not name_matches(self.ctx.full_name, str(row.get("name") or "")):
                continue
            text = str(row.get("text") or "")
            if url not in self.exact:
                self.exact[url] = text
            if url in self.tried or url in named or url in others:
                continue
            (named if _names_run_employer(text, self.ctx) else others).append(url)
        return named + others

    def read_rows(self, urls: list[str]) -> None:
        for url in urls:
            if _profile_reads_left(self.client) <= 0:
                return
            if url not in self.tried:
                self.read(url)

    def conclude(self) -> None:
        ctx = self.ctx
        unread = [url for url in self.exact if url not in self.tried or url in self.failed_reads]
        if len(self.passes) >= 2:
            ctx.set_identity(
                person.IDENTITY_UNCERTAIN,
                f"{len(self.passes)} LinkedIn profiles with this name match the employer",
            )
            ctx.set_linkedin_status(person.LINKEDIN_REJECTED)
            return
        if self.passes:
            if any(_names_run_employer(self.exact[url], ctx) for url in unread):
                ctx.set_identity(
                    person.IDENTITY_UNCERTAIN,
                    "another LinkedIn profile with this name also names the employer",
                )
                ctx.set_linkedin_status(person.LINKEDIN_REJECTED)
                return
            url, profile, basis = self.passes[0]
            _anchor_profile(ctx, url, profile, TREG_SOURCE)
            ctx.match_basis += [basis, SELF_REPORTED_BASIS]
            if unread:
                ctx.match_basis.append(
                    f"{_plural(len(unread), 'other exact-name profile')} not read"
                )
            ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
            return
        if self.rejected:
            ctx.set_linkedin_status(person.LINKEDIN_REJECTED)
        elif self.failed:
            ctx.set_linkedin_status(person.LINKEDIN_FAILED)
        else:
            ctx.set_linkedin_status(person.LINKEDIN_NOT_FOUND)


def _has_lookup_anchor(ctx: PersonContext) -> bool:
    """An employer or work email domain a discovered profile can be checked against."""
    return bool(ctx.employer_name or ctx.employer_domain or ctx.email_domain)


def _treg_look_up(
    ctx: PersonContext, config: dict, client, deadline, today: date | None = None,
    *, tried: Iterable[str] = (), rejected: bool = False, failed: bool = False,
) -> None:
    """Find the profile with treg: the Exa candidate first, then a people
    search filtered by the employer name, then, while nothing has verified
    and profile reads remain and no call timed out, a search by name alone (treg's company filter
    matches current positions only, so a past employer needs it). Runs only
    with an employer or a work email domain; a personal email alone gives
    nothing to verify against."""
    if not _has_lookup_anchor(ctx):
        ctx.set_linkedin_status(person.LINKEDIN_NOT_FOUND)
        return
    search = _TregSearch(ctx, client, deadline, today, tried)
    search.rejected, search.failed = rejected, failed

    for url in _exa_candidates(ctx, config, deadline)[:1]:
        if url not in search.tried and _profile_reads_left(client) > 0 and search.read(url) is not None:
            search.conclude()
            return

    # The two profile reads are shared with the Exa and host-found
    # candidates; a row past the cap is never read, and is no failure.
    company = _search_company(ctx)
    if _profile_reads_left(client) > 0 and company:
        search.read_rows(search.search(company=company))
    # After a timeout the deadline is spent; a second search would only
    # time out too and hold up the other person lanes.
    if not search.passes and not search.timed_out and _profile_reads_left(client) > 0:
        search.read_rows(search.search())
    search.conclude()


def _use_likely_match(ctx: PersonContext, url: str, profile: dict, basis: str) -> None:
    """Use a name-only match like a confirmed profile, labeled a likely match."""
    _anchor_profile(ctx, url, profile, TREG_SOURCE)
    ctx.match_basis.append(basis)
    ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
    ctx.set_identity(person.IDENTITY_HEDGED, HEDGED_REASON)


def _host_company_role(profile: dict, host_companies: list[str]) -> str:
    """The host company the profile names as a current operating employer, else "".

    Exact name keys only: a company whose name merely contains the host's
    ("Big Apple Dental" for "Apple") is someone else's employer. A board,
    advisor or investor seat is not employment, and a past role proves
    nothing about who the person is today.
    """
    wanted = {company_names.name_key(name): name for name in host_companies}
    wanted.pop("", None)
    if not wanted:
        return ""
    for role in profile.get("current_roles") or []:
        if person.classify_role_kind(role.get("title")) in person.SIDE_KINDS:
            continue
        key = company_names.name_key(str(role.get("company") or ""))
        if key in wanted:
            return str(role.get("company") or "").strip() or wanted[key]
    return ""


def _treg_name_only(ctx: PersonContext, client, deadline) -> None:
    """A bare-name lookup. The host's searched URL is read first when its name
    matches; otherwise one exact-name search row is read. Either is used as a
    likely match; none or several rows leave the identity uncertain."""
    other_name: set[str] = set()
    if ctx.linkedin_candidate_url:
        # Its own search state: a candidate that fails to load must not mark
        # the name search below as failed.
        candidate = _TregSearch(ctx, client, deadline, None)
        profile = candidate.read(ctx.linkedin_candidate_url, verify=False)
        if profile is not None:
            company = _host_company_role(profile, ctx.host_company_names)
            if company:
                _anchor_profile(ctx, ctx.linkedin_candidate_url, profile, TREG_SOURCE)
                ctx.match_basis.append(HOST_COMPANY_BASIS.format(company=company))
                ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
                return
            ctx.host_company_unmatched = bool(ctx.host_company_names)
            _use_likely_match(ctx, ctx.linkedin_candidate_url, profile, CANDIDATE_NAME_BASIS)
            return
        # A candidate that loaded under another name is someone else; one that
        # failed to load is still a possible namesake.
        other_name = candidate.tried - candidate.failed_reads
    search = _TregSearch(ctx, client, deadline, None)
    rows = [url for url in search.search() if url not in other_name]
    if search.failed:
        ctx.set_linkedin_status(person.LINKEDIN_FAILED)
        ctx.set_identity(person.IDENTITY_UNCERTAIN, "the LinkedIn name lookup failed")
        return
    if len(rows) != 1:
        ctx.set_linkedin_status(person.LINKEDIN_NOT_FOUND)
        reason = (
            f"{len(rows)} LinkedIn profiles share this exact name" if rows
            else "no LinkedIn profile has this exact name"
        )
        if rows:
            ctx.match_basis.append(f"{_plural(len(rows), 'exact-name profile')} found, none read")
        ctx.set_identity(person.IDENTITY_UNCERTAIN, reason)
        return
    url = rows[0]
    profile = search.read(url, verify=False)
    if profile is None:
        ctx.set_linkedin_status(person.LINKEDIN_FAILED if search.failed else person.LINKEDIN_REJECTED)
        ctx.set_identity(person.IDENTITY_UNCERTAIN, "the one exact-name LinkedIn profile could not be checked")
        return
    _use_likely_match(ctx, url, profile, HEDGED_BASIS)


def _read_candidate(ctx: PersonContext, client, deadline, today: date | None) -> tuple[bool, bool]:
    """Read the host-found URL and confirm it when its name and a role match.
    Returns (confirmed, failed)."""
    search = _TregSearch(ctx, client, deadline, today)
    if search.read(ctx.linkedin_candidate_url) is None:
        return False, search.failed
    url, profile, basis = search.passes[0]
    _anchor_profile(ctx, url, profile, TREG_SOURCE)
    ctx.match_basis += [CANDIDATE_BASIS, basis, SELF_REPORTED_BASIS]
    ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
    return True, False


def resolve_linkedin(
    ctx: PersonContext,
    config: dict,
    *,
    deadline_monotonic: float | None,
    run_id: str,
    requested_sources: Iterable[str] | None = None,
    today: date | None = None,
) -> PersonContext:
    """Resolve, read, and verify the person's LinkedIn profile into ``ctx``.

    Makes at most the Deepline or treg client's per-run paid calls (one
    Deepline lookup or two treg searches, and two profile reads shared by
    every path). Deepline keeps an anchored lookup when both keys are set;
    the host-found URL and name-only lookups use treg only, under the
    LinkedIn opt-in or the accepted treg disclosure. With linkedin in
    EXCLUDE_SOURCES nothing is called on any backend. ``today`` is the run
    date that past positions are measured from. Never raises for a provider
    failure: it becomes the "failed" status.
    """
    anchor_supplied_url(ctx)
    if linkedin_excluded(config):
        ctx.set_linkedin_status(person.LINKEDIN_EXCLUDED)
        _log(f"LinkedIn: {ctx.linkedin_status}")
        return ctx
    try:
        if ctx.linkedin_url:
            client = deepline.from_config(config, run_id)
            treg_client = treg.shared(config) if treg_allowed(ctx, config, requested_sources) else None
            _read_supplied(ctx, config, client, deadline_monotonic, requested_sources, treg_client)
        else:
            _resolve_discovered(ctx, config, deadline_monotonic, run_id, requested_sources, today)
    except Exception as exc:  # noqa: BLE001 - resolution never fails the run
        _log(f"LinkedIn resolution failed: {type(exc).__name__}")
        ctx.set_linkedin_status(person.LINKEDIN_FAILED)
    _log(f"LinkedIn: {ctx.linkedin_status}; identity: {ctx.identity_status}")
    return ctx


def _resolve_discovered(ctx, config, deadline, run_id, requested_sources, today) -> None:
    client = deepline.from_config(config, run_id)
    # Discovered lookups never use the supplied-URL exemption.
    discovered = (
        treg.shared(config)
        if treg_allowed(ctx, config, requested_sources, supplied=False) else None
    )
    anchored = _has_lookup_anchor(ctx)
    rejected = failed = False
    tried: list[str] = []
    if ctx.linkedin_candidate_url and discovered is not None and anchored:
        confirmed, failed = _read_candidate(ctx, discovered, deadline, today)
        if confirmed:
            return
        tried.append(ctx.linkedin_candidate_url)
        rejected = not failed

    if client is not None and (anchored or ctx.email):
        # The run's two profile reads are shared across providers.
        used = discovered.calls_made(treg.PROFILE) if discovered is not None else 0
        if used:
            client.caps[deepline.TOOL_PROFILE] = max(0, client.caps.get(deepline.TOOL_PROFILE, 0) - used)
        _look_up(ctx, config, client, deadline, today, rejected=rejected)
    elif discovered is not None and anchored:
        _treg_look_up(ctx, config, discovered, deadline, today, tried=tried, rejected=rejected, failed=failed)
    elif not anchored and (ctx.person_flagged or ctx.linkedin_candidate_url):
        if discovered is not None:
            _treg_name_only(ctx, discovered, deadline)
        elif client is not None:
            ctx.set_linkedin_status(person.LINKEDIN_NO_KEY)
            ctx.set_identity(person.IDENTITY_UNCERTAIN, DEEPLINE_NAME_ONLY_REASON)
        else:
            ctx.set_linkedin_status(person.LINKEDIN_NO_KEY)
    elif discovered is not None:
        _treg_look_up(ctx, config, discovered, deadline, today)
    else:
        ctx.set_linkedin_status(person.LINKEDIN_NO_KEY)

# -- X and GitHub handles by name search --------------------------------------
# A person run whose host passed no --x-handle or --github-user, and whose own
# links named none, searches Google through treg for "<name> site:x.com" and
# "<name> github". A result counts only when its URL is a profile root
# (x.com/<handle>, github.com/<user>) and its title carries the person's exact
# first and last name. One distinct handle is used and labeled a likely match;
# none or several (namesakes) leave the slot empty. Never runs for an
# uncertain identity, a one-word name, or without a treg key. Queries carry
# only the name.


def _resolve():
    from . import resolve

    return resolve


# Seconds the two searches may take together; they run in parallel.
HANDLE_SEARCH_SECONDS = 20.0

_HANDLE_QUERIES = {
    "x": "{name} site:x.com",
    "github": "{name} github",
}

# Title pieces: "Name (@handle) / X", "handle (Name) · GitHub", "Name - Title".
_TITLE_PARTS_RE = re.compile(r"\s+[-|/·–—]\s+|[()]")


def _profile_handle(slot: str, url: str) -> str:
    """The handle when ``url`` is a profile root on the slot's site, else ""."""
    url = str(url or "").strip()
    if slot == "x":
        match = _resolve()._X_PROFILE_LINK.match(url)
        if not match or match.group(1).lower() in _resolve()._X_NON_ACCOUNTS:
            return ""
        return match.group(1)
    match = _resolve()._GITHUB_OWNER_LINK.match(url)
    if not match:
        return ""
    segments = [part for part in urlsplit(url).path.split("/") if part]
    if len(segments) != 1 or match.group(1).lower() in _resolve()._GITHUB_NON_OWNERS:
        return ""
    return match.group(1).lower()


def _title_names(title: str, handle: str) -> Iterable[str]:
    """Name candidates in a result title: each piece as written, and with a
    leading or trailing handle or site word dropped ("Name handle")."""
    drop = {handle.lower(), "x", "github", "twitter"}
    for part in [title, *_TITLE_PARTS_RE.split(title)]:
        words = part.split()
        if words:
            yield " ".join(words)
        # Drop one handle or site word at either end, never into the name.
        if len(words) > 2 and words[-1].lower().lstrip("@") in drop:
            yield " ".join(words[:-1])
        if len(words) > 2 and words[0].lower().lstrip("@") in drop:
            yield " ".join(words[1:])


def _name_words(name: str) -> list[str]:
    """A display name's words, normalized as _name_parts reads them, without
    bracketed or comma-separated parts and trailing credentials or suffixes."""
    text = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    head = _BRACKETED_RE.sub(" ", text).split(",")[0]
    tokens = _NON_NAME_RE.sub(" ", _APOSTROPHE_RE.sub("", head.lower())).split()
    while tokens and (tokens[-1] in _GENERATIONAL or tokens[-1] in _CREDENTIALS):
        tokens.pop()
    return tokens


def _words_within(candidate: str, full_name: str) -> bool:
    """True when every word of ``candidate`` is a word of ``full_name``, or a
    one-letter initial of one. A dropped middle name passes; an added one fails."""
    known = set(_name_words(full_name))
    initials = {word[0] for word in known}
    return all(
        word in known or (len(word) == 1 and word in initials)
        for word in _name_words(candidate)
    )


def matching_handles(slot: str, full_name: str, rows: Iterable[dict]) -> list[str]:
    """Distinct profile handles whose result title names ``full_name``."""
    found: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        handle = _profile_handle(slot, row.get("url") or row.get("link") or "")
        if not handle or handle.lower() in {h.lower() for h in found}:
            continue
        title = str(row.get("title") or "")
        # No word the searched name lacks: name_matches alone would take an
        # extra word (another surname, the handle) for a middle name.
        if any(
            _words_within(name, full_name) and name_matches(full_name, name)
            for name in _title_names(title, handle)
        ):
            found.append(handle)
    return found


def should_search_handles(ctx: PersonContext, config: dict) -> bool:
    return (
        ctx.identity_trusted
        and len(ctx.full_name.split()) >= 2
        and treg.is_available(config)
        # Paid treg search: the same consent as a treg person read.
        and (treg.is_accepted(config) or linkedin_opted_in(config))
    )


def search_handles(
    ctx: PersonContext,
    config: dict,
    slots: Iterable[str],
    *,
    deadline_monotonic: float | None = None,
) -> dict[str, str]:
    """Search each empty slot by name; return ``{slot: handle}`` for unique matches."""
    slots = [slot for slot in slots if slot in _HANDLE_QUERIES]
    if not slots or not should_search_handles(ctx, config):
        return {}
    client = treg.shared(config)
    if client is None:
        return {}
    deadline = time.monotonic() + HANDLE_SEARCH_SECONDS
    if deadline_monotonic is not None:
        deadline = min(deadline, deadline_monotonic)
    results: dict[str, str] = {}
    lock = threading.Lock()

    def _one(slot: str) -> None:
        query = _HANDLE_QUERIES[slot].format(name=ctx.full_name)
        outcome = client.google_search(query, deadline_monotonic=deadline)
        if outcome.get("status") != treg.OK:
            return
        handles = matching_handles(slot, ctx.full_name, outcome.get("data") or [])
        handles = [h for h in handles if not person._is_company(h, ctx)]
        if len(handles) == 1:
            with lock:
                results[slot] = handles[0]

    threads = [threading.Thread(target=_one, args=(slot,), daemon=True) for slot in slots]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    with lock:
        return dict(results)
