"""Person run context: who the run is about and how to tell them apart.

A person run starts when the host passes ``--employer``, ``--linkedin``,
``--linkedin-candidate``, ``--email`` or ``--person`` for a person topic. The context holds the identity anchors that
later stages filter on (employer name, employer domain, and the email domain
unless it is a personal-mail provider) plus status fields those stages fill
in. With none of the flags there is no context and the run is unchanged.

The email address itself may drive a lookup but is never an anchor, never
logged, and never serialized.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlsplit

# Personal-mail providers: an address here says nothing about an employer.
FREEMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com",
    "msn.com", "icloud.com", "me.com", "mac.com",
    "proton.me", "pm.me", "protonmail.com", "protonmail.ch",
    "mail.com", "email.com", "fastmail.com", "fastmail.fm",
    "ymail.com", "rocketmail.com", "zoho.com", "zohomail.com",
    "tutanota.com", "tuta.io", "hey.com", "mail.ru", "web.de",
    "qq.com", "163.com", "126.com", "naver.com",
})

# Providers with per-country domains (yahoo.co.uk, hotmail.fr, gmx.de).
FREEMAIL_PROVIDER_LABELS = frozenset({
    "yahoo", "hotmail", "outlook", "live", "aol", "gmx", "yandex",
})

LINKEDIN_CHECKED = "checked"
LINKEDIN_NO_KEY = "no key"
LINKEDIN_FAILED = "failed"
LINKEDIN_NOT_FOUND = "profile not found"
LINKEDIN_REJECTED = "match rejected"
LINKEDIN_EXCLUDED = "excluded"
LINKEDIN_STATUSES = (
    LINKEDIN_CHECKED, LINKEDIN_NO_KEY, LINKEDIN_FAILED, LINKEDIN_NOT_FOUND, LINKEDIN_REJECTED,
    LINKEDIN_EXCLUDED,
)

# How sure the run is that the resolved profile is this person.
IDENTITY_CONFIRMED = "confirmed"
# One exact-name profile and nothing to check it against: "likely match, not
# confirmed". Its facts may be shown; nothing from it is trusted.
IDENTITY_HEDGED = "hedged"
# Several candidates fit, none did, or the lookup could not run.
IDENTITY_UNCERTAIN = "uncertain"
IDENTITY_NOT_CHECKED = "not checked"
IDENTITY_STATUSES = (
    IDENTITY_CONFIRMED, IDENTITY_HEDGED, IDENTITY_UNCERTAIN, IDENTITY_NOT_CHECKED,
)

_DOMAIN = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
_EMAIL = re.compile(r"[^@\s]+@([a-z0-9-]+(?:\.[a-z0-9-]+)+)")
_LINKEDIN_SLUG = re.compile(r"[A-Za-z0-9_%-]+")


def is_freemail_domain(domain: str) -> bool:
    """True when ``domain`` belongs to a personal-mail provider."""
    domain = (domain or "").strip().lower().rstrip(".")
    if domain in FREEMAIL_DOMAINS:
        return True
    label, _, suffix = domain.partition(".")
    # yahoo.co.uk or hotmail.com.br, but not outlook-freight.example.
    return (
        label in FREEMAIL_PROVIDER_LABELS
        and bool(suffix)
        and all(0 < len(part) <= 3 for part in suffix.split("."))
    )


def _site_domain(site: str) -> str:
    """A bare lowercase host from a domain or URL, without ``www.``, or ""."""
    text = (site or "").strip()
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", text, flags=re.IGNORECASE)
    host = re.split(r"[/?#:]", host, maxsplit=1)[0].strip().lower().rstrip(".")
    if not _DOMAIN.fullmatch(host):
        return ""
    return host.removeprefix("www.")


def parse_employer(raw: str) -> tuple[str, str]:
    """``"Name[:domain]"`` -> (name, domain). Raises ValueError when malformed.

    The name is everything before the first colon; the domain may be a bare
    domain or a URL and reduces to its host.
    """
    name, colon, site = (raw or "").partition(":")
    name = " ".join(name.split())[:80]
    if not name:
        raise ValueError('--employer needs a company name, as "Name" or "Name:domain"')
    domain = ""
    if colon and site.strip():
        domain = _site_domain(site)
        if not domain:
            raise ValueError(
                f"--employer {name}: the part after the colon is not a domain or URL"
            )
    return name, domain


def normalize_linkedin_url(raw: str, flag: str = "--linkedin") -> str:
    """An http(s) linkedin.com/in/<slug> URL -> https://www.linkedin.com/in/<slug>.

    Raises ValueError, naming ``flag``, for anything else.
    """
    error = ValueError(
        f"{flag} must be a profile URL like https://www.linkedin.com/in/<name>"
    )
    text = (raw or "").strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        raise error from None
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in {"http", "https"}:
        raise error
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        raise error
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) < 2 or segments[0].lower() != "in":
        raise error
    slug = segments[1]
    if not _LINKEDIN_SLUG.fullmatch(slug) or not unquote(slug).strip("-_"):
        raise error
    return f"https://www.linkedin.com/in/{slug.lower()}"


def _email_domain(raw: str) -> str:
    """The domain of a plausible email address. Raises ValueError otherwise.

    The message never repeats the address.
    """
    match = _EMAIL.fullmatch((raw or "").strip().lower())
    if not match:
        raise ValueError("--email is not an email address (expected name@domain)")
    return match.group(1)


@dataclass
class PersonContext:
    """Identity inputs and resolution state for one person run."""

    full_name: str
    employer_name: str = ""
    employer_domain: str = ""
    # Domain of a work address; "" for a personal-mail address or none.
    email_domain: str = ""
    # The full address, for a lookup only. Never logged or serialized.
    email: str = field(default="", repr=False)
    # The user's own --linkedin URL, or a discovered profile once confirmed.
    linkedin_url: str = ""
    # A profile URL the host found by search (--linkedin-candidate). Never
    # user-supplied, never consent to a paid read, and trusted only after
    # its name and an anchor match.
    linkedin_candidate_url: str = ""
    # Companies the host resolved for the topic by its own search (--company).
    # Checked only against a host-found profile on a name-only run; never an
    # anchor, so they widen nothing else.
    host_company_names: list[str] = field(default_factory=list)
    # True when a host-found profile was checked against those companies and
    # none matched a current operating role.
    host_company_unmatched: bool = False
    # The host marked the topic as a person (--person).
    person_flagged: bool = False
    identity_status: str = IDENTITY_NOT_CHECKED
    # Why the identity is not confirmed, in plain words, or "".
    identity_reason: str = ""
    # Text anchors an item must match to count as this person.
    anchors: list[str] = field(default_factory=list)
    # No anchor and no user-supplied profile: identity is uncertain.
    identity_weak: bool = False
    linkedin_status: str | None = None
    match_basis: list[str] = field(default_factory=list)
    linkedin_mismatch: str = ""
    profile: dict = field(default_factory=dict)
    bio: dict = field(default_factory=dict)
    # The person's own site (a personal-tagged profile link) read for a
    # self-description, confirmed identities only.
    personal_site: dict = field(default_factory=dict)
    # Dated posts from feeds the person authored, newest first, kept apart
    # from the LinkedIn posts so that lane's merge never overwrites them.
    # The pipeline marks each with ``in_window`` once the window is known.
    feed_posts: list[dict] = field(default_factory=list)
    derived_handles: dict = field(default_factory=dict)
    # Slots in derived_handles found by a name search (likely matches),
    # not read from the person's own links.
    searched_handles: list[str] = field(default_factory=list)
    older_posts: list[dict] = field(default_factory=list)
    dropped_counts: dict = field(default_factory=dict)
    timed_out: bool = False
    # Posts from the person's own LinkedIn inside the window, and every
    # first-party item (LinkedIn posts, authored feed posts, and the resolved
    # X and GitHub accounts) inside the window. Older activity shows only when the
    # second count is thin.
    in_window_posts: int = 0
    first_party_in_window: int = 0
    # True only when the posts read finished; a failed or timed-out read
    # leaves the post count unknown, not zero.
    posts_read: bool = False
    # Older background from the open web for a quiet, confirmed person:
    # ``{"status": ..., "pages": [...]}``, or {} when the lane did not run.
    background: dict = field(default_factory=dict)

    def add_anchor(self, anchor: str) -> None:
        """Add a text anchor once, ignoring case."""
        anchor = " ".join((anchor or "").split())
        if anchor and anchor.lower() not in {a.lower() for a in self.anchors}:
            self.anchors.append(anchor)

    def set_linkedin_status(self, status: str) -> None:
        if status not in LINKEDIN_STATUSES:
            raise ValueError(f"unknown LinkedIn status {status!r}")
        self.linkedin_status = status

    def set_identity(self, status: str, reason: str = "") -> None:
        if status not in IDENTITY_STATUSES:
            raise ValueError(f"unknown identity status {status!r}")
        self.identity_status = status
        self.identity_reason = reason

    @property
    def identity_trusted(self) -> bool:
        """False for an uncertain identity: nothing from its profile may become
        an anchor, a handle, or a source to read."""
        return self.identity_status != IDENTITY_UNCERTAIN

    @property
    def identity_usable(self) -> bool:
        """True when a LinkedIn profile was matched and is used: confirmed, or
        the one exact-name match a name-only run found (hedged, which the
        report labels a likely match)."""
        return self.identity_status in (IDENTITY_CONFIRMED, IDENTITY_HEDGED)

    def to_dict(self) -> dict:
        """JSON-safe view for artifacts. Omits the email address."""
        return {
            "full_name": self.full_name,
            "employer_name": self.employer_name,
            "employer_domain": self.employer_domain,
            "email_domain": self.email_domain,
            "email_given": bool(self.email),
            "linkedin_url": self.linkedin_url,
            "linkedin_candidate_url": self.linkedin_candidate_url,
            "person_flagged": self.person_flagged,
            "identity_status": self.identity_status,
            "identity_reason": self.identity_reason,
            "host_company_names": list(self.host_company_names),
            "host_company_unmatched": self.host_company_unmatched,
            "anchors": list(self.anchors),
            "identity_weak": self.identity_weak,
            "linkedin_status": self.linkedin_status,
            "match_basis": list(self.match_basis),
            "linkedin_mismatch": self.linkedin_mismatch,
            "profile": dict(self.profile),
            "career": career_roles(self.profile),
            "bio": dict(self.bio),
            "personal_site": dict(self.personal_site),
            "feed_posts": [dict(post) for post in self.feed_posts],
            "derived_handles": dict(self.derived_handles),
            "searched_handles": list(self.searched_handles),
            "older_posts": list(self.older_posts),
            "dropped_counts": dict(self.dropped_counts),
            "timed_out": self.timed_out,
            "in_window_posts": self.in_window_posts,
            "first_party_in_window": self.first_party_in_window,
            "posts_read": self.posts_read,
            "background": {
                key: [dict(page) for page in value] if key == "pages" else value
                for key, value in self.background.items()
            },
        }


def build_person_context(
    topic: str,
    employer: str | None = None,
    linkedin: str | None = None,
    email: str | None = None,
    linkedin_candidate: str | None = None,
    person: bool = False,
    host_companies: list[str] | None = None,
) -> PersonContext | None:
    """The person context for these flags, or None when none was passed.

    Raises ValueError, naming the flag, when a value is malformed or when
    both a supplied and a host-found LinkedIn URL are given.
    """
    if (
        employer is None and linkedin is None and email is None
        and linkedin_candidate is None and person is not True
    ):
        return None
    if linkedin is not None and linkedin_candidate is not None:
        raise ValueError(
            "--linkedin and --linkedin-candidate cannot be combined: pass the URL the "
            "user gave as --linkedin, or a URL found by search as --linkedin-candidate"
        )
    ctx = PersonContext(full_name=" ".join((topic or "").split()))
    ctx.person_flagged = person is True
    ctx.host_company_names = [name.strip() for name in host_companies or [] if name and name.strip()]
    if linkedin_candidate is not None:
        ctx.linkedin_candidate_url = normalize_linkedin_url(linkedin_candidate, "--linkedin-candidate")
    if employer is not None:
        ctx.employer_name, ctx.employer_domain = parse_employer(employer)
        ctx.add_anchor(ctx.employer_name)
        ctx.add_anchor(ctx.employer_domain)
    if linkedin is not None:
        ctx.linkedin_url = normalize_linkedin_url(linkedin)
    if email is not None:
        domain = _email_domain(email)
        ctx.email = email.strip()
        if not is_freemail_domain(domain):
            ctx.email_domain = domain
            ctx.add_anchor(domain)
    ctx.identity_weak = not ctx.anchors and not ctx.linkedin_url
    return ctx


# -- handle discovery ----------------------------------------------------------

_NON_SITE_HOSTS = (
    "linkedin.com", "x.com", "twitter.com", "github.com", "facebook.com",
    "instagram.com", "youtube.com", "tiktok.com", "threads.net", "bsky.app",
    "medium.com", "substack.com",
)


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _company_markers(ctx: PersonContext) -> list[str]:
    """Compact forms of the employer's name and site labels. A handle or site
    containing one is the company's account, not the person's."""
    from . import company_names

    markers = [_compact(company_names.name_key(ctx.employer_name))]
    for domain in (ctx.employer_domain, ctx.email_domain):
        if domain:
            markers.append(_compact(domain.split(".")[0]))
    return [marker for marker in markers if len(marker) >= 3]


def _is_company(name: str, ctx: PersonContext) -> bool:
    compact = _compact(name)
    return any(marker in compact for marker in _company_markers(ctx))


def same_or_subdomain(host: str, domain: str) -> bool:
    return bool(host and domain) and (host == domain or host.endswith("." + domain))


def discover_handles(ctx: PersonContext) -> dict:
    """X handle, GitHub user and personal site from the person's own links.

    Links from the person's block on the employer's bio page come before the
    profile's listed websites, which count only for a matched profile
    (confirmed, or a name-only likely match). An
    unchecked identity uses bio links only when the bio sits on a site the
    user named (the --employer or work-email domain): a page found by a
    company-name lookup may describe a namesake. An uncertain identity
    yields nothing. A link whose handle or host names the employer
    (its name key or its domain) is the company's account and is skipped.
    Returns only what was found, e.g. ``{"x": ..., "github": ..., "site": ...}``.
    """
    from . import resolve

    if not ctx.identity_trusted:
        return {}
    confirmed = ctx.identity_usable
    bio = ctx.bio or {}
    bio_domain = str(bio.get("domain") or "")
    user_named = any(same_or_subdomain(bio_domain, d) for d in (ctx.employer_domain, ctx.email_domain))
    links = list(bio.get("links") or []) if confirmed or user_named else []
    if confirmed:
        links += list((ctx.profile or {}).get("websites") or [])
    found: dict = {}
    for raw in links:
        url = str(raw or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        x_match = resolve._X_PROFILE_LINK.match(url)
        if x_match:
            handle = x_match.group(1)
            if "x" not in found and handle.lower() not in resolve._X_NON_ACCOUNTS and not _is_company(handle, ctx):
                found["x"] = handle
            continue
        gh_match = resolve._GITHUB_OWNER_LINK.match(url)
        if gh_match:
            user = gh_match.group(1)
            if "github" not in found and user.lower() not in resolve._GITHUB_NON_OWNERS and not _is_company(user, ctx):
                found["github"] = user.lower()
            continue
        host = _site_domain(url)
        if (
            "site" in found
            or not host
            or any(same_or_subdomain(host, social) for social in _NON_SITE_HOSTS)
            or any(same_or_subdomain(host, d) for d in (ctx.employer_domain, ctx.email_domain))
            or _is_company(host.rsplit(".", 1)[0], ctx)
        ):
            continue
        found["site"] = url
    return found


def apply_derived_handles(
    ctx: PersonContext, *, x_handle: str | None, github_user: str | None,
) -> tuple[str | None, str | None]:
    """Fill empty handle slots from the person's own links.

    Host-passed handles always win. A hedged or uncertain identity derives
    nothing. What fills a slot (and any personal site)
    is recorded in ``ctx.derived_handles``, which marks it as discovered by
    the engine rather than supplied. Returns the (x_handle, github_user) to use.
    """
    found = discover_handles(ctx)
    derived: dict = {}
    if not x_handle and found.get("x"):
        x_handle = derived["x"] = found["x"]
    if not github_user and found.get("github"):
        github_user = derived["github"] = found["github"]
    if found.get("site"):
        derived["site"] = found["site"]
    ctx.derived_handles = derived
    return x_handle, github_user


def apply_searched_handles(
    ctx: PersonContext, found: dict, *, x_handle: str | None, github_user: str | None,
) -> tuple[str | None, str | None]:
    """Fill slots still empty from a name search (person_linkedin.search_handles).

    Each filled slot is recorded in ``derived_handles`` and listed in
    ``searched_handles`` so the report labels it a likely match.
    """
    if not x_handle and found.get("x"):
        x_handle = ctx.derived_handles["x"] = found["x"]
        ctx.searched_handles.append("x")
    if not github_user and found.get("github"):
        github_user = ctx.derived_handles["github"] = found["github"]
        ctx.searched_handles.append("github")
    return x_handle, github_user


# Career: roles from a stored LinkedIn profile, split into current jobs, prior
# jobs (newest first) and side roles (board, advisor, investor seats) so a
# board seat never reads as the operating job. Pure functions, no I/O.
FOUNDING = "founding"
OPERATING = "operating"
ADVISOR = "advisor"
BOARD = "board"
INVESTOR = "investor"
SIDE_KINDS = (ADVISOR, BOARD, INVESTOR)

_FOUNDING_RE = re.compile(r"\b(?:co-?\s?)?found(?:er|ers|ing)\b", re.IGNORECASE)
_BOARD_RE = re.compile(
    r"\bboard\s+(?:of\s+(?:directors|trustees|advisors|advisers)|member|director|observer|seat|chair)\b"
    r"|\b(?:member|chair(?:man|woman|person)?)\s+of\s+the\s+board(?:\s+of\s+\w+)?\b"
    r"|\bnon-?\s?executive\s+director\b|\bboard\b(?!\s*-?\s*certified)|\btrustee\b",
    re.IGNORECASE,
)
_ADVISOR_RE = re.compile(r"\b(?:advisor|adviser|advisory)\b", re.IGNORECASE)
_INVESTOR_RE = re.compile(r"\b(?:investor(?!\s+relations)|angel|limited\s+partner)\b", re.IGNORECASE)
# A title naming a job the person does, once any board phrase is removed.
_OPERATING_RE = re.compile(
    r"\b(?:ceo|cto|coo|cfo|cmo|cpo|cro|ciso|chief|president|vp|svp|evp|vice\s+president"
    r"|head|director|manager|engineer|lead|officer|partner|principal|owner|scientist"
    r"|designer|analyst|consultant|developer|editor|producer|specialist|coordinator"
    r"|associate|architect|researcher|professor|dispatcher|planner)\b",
    re.IGNORECASE,
)

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH_YEAR_RE = re.compile(r"^([A-Za-z]{3,9})\.?\s+((?:19|20)\d{2})$")
_ISO_RE = re.compile(r"^((?:19|20)\d{2})-(\d{2})(?:-\d{2})?$")
_YEAR_RE = re.compile(r"^((?:19|20)\d{2})$")
_ONGOING = frozenset({"present", "current", "now"})


def classify_role_kind(title: Any) -> str:
    """``founding``, ``operating``, ``advisor``, ``board`` or ``investor``."""
    text = str(title or "")
    if _FOUNDING_RE.search(text):
        return FOUNDING
    side = [
        kind for kind, pattern in ((ADVISOR, _ADVISOR_RE), (BOARD, _BOARD_RE), (INVESTOR, _INVESTOR_RE))
        if pattern.search(text)
    ]
    if not side:
        return OPERATING
    if _OPERATING_RE.search(_BOARD_RE.sub(" ", text)):
        return OPERATING
    return side[0]


def names_side_seat(title: Any) -> bool:
    """True when a title carries any advisor, board or investor wording and is
    not a founder title, even if an operating word ("CEO", "partner") also
    appears: "Advisor to the CEO" and "Limited Partner" are side seats."""
    text = str(title or "")
    if _FOUNDING_RE.search(text):
        return False
    return any(pattern.search(text) for pattern in (_ADVISOR_RE, _BOARD_RE, _INVESTOR_RE))


def display_date(value: Any) -> str:
    """"Mon YYYY" for a month date, "YYYY" for a year, "" for anything else."""
    text = " ".join(str(value or "").split())
    match = _MONTH_YEAR_RE.match(text)
    if match:
        month = match.group(1)[:3].lower()
        return f"{month.title()} {match.group(2)}" if month in _MONTHS else ""
    match = _ISO_RE.match(text)
    if match:
        month = int(match.group(2))
        return f"{_MONTHS[month - 1].title()} {match.group(1)}" if 1 <= month <= 12 else ""
    match = _YEAR_RE.match(text)
    return match.group(1) if match else ""


def _sort_key(shown: str) -> tuple[int, int]:
    """(year, month) for a displayed date; a year alone sorts as its end."""
    if not shown:
        return (0, 0)
    parts = shown.split()
    if len(parts) == 2:
        return (int(parts[1]), _MONTHS.index(parts[0].lower()) + 1)
    return (int(parts[0]), 13)


def _ongoing(value: Any) -> bool:
    return str(value or "").strip().lower() in _ONGOING


def _entry(role: dict, current: bool) -> dict:
    title = " ".join(str(role.get("title") or "").split())
    return {
        "title": title,
        "company": " ".join(str(role.get("company") or "").split()),
        "kind": classify_role_kind(title),
        "current": current,
        "start": display_date(role.get("start_date")),
        "end": "" if current else display_date(role.get("end_date")),
        "description": str(role.get("description") or ""),
        "location": str(role.get("location") or ""),
        "duration": str(role.get("duration") or ""),
    }


def career_roles(profile: Any) -> dict:
    """``{"current", "prior", "side"}`` from a stored profile.

    Current roles come from ``current_roles`` plus history entries whose end
    is explicitly ongoing ("Present"). Every other history entry is prior,
    newest end first and undated last. Board, advisor and investor roles go
    to ``side`` (current ones first, each marked ``current``) and never to
    the other two lists.
    """
    profile = profile if isinstance(profile, dict) else {}
    seen: set[tuple[str, str, str, str]] = set()
    current: list[dict] = []
    prior: list[dict] = []

    def add(role: Any, is_current: bool) -> None:
        if not isinstance(role, dict):
            return
        entry = _entry(role, is_current)
        if not entry["title"] and not entry["company"]:
            return
        key = (entry["title"].lower(), entry["company"].lower(), entry["start"], entry["end"])
        if key in seen:
            return
        seen.add(key)
        (current if is_current else prior).append(entry)

    for role in profile.get("current_roles") or []:
        add(role, True)
    for role in profile.get("history") or []:
        add(role, isinstance(role, dict) and _ongoing(role.get("end_date")))
    # Newest end first (a role with no end by its start), undated last.
    prior.sort(key=lambda r: (_sort_key(r["end"] or r["start"]), _sort_key(r["start"])), reverse=True)
    return {
        "current": [r for r in current if r["kind"] not in SIDE_KINDS],
        "prior": [r for r in prior if r["kind"] not in SIDE_KINDS],
        "side": [r for r in current + prior if r["kind"] in SIDE_KINDS],
    }
