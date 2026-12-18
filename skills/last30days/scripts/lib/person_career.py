"""A person's career, structured from a stored LinkedIn profile.

``career_roles`` merges the profile's current roles with its history into
three lists: current jobs, prior jobs (newest first), and side roles (board,
advisor and investor seats), so a board seat never reads as the operating
job. Exact repeats collapse; separate tenures at one employer both stay.

``classify_role_kind`` names what a title is, by a fixed precedence: founding
over operating, then advisor, board, investor. ``display_date`` keeps a
date's source precision, "Mon YYYY" or "YYYY".

Pure functions over plain dicts; no I/O.
"""

from __future__ import annotations

import re
from typing import Any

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
