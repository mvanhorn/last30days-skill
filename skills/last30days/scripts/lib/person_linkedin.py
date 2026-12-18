"""Find and verify a person's LinkedIn profile for a person run.

Order of trust:

1. A ``--linkedin`` URL the user supplied is an anchor as given. Its profile
   is read for facts (Deepline when keyed, else treg, else ScrapeCreators);
   if its current employer differs from ``--employer`` the mismatch is
   recorded, since people change jobs.
2. With an Exa key, an Exa people search on the name and employer (never any
   part of an email) proposes ``linkedin.com/in/`` URLs. Only results whose
   text names the employer are read, so a namesake costs nothing.
3. A name lookup. With a Deepline key: by name plus employer, or by the full
   email when there is no employer. Without one, a treg key looks up by name
   only, and only when the run has an employer or a work email domain; a
   result is read only when its text names that employer or domain. The two
   profile reads a run allows are shared with the Exa candidate.

A looked-up URL becomes an anchor only when the profile read shows a current
or recent position at the employer (by name or company website), or at the
work email's domain, or when the Deepline lookup found it from the email
itself. A rejected candidate leaves nothing behind. Without a Deepline or
treg key the ScrapeCreators profile reader can read a supplied URL when
LinkedIn is opted in or the URL was passed; it never looks a URL up and never
reports a role.

Every treg read needs consent: LinkedIn opted in or a supplied URL, and
``EXCLUDE_SOURCES`` not listing linkedin.

Every outcome lands on the ``PersonContext``: ``linkedin_status``,
``match_basis`` in plain words, ``linkedin_url``, ``anchors`` and ``profile``.
"""

from __future__ import annotations

import re
import time
from datetime import date
from typing import Iterable
from urllib.parse import urlsplit

from . import company_names, deepline, env, grounding, linkedin, log, treg
from . import person, person_privacy
from .person import PersonContext, normalize_linkedin_url

# Exa people results read for candidates.
EXA_RESULT_COUNT = 5
# The free pre-search gets at most this long, and runs only when enough of the
# shared deadline is left for the paid profile read after it.
EXA_SECONDS = 15.0
# History entries, newest first, that count as a recent position.
RECENT_POSITIONS = 3
# A past position counts only when it ended within this many years.
RECENT_POSITION_YEARS = 2
# Current-role employers added as anchors from an anchored profile.
MAX_EMPLOYER_ANCHORS = 3

SUPPLIED_BASIS = "LinkedIn URL supplied by user"
SELF_REPORTED_BASIS = "profile employer is self-reported"
EMAIL_LOOKUP_BASIS = "LinkedIn profile found by email lookup"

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


def scrapecreators_allowed(
    ctx: PersonContext, config: dict, requested_sources: Iterable[str] | None = None,
) -> bool:
    """The ScrapeCreators fallback: no Deepline key, a ScrapeCreators key, and
    LinkedIn opted in or a URL supplied (which is consent to read that one)."""
    if deepline.is_available(config) or not str(config.get("SCRAPECREATORS_API_KEY") or "").strip():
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
    EXCLUDE_SOURCES, and LinkedIn opted in or a supplied URL.

    ``supplied`` defaults to whether the context holds a URL, which before
    any lookup can only be the one the user passed.
    """
    if not treg.is_available(config) or "linkedin" in env.exclude_sources(config):
        return False
    has_url = bool(ctx.linkedin_url) if supplied is None else supplied
    return has_url or linkedin_opted_in(config, requested_sources)


def anchor_supplied_url(ctx: PersonContext) -> None:
    """Anchor a user-supplied URL. No network; safe to call before any lookup."""
    if ctx.linkedin_url:
        ctx.add_anchor(ctx.linkedin_url)
        if SUPPLIED_BASIS not in ctx.match_basis:
            ctx.match_basis.append(SUPPLIED_BASIS)
        ctx.identity_weak = False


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


def _role_match(role: dict, ctx: PersonContext) -> str:
    """What about this role matches the person's anchors, or ""."""
    company = str(role.get("company") or "")
    if ctx.employer_name and _names_match(company, ctx.employer_name):
        return ctx.employer_name
    website = _host(str(role.get("company_website") or ""))
    for domain in (ctx.employer_domain, ctx.email_domain):
        if person.same_or_subdomain(website, domain):
            return domain
    return ""


def _ended_recently(role: dict, today: date | None = None) -> bool:
    """True when the role is ongoing or ended within RECENT_POSITION_YEARS. A
    role whose end cannot be dated does not count: an old job at the same
    employer must not confirm a namesake."""
    end = str(role.get("end_date") or "").strip().lower()
    if end in ("present", "current", "now"):
        return True
    years = [int(y) for y in re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", end)]
    if not years:
        return False
    today = today or date.today()
    return max(years) >= today.year - RECENT_POSITION_YEARS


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
    return any(
        company_names.name_key(v) == key
        for v in (ctx.employer_name, ctx.employer_domain, ctx.email_domain)
        if v and company_names.name_key(v)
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


def _verify(profile: dict, ctx: PersonContext) -> str:
    """A plain-words basis when a current or recent position matches, else ""."""
    for role in profile.get("current_roles") or []:
        matched = _role_match(role, ctx)
        if matched:
            return f"profile current employer matches {matched}"
    for role in (profile.get("history") or [])[:RECENT_POSITIONS]:
        if not _ended_recently(role):
            continue
        matched = _role_match(role, ctx)
        if matched:
            return f"profile recent position matches {matched}"
    if not (profile.get("current_roles") or profile.get("history")):
        headline = str(profile.get("headline") or "").strip()
        if headline and _headline_shows_current_employer(headline, ctx):
            return "profile headline matches employer"
    return ""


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
        "headline": profile.get("headline") or "",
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
    if profile is None:
        return
    _store_profile(ctx, profile, source)
    employers = [
        str(role.get("company") or "").strip()
        for role in profile.get("current_roles") or []
        if str(role.get("company") or "").strip()
    ]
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


def _read_supplied(ctx, config, client, deadline, requested_sources, treg_client=None) -> None:
    if client is not None:
        result = client.get_profile(ctx.linkedin_url, deadline_monotonic=deadline)
        if result["status"] != deepline.OK:
            ctx.set_linkedin_status(person.LINKEDIN_FAILED)
            return
        _anchor_profile(ctx, ctx.linkedin_url, result["data"], "deepline")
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
        ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
        return
    ctx.set_linkedin_status(person.LINKEDIN_NO_KEY)


def _exa_candidates(ctx: PersonContext, config: dict, deadline: float | None = None) -> list[str]:
    """LinkedIn profile URLs from an Exa people search whose result text names
    the employer. The query is the name and employer only."""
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
        text = f"{result.get('title') or ''} {result.get('snippet') or ''}"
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


def _look_up(ctx, config, client, deadline) -> None:
    rejected = failed = False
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
        basis = _verify(profile, ctx)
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
        basis = _verify(profile, ctx) if profile is not None else ""
        if by_email:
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
    return False


def _split_first_last(full_name: str) -> tuple[str, str]:
    """Split a clean two-token name into (first, last) for treg's people
    search; multi-token or initialed names are sent whole."""
    parts = [p for p in str(full_name or "").strip().split() if p]
    if len(parts) == 2 and all(len(p.strip(".")) >= 2 for p in parts):
        return parts[0], parts[1]
    return "", ""


def _profile_reads_left(client) -> int:
    return max(0, client.caps.get(treg.PROFILE, 0) - client.calls_made(treg.PROFILE))


def _treg_look_up(ctx: PersonContext, config: dict, client, deadline) -> None:
    """Find the profile with treg: the Exa candidate first, then a server-side
    company-filtered name search (first and last name plus company)
    when the employer name is known, falling back once to a name-plus-employer search if the
    filtered search returns zero rows. Every candidate is read and must pass
    ``_verify``. Runs only with an employer or a work email domain; a personal
    email alone gives nothing to verify against."""
    if not (ctx.employer_name or ctx.employer_domain or ctx.email_domain):
        ctx.set_linkedin_status(person.LINKEDIN_NOT_FOUND)
        return
    rejected = failed = False
    tried: set[str] = set()

    def anchored(url: str) -> bool:
        nonlocal rejected, failed
        tried.add(url)
        handle = treg.handle_from_url(url)
        if not handle:
            return False
        result = client.get_profile(handle, deadline_monotonic=deadline)
        if result["status"] != treg.OK:
            failed = True
            return False
        basis = _verify(result["data"] or {}, ctx)
        if not basis:
            rejected = True
            return False
        _anchor_profile(ctx, url, result["data"], TREG_SOURCE)
        ctx.match_basis += [basis, SELF_REPORTED_BASIS]
        ctx.set_linkedin_status(person.LINKEDIN_CHECKED)
        return True

    for url in _exa_candidates(ctx, config, deadline)[:1]:
        if anchored(url):
            return

    # The two profile reads are shared with the Exa candidate; a candidate
    # past the cap is never read, and is no failure.
    left = _profile_reads_left(client)
    if left:
        employer_kw = (ctx.employer_name or "").strip()
        used_company_filter = bool(employer_kw)
        if used_company_filter:
            first, last = _split_first_last(ctx.full_name)
            result = client.search_people(
                ctx.full_name,
                deadline_monotonic=deadline,
                first_name=first or None,
                last_name=last or None,
                company_keywords=employer_kw,
            )
            if result["status"] == treg.OK and not (result.get("data") or []):
                used_company_filter = False
                result = client.search_people(
                    f"{ctx.full_name} {employer_kw}", deadline_monotonic=deadline,
                )
        else:
            result = client.search_people(ctx.full_name, deadline_monotonic=deadline)

        if result["status"] != treg.OK:
            failed = True
        else:
            named_candidates: list[str] = []
            filtered_candidates: list[str] = []
            for row in result["data"] or []:
                url = _canonical(str(row.get("url") or ""))
                if not url or url in tried:
                    continue
                if _names_run_employer(str(row.get("text") or ""), ctx):
                    if url not in named_candidates:
                        named_candidates.append(url)
                elif used_company_filter and url not in filtered_candidates:
                    # treg asks only providers that match the company against the
                    # profile's experience server-side even when the 1-line
                    # headline omits the company; anchored() still verifies the
                    # full profile via _verify().
                    filtered_candidates.append(url)
            candidates = named_candidates + [
                u for u in filtered_candidates if u not in named_candidates
            ]
            for url in candidates[:left]:
                if anchored(url):
                    return

    if rejected:
        ctx.set_linkedin_status(person.LINKEDIN_REJECTED)
    elif failed:
        ctx.set_linkedin_status(person.LINKEDIN_FAILED)
    else:
        ctx.set_linkedin_status(person.LINKEDIN_NOT_FOUND)


def resolve_linkedin(
    ctx: PersonContext,
    config: dict,
    *,
    deadline_monotonic: float | None,
    run_id: str,
    requested_sources: Iterable[str] | None = None,
) -> PersonContext:
    """Resolve, read, and verify the person's LinkedIn profile into ``ctx``.

    Makes at most the Deepline or treg client's per-run paid calls (one
    lookup, two profile reads). Deepline keeps the lookup when both keys are
    set. Never raises for a provider failure: it becomes the "failed" status.
    """
    anchor_supplied_url(ctx)
    client = deepline.from_config(config, run_id)
    treg_client = treg.shared(config) if treg_allowed(ctx, config, requested_sources) else None
    try:
        if ctx.linkedin_url:
            _read_supplied(ctx, config, client, deadline_monotonic, requested_sources, treg_client)
        elif client is not None:
            _look_up(ctx, config, client, deadline_monotonic)
        elif treg_client is not None:
            _treg_look_up(ctx, config, treg_client, deadline_monotonic)
        else:
            ctx.set_linkedin_status(person.LINKEDIN_NO_KEY)
    except Exception as exc:  # noqa: BLE001 - resolution never fails the run
        _log(f"LinkedIn resolution failed: {type(exc).__name__}")
        ctx.set_linkedin_status(person.LINKEDIN_FAILED)
    _log(f"LinkedIn: {ctx.linkedin_status}")
    return ctx
