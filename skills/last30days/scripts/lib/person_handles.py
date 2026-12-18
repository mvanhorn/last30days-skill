"""Find a person's X and GitHub handles by searching their name.

A person run whose host passed no ``--x-handle`` or ``--github-user``, and
whose own links named none, searches Google through treg for
``<name> site:x.com`` and ``<name> github``. A result counts only when its URL
is a profile root (``x.com/<handle>``, ``github.com/<user>``) and its title
carries the person's exact first and last name. One distinct handle is used
and labeled a likely match; none or several (namesakes) leave the slot empty.

Never runs for an uncertain identity (LinkedIn already showed namesakes), for
a one-word name, or without a treg key. Queries carry only the name.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlsplit

from . import person, resolve, treg
from .person_linkedin import name_matches

# Seconds the two searches may take together; they run in parallel.
SEARCH_SECONDS = 20.0

_SLOTS = {
    "x": "{name} site:x.com",
    "github": "{name} github",
}

# Title pieces: "Name (@handle) / X", "handle (Name) · GitHub", "Name - Title".
_TITLE_PARTS_RE = re.compile(r"\s+[-|/·–—]\s+|[()]")


def _profile_handle(slot: str, url: str) -> str:
    """The handle when ``url`` is a profile root on the slot's site, else ""."""
    url = str(url or "").strip()
    if slot == "x":
        match = resolve._X_PROFILE_LINK.match(url)
        if not match or match.group(1).lower() in resolve._X_NON_ACCOUNTS:
            return ""
        return match.group(1)
    match = resolve._GITHUB_OWNER_LINK.match(url)
    if not match:
        return ""
    segments = [part for part in urlsplit(url).path.split("/") if part]
    if len(segments) != 1 or match.group(1).lower() in resolve._GITHUB_NON_OWNERS:
        return ""
    return match.group(1).lower()


def _title_names(title: str, handle: str) -> Iterable[str]:
    """Name candidates in a result title: each piece as written, and with a
    leading or trailing handle or site word dropped ("Name handle")."""
    drop = {handle.lower(), "x", "github", "twitter"}
    for part in [title, *_TITLE_PARTS_RE.split(title)]:
        words = part.split()
        while words and words[-1].lower().lstrip("@") in drop:
            words = words[:-1]
        while words and words[0].lower().lstrip("@") in drop and len(words) > 2:
            words = words[1:]
        if words:
            yield " ".join(words)


def matching_handles(slot: str, full_name: str, rows: Iterable[Dict[str, Any]]) -> List[str]:
    """Distinct profile handles whose result title names ``full_name``."""
    found: List[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        handle = _profile_handle(slot, row.get("url") or row.get("link") or "")
        if not handle or handle.lower() in {h.lower() for h in found}:
            continue
        title = str(row.get("title") or "")
        if any(name_matches(full_name, name) for name in _title_names(title, handle)):
            found.append(handle)
    return found


def should_search(ctx: "person.PersonContext", config: Dict[str, Any]) -> bool:
    return (
        ctx.identity_trusted
        and len(ctx.full_name.split()) >= 2
        and treg.is_available(config)
    )


def search_handles(
    ctx: "person.PersonContext",
    config: Dict[str, Any],
    slots: Iterable[str],
    *,
    deadline_monotonic: Optional[float] = None,
) -> Dict[str, str]:
    """Search each empty slot by name; return ``{slot: handle}`` for unique matches."""
    slots = [slot for slot in slots if slot in _SLOTS]
    if not slots or not should_search(ctx, config):
        return {}
    client = treg.shared(config)
    if client is None:
        return {}
    deadline = time.monotonic() + SEARCH_SECONDS
    if deadline_monotonic is not None:
        deadline = min(deadline, deadline_monotonic)
    results: Dict[str, str] = {}
    lock = threading.Lock()

    def _one(slot: str) -> None:
        query = _SLOTS[slot].format(name=ctx.full_name)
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
